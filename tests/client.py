#!/usr/bin/env python3
"""Checks the example server with the `h2` library for Python, which knows nothing of this one.

PYTHONPATH=WHEELS tests/client.py PORT [CHECK]...
"""

import os
import random
import signal
import socket
import sys
import time

import h2.config
import h2.connection
import h2.errors
import h2.events
import h2.settings
import hpack
import hyperframe.frame

PORT = int(sys.argv[1])


class Client:
    def __init__(self, window=None):
        self.socket = socket.create_connection(("127.0.0.1", PORT), timeout=20)
        self.core = h2.connection.H2Connection(h2.config.H2Configuration(client_side=True, header_encoding="utf-8"))
        self.core.initiate_connection()
        if window is not None:
            self.core.update_settings({h2.settings.SettingCodes.INITIAL_WINDOW_SIZE: window})
        self.streams = {}
        self.over = None
        self.flush()

    def flush(self):
        self.socket.sendall(self.core.data_to_send())

    def request(self, path, method="GET", ends=True, extra=()):
        stream = self.core.get_next_available_stream_id()
        fields = [(":method", method), (":scheme", "http"), (":authority", "localhost"), (":path", path), *extra]
        self.core.send_headers(stream, fields, end_stream=ends)
        self.streams[stream] = {"body": bytearray(), "fields": None, "trailers": None, "ended": False, "reset": None}
        self.flush()
        return stream

    def pump(self, consume=True):
        data = self.socket.recv(65536)
        if not data:
            self.over = self.over or "closed"
            return False
        for event in self.core.receive_data(data):
            one = self.streams.get(getattr(event, "stream_id", None))
            if isinstance(event, h2.events.ResponseReceived):
                one["fields"] = dict(event.headers)
            elif isinstance(event, h2.events.DataReceived):
                one["body"] += event.data
                if consume:
                    self.core.acknowledge_received_data(event.flow_controlled_length, event.stream_id)
            elif isinstance(event, h2.events.TrailersReceived):
                one["trailers"] = dict(event.headers)
            elif isinstance(event, h2.events.StreamEnded):
                one["ended"] = True
            elif isinstance(event, h2.events.StreamReset):
                if one is not None:
                    one["reset"] = event.error_code
            elif isinstance(event, h2.events.ConnectionTerminated):
                self.over = event.error_code
        self.flush()
        return True

    def finish(self, *streams):
        while not all(self.streams[stream]["ended"] or self.streams[stream]["reset"] is not None for stream in streams):
            assert self.pump(), f"the connection ended: {self.over}"

    def send_all(self, bodies, chunk=20000, trailers=None):
        """Sends the bodies of several streams in turns, in pieces of random size."""
        left = {stream: memoryview(body) for stream, body in bodies.items()}
        while left:
            moved = False
            for stream in list(left):
                room = min(self.core.local_flow_control_window(stream), self.core.max_outbound_frame_size, chunk)
                if room > 0 and len(left[stream]):
                    count = random.randint(1, min(room, len(left[stream])))
                    self.core.send_data(stream, bytes(left[stream][:count]), pad_length=random.choice([None, 0, 7]))\
                        if count + 8 <= room else self.core.send_data(stream, bytes(left[stream][:count]))
                    left[stream] = left[stream][count:]
                    moved = True
                if not len(left[stream]):
                    if trailers:
                        self.core.send_headers(stream, trailers, end_stream=True)
                    else:
                        self.core.end_stream(stream)
                    del left[stream]
            self.flush()
            if left and not moved:
                assert self.pump(), f"the connection ended: {self.over}"


def hello():
    client = Client()
    stream = client.request("/")
    client.finish(stream)
    one = client.streams[stream]
    assert one["fields"][":status"] == "200" and one["body"] == b"Hello from Rattle!\n"


def not_found():
    client = Client()
    stream = client.request("/nothing")
    client.finish(stream)
    assert client.streams[stream]["fields"][":status"] == "404"


def many_echoes():
    """Each stream gets its own bytes back, while all of them go on at once."""
    client = Client()
    bodies = {client.request("/echo", "POST", ends=False): random.randbytes(random.randint(0, 300_000)) for _ in range(40)}
    client.send_all(bodies)
    client.finish(*bodies)
    for stream, body in bodies.items():
        assert client.streams[stream]["body"] == body, stream


