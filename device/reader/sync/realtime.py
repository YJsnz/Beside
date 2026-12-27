"""WSS notification loop. HTTPS change pages remain authoritative."""

import json
import random
import ssl
from time import monotonic
from urllib.parse import urlsplit

from .https_client import ClientConfigurationError, ReadingSyncError


class WssTransport:
    """TLS-verified websocket-client transport with redirects disabled."""

    def __init__(self, url, token):
        parsed = urlsplit(url)
        if (parsed.scheme != "wss" or not parsed.hostname or parsed.username is not None
                or parsed.password is not None or parsed.query or parsed.fragment):
            raise ClientConfigurationError("a credential-free WSS URL is required")
        if not isinstance(token, str) or not token or any(not 0x21 <= ord(c) <= 0x7e for c in token):
            raise ClientConfigurationError("invalid device token")
        import websocket
        self.library = websocket
        self.socket = websocket.create_connection(url, timeout=5, redirect_limit=0,
            header=["Authorization: Bearer " + token],
            sslopt={"cert_reqs": ssl.CERT_REQUIRED, "check_hostname": True})
        if self.socket.getstatus() != 101:
            self.socket.close()
            raise ReadingSyncError("WSS handshake rejected")
        self.socket.settimeout(0.05)

    def send(self, message):
        self.socket.send(message)

    def receive(self):
        try:
            opcode, data = self.socket.recv_data(control_frame=True)
        except self.library.WebSocketTimeoutException:
            return None
        if opcode == 8:
            raise ReadingSyncError("WSS connection closed")
        if opcode in (9, 10):
            return None
        if opcode != 1 or not isinstance(data, (str, bytes)) or len(data) > 4096:
            raise ReadingSyncError("invalid WSS message")
        return data

    def close(self):
        self.socket.close(timeout=1)


class RealtimeSync:
    """Call tick frequently. Reconnect always pulls changes before notifications.

    pull must revalidate binding and apply all outstanding pages. last_sync is
    updated only after that call succeeds, including on reconnection.
    """

    def __init__(self, connect, pull, *, clock=monotonic, jitter=random.uniform):
        self.connect, self.pull, self.clock, self.jitter = connect, pull, clock, jitter
        self.transport = None
        self.last_sync = None
        self.next_connect = 0.0
        self.last_received = self.last_heartbeat = 0.0
        self.failures = 0
        self.stopped = False

    def _disconnect(self):
        transport, self.transport = self.transport, None
        if transport is not None:
            try:
                transport.close()
            except Exception:
                pass

    def tick(self):
        if self.stopped:
            return "stopped"
        now = self.clock()
        if self.transport is None and now < self.next_connect:
            return "backoff"
        try:
            if self.transport is None:
                self.transport = self.connect()
                self.last_received = self.last_heartbeat = now
                self.pull()
                self.last_sync = now
            if now - self.last_received >= 90:
                raise ReadingSyncError("WSS heartbeat expired")
            if now - self.last_heartbeat >= 30:
                self.transport.send(json.dumps({"type": "heartbeat"}))
                self.last_heartbeat = now
            message = self.transport.receive()
            if message is not None:
                if len(message) > 4096:
                    raise ValueError("message too large")
                event = json.loads(message)
                if not isinstance(event, dict) or set(event) != {"type"} or event["type"] not in ("heartbeat", "changed"):
                    raise ValueError("invalid notification")
                self.last_received = now
                self.failures = 0
                if event["type"] == "changed":
                    self.pull()
                    self.last_sync = now
            return "connected"
        except Exception:
            self._disconnect()
            delay = min(60, 2 ** min(self.failures, 6))
            self.failures += 1
            self.next_connect = now + min(60, delay + self.jitter(0, delay * 0.25))
            return "disconnected"

    def close(self):
        self.stopped = True
        self._disconnect()
