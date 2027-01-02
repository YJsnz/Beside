"""Run the durable notification consumer with DATABASE_URL configured."""
import argparse
import os
from pathlib import Path
import signal
import threading
import time

import psycopg

from .notifications import deliver_one
from ..family_interaction.unread_days import queue_due


def _heartbeat():
    """Optional local supervisor signal, updated only after a successful DB cycle."""
    path = os.environ.get("BESIDE_WORKER_HEARTBEAT")
    if not path:
        return
    target = Path(path)
    temporary = target.with_suffix(".tmp")
    try:
        temporary.write_text(str(time.time()), encoding="ascii")
        temporary.replace(target)
    except OSError:
        pass


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    next_unread = 0.0
    while not stop.is_set():
        try:
            with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=3) as conn:
                if time.monotonic() >= next_unread:
                    queue_due(conn)
                    next_unread = time.monotonic() + 60
                status = deliver_one(conn)
                _heartbeat()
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