def trailers():
    client = Client()
    stream = client.request("/echo", "POST", ends=False)
    client.send_all({stream: b"abc"}, trailers=[("x-sum", "6")])
    client.finish(stream)
    assert client.streams[stream]["trailers"] == {"x-sum": "6"}


def large():
    client = Client()
    stream = client.request("/large")
    client.finish(stream)
    assert client.streams[stream]["body"] == b"x" * (16384 * 1024)


def small_windows():
    """The server never sends more than the windows allow, or the library would complain."""
    client = Client(window=1000)
    streams = [client.request("/large") for _ in range(3)]
    for _ in range(400):
        client.pump()
    assert all(len(client.streams[stream]["body"]) > 1000 for stream in streams)


def not_consumed():
    """A client that takes nothing gets one window, and other requests go on."""
    client = Client(window=5000)
    stuck = client.request("/large")
    end = time.time() + 1
    client.socket.settimeout(0.3)
    while time.time() < end:
        try:
            client.pump(consume=False)
        except TimeoutError:
            break
    assert len(client.streams[stuck]["body"]) == 5000
    client.socket.settimeout(20)
    other = client.request("/")
    client.finish(other)
    assert client.streams[other]["body"] == b"Hello from Rattle!\n"


def reset_and_go_on():
    client = Client()
    for _ in range(20):
        stream = client.request("/slow")
        client.core.reset_stream(stream)
    stream = client.request("/")
    client.finish(stream)
    assert client.streams[stream]["ended"]


def rapid_reset():
    """CVE-2023-44487: a client that keeps opening and resetting streams loses its connection."""
    client = Client()
    try:
        for _ in range(6000):
            client.core.reset_stream(client.request("/"))
            client.flush()
        while client.pump():
            pass
    except ConnectionError:
        client.over = client.over or "closed"
    assert client.over in (h2.errors.ErrorCodes.ENHANCE_YOUR_CALM, "closed"), client.over


def rapid_reset_slow():
    """The same on requests whose answers take a second. Once the server has no room for more of them it refuses those that
    come, and a refused request does no work and costs nothing. So a short burst may pass, but one that goes on doesn't."""
    client = Client()
    began = time.time()
    try:
        while client.over is None and time.time() < began + 60:
            for _ in range(100):
                client.core.reset_stream(client.request("/slow"))
            client.flush()
            client.socket.settimeout(0.01)
            try:
                if not client.pump():
                    break
            except TimeoutError:
                pass
            client.socket.settimeout(20)
        while client.pump():
            pass
    except (ConnectionError, h2.exceptions.ProtocolError):
        client.over = client.over or "closed"
    assert client.over in (h2.errors.ErrorCodes.ENHANCE_YOUR_CALM, "closed"), client.over
    print(f"   it ended after {time.time() - began:.1f} s")


def slow_leavers():
    """Visitors who leave at a normal pace never end a connection that others share."""
    client = Client()
    stays = client.request("/echo", "POST", ends=False)
    for _ in range(260):
        client.core.reset_stream(client.request("/slow"))
        client.flush()
        time.sleep(0.02)
    client.send_all({stays: b"still here"})
    client.finish(stays)
    assert client.streams[stays]["body"] == b"still here"


def leaving_costs_come_back():
    """A crowd may leave at once, and after some time another one. Together they are more than may leave at once."""
    client = Client()
    stays = client.request("/echo", "POST", ends=False)
    for wait in (12, 0):
        for _ in range(1500):
            client.core.reset_stream(client.request("/slow"))
        client.flush()
        time.sleep(wait)
    client.send_all({stays: b"still here"})
    client.finish(stays)
    assert client.streams[stays]["body"] == b"still here"


def crowd():
    """A proxy may send this many requests before it knows the limit. Those over it are refused, and nothing else happens."""
    client = Client()
    streams = []
    for _ in range(1024):
        stream = client.core.get_next_available_stream_id()
        client.core.send_headers(stream, [(":method", "GET"), (":scheme", "http"), (":authority", "a"), (":path", "/slow")], end_stream=True)
        client.streams[stream] = {"body": bytearray(), "fields": None, "trailers": None, "ended": False, "reset": None}
        streams.append(stream)
    client.flush()
    client.finish(*streams)
    ends = [client.streams[stream] for stream in streams]
    refused = [one["reset"] for one in ends if one["reset"] is not None]
    assert set(refused) == {h2.errors.ErrorCodes.REFUSED_STREAM} and len(refused) <= 924, len(refused)
    assert all(one["body"] == b"At last.\n" for one in ends if one["reset"] is None)
    last = client.request("/")
    client.finish(last)
    assert client.streams[last]["ended"]


