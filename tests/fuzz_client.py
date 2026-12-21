#!/usr/bin/env python3
"""Tries the client against servers made to be hard on it, some correct and some broken.

PYTHONPATH=WHEELS tests/fuzz_client.py PROGRAM SECONDS [SEED]

PROGRAM is the client of examples/plain. A correct server is the `h2` library for Python, which reads everything that the
client sends and refuses what breaks the protocol, also streams or bytes above the limits that it gave. It answers in a
random order, with early responses, trailers, refusals, resets and GOAWAY. Then what the client printed has to be what was
sent, for each request, and no request may be tried again that the server has done something with.

A broken server sends spoiled frames. Then the client has to end soon, by itself, without a panic, in little memory.
"""

import collections
import random
import resource
import socket
import struct
import subprocess
import sys
import threading
import time

import h2.config
import h2.connection
import h2.errors
import h2.events
import h2.exceptions
import h2.settings
import hpack

PROGRAM, SECONDS = sys.argv[1], float(sys.argv[2])
SEED = int(sys.argv[3]) if len(sys.argv) > 3 else 1
counts = collections.Counter()
wrong = []


def checksum(data):
    total = 1
    for byte in data:
        total = (total * 31 + byte) & 0xFFFFFFFF
    return total


def frame(kind, flags, stream, payload, length=None):
    size = len(payload) if length is None else length
    return struct.pack(">I", size & 0xFFFFFF)[1:] + bytes([kind, flags]) + struct.pack(">I", stream) + payload


class Plan:
    """What a server does with one request. The client has to print `line`, except for a refusal."""

    def __init__(self, rng, method, path, stream):
        self.path, self.stream = path, stream
        self.interim = rng.choice([0, 0, 0, 1, 3])
        self.status = rng.choice(["200", "200", "404", "500", "204", "304"])
        self.body = b"" if method == "HEAD" or self.status in ("204", "304") else \
            rng.randbytes(rng.choice([0, 1, 10, 1000, 20000, 90000]))
        self.length = str(len(self.body)) if self.status == "200" and method != "HEAD" and rng.random() < 0.5 else \
            "77" if method == "HEAD" or self.status == "304" else None
        self.trailers = rng.choice([0, 0, 2])
        self.end = rng.choices(["whole", "refuse", "reset"], [20, 2, 1])[0]
        self.cut = rng.randrange(len(self.body) + 1)
        self.sent, self.began, self.over = 0, False, False
        sent = self.body if self.end == "whole" else self.body[: self.cut]
        how = "done" if self.end == "whole" else "gone 2"
        trailers = self.trailers if self.end == "whole" else 0
        self.line = f"{how} {method} {path} {self.status} {len(sent)} {checksum(sent)} interim {self.interim} trailers {trailers}"


def correct(rng, connection, seen):
    """Serves one connection. It gives the lines that the client has to print for it."""
    config = h2.config.H2Configuration(client_side=False, header_encoding="utf-8")
    server = h2.connection.H2Connection(config)
    limit = rng.choice([1, 2, 5, 100, 1000])
    server.initiate_connection()
    # These hold once the client has answered them (RFC 9113, 6.5.3).
    codes = h2.settings.SettingCodes
    server.update_settings({
        codes.MAX_CONCURRENT_STREAMS: rng.choice([1, 2, 5, 100, 1000]),
        codes.INITIAL_WINDOW_SIZE: rng.choice([1, 100, 65535, 1000000]),
        codes.HEADER_TABLE_SIZE: rng.choice([0, 100, 4096]),
    })
    plans, lines, last, begun, highest = {}, [], None, 0, 0
    leaves_at = rng.randrange(1, 40) if rng.random() < 0.3 else None
    connection.settimeout(0.002)
    until = time.time() + 20
    while time.time() < until:
        if data := server.data_to_send():
            connection.settimeout(5)
            connection.sendall(data)
            connection.settimeout(0.002)
        try:
            data = connection.recv(65536)
            if not data:
                break
        except TimeoutError:
            data = b""
        for event in server.receive_data(data):
            if isinstance(event, h2.events.RequestReceived):
                fields = dict(event.headers)
                counts["requests"] += 1
                if last is not None and event.stream_id > last:
                    continue
                if fields[":path"] in seen:
                    raise ValueError("a request came again that the server had done something with")
                begun, highest = begun + 1, event.stream_id
                plans[event.stream_id] = plan = Plan(rng, fields[":method"], fields[":path"], event.stream_id)
                if plan.end != "refuse":
                    seen.add(plan.path)
                else:
                    counts["refused"] += 1
            elif isinstance(event, h2.events.DataReceived):
                if event.flow_controlled_length:
                    server.acknowledge_received_data(event.flow_controlled_length, event.stream_id)
            elif isinstance(event, h2.events.ConnectionTerminated):
                return lines
        if leaves_at is not None and begun >= leaves_at and last is None:
            last = rng.choice([highest, highest, 2**31 - 1])
            connection.settimeout(5)
            connection.sendall(server.data_to_send() + frame(7, 0, 0, struct.pack(">II", last, 0)))
            connection.settimeout(0.002)
            counts["goaway"] += 1
        for plan in rng.sample(list(plans.values()), min(len(plans), 5)):
            if advance(rng, server, plan):
                del plans[plan.stream]
                if plan.end != "refuse":
                    lines.append(plan.line)
    return lines


