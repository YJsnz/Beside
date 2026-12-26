import argparse, os, time

DEVICE, ADDR, I2C_SLAVE = "/dev/i2c-3", 0x24, 0x0703
PAUSE, DEADLINE = 0.015, 1.5
ACK = bytes.fromhex("01 00 00 ff 00 ff 00")

def _frame(cmd, args=b""):
    body = bytes((0xD4, cmd)) + args
    n = len(body)
    return b"\x00\x00\xff" + bytes((n, -n & 255)) + body + bytes((-sum(body) & 255, 0))

def _response(raw, op):
    if len(raw) < 7 or raw[:3] != b"\x00\x00\xff": raise OSError("header")
    n = raw[3]
    if len(raw) < n + 7: raise OSError("length")
    if (n + raw[4]) & 255: raise OSError("LCS")
    body = raw[5:5+n]
    if len(body) < 2 or body[0] != 0xD5 or body[1] != op: raise OSError("opcode")
    if (sum(body) + raw[5+n]) & 255: raise OSError("DCS")
    if raw[6+n]: raise OSError("postamble")
    return body[2:]

class Reader:
    def __init__(self, transport=None, device=DEVICE, addr=ADDR):
        self.transport, self.device, self.addr = transport, device, addr
        self.fd = self.last = None
        self.empty = 0

    def close(self):
        fd, self.fd = self.fd, None
        if fd is not None:
            try:
                (os.close if self.transport is None else self.transport.close)(fd)
            except OSError:
                pass

    def _open(self):
        if self.transport is not None:
            self.fd = self.transport.open(self.device, os.O_RDWR)
            return
        self.fd = os.open(self.device, os.O_RDWR)
        try:
            import fcntl
            fcntl.ioctl(self.fd, I2C_SLAVE, self.addr)
        except ImportError:
            self.close()
            raise OSError("fcntl")
        except OSError:
            self.close()
            raise

    def _read(self, n):
        return (os.read if self.transport is None else self.transport.read)(self.fd, n)

    def _write(self, data):
        return (os.write if self.transport is None else self.transport.write)(self.fd, data)

    def _exchange(self, cmd, args=b""):
        tx = _frame(cmd, args)
        if self._write(tx) != len(tx):
            raise OSError("write")
        end = time.monotonic() + DEADLINE
        while time.monotonic() < end:
            time.sleep(PAUSE)
            raw = self._read(7)
            if len(raw) != 7:
                raise OSError("ACK")
            if raw[0] == 0:
                continue
            if raw[0] != 1:
                raise OSError("status")
            if raw != ACK:
                raise OSError("ACK")
            break
        else:
            raise OSError("ACK")
        while time.monotonic() < end:
            time.sleep(PAUSE)
            raw = self._read(41)
            if len(raw) != 41:
                raise OSError("response")
            if raw[0] == 0:
                continue
            if raw[0] != 1:
                raise OSError("status")
            return _response(raw[1:], cmd + 1)
        raise OSError("response")

    def _ensure(self):
        if self.fd is not None: return
        self._open()
        try:
            fw = self._exchange(0x02)
            if not fw or fw[0] != 0x32: raise OSError("PN532")
            self._exchange(0x14, b"\x01\x14\x00")
            self._exchange(0x32, b"\x05\xff\x01\x01")
        except OSError:
            self.close()
            raise

    @staticmethod
    def _uid(a):
        if not a: raise OSError("poll")
        if a[0] == 0: return None
        if a[0] != 1 or len(a) < 6: raise OSError("poll")
        n = a[5]
        if n not in (4, 7, 10) or len(a) < 6 + n: raise OSError("UID")
        return a[6:6+n]

    def poll(self):
        try:
            self._ensure()
            uid = self._uid(self._exchange(0x4A, b"\x01\x00"))
        except OSError:
            self.close()
            self.empty = 0
            raise
        if uid is None:
            self.empty += 1
            if self.empty >= 2: self.last = None
            return None
        self.empty = 0
        if uid == self.last: return None
        self.last = uid
        return uid

def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--seconds", type=int, default=30)
    end = time.monotonic() + max(0, p.parse_args(argv).seconds)
    reader, seen, offline, backoff = Reader(), {}, False, 0.1
    try:
        while time.monotonic() < end:
            try:
                uid = reader.poll()
            except OSError:
                if not offline: print("offline")
                offline = True
                time.sleep(min(backoff, max(0.0, end - time.monotonic())))
                backoff = min(backoff * 2, 1.0)
                continue
            if offline:
                print("recovered")
                offline = False
            backoff = 0.1
            if uid is not None:
                if uid not in seen: seen[uid] = len(seen) + 1
                print(seen[uid])
            time.sleep(min(0.05, max(0.0, end - time.monotonic())))
    finally:
        reader.close()
    return 1 if offline else 0

if __name__ == "__main__":
    raise SystemExit(main())