def headers(stream, fields, flags=("END_HEADERS",)):
    """A frame that the library wouldn't send."""
    frame = hyperframe.frame.HeadersFrame(stream, hpack.Encoder().encode([(hpack.NeverIndexedHeaderTuple(*one)) for one in fields]))
    for flag in flags:
        frame.flags.add(flag)
    return frame.serialize()


def late_trailers():
    """Trailers may still come for each of 100 streams that the server has answered and reset."""
    client = Client()
    streams = [client.request("/nothing", "POST", ends=False) for _ in range(100)]
    client.finish(*streams)
    while any(client.streams[stream]["reset"] is None for stream in streams):
        assert client.pump(), f"the connection ended: {client.over}"
    for stream in streams:
        client.socket.sendall(headers(stream, [("x-sum", "1")], ("END_HEADERS", "END_STREAM")))
    last = client.request("/")
    client.finish(last)
    assert client.streams[last]["ended"]


def last_never_rises():
    """What a GOAWAY says about the last stream isn't more than an earlier one said (RFC 9113, 6.8)."""
    client = Client()
    lasts = []
    client.request("/slow")  # The connection goes on until this is answered.
    first = client.request("/leave")
    late = headers(first + 2, [(":method", "GET"), (":scheme", "http"), (":authority", "a"), (":path", "/")], ("END_HEADERS", "END_STREAM"))
    data = b""
    wrong = hyperframe.frame.PingFrame(0, b"12345678").serialize()
    wrong = wrong[:8] + b"\x01" + wrong[9:]
    sent = False
    while True:
        part = client.socket.recv(65536)
        if not part:
            break
        data += part
        while len(data) >= 9 and len(data) >= 9 + int.from_bytes(data[:3], "big"):
            size = 9 + int.from_bytes(data[:3], "big")
            if data[3] == 7:
                lasts.append(int.from_bytes(data[9:13], "big"))
            data = data[size:]
        if lasts and not sent:
            sent = True
            # Another request on its way, and then a mistake, for which the server says the number again.
            try:
                client.socket.sendall(late + wrong)
            except ConnectionError:
                break
    assert lasts and lasts == sorted(lasts, reverse=True) and lasts[0] == first, lasts


def wrong_response():
    """A server's own mistake costs the request that it was for, and no other."""
    client = Client()
    other = client.request("/slow")
    bad = client.request("/bad")
    client.finish(bad, other)
    assert client.streams[bad]["reset"] is not None and client.streams[bad]["fields"] is None
    assert client.streams[other]["body"] == b"At last.\n"


def large_fields():
    """So does a request with too many fields, and those after it are understood."""
    client = Client()
    other = client.request("/slow")
    big = client.request("/", extra=[(f"x-{place}", "y" * 1000) for place in range(100)])
    client.finish(big, other)
    assert client.streams[big]["reset"] is not None
    assert client.streams[other]["body"] == b"At last.\n"
    last = client.request("/")
    client.finish(last)
    assert client.streams[last]["body"] == b"Hello from Rattle!\n"


def bomb():
    """A small block that stands for very many bytes ends the connection, before those are made."""
    client = Client()
    fields = hpack.Encoder().encode([(":method", "GET"), (":scheme", "http"), (":authority", "a"), (":path", "/"), ("x-a", "y" * 3900)])
    frame = hyperframe.frame.HeadersFrame(1, fields + b"\xbe" * 12_000)
    for flag in ("END_HEADERS", "END_STREAM"):
        frame.flags.add(flag)
    try:
        client.socket.sendall(frame.serialize())
        while client.over is None and client.pump():
            pass
    except ConnectionError:
        client.over = client.over or "closed"
    assert client.over in (h2.errors.ErrorCodes.ENHANCE_YOUR_CALM, "closed"), client.over



def quiet():
    """A client that connects and says nothing, and one that stops asking, are let go after five quiet seconds."""
    silent = socket.create_connection(("127.0.0.1", PORT), timeout=20)
    client = Client()
    client.finish(client.request("/"))
    began = time.time()
    while client.pump():
        pass
    took = time.time() - began
    # A GOAWAY came before the end. Its code is NO_ERROR, which is 0, so `over` can't tell it from a plain close.
    assert client.core.state_machine.state == h2.connection.ConnectionState.CLOSED, client.over
    assert 4.5 < took < 8, took
    silent.settimeout(5)
    while silent.recv(65536):
        pass
    silent.close()


