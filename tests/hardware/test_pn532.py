import unittest
from unittest import mock
from device.reader.adapters import pn532

def frame(op, args=b""):
    body = b"\xd5" + bytes((op,)) + args
    return b"\x00\x00\xff" + bytes((len(body), -len(body) & 255)) + body + bytes((-sum(body) & 255, 0))

def wrap(raw): return b"\x01" + raw + b"\x00" * (40 - len(raw))

def poll_reply(uid):
    return frame(0x4b, b"\x01\x01\x00\x04\x08" + bytes((len(uid),)) + uid)

def bad(kind):
    raw = bytearray(frame(0x4b, b"\x00"))
    if kind == "hdr": raw[0] = 1
    elif kind == "len": raw[3] = 255
    elif kind == "lcs": raw[4] ^= 1
    elif kind == "dcs": raw[-2] ^= 1
    elif kind == "op": raw = bytearray(frame(0x4c, b"\x00"))
    elif kind == "post": raw[-1] = 1
    return wrap(bytes(raw))

class Fake:
    def __init__(self, script):
        self.script, self.reply, self.cmd = list(script), None, None
        self.opens = self.closed = 0
    def open(self, path, flags):
        self.opens += 1
        return 2 + self.opens
    def close(self, fd): self.closed += 1
    def write(self, fd, data):
        self.cmd = data[6]
        self.reply = self.script.pop(0) if self.cmd == 0x4a else None
        return len(data) - (1 if self.reply == "short" else 0)
    def read(self, fd, n):
        if n == 7:
            if self.reply == "ack": return b"\x00" * 7
            if self.reply == "badack": return bytes.fromhex("01 00 00 ff 00 ff 01")
            return bytes.fromhex("01 00 00 ff 00 ff 00")
        if self.cmd == 0x4a:
            r = self.reply
            if r is None: return wrap(frame(0x4b, b"\x00"))
            if r == "err": raise OSError("offline")
            if isinstance(r, bytes) and len(r) in (4, 7, 10): return wrap(poll_reply(r))
            return r
        return wrap(frame(self.cmd + 1, b"\x32\x01\x06\x07" if self.cmd == 2 else b""))

class T(unittest.TestCase):
    def test_sequence(self):
        a, b, c = b"A" * 4, b"B" * 7, b"C" * 10
        bads = ["ack", "short"] + [bad(k) for k in ("hdr", "len", "lcs", "dcs", "op", "post")]
        fake = Fake(bads + [a, a, None, a, None, None, a, b, "err", b, c])
        reader = pn532.Reader(transport=fake)
        clock = {"t": 0.0}
        with mock.patch.object(pn532.time, "monotonic", lambda: clock["t"]), \
             mock.patch.object(pn532.time, "sleep", lambda s: clock.__setitem__("t", clock["t"] + s)):
            for _ in bads:
                with self.assertRaises(OSError): reader.poll()
                self.assertEqual(fake.opens, fake.closed)
            self.assertEqual(reader.poll(), a)
            for want in (None, None, None, None, None, a, b):
                self.assertEqual(reader.poll(), want)
            with self.assertRaises(OSError): reader.poll()
            self.assertEqual(fake.opens, fake.closed)
            self.assertIsNone(reader.poll())
            self.assertEqual(reader.poll(), c)
            reader.close()
        self.assertEqual(fake.opens, fake.closed)

    def test_invalid_ready_ack_immediate(self):
        fake = Fake(["badack"])
        reader = pn532.Reader(transport=fake)
        clock = {"t": 0.0}
        with mock.patch.object(pn532.time, "monotonic", lambda: clock["t"]), \
             mock.patch.object(pn532.time, "sleep", lambda s: clock.__setitem__("t", clock["t"] + s)):
            with self.assertRaises(OSError): reader.poll()
            self.assertLess(clock["t"], pn532.DEADLINE)
        self.assertEqual(fake.opens, fake.closed)

    def test_empty_error_empty_a(self):
        a = b"A" * 4
        fake = Fake([a, None, "err", None, a])
        reader = pn532.Reader(transport=fake)
        with mock.patch.object(pn532.time, "sleep", lambda s: None):
            self.assertEqual(reader.poll(), a)
            self.assertIsNone(reader.poll())
            with self.assertRaises(OSError): reader.poll()
            self.assertEqual(reader.empty, 0)
            self.assertEqual(reader.last, a)
            self.assertIsNone(reader.poll())
            self.assertIsNone(reader.poll())
            reader.close()
        self.assertEqual(fake.opens, fake.closed)

if __name__ == "__main__":
    unittest.main()
