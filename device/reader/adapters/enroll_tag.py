"""Read one NFC UID locally for the parent book-tag confirmation screen."""
import argparse
import time

from .pn532 import ADDR, DEVICE, Reader


def read_once(reader, seconds, *, clock=time.monotonic, sleep=time.sleep):
    deadline = clock() + seconds
    try:
        while clock() < deadline:
            uid = reader.poll()
            if uid is not None:
                return uid
            sleep(.05)
    finally:
        reader.close()
    return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--device", default=DEVICE)
    parser.add_argument("--address", type=lambda s: int(s, 0), default=ADDR)
    parser.add_argument("--seconds", type=int, default=60)
    args = parser.parse_args()
    if not 1 <= args.seconds <= 300 or not 0x03 <= args.address <= 0x77:
        parser.error("invalid timeout or I2C address")
    try:
        uid = read_once(Reader(device=args.device, addr=args.address), args.seconds)
    except OSError:
        print("NFC reader unavailable")
        return 1
    if uid is None:
        print("No tag detected")
        return 1
    # Explicit local enrollment command only. Never include this output in logs.
    print(uid.hex().upper())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
