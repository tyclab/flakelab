"""Exercise an upgraded terminal relay against a local ttyd stand-in."""

import secrets
import socket
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import web


def headers(sock):
    head = b""
    while b"\r\n\r\n" not in head:
        chunk = sock.recv(4096)
        if not chunk:
            raise AssertionError("connection closed before upgrade")
        head += chunk
    return head


class TerminalRelay(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = str(root / "ttyd.sock")
        self.enterContext(patch.multiple(
            web, TOKEN_FILE=root / "token", TOKEN=web.Token(), TERMINAL_SOCKET=path, BIND="127.0.0.1"
        ))
        listener = self.enterContext(socket.socket(socket.AF_UNIX))
        listener.bind(path)
        listener.listen()
        listener.settimeout(3)
        client, downstream = socket.socketpair()
        downstream.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
        client.settimeout(3)

        def serve():
            with downstream:
                server = SimpleNamespace(server_address=("127.0.0.1", 8321))
                web.Handler(downstream, ("127.0.0.1", 1), server)

        self.thread = threading.Thread(target=serve, daemon=True)
        self.thread.start()
        self.addCleanup(self.thread.join, 3)
        self.client = self.enterContext(client)
        self.sid = web.TOKEN.open_session(web.TOKEN.current())
        client.sendall((
            "GET /terminal/ws HTTP/1.1\r\nHost: 127.0.0.1:8321\r\n"
            "Connection: Upgrade\r\nUpgrade: websocket\r\nOrigin: http://127.0.0.1:8321\r\n"
            f"Cookie: {web.COOKIE}={self.sid}\r\nAuthorization: Bearer {web.TOKEN.current()}\r\n\r\n"
        ).encode())
        self.up = self.enterContext(listener.accept()[0])
        self.up.settimeout(3)
        self.head = headers(self.up)
        self.up.sendall(b"HTTP/1.1 101 Switching Protocols\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n\r\n")
        self.assertTrue(headers(client).startswith(b"HTTP/1.1 101"))
        client.sendall(b"x")
        self.assertEqual(self.up.recv(1), b"x")

    def rotate(self):
        replacement = web.TOKEN_FILE.with_suffix(".tmp")
        replacement.write_text(secrets.token_urlsafe(32))
        replacement.replace(web.TOKEN_FILE)

    def assert_closed(self):
        self.thread.join(3)
        self.assertFalse(self.thread.is_alive(), "relay did not terminate")
        self.assertEqual(self.up.recv(1), b"")
        self.assertEqual(self.client.recv(1), b"")

    def test_idle_rotation(self):
        self.rotate()
        self.assert_closed()

    def test_reject_invalid_bearer_on_issue(self):
        for invalid in ("", "é"):
            self.assertIsNone(web.TOKEN.open_session(invalid))

    def test_rotation_between_authentication_and_issue(self):
        bearer = web.TOKEN.current()
        self.assertTrue(web.TOKEN.check(bearer))
        self.rotate()
        self.assertTrue(web.TOKEN.open_session(bearer) is None)
        fresh = web.TOKEN.open_session(web.TOKEN.current())
        self.assertTrue(fresh and web.TOKEN.has_session(fresh))
        self.assertFalse(web.TOKEN.has_session(self.sid))

    def test_rotation_stops_input(self):
        self.rotate()
        self.client.sendall(b"x")
        self.assert_closed()

    def test_expiry_stops_output(self):
        with web.TOKEN.lock:
            web.TOKEN.sessions[self.sid] = 0
        self.up.sendall(b"x")
        self.assert_closed()

    def test_partial_writes_preserve_bytes(self):
        body = bytes(range(256)) * 256
        self.up.sendall(body)
        received = bytearray()
        while len(received) < len(body):
            part = self.client.recv(4096)
            self.assertTrue(part)
            received.extend(part)
        self.assertEqual(received, body)

    def test_rotation_with_a_blocked_write(self):
        self.up.sendall(b"x" * 65536)
        self.assertEqual(self.client.recv(1), b"x")
        self.rotate()
        self.thread.join(3)
        self.assertFalse(self.thread.is_alive(), "relay stayed blocked writing to the client")

    def test_no_credentials_forwarded(self):
        self.assertFalse(web.TOKEN.current().encode() in self.head or self.sid.encode() in self.head)
