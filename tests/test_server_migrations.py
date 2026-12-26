"""Unit and optional integration tests for SYS-02 migrations."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import os
import re
import shutil
import sys
import unittest
import uuid
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any, Iterator
from unittest import mock

MIGRATE_PATH = (
    Path(__file__).resolve().parents[1] / "software" / "server" / "migrate.py"
)
_SPEC = importlib.util.spec_from_file_location("sys02_migrate_under_test", MIGRATE_PATH)
if _SPEC is None or _SPEC.loader is None:  # pragma: no cover
    raise RuntimeError(f"Unable to load migrate module from {MIGRATE_PATH}")
migrate = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = migrate
_SPEC.loader.exec_module(migrate)

# Keep test temporaries inside the writable project tree rather than relying
# on a platform temp directory that may be read-only in sandboxed runners.
TEST_ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def temporary_directory() -> Iterator[str]:
    path = TEST_ROOT / f".sys02_test_{os.getpid()}_{uuid.uuid4().hex}"
    path.mkdir()
    try:
        yield str(path)
    finally:
        shutil.rmtree(path, ignore_errors=True)


def write_migration(directory: str | Path, filename: str, content: str | bytes) -> Path:
    path = Path(directory) / filename
    if isinstance(content, str):
        content = content.encode("utf-8")
    path.write_bytes(content)
    return path


class FakeMigrationFailure(RuntimeError):
    """Simulated SQL failure raised by the fake connection."""


class FakeCursor:
    def __init__(self, connection: "FakeConnection") -> None:
        self._connection = connection
        self._rows: list[Any] = []
        self.closed = False

    def execute(self, query: str, params: Any = None) -> None:
        self._connection._handle_execute(query, params, self)

    def fetchall(self) -> list[Any]:
        rows = self._rows
        self._rows = []
        return rows

    def close(self) -> None:
        self.closed = True


class FakeConnection:
    """Tiny in-memory connection modeling transactions and the ledger.

    Committed state is ``applied`` (schema_migrations rows) and ``tables``.
    A ``transaction()`` block works on a snapshot and restores it on error,
    mirroring PostgreSQL's rollback of both DDL and ledger changes.
    """

    def __init__(
        self,
        applied: list[tuple[int, str, str]] | None = None,
        tables: list[str] | None = None,
        fail_insert_for: set[int] | None = None,
    ) -> None:
        self.applied = list(applied or [])
        self.tables = set(tables or [])
        self.fail_insert_for = set(fail_insert_for or set())
        self.calls: list[tuple[str, str]] = []
        self.events: list[str] = []

    @contextmanager
    def transaction(self) -> Iterator[None]:
        snapshot_applied = list(self.applied)
        snapshot_tables = set(self.tables)
        self.events.append("begin")
        try:
            yield
        except BaseException:
            self.applied = snapshot_applied
            self.tables = snapshot_tables
            self.events.append("rollback")
            raise
        else:
            self.events.append("commit")

    def cursor(self) -> FakeCursor:
        return FakeCursor(self)

    def _handle_execute(
        self, query: str, params: Any, cursor: FakeCursor
    ) -> None:
        text = query.strip()
        upper = text.upper()

        if "pg_advisory_xact_lock" in text:
            self.events.append("advisory_lock")
            cursor._rows = [(None,)]
            return

        if upper.startswith("CREATE TABLE IF NOT EXISTS SCHEMA_MIGRATIONS"):
            self.events.append("ensure_ledger")
            cursor._rows = []
            return

        if upper.startswith(
            "SELECT VERSION, FILENAME, SHA256 FROM SCHEMA_MIGRATIONS"
        ):
            self.events.append("read_ledger")
            cursor._rows = sorted(self.applied, key=lambda row: int(row[0]))
            return

        if upper.startswith("INSERT INTO SCHEMA_MIGRATIONS"):
            self.events.append("insert_ledger")
            version, filename, sha256 = params
            version = int(version)
            if version in self.fail_insert_for:
                raise FakeMigrationFailure(
                    f"simulated ledger insert failure for {version}"
                )
            if any(int(row[0]) == version for row in self.applied):
                raise FakeMigrationFailure(f"duplicate ledger version {version}")
            self.applied.append((version, str(filename), str(sha256)))
            cursor._rows = []
            return

        # Anything else is migration SQL.  The production code must execute
        # the entire script in a single call; this fake records exactly that.
        self.calls.append(("sql", query))
        self.events.append("migration_sql")
        if "FAIL_MIGRATION" in query:
            raise FakeMigrationFailure("simulated migration failure")

        for match in re.finditer(
            r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?"
            r"([A-Za-z_][A-Za-z0-9_]*)",
            query,
            re.IGNORECASE,
        ):
            table = match.group(1)
            if table.lower() != "schema_migrations":
                self.tables.add(table)

        cursor._rows = []


class DiscoveryTests(unittest.TestCase):
    def test_discovers_sorted_unique_numeric_versions_and_ignores_noise(self) -> None:
        with temporary_directory() as tmp:
            core = write_migration(
                tmp,
                "001_core.sql",
                "-- core schema\nCREATE TABLE core (id integer);\n",
            )
            write_migration(tmp, "010_tenth.sql", "CREATE TABLE tenth (id integer);\n")
            second = write_migration(
                tmp, "002_second.sql", "CREATE TABLE second (id integer);\n"
            )
            write_migration(tmp, "README.md", "not sql")
            write_migration(tmp, "notes.txt", "not sql")
            write_migration(tmp, "001.sql", "missing name")
            write_migration(tmp, "abc_bad.sql", "not numeric")
            write_migration(tmp, "001_ignored.sql.bak", "wrong extension")

            migrations = migrate.discover_migrations(tmp)

            self.assertEqual([m.version for m in migrations], [1, 2, 10])
            self.assertEqual(
                [m.filename for m in migrations],
                ["001_core.sql", "002_second.sql", "010_tenth.sql"],
            )

            core_migration = migrations[0]
            self.assertEqual(core_migration.path, core)
            self.assertEqual(core_migration.sql, core.read_text(encoding="utf-8"))
            self.assertEqual(
                core_migration.sha256,
                hashlib.sha256(core.read_bytes()).hexdigest(),
            )
            self.assertEqual(
                migrations[1].sha256,
                hashlib.sha256(second.read_bytes()).hexdigest(),
            )

    def test_duplicate_numeric_versions_are_rejected(self) -> None:
        with temporary_directory() as tmp:
            write_migration(tmp, "001_one.sql", "SELECT 1;")
            write_migration(tmp, "001_two.sql", "SELECT 2;")
            with self.assertRaises(migrate.MigrationDiscoveryError):
                migrate.discover_migrations(tmp)

        with temporary_directory() as tmp:
            write_migration(tmp, "001_one.sql", "SELECT 1;")
            write_migration(tmp, "1_also_one.sql", "SELECT 2;")
            with self.assertRaises(migrate.MigrationDiscoveryError):
                migrate.discover_migrations(tmp)

    def test_empty_directory_and_missing_directory(self) -> None:
        with temporary_directory() as tmp:
            self.assertEqual(migrate.discover_migrations(tmp), [])
            missing = Path(tmp) / "does-not-exist"
            with self.assertRaises(migrate.MigrationDiscoveryError):
                migrate.discover_migrations(missing)


class WrapperTests(unittest.TestCase):
    def test_strips_comments_then_begin_and_trailing_commit(self) -> None:
        sql = (
            "-- core schema\n"
            "-- second comment line\n"
            "BEGIN;\n"
            "CREATE TABLE core (id integer);\n"
            "INSERT INTO core (id) VALUES (1);\n"
            "COMMIT;\n"
        )
        body = migrate.strip_transaction_wrapper(sql)

        self.assertIn("-- core schema", body)
        self.assertIn("-- second comment line", body)
        self.assertIn("CREATE TABLE core (id integer);", body)
        self.assertIn("INSERT INTO core (id) VALUES (1);", body)
        self.assertNotIn("BEGIN;", body)
        self.assertNotIn("COMMIT;", body)
        self.assertEqual(
            body,
            "-- core schema\n"
            "-- second comment line\n"
            "\n"
            "CREATE TABLE core (id integer);\n"
            "INSERT INTO core (id) VALUES (1);\n"
            "\n",
        )

    def test_migration_without_wrapper_is_unchanged(self) -> None:
        sql = (
            "-- no wrapper here\n"
            "CREATE TABLE t (id integer);\n"
            "INSERT INTO t (id) VALUES (1);\n"
            "-- trailing comment\n"
        )
        self.assertEqual(migrate.strip_transaction_wrapper(sql), sql)

    def test_case_insensitive_optional_wrapper_keywords_and_trailing_comments(
        self,
    ) -> None:
        sql = (
            "/* leading comment */\n"
            "begin transaction;\n"
            "CREATE TABLE t (id integer);\n"
            "commit work;\n"
            "-- trailing comment\n"
        )
        body = migrate.strip_transaction_wrapper(sql)

        self.assertIn("/* leading comment */", body)
        self.assertIn("CREATE TABLE t (id integer);", body)
        self.assertIn("-- trailing comment", body)
        self.assertNotIn("begin transaction;", body.lower())
        self.assertNotIn("commit work;", body.lower())

    def test_keywords_inside_comments_and_quoted_bodies_are_not_wrappers(self) -> None:
        sql = (
            "-- BEGIN; this comment is not a wrapper\n"
            "CREATE TABLE t (note text DEFAULT 'COMMIT; -- literal');\n"
            "INSERT INTO t (note) VALUES ($$BEGIN; COMMIT; -- dollar body$$);\n"
            "CREATE FUNCTION f() RETURNS void LANGUAGE plpgsql AS $body$\n"
            "BEGIN\n"
            "    PERFORM 1;\n"
            "END;\n"
            "$body$;\n"
            "/* nested /* BEGIN; */ comment with COMMIT; */\n"
            "-- COMMIT;\n"
        )
        self.assertEqual(migrate.strip_transaction_wrapper(sql), sql)

    def test_outer_wrapper_is_removed_but_body_literals_and_comments_survive(
        self,
    ) -> None:
        sql = (
            "-- lead\n"
            "BEGIN;\n"
            "CREATE TABLE t (v text);\n"
            "INSERT INTO t (v) VALUES ('COMMIT;');\n"
            "-- not a COMMIT;\n"
            "/* nested /* BEGIN; */ comment */\n"
            "COMMIT;\n"
            "-- tail\n"
        )
        body = migrate.strip_transaction_wrapper(sql)

        self.assertIn("-- lead", body)
        self.assertIn("CREATE TABLE t (v text);", body)
        self.assertIn("INSERT INTO t (v) VALUES ('COMMIT;');", body)
        self.assertIn("-- not a COMMIT;", body)
        self.assertIn("/* nested /* BEGIN; */ comment */", body)
        self.assertIn("-- tail", body)
        # The only BEGIN;/COMMIT; left are the ones in comments and literals.
        self.assertEqual(body.count("BEGIN;"), 1)
        self.assertEqual(body.count("COMMIT;"), 2)

    def test_empty_wrapper_is_allowed_and_comment_only_sql_has_no_tokens(self) -> None:
        body = migrate.strip_transaction_wrapper("-- c\nBEGIN;\nCOMMIT;\n-- d\n")
        self.assertIn("-- c", body)
        self.assertIn("-- d", body)
        self.assertNotIn("BEGIN;", body)
        self.assertNotIn("COMMIT;", body)
        self.assertEqual(migrate.strip_transaction_wrapper(""), "")
        comments = "-- BEGIN;\n/* COMMIT; */\n"
        self.assertEqual(migrate.strip_transaction_wrapper(comments), comments)

    def test_unbalanced_wrappers_are_rejected(self) -> None:
        cases = [
            "BEGIN;\nCREATE TABLE t (id integer);\n",
            "CREATE TABLE t (id integer);\nCOMMIT;\n",
            "BEGIN;\n",
            "COMMIT;\n",
        ]
        for sql in cases:
            with self.subTest(sql=sql):
                with self.assertRaises(migrate.MigrationWrapperError):
                    migrate.strip_transaction_wrapper(sql)

    def test_leftover_transaction_control_in_body_is_rejected(self) -> None:
        sql = (
            "BEGIN;\n"
            "CREATE TABLE t (id integer);\n"
            "COMMIT;\n"
            "SELECT 1;\n"
            "COMMIT;\n"
        )
        with self.assertRaises(migrate.MigrationWrapperError):
            migrate.strip_transaction_wrapper(sql)

        nested_begins = (
            "BEGIN;\n"
            "BEGIN;\n"
            "SELECT 1;\n"
            "COMMIT;\n"
            "COMMIT;\n"
        )
        with self.assertRaises(migrate.MigrationWrapperError):
            migrate.strip_transaction_wrapper(nested_begins)


class MigrationRunnerTests(unittest.TestCase):
    def test_applies_pending_migrations_in_order_with_ledger_and_lock(self) -> None:
        with temporary_directory() as tmp:
            write_migration(
                tmp,
                "001_core.sql",
                "-- core\n"
                "BEGIN;\n"
                "CREATE TABLE alpha (id integer);\n"
                "INSERT INTO alpha (id) VALUES (1);\n"
                "COMMIT;\n",
            )
            write_migration(
                tmp,
                "002_more.sql",
                "CREATE TABLE beta (id integer);\n"
                "INSERT INTO beta (id) VALUES (2);\n",
            )
            discovered = migrate.discover_migrations(tmp)
            expected = {m.version: (m.filename, m.sha256) for m in discovered}

            fake = FakeConnection()
            applied = migrate.apply_migrations(fake, tmp)

            self.assertEqual(applied, [1, 2])
            self.assertEqual(fake.tables, {"alpha", "beta"})
            self.assertEqual([row[0] for row in fake.applied], [1, 2])
            for version, filename, sha256 in fake.applied:
                self.assertEqual((filename, sha256), expected[version])

            sql_calls = [query for kind, query in fake.calls if kind == "sql"]
            # One execute per migration: the script was not split on semicolons.
            self.assertEqual(len(sql_calls), 2)
            self.assertIn("CREATE TABLE alpha", sql_calls[0])
            self.assertIn("INSERT INTO alpha", sql_calls[0])
            self.assertEqual(sql_calls[0].count(";"), 2)
            self.assertNotIn("BEGIN;", sql_calls[0])
            self.assertNotIn("COMMIT;", sql_calls[0])
            self.assertIn("CREATE TABLE beta", sql_calls[1])
            self.assertIn("INSERT INTO beta", sql_calls[1])

            # The last transaction: lock, read ledger, run SQL, write ledger,
            # commit -- all in one transaction.
            self.assertEqual(
                fake.events[-6:],
                [
                    "begin",
                    "advisory_lock",
                    "read_ledger",
                    "migration_sql",
                    "insert_ledger",
                    "commit",
                ],
            )
            self.assertEqual(fake.events.count("rollback"), 0)
            self.assertGreaterEqual(fake.events.count("advisory_lock"), 3)

    def test_matching_checksum_is_skipped(self) -> None:
        with temporary_directory() as tmp:
            write_migration(tmp, "001_core.sql", "CREATE TABLE alpha (id integer);\n")
            fake = FakeConnection()

            self.assertEqual(migrate.apply_migrations(fake, tmp), [1])
            fake.calls.clear()
            fake.events.clear()

            self.assertEqual(migrate.apply_migrations(fake, tmp), [])
            self.assertEqual(fake.calls, [])
            self.assertEqual(len(fake.applied), 1)
            self.assertEqual(fake.tables, {"alpha"})
            self.assertEqual(fake.events.count("rollback"), 0)

    def test_changed_applied_migration_is_rejected(self) -> None:
        with temporary_directory() as tmp:
            write_migration(tmp, "001_core.sql", "CREATE TABLE alpha (id integer);\n")
            fake = FakeConnection()
            self.assertEqual(migrate.apply_migrations(fake, tmp), [1])

            write_migration(
                tmp,
                "001_core.sql",
                "CREATE TABLE alpha (id integer);\n-- edited\n",
            )
            write_migration(tmp, "002_new.sql", "CREATE TABLE beta (id integer);\n")

            with self.assertRaises(migrate.MigrationChecksumError):
                migrate.apply_migrations(fake, tmp)

            self.assertEqual([row[0] for row in fake.applied], [1])
            self.assertEqual(fake.tables, {"alpha"})
            self.assertNotIn("beta", fake.tables)

    def test_missing_applied_file_is_rejected(self) -> None:
        with temporary_directory() as tmp:
            first = write_migration(
                tmp, "001_core.sql", "CREATE TABLE alpha (id integer);\n"
            )
            write_migration(tmp, "002_more.sql", "CREATE TABLE beta (id integer);\n")
            fake = FakeConnection()
            self.assertEqual(migrate.apply_migrations(fake, tmp), [1, 2])

            first.unlink()
            write_migration(tmp, "003_new.sql", "CREATE TABLE gamma (id integer);\n")

            with self.assertRaises(migrate.MigrationError) as ctx:
                migrate.apply_migrations(fake, tmp)
            self.assertIn("missing", str(ctx.exception).lower())
            self.assertEqual([row[0] for row in fake.applied], [1, 2])
            self.assertNotIn("gamma", fake.tables)

    def test_failed_migration_rolls_back_own_changes_and_ledger(self) -> None:
        with temporary_directory() as tmp:
            write_migration(
                tmp,
                "001_good.sql",
                "BEGIN;\n"
                "CREATE TABLE alpha (id integer);\n"
                "INSERT INTO alpha (id) VALUES (1);\n"
                "COMMIT;\n",
            )
            write_migration(
                tmp,
                "002_bad.sql",
                "CREATE TABLE beta (id integer);\n"
                "FAIL_MIGRATION;\n",
            )
            write_migration(
                tmp, "003_later.sql", "CREATE TABLE gamma (id integer);\n"
            )
            fake = FakeConnection()

            with self.assertRaises(FakeMigrationFailure):
                migrate.apply_migrations(fake, tmp)

            # 001 stays committed; 002's table and ledger row were rolled back;
            # 003 never ran.
            self.assertEqual([row[0] for row in fake.applied], [1])
            self.assertEqual(fake.tables, {"alpha"})
            self.assertNotIn("beta", fake.tables)
            self.assertNotIn("gamma", fake.tables)
            self.assertIn("rollback", fake.events)
            self.assertEqual(fake.events.count("rollback"), 1)

            # Fix 002 and rerun: only 002 and 003 are applied; 001 is skipped.
            write_migration(
                tmp, "002_bad.sql", "CREATE TABLE beta (id integer);\n"
            )
            alpha_calls_before = sum(
                "CREATE TABLE alpha" in query for kind, query in fake.calls
            )
            self.assertEqual(alpha_calls_before, 1)

            self.assertEqual(migrate.apply_migrations(fake, tmp), [2, 3])
            self.assertEqual([row[0] for row in fake.applied], [1, 2, 3])
            self.assertEqual(fake.tables, {"alpha", "beta", "gamma"})
            alpha_calls_after = sum(
                "CREATE TABLE alpha" in query for kind, query in fake.calls
            )
            self.assertEqual(alpha_calls_after, 1)

    def test_ledger_insert_failure_rolls_back_migration_changes(self) -> None:
        with temporary_directory() as tmp:
            write_migration(tmp, "001_core.sql", "CREATE TABLE alpha (id integer);\n")
            write_migration(tmp, "002_more.sql", "CREATE TABLE beta (id integer);\n")
            fake = FakeConnection(fail_insert_for={2})

            with self.assertRaises(FakeMigrationFailure):
                migrate.apply_migrations(fake, tmp)

            self.assertEqual([row[0] for row in fake.applied], [1])
            self.assertEqual(fake.tables, {"alpha"})
            self.assertNotIn("beta", fake.tables)
            self.assertIn("rollback", fake.events)


class CliTests(unittest.TestCase):
    def test_default_migrations_dir_is_relative_to_script(self) -> None:
        self.assertEqual(
            migrate.DEFAULT_MIGRATIONS_DIR,
            MIGRATE_PATH.parent / "db",
        )
        self.assertEqual(
            migrate.DEFAULT_MIGRATIONS_DIR,
            Path(migrate.__file__).resolve().parent / "db",
        )

    def test_cli_default_dir_from_unrelated_cwd_ignores_cwd_db(self) -> None:
        with temporary_directory() as tmp:
            decoy_db = Path(tmp) / "db"
            decoy_db.mkdir()
            write_migration(
                decoy_db,
                "999_decoy.sql",
                "CREATE TABLE decoy (id integer);\n",
            )
            captured: dict[str, Any] = {}

            def fake_migrate(
                database_url: str | None = None,
                migrations_dir: str | os.PathLike[str] = migrate.DEFAULT_MIGRATIONS_DIR,
            ) -> list[int]:
                captured["database_url"] = database_url
                captured["migrations_dir"] = Path(migrations_dir)
                return [1]

            old_cwd = Path.cwd()
            try:
                os.chdir(tmp)
                with mock.patch.dict(os.environ):
                    os.environ.pop("MIGRATIONS_DIR", None)
                    expected = migrate.DEFAULT_MIGRATIONS_DIR
                    self.assertEqual(migrate._resolve_cli_migrations_dir(None), expected)
                    self.assertNotEqual(expected, decoy_db)

                    stdout = io.StringIO()
                    stderr = io.StringIO()
                    with mock.patch.object(
                        migrate, "migrate", side_effect=fake_migrate
                    ):
                        with redirect_stdout(stdout), redirect_stderr(stderr):
                            code = migrate.main(
                                [
                                    "--database-url",
                                    "postgresql://user:pw@localhost/app",
                                ]
                            )
            finally:
                os.chdir(old_cwd)

            self.assertEqual(code, 0)
            self.assertEqual(captured["migrations_dir"], expected)
            self.assertEqual(
                captured["migrations_dir"], MIGRATE_PATH.parent / "db"
            )
            self.assertEqual(stderr.getvalue(), "")
            self.assertIn("applied migration version 1", stdout.getvalue())

    def test_cli_sanitizes_unexpected_database_error_credentials(self) -> None:
        database_url = "postgresql://admin:supersecret@db.example/app"
        secret = "supersecret"

        def failing_migrate(
            database_url: str | None = None,
            migrations_dir: str | os.PathLike[str] = migrate.DEFAULT_MIGRATIONS_DIR,
        ) -> list[int]:
            raise RuntimeError(f"connection failed for {database_url}")

        stdout = io.StringIO()
        stderr = io.StringIO()
        with mock.patch.object(migrate, "migrate", side_effect=failing_migrate):
            with redirect_stdout(stdout), redirect_stderr(stderr):
                code = migrate.main(["--database-url", database_url])

        self.assertEqual(code, 1)
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("error", stderr.getvalue())
        self.assertNotIn(secret, stderr.getvalue())
        self.assertNotIn(database_url, stderr.getvalue())


@unittest.skipUnless(
    os.environ.get("DATABASE_URL"),
    "DATABASE_URL not set; skipping optional PostgreSQL integration test",
)
class PostgresIntegrationTests(unittest.TestCase):
    """Optional integration test against the DATABASE_URL test database.

    A unique temporary schema is used so the test does not disturb anything
    else in the dedicated test database.
    """

    def test_real_postgres_migrations_transactions_and_validation(self) -> None:
        try:
            import psycopg  # type: ignore[import-not-found]
        except ImportError:
            self.skipTest("psycopg 3 is not installed")

        schema = f"sys02_migrate_test_{os.getpid()}_{id(self):x}"
        conn = psycopg.connect(os.environ["DATABASE_URL"], autocommit=True)
        try:
            with conn.cursor() as cur:
                cur.execute(f'CREATE SCHEMA "{schema}"')
                cur.execute(f'SET search_path TO "{schema}"')

            with temporary_directory() as tmp:
                core_sql = (
                    "-- core schema\n"
                    "BEGIN;\n"
                    "CREATE TABLE alpha (id integer PRIMARY KEY);\n"
                    "INSERT INTO alpha (id) VALUES (1);\n"
                    "COMMIT;\n"
                )
                core_path = write_migration(tmp, "001_core.sql", core_sql)
                write_migration(
                    tmp,
                    "002_more.sql",
                    "CREATE TABLE beta (id integer PRIMARY KEY);\n"
                    "INSERT INTO beta (id) VALUES (2);\n",
                )

                self.assertEqual(migrate.apply_migrations(conn, tmp), [1, 2])
                self.assertEqual(migrate.apply_migrations(conn, tmp), [])

                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT version, filename, sha256 "
                        "FROM schema_migrations ORDER BY version"
                    )
                    ledger = cur.fetchall()
                    self.assertEqual(
                        [(row[0], row[1]) for row in ledger],
                        [(1, "001_core.sql"), (2, "002_more.sql")],
                    )
                    self.assertEqual(
                        ledger[0][2], hashlib.sha256(core_sql.encode("utf-8")).hexdigest()
                    )
                    cur.execute("SELECT id FROM alpha")
                    self.assertEqual(cur.fetchall(), [(1,)])
                    cur.execute("SELECT id FROM beta")
                    self.assertEqual(cur.fetchall(), [(2,)])

                # Changed applied migration is rejected before pending work.
                write_migration(tmp, "001_core.sql", core_sql + "-- changed\n")
                write_migration(
                    tmp, "003_pending.sql", "CREATE TABLE delta (id integer);\n"
                )
                with self.assertRaises(migrate.MigrationError):
                    migrate.apply_migrations(conn, tmp)

                with conn.cursor() as cur:
                    cur.execute("SELECT to_regclass('delta')")
                    self.assertIsNone(cur.fetchone()[0])
                    cur.execute("SELECT version FROM schema_migrations ORDER BY version")
                    self.assertEqual(cur.fetchall(), [(1,), (2,)])

                # Restore 001; a failing 003 rolls back its table and ledger.
                write_migration(tmp, "001_core.sql", core_sql)
                write_migration(
                    tmp,
                    "003_pending.sql",
                    "BEGIN;\n"
                    "CREATE TABLE gamma (id integer);\n"
                    "SELECT 1 / 0;\n"
                    "COMMIT;\n",
                )
                with self.assertRaises(Exception):
                    migrate.apply_migrations(conn, tmp)

                with conn.cursor() as cur:
                    cur.execute("SELECT to_regclass('gamma')")
                    self.assertIsNone(cur.fetchone()[0])
                    cur.execute("SELECT version FROM schema_migrations ORDER BY version")
                    self.assertEqual(cur.fetchall(), [(1,), (2,)])

                # A missing applied migration file is rejected.
                (Path(tmp) / "002_more.sql").unlink()
                (Path(tmp) / "003_pending.sql").unlink()
                with self.assertRaises(migrate.MigrationError):
                    migrate.apply_migrations(conn, tmp)
        finally:
            try:
                with conn.cursor() as cur:
                    cur.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