def advance(rng, server, plan):
    """Sends some of an answer. It is true once nothing more is to come."""
    if plan.end == "refuse":
        server.reset_stream(plan.stream, h2.errors.ErrorCodes.REFUSED_STREAM)
        return True
    if not plan.began:
        for _ in range(plan.interim):
            server.send_headers(plan.stream, [(":status", rng.choice(["100", "103"])), ("link", "x")])
        fields = [(":status", plan.status), ("x-some", "y" * rng.choice([1, 100, 20000]))]
        if plan.length is not None:
            fields.append(("content-length", plan.length))
        ends = plan.end == "whole" and not plan.body and not plan.trailers and rng.random() < 0.7
        server.send_headers(plan.stream, fields, end_stream=ends)
        plan.began = True
        return ends
    whole = plan.body if plan.end == "whole" else plan.body[: plan.cut]
    room = min(server.local_flow_control_window(plan.stream), server.max_outbound_frame_size - 40)
    size = min(rng.choice([1, 5000, 16384]), room, len(whole) - plan.sent)
    if size > 0:
        padding = rng.choice([None, None, 0, 20]) if room > size + 40 else None
        server.send_data(plan.stream, whole[plan.sent : plan.sent + size], pad_length=padding)
        plan.sent += size
    if plan.sent < len(whole):
        return False
    if plan.end == "reset":
        server.reset_stream(plan.stream, h2.errors.ErrorCodes.INTERNAL_ERROR)
    elif plan.trailers:
        server.send_headers(plan.stream, [("x-end", "yes")] * plan.trailers, end_stream=True)
    else:
        server.end_stream(plan.stream)
    return True


def broken(rng, connection):
    """Sends frames that are partly nonsense, whatever comes."""
    encoder, streams, madness = hpack.Encoder(), 0, rng.choice([0.05, 0.3, 1])
    frames = [frame(4, 0, 0, b"")]
    for _ in range(rng.randrange(1, 60)):
        streams += 2 * (rng.random() < 0.3)
        stream = rng.choice([1, 3, 5, 1 + streams]) if rng.random() > madness else rng.randrange(20)
        kind = rng.choices(range(12), [30, 30, 2, 4, 5, 2, 4, 2, 10, 4, 2, 1])[0]
        payload = rng.randbytes(rng.choice([0, 1, 4, 8, 50, 16384, 17000]))
        flags = rng.randrange(256) if rng.random() < madness else rng.choice([0, 0, 0, 1])
        if kind in (1, 9) and rng.random() > madness / 2:
            some = [(":status", rng.choice(["200", "100", "103", "20", "101", "2000"]))] if rng.random() < 0.8 else []
            some += [(rng.choice(["a", "content-length", "x" * 50, "Bad", ":path"]), str(rng.randrange(99))) for _ in range(rng.randrange(3))]
            payload, flags = encoder.encode(some), 4 | (flags & 1)
        elif kind == 8:
            stream, payload = rng.choice([0, stream]), struct.pack(">I", rng.choice([0, 1, 70000, 2**31 - 1]))
        elif kind == 4:
            stream, payload = 0, struct.pack(">HI", rng.randrange(7), rng.choice([0, 1, 5, 65535, 2**31]))
        elif kind == 7:
            stream, payload = 0, struct.pack(">II", rng.choice([0, 1, 3, 2**31 - 1]), rng.randrange(14))
        elif kind == 3:
            payload = struct.pack(">I", rng.randrange(15))
        elif kind == 6:
            stream, payload = 0, rng.randbytes(8)
        frames += [frame(kind, flags, stream, payload)] * (1 if rng.random() < 0.95 else rng.choice([2, 100, 1000]))
    if rng.random() < 0.3:
        spoiled = bytearray(frames[rng.randrange(len(frames))])
        for _ in range(3):
            spoiled[rng.randrange(len(spoiled))] ^= 1 << rng.randrange(8)
        frames.insert(rng.randrange(len(frames)), bytes(spoiled))
    counts["frames"] += len(frames)
    data = b"".join(frames)
    connection.settimeout(5)
    drain = threading.Thread(target=swallow, args=(connection,))
    drain.start()
    while data:
        cut = rng.choice([len(data), rng.randrange(1, 100), 5000])
        connection.sendall(data[:cut])
        data = data[cut:]
    connection.shutdown(socket.SHUT_WR)
    drain.join(8)


