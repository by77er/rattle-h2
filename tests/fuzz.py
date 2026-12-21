#!/usr/bin/env python3
"""Throws broken connections at the example server, and checks after each batch that it still answers.

PYTHONPATH=WHEELS tests/fuzz.py PORT SECONDS PID [SEED]

Each connection starts from frames that the `h2` library for Python could send, and then goes wrong: bytes flipped,
frames cut, repeated, dropped or out of order, lengths and streams changed, header blocks of random bytes. What the
server sends back is read frame by frame, so nonsense from its side shows too. PID is the server's, whose memory has to
stay small.
"""

import random
import re
import socket
import struct
import sys
import threading
import time

import hpack

PORT, SECONDS, PID = int(sys.argv[1]), float(sys.argv[2]), int(sys.argv[3])
SEED = int(sys.argv[4]) if len(sys.argv) > 4 else 1
PREFACE = b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n"
counts = {"connections": 0, "frames": 0, "goaway": 0, "reset": 0, "answers": 0}
wrong = []


def frame(kind, flags, stream, payload, length=None):
    size = len(payload) if length is None else length
    return struct.pack(">I", size & 0xFFFFFF)[1:] + bytes([kind, flags]) + struct.pack(">I", stream) + payload


def fields(rng, encoder):
    some = [(":method", rng.choice(["GET", "POST"])), (":scheme", "http"), (":path", rng.choice(["/", "/echo", "/large"])),
            (":authority", "x")]
    some += [(rng.choice(["a", "content-length", "te", "cookie", "x-" + "y" * rng.randrange(40)]), str(rng.randrange(9)))
             for _ in range(rng.randrange(4))]
    if rng.random() < 0.2:
        rng.shuffle(some)
    return encoder.encode(some, huffman=rng.random() < 0.5)


def good_frame(rng, encoder, streams):
    """One that the server should bear, or answer with an error of one stream only."""
    kind = rng.choice([0, 0, 0, 1, 1, 2, 3, 4, 6, 8, 8, 10])
    if kind == 1 or not streams:
        streams.append((streams[-1] if streams else -1) + 2 * rng.randrange(1, 3))
        return frame(1, 4 | (rng.random() < 0.3), streams[-1], fields(rng, encoder))
    known = rng.choice(streams[-5:])
    if kind == 0:
        padding = rng.randrange(20)
        body = rng.randbytes(rng.choice([0, 1, 50, 3000]))
        return frame(0, 8 | (rng.random() < 0.2), known, bytes([padding]) + body + bytes(padding)) if rng.random() < 0.3 else \
            frame(0, rng.random() < 0.2, known, body)
    if kind == 2:
        return frame(2, 0, known, rng.randbytes(5))
    if kind == 3:
        return frame(3, 0, known, struct.pack(">I", 8)) if rng.random() < 0.3 else frame(6, 0, 0, rng.randbytes(8))
    if kind == 4:
        return frame(4, 0, 0, struct.pack(">HI", 4, rng.choice([0, 1, 100, 65535, 200000])))
    if kind == 6:
        return frame(6, rng.randrange(2), 0, rng.randbytes(8))
    if kind == 8:
        return frame(8, 0, rng.choice([0, known]), struct.pack(">I", rng.choice([1, 100, 65535])))
    return frame(rng.randrange(10, 256), rng.randrange(256), rng.randrange(60), rng.randbytes(rng.randrange(30)))


def one_frame(rng, encoder, streams):
    known = rng.choice(streams) if streams and rng.random() < 0.8 else rng.randrange(0, 60)
    kind = rng.choices(range(12), [30, 25, 3, 8, 6, 1, 5, 1, 12, 5, 2, 1])[0]
    if kind == 0:
        body = rng.randbytes(rng.choice([0, 1, 100, 16384, 20000]) if rng.random() < 0.3 else rng.randrange(200))
        if rng.random() < 0.3:
            body = bytes([rng.randrange(20)]) + body
            return frame(0, 8 | rng.randrange(2), known, body)
        return frame(0, rng.randrange(2), known, body)
    if kind == 1:
        if rng.random() < 0.8:
            streams.append((streams[-1] if streams else -1) + 2 * rng.randrange(1, 3))
            known = streams[-1]
        block = fields(rng, encoder) if rng.random() < 0.8 else rng.randbytes(rng.randrange(60))
        if rng.random() < 0.3 and len(block) > 1:
            cut = rng.randrange(len(block))
            return frame(1, rng.randrange(2), known, block[:cut]) + frame(9, 4, known, block[cut:])
        return frame(1, 4 | rng.randrange(2), known, block)
    if kind == 3:
        return frame(3, 0, known, struct.pack(">I", rng.randrange(20)))
    if kind == 4:
        return frame(4, rng.choice([0, 0, 0, 1]), 0,
                     b"".join(struct.pack(">HI", rng.randrange(8), rng.choice([0, 1, 100, 65535, 2**31 - 1, 2**31])) for _ in range(rng.randrange(4))))
    if kind == 6:
        return frame(6, rng.randrange(2), 0, rng.randbytes(8))
    if kind == 8:
        return frame(8, 0, rng.choice([0, known]), struct.pack(">I", rng.choice([0, 1, 1000, 2**31 - 1, 2**32 - 1])))
    return frame(kind, rng.randrange(256), rng.choice([0, known]), rng.randbytes(rng.randrange(30)))


