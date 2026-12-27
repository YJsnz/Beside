"""Local TLS WebSocket handshake without external services."""

import base64
import hashlib
import importlib.util
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from device.reader.sync.realtime import WssTransport


@unittest.skipUnless(importlib.util.find_spec("websocket") and shutil.which("openssl"),
                     "websocket-client and openssl required")
class WssTransportTests(unittest.TestCase):
    def test_verified_tls_handshake_and_notification(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cert, key = root / "cert.pem", root / "key.pem"
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost", "-keyout", str(key),
                "-out", str(cert)], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(cert, key)
            server = socket.socket()
            self.addCleanup(server.close)
            server.bind(("127.0.0.1", 0))
            server.listen(1)
            server.settimeout(5)
            done, errors, headers = threading.Event(), [], []
            def serve():
                try:
                    raw, _ = server.accept()
                    with ctx.wrap_socket(raw, server_side=True) as conn:
                        data = b""
                        while b"\r\n\r\n" not in data:
                            data += conn.recv(4096)
                        headers.append(data.decode("ascii"))
                        key_line = next(l for l in headers[0].split("\r\n") if l.lower().startswith("sec-websocket-key:"))
                        digest = base64.b64encode(hashlib.sha1((key_line.split(":", 1)[1].strip() +
                            "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest())
                        conn.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                                     b"Sec-WebSocket-Accept: " + digest + b"\r\n\r\n")
                        msg = b'{"type":"changed"}'
                        conn.sendall(bytes((0x81, len(msg))) + msg)
                        done.wait(5)
                except Exception as error:
                    errors.append(error)
            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            try:
                with patch.dict(os.environ, {"SSL_CERT_FILE": str(cert), "no_proxy": "localhost,127.0.0.1"}):
                    client = WssTransport(f"wss://localhost:{server.getsockname()[1]}/realtime", "test-token")
                    try:
                        end = time.monotonic() + 3
                        message = None
                        while message is None and time.monotonic() < end:
                            message = client.receive()
                        if isinstance(message, bytes):
                            message = message.decode("utf-8")
                        self.assertEqual(message, '{"type":"changed"}')
                    finally:
                        done.set()
                        client.close()
            finally:
                done.set()
                thread.join(6)
            self.assertEqual(errors, [])
            self.assertIn("Authorization: Bearer test-token", headers[0])
