#!/usr/bin/env python3
"""Lets a program that speaks HTTP/2 in the clear reach a server that speaks it over TLS 1.3 only.

relay.py LISTEN_PORT SERVER_PORT ROOTS_PEM
"""
import socket
import ssl
import sys
import threading

listen_port, server_port, roots = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3]
context = ssl.create_default_context(cafile=roots)
context.minimum_version = ssl.TLSVersion.TLSv1_3
context.set_alpn_protocols(["h2"])


def pump(source, sink):
    try:
        while True:
            data = source.recv(65536)
            if not data:
                break
            sink.sendall(data)
    except OSError:
        pass
    for it in (sink, source):
        try:
            it.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


def serve(plain):
    try:
        tls = context.wrap_socket(socket.create_connection(("127.0.0.1", server_port)), server_hostname="localhost")
    except OSError as error:
        print("no TLS:", error, flush=True)
        plain.close()
        return
    assert tls.version() == "TLSv1.3" and tls.selected_alpn_protocol() == "h2", (tls.version(), tls.selected_alpn_protocol())
    threading.Thread(target=pump, args=(tls, plain), daemon=True).start()
    pump(plain, tls)


door = socket.create_server(("127.0.0.1", listen_port))
print("ready", flush=True)
while True:
    plain, _ = door.accept()
    threading.Thread(target=serve, args=(plain,), daemon=True).start()
