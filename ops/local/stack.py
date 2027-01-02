"""Run and control an isolated local API, worker and asset store."""
import argparse
import json
import os
from pathlib import Path
import queue
import socket
import subprocess
import sys
import tempfile
import threading
import time
from urllib.error import URLError
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[2]
SERVER = ROOT / "software" / "server"


def emit(event, **fields):
    print(json.dumps({"event": event, **fields}, ensure_ascii=False), flush=True)


def configuration(port):
    from psycopg.conninfo import conninfo_to_dict
    if not 1 <= port <= 65535 or not os.environ.get("DATABASE_URL") or not os.environ.get("BESIDE_ASSET_STORE"):
        raise ValueError("configuration missing")
    settings = conninfo_to_dict(os.environ["DATABASE_URL"])
    if settings.get("service") or os.environ.get("PGSERVICE") or os.environ.get("PGHOSTADDR"):
        raise ValueError("implicit database routing is not allowed")
    for key in ("host", "hostaddr"):
        if key in settings and any(h not in ("localhost", "127.0.0.1", "::1") for h in settings[key].split(",")):
            raise ValueError("database must be local")
    if not settings.get("host") and not settings.get("hostaddr"):
        raise ValueError("explicit local database host required")
    store = Path(os.environ["BESIDE_ASSET_STORE"]).expanduser().resolve()
    if store == ROOT or ROOT in store.parents:
        raise ValueError("store must be outside repository")
    store.mkdir(parents=True, exist_ok=True)
    check_store(store)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", port))
    env = os.environ.copy()
    env.update(BESIDE_HOST="127.0.0.1", BESIDE_PORT=str(port), BESIDE_ASSET_STORE=str(store),
               PYTHONPATH=str(SERVER) + os.pathsep + str(ROOT), PYTHONUTF8="1")
    return env, store


def check_store(store):
    with tempfile.TemporaryFile(dir=store) as probe:
        probe.write(b"beside-health")
        probe.flush()
        probe.seek(0)
        if probe.read() != b"beside-health":
            raise OSError("storage unavailable")


def check_schema(env):
    import psycopg
    if str(SERVER) not in sys.path:
        sys.path.insert(0, str(SERVER))
    import migrate
    try:
        expected = {(m.version, m.filename, m.sha256) for m in migrate.discover_migrations()}
        with psycopg.connect(env["DATABASE_URL"], connect_timeout=2) as conn:
            applied = set(conn.execute("SELECT version,filename,sha256 FROM schema_migrations").fetchall())
        return applied == expected
    except (psycopg.Error, OSError, migrate.MigrationError):
        return False


def stop_process(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


class Stack:
    def __init__(self, env, store, heartbeat, port):
        self.env = dict(env, BESIDE_WORKER_HEARTBEAT=str(heartbeat))
        self.store, self.heartbeat, self.port = store, heartbeat, port
        self.processes = []
        self.generation = 0

    def start(self):
        self.heartbeat.unlink(missing_ok=True)
        try:
            for module in ("app.serve", "app.worker"):
                self.processes.append(subprocess.Popen([sys.executable, "-m", module], cwd=SERVER,
                    env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        except Exception:
            self.stop()
            raise
        self.generation += 1

    def stop(self):
        for process in reversed(self.processes):
            stop_process(process)
        self.processes.clear()

    def status(self):
        alive = len(self.processes) == 2 and all(p.poll() is None for p in self.processes)
        api = False
        if alive:
            try:
                for route in ("live", "ready"):
                    with urlopen(f"http://127.0.0.1:{self.port}/health/{route}", timeout=2) as response:
                        if response.status != 200:
                            break
                else:
                    api = True
            except (OSError, URLError, TimeoutError):
                pass
        try:
            worker = alive and 0 <= time.time() - self.heartbeat.stat().st_mtime < 12
        except OSError:
            worker = False
        try:
            check_store(self.store)
            storage = True
        except OSError:
            storage = False
        schema = check_schema(self.env)
        return {"healthy": bool(api and worker and storage and schema), "api": api, "worker": bool(worker),
                "storage": storage, "schema": schema, "generation": self.generation}

    def wait_ready(self):
        deadline = time.monotonic() + 35
        while time.monotonic() < deadline:
            state = self.status()
            if state["healthy"]:
                return state
            if any(p.poll() is not None for p in self.processes):
                break
            time.sleep(0.25)
        return self.status()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--confirm-isolated", action="store_true", required=True)
    parser.add_argument("--migrate", action="store_true", help="apply migrations to the configured local database")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    try:
        env, store = configuration(args.port)
        if args.migrate:
            result = subprocess.run([sys.executable, str(SERVER / "migrate.py")], cwd=SERVER, env=env,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180)
            if result.returncode:
                emit("error", message="migration failed; check isolated database configuration")
                return 1
        with tempfile.TemporaryDirectory(prefix="beside-local-stack-") as directory:
            stack = Stack(env, store, Path(directory) / "worker.heartbeat", args.port)
            commands = queue.Queue()
            def read_commands():
                for line in sys.stdin:
                    command = line.strip().lower()
                    commands.put(command)
                    if command == "stop":
                        return
                commands.put("stop")
            threading.Thread(target=read_commands, daemon=True).start()
            try:
                stack.start()
                state = stack.wait_ready()
                emit("ready" if state["healthy"] else "degraded", **state)
                while True:
                    try:
                        command = commands.get(timeout=1)
                    except queue.Empty:
                        continue
                    if command == "stop":
                        break
                    if command == "restart":
                        stack.stop()
                        stack.start()
                        state = stack.wait_ready()
                        emit("ready" if state["healthy"] else "degraded", **state)
                    elif command == "status":
                        emit("status", **stack.status())
                    else:
                        emit("unknown_command")
            finally:
                stack.stop()
            emit("stopped")
    except KeyboardInterrupt:
        emit("stopped")
        return 0
    except (OSError, ValueError, subprocess.SubprocessError, ImportError):
        emit("error", message="local stack configuration or process failed; details redacted")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