def spoil(rng, frames):
    how = rng.randrange(7)
    place = rng.randrange(len(frames))
    if how == 0:
        frames[place] = frames[place][: rng.randrange(len(frames[place]) + 1)]
    elif how == 1:
        frames.insert(place, frames[rng.randrange(len(frames))])
    elif how == 2:
        frames[place : place + 1] = [frames[place]] * rng.choice([2, 50, 400])
    elif how == 3 and len(frames[place]):
        bad = bytearray(frames[place])
        for _ in range(rng.randrange(1, 4)):
            bad[rng.randrange(len(bad))] ^= 1 << rng.randrange(8)
        frames[place] = bytes(bad)
    elif how == 4:
        rng.shuffle(frames)
    elif how == 5:
        frames.insert(place, rng.randbytes(rng.randrange(40)))


def read_all(connection, sink):
    """Everything the server sends has to be whole frames of at most 16 KiB."""
    data = bytearray()
    try:
        while part := connection.recv(65536):
            data += part
            while len(data) >= 9:
                length = int.from_bytes(data[:3], "big")
                if length > 16384 or data[3] > 9 or data[3] in (2, 5):
                    wrong.append(f"the server sent a frame of kind {data[3]} and length {length}")
                    return
                if len(data) < 9 + length:
                    break
                sink.append(data[3])
                del data[: 9 + length]
    except OSError:
        pass


def attack(rng):
    encoder, streams, madness = hpack.Encoder(), [], rng.choice([0, 0.02, 0.1, 1])
    frames = [frame(4, 0, 0, b"")] + [
        (one_frame if rng.random() < madness else good_frame)(rng, encoder, streams) for _ in range(rng.randrange(1, 80))]
    for _ in range(0 if rng.random() < 0.5 else rng.choice([1, 1, 2, 5])):
        spoil(rng, frames)
    data = PREFACE + b"".join(frames) if rng.random() < 0.97 else rng.randbytes(100)
    with socket.create_connection(("127.0.0.1", PORT), timeout=5) as connection:
        got = []
        reader = threading.Thread(target=read_all, args=(connection, got))
        reader.start()
        try:
            while data:
                cut = rng.choice([len(data), rng.randrange(1, 100), 5000])
                connection.sendall(data[:cut])
                data = data[cut:]
            connection.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        reader.join(8)
        if reader.is_alive():
            wrong.append("the server doesn't close a connection that the client has closed")
    counts["connections"] += 1
    counts["frames"] += len(frames)
    counts["goaway"] += 7 in got
    counts["reset"] += got.count(3)
    counts["answers"] += got.count(1)


def answers():
    block = hpack.Encoder().encode([(":method", "GET"), (":scheme", "http"), (":path", "/"), (":authority", "x")])
    with socket.create_connection(("127.0.0.1", PORT), timeout=5) as connection:
        connection.sendall(PREFACE + frame(4, 0, 0, b"") + frame(1, 5, 1, block))
        data = b""
        while b"Hello from Rattle!\n" not in data:
            part = connection.recv(65536)
            if not part:
                return False
            data += part
    return True


def memory():
    return int(re.search(r"VmRSS:\s+(\d+)", open(f"/proc/{PID}/status").read())[1]) / 1024


def work(seed):
    rng = random.Random(seed)
    while time.time() < end and not wrong:
        try:
            attack(rng)
        except Exception as error:
            wrong.append(repr(error))


end = time.time() + SECONDS
threads = [threading.Thread(target=work, args=(SEED * 1000 + n,)) for n in range(6)]
for thread in threads:
    thread.start()
most = 0
while any(thread.is_alive() for thread in threads):
    time.sleep(0.5)
    most = max(most, memory())
    if not answers():
        wrong.append("the server doesn't answer any more")
for thread in threads:
    thread.join()
print(f"{counts}, at most {most:.0f} MiB")
if most > 300:
    wrong.append("too much memory")
if wrong:
    sys.exit("wrong: " + wrong[0])