def chatty():
    """A client that sends a PING each second but never asks is let go after five seconds."""
    client = Client()
    client.socket.settimeout(1)
    began = time.time()
    while time.time() - began < 15:
        if client.core.state_machine.state != h2.connection.ConnectionState.CLOSED:
            client.core.ping(b"stillhi!")
            try:
                client.flush()
            except OSError:
                break
        try:
            if not client.pump():
                break
        except socket.timeout:
            pass
        except OSError:
            break
    took = time.time() - began
    assert client.core.state_machine.state == h2.connection.ConnectionState.CLOSED, f"still open after {took:.1f} s"
    assert 4.5 < took < 8, took


def trickle():
    """A client that sends its preface a byte at a time is let go after five seconds."""
    raw = socket.create_connection(("127.0.0.1", PORT), timeout=20)
    raw.settimeout(0.5)
    preface = b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n" * 2
    began = time.time()
    over = None
    for byte in preface:
        try:
            raw.sendall(bytes([byte]))
            if raw.recv(65536) == b"":
                over = time.time() - began
                break
        except socket.timeout:
            pass
        except OSError:
            over = time.time() - began
            break
    raw.close()
    assert over is not None, "still open after the whole preface, twice over"
    assert 4.5 < over < 8, over


def steady():
    """A client that asks every three seconds stays, though no request is ever open for five."""
    client = Client()
    for _ in range(5):
        client.finish(client.request("/"))
        time.sleep(3)
    client.finish(client.request("/"))
    assert client.core.state_machine.state != h2.connection.ConnectionState.CLOSED, client.over
    client.socket.close()


def length():
    """A handler is told the length that a request's `content-length` gives, and none without one."""
    client = Client()
    given = client.request("/length", "POST", ends=False, extra=[("content-length", "5")])
    client.core.send_data(given, b"hello", end_stream=True)
    none = client.request("/length", "POST", ends=False)
    client.core.send_data(none, b"hello", end_stream=True)
    client.flush()
    client.finish(given, none)
    assert client.streams[given]["body"] == b"5", client.streams[given]["body"]
    assert client.streams[none]["body"] == b"none", client.streams[none]["body"]
    client.socket.close()


def stalled():
    """A response that the client gives no window is given up after three seconds, and the connection goes on."""
    client = Client(window=0)
    stuck = client.request("/large")
    began = time.time()
    while client.streams[stuck]["reset"] is None:
        assert client.pump(consume=False), client.over
    took = time.time() - began
    assert client.streams[stuck]["reset"] == h2.errors.ErrorCodes.CANCEL, client.streams[stuck]["reset"]
    assert 2.5 < took < 5, took
    client.core.update_settings({h2.settings.SettingCodes.INITIAL_WINDOW_SIZE: 65535})
    client.flush()
    other = client.request("/")
    client.finish(other)
    assert client.streams[other]["body"] == b"Hello from Rattle!\n"
    client.socket.close()


def listening(path="/events", gap=7):
    """A response that the server keeps sending, slower than the idle time, while the client sends nothing at all, isn't
    cut: an open stream is busy."""
    client = Client()
    client.socket.settimeout(gap + 10)
    stream = client.request(path)
    began = time.time()
    while not client.streams[stream]["ended"]:
        assert client.pump(consume=False), f"the connection ended after {time.time() - began:.1f} s: {client.over}"
    took = time.time() - began
    assert client.streams[stream]["body"] == b"data: one\n\ndata: two\n\ndata: three\n\n", client.streams[stream]["body"]
    assert 2 * gap - 0.5 < took < 2 * gap + 3, took
    client.socket.close()


def listening_long():
    """The same with 20 seconds between events, four times the idle time."""
    listening("/events-long", 20)