def swallow(connection):
    try:
        while connection.recv(65536):
            pass
    except OSError:
        pass


def one(rng, number):
    is_correct = rng.random() < 0.6
    times = rng.choice([1, 3, 30])
    wishes = []
    for n in range(rng.randrange(1, 5)):
        method = rng.choice(["GET", "HEAD", "POST"])
        wishes += [method, f"/{number}-{n}", str(rng.choice([1, 1000, 70000]) if method == "POST" else 0)]
    if is_correct:
        # Each path is asked for once, so that a request that came twice shows.
        times, more = 1, rng.choice([0, 10, 60])
        for n in range(more):
            wishes += ["GET", f"/{number}+{n}", "0"]
    lines, seen, failure = [], set(), []
    with socket.create_server(("127.0.0.1", 0)) as listener:
        listener.settimeout(0.1)

        def serve():
            while not done.is_set():
                try:
                    connection, _ = listener.accept()
                except TimeoutError:
                    continue
                counts["connections"] += 1
                with connection:
                    try:
                        if is_correct:
                            lines.extend(correct(rng, connection, seen))
                        else:
                            broken(rng, connection)
                    except h2.exceptions.ProtocolError as error:
                        failure.append(f"the client broke the protocol: {error!r}")
                    except ValueError as error:
                        failure.append(str(error))
                    except OSError as error:
                        if is_correct:
                            failure.append(f"the client went away: {error!r}")

        done = threading.Event()
        server = threading.Thread(target=serve)
        server.start()
        command = [PROGRAM, str(listener.getsockname()[1]), str(times), *wishes]
        try:
            run = subprocess.run(command, capture_output=True, text=True, timeout=60, check=False,
                                 preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_AS, (400 << 20, 400 << 20)))
            if run.returncode:
                failure.append(f"exit {run.returncode}: {run.stderr[-300:]}")
            printed = run.stdout.splitlines()
        except subprocess.TimeoutExpired:
            failure.append("the client doesn't end")
            printed = []
        done.set()
        server.join()
    if is_correct and not failure:
        told = sorted(line for line in printed if line.startswith(("done", "gone")))
        if told != sorted(lines):
            failure.append(f"the client says {sorted(set(told) - set(lines))[:3]}, but was sent {sorted(set(lines) - set(told))[:3]}")
        elif printed[-1] != "left 0" and not any(line.startswith("refused") for line in printed):
            failure.append("requests are left, although none was refused: " + " | ".join(printed[-4:]))
        counts["answers"] += len(told)
    if failure:
        wrong.append(f"seed {number}: {failure[0]}")
    counts["correct" if is_correct else "broken"] += 1


def work(first):
    number = first
    while time.time() < end and not wrong:
        one(random.Random(number), number)
        number += 1


if __name__ == "__main__":
    if len(sys.argv) > 4:
        one(random.Random(int(sys.argv[4])), int(sys.argv[4]))
    end = time.time() + SECONDS
    threads = [threading.Thread(target=work, args=((SEED * 100 + n) * 1000000,)) for n in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    print(dict(counts))
    if wrong:
        sys.exit("wrong: " + wrong[0])
