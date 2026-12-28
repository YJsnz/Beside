"""Run the durable notification consumer with DATABASE_URL configured."""
import argparse
import os
import signal
import threading

import psycopg

from .notifications import deliver_one


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    while not stop.is_set():
        try:
            with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=3) as conn:
                status = deliver_one(conn)
        except (psycopg.Error, KeyError):
            status = "unavailable"
        if args.once:
            print(status, flush=True)
            return 0 if status in ("empty", "delivered", "discarded") else 1
        if status in ("empty", "unavailable", "retry"):
            stop.wait(1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