class Raw:
    """A client that reads frames by hand, since the `h2` library refuses those that come after a GOAWAY, though they may
    (6.8)."""

    def __init__(self):
        self.socket = socket.create_connection(("127.0.0.1", PORT), timeout=20)
        self.encoder, self.decoder = hpack.Encoder(), hpack.Decoder()
        self.bodies, self.ended, self.goaway, self.buffer = {}, set(), None, b""
        self.next = 1
        self.socket.sendall(b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n" + hyperframe.frame.SettingsFrame(0).serialize())

    def request(self, path):
        stream, self.next = self.next, self.next + 2
        fields = [(":method", "GET"), (":scheme", "http"), (":authority", "localhost"), (":path", path)]
        headers = hyperframe.frame.HeadersFrame(stream, self.encoder.encode(fields), flags=["END_HEADERS", "END_STREAM"])
        self.socket.sendall(headers.serialize())
        self.bodies[stream] = b""
        return stream

    def read(self):
        """Takes in the frames that have come, and whether the connection is still there."""
        data = self.socket.recv(65536)
        self.buffer += data
        while len(self.buffer) >= 9:
            frame, length = hyperframe.frame.Frame.parse_frame_header(memoryview(self.buffer[:9]))
            if len(self.buffer) < 9 + length:
                break
            frame.parse_body(memoryview(self.buffer[9:9 + length]))
            self.buffer = self.buffer[9 + length:]
            if isinstance(frame, hyperframe.frame.HeadersFrame):
                self.decoder.decode(frame.data)
            elif isinstance(frame, hyperframe.frame.DataFrame):
                self.bodies[frame.stream_id] += frame.data
            elif isinstance(frame, hyperframe.frame.GoAwayFrame):
                self.goaway = frame.error_code
            elif isinstance(frame, hyperframe.frame.SettingsFrame) and "ACK" not in frame.flags:
                self.socket.sendall(hyperframe.frame.SettingsFrame(0, flags=["ACK"]).serialize())
            if "END_STREAM" in frame.flags:
                self.ended.add(frame.stream_id)
        return bool(data)


def resting():
    """A connection with nothing to do, and one with a stream of events open, leave the server idle: it uses almost no CPU
    while they wait. Its process is SERVER_PID."""
    pid = os.environ.get("SERVER_PID")
    if not pid:
        print("  (resting needs SERVER_PID)")
        return
    def ticks():
        fields = open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1].split()
        return int(fields[11]) + int(fields[12])
    quiet = Client()
    quiet.pump()
    busy = Raw()
    events = busy.request("/events")
    while not busy.bodies[events]:
        assert busy.read(), "the connection ended"
    time.sleep(0.5)
    before = ticks()
    time.sleep(3)
    used = (ticks() - before) / os.sysconf("SC_CLK_TCK") / 3
    assert used < 0.05, f"{used:.0%} of a core while idle"
    quiet.socket.close()
    busy.socket.close()


def stopping():
    """When the program stops, every connection is told GOAWAY, what is under way is answered, a stream of events ends at
    once, and a connection with nothing under way ends. It sends the server SIGTERM (its process is SERVER_PID), so it goes
    last, by name."""
    busy = Raw()
    slow, events = busy.request("/slow"), busy.request("/events")
    while not busy.bodies[events]:
        assert busy.read(), "the connection ended"
    quiet = Client()
    quiet.pump()  # its settings
    os.kill(int(os.environ["SERVER_PID"]), signal.SIGTERM)
    began = time.time()
    while busy.read():
        pass
    took = time.time() - began
    assert busy.goaway == 0, busy.goaway
    assert slow in busy.ended and busy.bodies[slow] == b"At last.\n", busy.bodies
    assert events in busy.ended and busy.bodies[events] == b"data: one\n\ndata: bye\n\n", busy.bodies
    assert took < 2, took
    while quiet.pump():
        pass
    # A GOAWAY came: its code, NO_ERROR, is 0, so `over` can't tell it from a plain close.
    assert quiet.core.state_machine.state == h2.connection.ConnectionState.CLOSED, quiet.over

CHECKS = [
    hello, not_found, many_echoes, trailers, large, small_windows, not_consumed, reset_and_go_on, rapid_reset, rapid_reset_slow, slow_leavers,
    leaving_costs_come_back, crowd, late_trailers, last_never_rises, wrong_response, large_fields, bomb, quiet,
    chatty, trickle, steady, listening, length, stalled, resting,
]

random.seed(7)
failed = []
# Too slow for every run; ask for them by name.
LONG = [listening_long, stopping]

for check in CHECKS + LONG:
    chosen = sys.argv[2:]
    if (chosen and check.__name__ not in chosen) or (not chosen and check in LONG):
        continue
    start = time.time()
    try:
        check()
        print(f"ok {check.__name__} ({time.time() - start:.2f} s)", flush=True)
    except Exception as error:
        failed.append(check.__name__)
        print(f"FAILED {check.__name__}: {type(error).__name__} {str(error)[:200]}", flush=True)
sys.exit(1 if failed else 0)
