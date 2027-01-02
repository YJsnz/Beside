"""Exercise actual local API, worker, storage and restart in an isolated schema."""
import json
import os
from pathlib import Path
import queue
import socket
import subprocess
import sys
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]
try:
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import make_conninfo
except ImportError:
    psycopg = None


@unittest.skipUnless(psycopg and os.getenv("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class LocalStackTests(unittest.TestCase):
    def test_start_status_restart_and_stop(self):
        import uuid
        base = os.environ["BESIDE_TEST_DATABASE_URL"]
        schema = "stack_test_" + uuid.uuid4().hex
        with psycopg.connect(base, autocommit=True) as db, tempfile.TemporaryDirectory() as directory:
            db.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
            try:
                connection = make_conninfo(base, options="-csearch_path=" + schema)
                with socket.socket() as sock:
                    sock.bind(("127.0.0.1", 0))
                    port = sock.getsockname()[1]
                store = Path(directory) / "assets"
                env = dict(os.environ, DATABASE_URL=connection, BESIDE_ASSET_STORE=str(store), PYTHONUTF8="1")
                process = subprocess.Popen([sys.executable, str(ROOT / "ops/local/stack.py"), "--confirm-isolated",
                    "--migrate", "--port", str(port)], cwd=ROOT, env=env, stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf8")
                events = queue.Queue()
                def read_output():
                    for line in process.stdout:
                        events.put(line)
                threading.Thread(target=read_output, daemon=True).start()
                def event():
                    return json.loads(events.get(timeout=100))
                def command(value):
                    process.stdin.write(value + "\n")
                    process.stdin.flush()
                try:
                    started = event()
                    self.assertEqual(started["event"], "ready", started)
                    self.assertTrue(all(started[k] for k in ("api", "worker", "storage", "schema", "healthy")))
                    self.assertTrue(store.is_dir())
                    command("status")
                    self.assertTrue(event()["healthy"])
                    with psycopg.connect(connection, autocommit=True) as scoped:
                        version, digest = scoped.execute("SELECT version,sha256 FROM schema_migrations ORDER BY version LIMIT 1").fetchone()
                        scoped.execute("UPDATE schema_migrations SET sha256=%s WHERE version=%s", ("0" * 64, version))
                        try:
                            command("status")
                            degraded = event()
                            self.assertFalse(degraded["schema"])
                            self.assertFalse(degraded["healthy"])
                        finally:
                            scoped.execute("UPDATE schema_migrations SET sha256=%s WHERE version=%s", (digest, version))
                    command("restart")
                    restarted = event()
                    self.assertEqual(restarted["event"], "ready", restarted)
                    self.assertGreater(restarted["generation"], started["generation"])
                    command("stop")
                    self.assertEqual(event()["event"], "stopped")
                    self.assertEqual(process.wait(timeout=15), 0)
                finally:
                    if process.poll() is None:
                        process.terminate()
                        process.wait(timeout=15)
                    process.stdin.close()
                    process.stdout.close()
                    process.stderr.close()
            finally:
                db.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))

    def test_rejects_repository_store_and_remote_database(self):
        for url, store in (("host=example.invalid dbname=test", str(ROOT / "private")),
                           ("host=127.0.0.1 dbname=test", str(ROOT / "private"))):
            env = dict(os.environ, DATABASE_URL=url, BESIDE_ASSET_STORE=store)
            result = subprocess.run([sys.executable, str(ROOT / "ops/local/stack.py"), "--confirm-isolated"],
                                    input="stop\n", capture_output=True, text=True, env=env, timeout=15)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(json.loads(result.stdout)["event"], "error")
