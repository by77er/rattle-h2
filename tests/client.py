#!/usr/bin/env python3
"""Checks the example server with the `h2` library for Python, which knows nothing of this one.

PYTHONPATH=WHEELS tests/client.py PORT
"""

import random
import socket
import sys
import time

import h2.config
import h2.connection
import h2.errors
import h2.events
import h2.settings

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
        for _ in range(3000):
            client.core.reset_stream(client.request("/slow"))
            client.flush()
        while client.pump():
            pass
    except ConnectionError:
        client.over = client.over or "closed"
    assert client.over in (h2.errors.ErrorCodes.ENHANCE_YOUR_CALM, "closed"), client.over


CHECKS = [hello, not_found, many_echoes, trailers, large, small_windows, not_consumed, reset_and_go_on, rapid_reset]

random.seed(7)
for check in CHECKS:
    start = time.time()
    check()
    print(f"ok {check.__name__} ({time.time() - start:.2f} s)", flush=True)
