"""PostgreSQL schema migration runner (SYS-02).

The runner discovers ``db/NNN_name.sql`` files, keeps a ``schema_migrations``
ledger (version, filename, sha256), serializes runners with a transaction
scoped PostgreSQL advisory lock, and applies each pending migration in its own
transaction together with its ledger row.

An existing migration may be wrapped in an outer ``BEGIN; ... COMMIT;`` pair.
That wrapper is stripped lexically (never by splitting on semicolons) so the
runner's own transaction can atomically commit the migration and its ledger
entry.  SQL is always handed to PostgreSQL as one script.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

__all__ = [
    "ADVISORY_LOCK_KEY",
    "DEFAULT_MIGRATIONS_DIR",
    "REPO_ROOT",
    "MigrationError",
    "MigrationDiscoveryError",
    "MigrationChecksumError",
    "MigrationWrapperError",
    "Migration",
    "AppliedMigration",
    "discover_migrations",
    "strip_transaction_wrapper",
    "apply_migrations",
    "migrate",
    "run_migrations",
    "main",
]

REPO_ROOT = Path(__file__).resolve().parents[2]
SERVER_DIR = Path(__file__).resolve().parent
DEFAULT_MIGRATIONS_DIR = SERVER_DIR / "db"

# Fixed application-wide key for pg_advisory_xact_lock (ASCII "SYS02" in hex).
ADVISORY_LOCK_KEY = 0x5359533032

_MIGRATION_FILENAME_RE = re.compile(r"^(?P<version>\d+)_(?P<name>.+)\.sql$")

_CREATE_LEDGER_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version BIGINT PRIMARY KEY,
    filename TEXT NOT NULL,
    sha256 TEXT NOT NULL
)
"""

_SELECT_LEDGER_SQL = (
    "SELECT version, filename, sha256 FROM schema_migrations ORDER BY version"
)

_INSERT_LEDGER_SQL = (
    "INSERT INTO schema_migrations (version, filename, sha256) "
    "VALUES (%s, %s, %s)"
)

_ACQUIRE_LOCK_SQL = "SELECT pg_advisory_xact_lock(%s)"


class MigrationError(RuntimeError):
    """Base class for migration failures."""


class MigrationDiscoveryError(MigrationError):
    """Raised when migration files are missing, malformed, or duplicated."""


class MigrationChecksumError(MigrationError):
    """Raised when an applied migration no longer matches the ledger."""


class MigrationWrapperError(MigrationError):
    """Raised when a migration has an unsafe or unbalanced transaction wrapper."""


@dataclass(frozen=True)
class Migration:
    """A discovered migration file."""

    version: int
    filename: str
    path: Path
    sha256: str
    sql: str


@dataclass(frozen=True)
class AppliedMigration:
    """A row from schema_migrations."""

    version: int
    filename: str
    sha256: str


def discover_migrations(
    migrations_dir: str | os.PathLike[str] = DEFAULT_MIGRATIONS_DIR,
) -> list[Migration]:
    """Return migrations in ascending numeric version order.

    Only files whose names match ``<digits>_<name>.sql`` are considered.
    Numeric versions must be unique (``001_a.sql`` and ``1_b.sql`` conflict).
    """

    directory = Path(migrations_dir)
    if not directory.exists():
        raise MigrationDiscoveryError(
            f"Migrations directory does not exist: {directory}"
        )
    if not directory.is_dir():
        raise MigrationDiscoveryError(
            f"Migrations path is not a directory: {directory}"
        )

    migrations: list[Migration] = []
    by_version: dict[int, Migration] = {}

    for path in directory.iterdir():
        if not path.is_file():
            continue
        match = _MIGRATION_FILENAME_RE.fullmatch(path.name)
        if match is None:
            continue

        version = int(match.group("version"))
        data = path.read_bytes()
        try:
            sql = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise MigrationDiscoveryError(
                f"Migration {path.name} is not valid UTF-8: {exc}"
            ) from exc

        migration = Migration(
            version=version,
            filename=path.name,
            path=path,
            sha256=hashlib.sha256(data).hexdigest(),
            sql=sql,
        )
        previous = by_version.get(version)
        if previous is not None:
            raise MigrationDiscoveryError(
                f"Duplicate migration version {version}: "
                f"{previous.filename} and {path.name}"
            )
        by_version[version] = migration
        migrations.append(migration)

    migrations.sort(key=lambda item: item.version)
    return migrations


@dataclass(frozen=True)
class _Token:
    kind: str
    value: str
    start: int
    end: int


def _is_word_char(char: str) -> bool:
    return char.isalnum() or char in "_$"


def _skip_comment(sql: str, pos: int) -> int:
    """Skip one SQL comment starting at *pos*; return the position after it."""

    length = len(sql)
    if sql.startswith("--", pos):
        newline = sql.find("\n", pos + 2)
        return length if newline == -1 else newline + 1

    if sql.startswith("/*", pos):
        depth = 1
        pos += 2
        while pos < length and depth:
            if sql.startswith("/*", pos):
                depth += 1
                pos += 2
            elif sql.startswith("*/", pos):
                depth -= 1
                pos += 2
            else:
                pos += 1
        if depth:
            raise MigrationWrapperError("Unterminated block comment in migration SQL")
        return pos

    return pos


def _tokenize(sql: str) -> list[_Token]:
    """Tokenize enough PostgreSQL syntax to find outer transaction keywords.

    Comments and whitespace are discarded.  String literals, quoted
    identifiers, and dollar-quoted bodies are single opaque tokens so that
    words such as BEGIN or COMMIT inside them can never be mistaken for
    transaction control.  Semicolons are emitted as punctuation tokens, but
    the SQL is never split on them.
    """

    tokens: list[_Token] = []
    pos = 0
    length = len(sql)

    while pos < length:
        char = sql[pos]

        if char.isspace():
            pos += 1
            continue

        if sql.startswith("--", pos) or sql.startswith("/*", pos):
            pos = _skip_comment(sql, pos)
            continue

        if char == "'":
            # PostgreSQL escape string E'...' allows backslash escapes.
            is_escape_string = (
                pos > 0
                and sql[pos - 1] in "eE"
                and (pos < 2 or not _is_word_char(sql[pos - 2]))
            )
            start = pos
            pos += 1
            while pos < length:
                current = sql[pos]
                if current == "'":
                    if pos + 1 < length and sql[pos + 1] == "'":
                        pos += 2
                        continue
                    pos += 1
                    break
                if is_escape_string and current == "\\":
                    pos += 2
                    continue
                pos += 1
            else:
                raise MigrationWrapperError(
                    "Unterminated string literal in migration SQL"
                )
            tokens.append(_Token("string", sql[start:pos], start, pos))
            continue

        if char == '"':
            start = pos
            pos += 1
            while pos < length:
                if sql[pos] == '"':
                    if pos + 1 < length and sql[pos + 1] == '"':
                        pos += 2
                        continue
                    pos += 1
                    break
                pos += 1
            else:
                raise MigrationWrapperError(
                    "Unterminated quoted identifier in migration SQL"
                )
            tokens.append(_Token("identifier", sql[start:pos], start, pos))
            continue

        if char == "$":
            # Dollar-quoted string: $tag$ ... $tag$ (tag may be empty).
            tag_end = pos + 1
            if tag_end < length and (sql[tag_end].isalpha() or sql[tag_end] == "_"):
                while tag_end < length and (
                    sql[tag_end].isalnum() or sql[tag_end] == "_"
                ):
                    tag_end += 1
            if tag_end < length and sql[tag_end] == "$":
                delimiter = sql[pos : tag_end + 1]
                close = sql.find(delimiter, tag_end + 1)
                if close == -1:
                    raise MigrationWrapperError(
                        "Unterminated dollar-quoted string in migration SQL"
                    )
                end = close + len(delimiter)
                tokens.append(_Token("dollar", sql[pos:end], pos, end))
                pos = end
                continue

        if char.isalpha() or char == "_":
            start = pos
            pos += 1
            while pos < length and _is_word_char(sql[pos]):
                pos += 1
            tokens.append(_Token("word", sql[start:pos], start, pos))
            continue

        tokens.append(_Token("punct", char, pos, pos + 1))
        pos += 1

    return tokens


def _check_no_transaction_control(tokens: Sequence[_Token]) -> None:
    """Reject transaction control statements left in the runnable SQL body."""

    at_statement_start = True
    for index, token in enumerate(tokens):
        if at_statement_start and token.kind == "word":
            word = token.value.lower()
            next_token = tokens[index + 1] if index + 1 < len(tokens) else None
            next_word = (
                next_token.value.lower()
                if next_token is not None and next_token.kind == "word"
                else None
            )

            if word in ("begin", "commit", "rollback", "abort"):
                raise MigrationWrapperError(
                    f"Unsupported transaction control statement {token.value!r} "
                    "inside migration body; wrap the whole migration in a single "
                    "outer BEGIN; ... COMMIT; pair instead"
                )
            if word == "start" and next_word == "transaction":
                raise MigrationWrapperError(
                    "Unsupported START TRANSACTION inside migration body"
                )
            if word == "prepare" and next_word == "transaction":
                raise MigrationWrapperError(
                    "Unsupported PREPARE TRANSACTION inside migration body"
                )
            if word == "end" and next_word in ("transaction", "work"):
                raise MigrationWrapperError(
                    "Unsupported END TRANSACTION inside migration body"
                )

        at_statement_start = token.kind == "punct" and token.value == ";"


def strip_transaction_wrapper(sql: str) -> str:
    """Remove a single outer ``BEGIN; ... COMMIT;`` transaction wrapper.

    Leading and trailing comments/whitespace are preserved.  Only the outer
    wrapper is touched; words inside comments, string literals, quoted
    identifiers, and dollar-quoted function bodies are never treated as
    transaction control.  SQL is not split on semicolons.

    A migration with no outer wrapper is returned unchanged.  An unbalanced
    wrapper or a leftover top-level transaction control statement raises
    :class:`MigrationWrapperError`, because it would otherwise commit (or
    roll back) part of the runner's own transaction and break atomicity.
    """

    tokens = _tokenize(sql)
    if not tokens:
        return sql

    begin_start: int | None = None
    begin_end: int | None = None
    begin_next_index = 0

    first = tokens[0]
    if first.kind == "word":
        first_word = first.value.lower()
        if first_word == "begin":
            index = 1
            if (
                index < len(tokens)
                and tokens[index].kind == "word"
                and tokens[index].value.lower() in ("work", "transaction")
            ):
                index += 1
            if (
                index < len(tokens)
                and tokens[index].kind == "punct"
                and tokens[index].value == ";"
            ):
                begin_start = first.start
                begin_end = tokens[index].end
                begin_next_index = index + 1
        elif (
            first_word == "start"
            and len(tokens) > 1
            and tokens[1].kind == "word"
            and tokens[1].value.lower() == "transaction"
        ):
            index = 2
            if (
                index < len(tokens)
                and tokens[index].kind == "punct"
                and tokens[index].value == ";"
            ):
                begin_start = first.start
                begin_end = tokens[index].end
                begin_next_index = index + 1

    commit_start: int | None = None
    commit_end: int | None = None
    commit_start_index = len(tokens)

    if (
        len(tokens) >= 2
        and tokens[-1].kind == "punct"
        and tokens[-1].value == ";"
    ):
        index = len(tokens) - 2
        if (
            index >= 0
            and tokens[index].kind == "word"
            and tokens[index].value.lower() in ("work", "transaction")
        ):
            index -= 1
        if (
            index >= 0
            and tokens[index].kind == "word"
            and tokens[index].value.lower() in ("commit", "end")
        ):
            commit_start = tokens[index].start
            commit_end = tokens[-1].end
            commit_start_index = index

    if (begin_start is None) != (commit_start is None):
        raise MigrationWrapperError(
            "Unbalanced outer transaction wrapper: migration must have both "
            "BEGIN; and COMMIT; or neither"
        )

    if begin_start is not None and commit_start is not None:
        if begin_end is None or commit_end is None:
            raise MigrationWrapperError("Invalid outer transaction wrapper")
        if begin_end > commit_start:
            raise MigrationWrapperError(
                "Outer transaction wrapper is malformed: COMMIT appears before "
                "the matching BEGIN"
            )
        body_tokens = tokens[begin_next_index:commit_start_index]
        _check_no_transaction_control(body_tokens)
        return sql[:begin_start] + sql[begin_end:commit_start] + sql[commit_end:]

    _check_no_transaction_control(tokens)
    return sql


def _has_executable_sql(sql: str) -> bool:
    tokens = _tokenize(sql)
    return any(not (token.kind == "punct" and token.value == ";") for token in tokens)


def _close_cursor(cursor: Any) -> None:
    close = getattr(cursor, "close", None)
    if callable(close):
        close()


def _query(conn: Any, sql: str, params: Sequence[Any] | None = None) -> list[Any]:
    cursor = conn.cursor()
    try:
        if params is None:
            cursor.execute(sql)
        else:
            cursor.execute(sql, params)
        fetchall = getattr(cursor, "fetchall", None)
        if callable(fetchall):
            rows = fetchall()
            return list(rows) if rows is not None else []
        return []
    finally:
        _close_cursor(cursor)


def _execute(conn: Any, sql: str, params: Sequence[Any] | None = None) -> None:
    cursor = conn.cursor()
    try:
        if params is None:
            cursor.execute(sql)
        else:
            cursor.execute(sql, params)
    finally:
        _close_cursor(cursor)


@contextmanager
def _transaction(conn: Any) -> Iterator[None]:
    """Run a block in a transaction/rollback context.

    Real psycopg 3 connections provide ``transaction()``.  A small DB-API
    fallback keeps simple fake connections (and other drivers) usable in
    tests without changing the migration logic.
    """

    transaction_factory = getattr(conn, "transaction", None)
    if callable(transaction_factory):
        with transaction_factory():
            yield
        return

    _execute(conn, "BEGIN")
    try:
        yield
    except BaseException:
        rollback = getattr(conn, "rollback", None)
        try:
            if callable(rollback):
                rollback()
            else:
                _execute(conn, "ROLLBACK")
        except Exception:
            pass
        raise
    else:
        commit = getattr(conn, "commit", None)
        if callable(commit):
            commit()
        else:
            _execute(conn, "COMMIT")


def _acquire_advisory_xact_lock(conn: Any) -> None:
    _query(conn, _ACQUIRE_LOCK_SQL, (ADVISORY_LOCK_KEY,))


def _read_applied(conn: Any) -> dict[int, AppliedMigration]:
    rows = _query(conn, _SELECT_LEDGER_SQL)
    applied: dict[int, AppliedMigration] = {}
    for row in rows:
        if isinstance(row, Mapping):
            version = row["version"]
            filename = row["filename"]
            sha256 = row["sha256"]
        else:
            version, filename, sha256 = row[0], row[1], row[2]

        numeric_version = int(version)
        if numeric_version in applied:
            raise MigrationError(
                f"Duplicate schema_migrations rows for version {numeric_version}"
            )
        applied[numeric_version] = AppliedMigration(
            version=numeric_version,
            filename=str(filename),
            sha256=str(sha256),
        )
    return applied


def _validate_applied(
    applied: Mapping[int, AppliedMigration],
    migrations_by_version: Mapping[int, Migration],
) -> None:
    for version in sorted(applied):
        record = applied[version]
        migration = migrations_by_version.get(version)

        if migration is None:
            raise MigrationError(
                f"Applied migration {version} ({record.filename}) is missing "
                "from the migrations directory"
            )
        if migration.filename != record.filename:
            raise MigrationError(
                f"Applied migration {version} was {record.filename!r} but "
                f"discovered {migration.filename!r}; the migration file was "
                "renamed or replaced"
            )
        if migration.sha256 != record.sha256:
            raise MigrationChecksumError(
                f"Checksum mismatch for applied migration {migration.filename} "
                f"(version {version}): recorded {record.sha256}, "
                f"found {migration.sha256}"
            )


def apply_migrations(
    conn: Any,
    migrations_dir: str | os.PathLike[str] = DEFAULT_MIGRATIONS_DIR,
    *,
    migrations: Sequence[Migration] | None = None,
) -> list[int]:
    """Apply pending migrations on *conn* and return versions applied now.

    Each pending migration runs in its own transaction.  Inside that
    transaction the runner first takes a transaction-scoped PostgreSQL
    advisory lock, re-reads the ledger, validates applied checksums/files, and
    only then executes the migration SQL and inserts its ledger row.  A
    failure rolls back both the migration's changes and its ledger row, while
    migrations that already committed remain applied.
    """

    if migrations is None:
        migrations = discover_migrations(migrations_dir)
    else:
        migrations = sorted(migrations, key=lambda item: item.version)

    migrations_by_version = {item.version: item for item in migrations}
    if len(migrations_by_version) != len(migrations):
        raise MigrationDiscoveryError("Duplicate migration versions supplied")

    # Serialize ledger creation and do a first validation under the lock.
    with _transaction(conn):
        _acquire_advisory_xact_lock(conn)
        _execute(conn, _CREATE_LEDGER_SQL)
        applied = _read_applied(conn)
        _validate_applied(applied, migrations_by_version)

    pending = [item for item in migrations if item.version not in applied]
    applied_now: list[int] = []

    for migration in pending:
        with _transaction(conn):
            _acquire_advisory_xact_lock(conn)
            applied = _read_applied(conn)
            _validate_applied(applied, migrations_by_version)

            # Another runner may have applied this migration while we waited
            # for the advisory lock; matching rows are skipped (idempotent).
            if migration.version in applied:
                continue

            body = strip_transaction_wrapper(migration.sql)
            if _has_executable_sql(body):
                # One execute call for the whole script: never split SQL on
                # semicolons.  psycopg 3 uses the simple query protocol when
                # no parameters are bound, so multi-statement files work.
                _execute(conn, body)
            _execute(
                conn,
                _INSERT_LEDGER_SQL,
                (migration.version, migration.filename, migration.sha256),
            )
            applied_now.append(migration.version)

    return applied_now


def migrate(
    database_url: str | None = None,
    migrations_dir: str | os.PathLike[str] = DEFAULT_MIGRATIONS_DIR,
) -> list[int]:
    """Connect to PostgreSQL, apply pending migrations, and return versions."""

    if database_url is None:
        database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise MigrationError("DATABASE_URL is not set")

    try:
        import psycopg  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover - depends on environment
        raise MigrationError(
            "psycopg 3 is required to run PostgreSQL migrations"
        ) from exc

    conn = psycopg.connect(database_url)
    try:
        # Explicit transaction blocks via connection.transaction() work with
        # autocommit enabled and avoid leaving an implicit transaction open.
        try:
            conn.autocommit = True
        except Exception:
            pass
        return apply_migrations(conn, migrations_dir)
    finally:
        conn.close()


def run_migrations(
    database_url_or_connection: str | Any,
    migrations_dir: str | os.PathLike[str] = DEFAULT_MIGRATIONS_DIR,
) -> list[int]:
    """Convenience wrapper accepting either a database URL or a connection."""

    if isinstance(database_url_or_connection, (str, bytes, os.PathLike)):
        url = os.fsdecode(database_url_or_connection)
        return migrate(url, migrations_dir)
    return apply_migrations(database_url_or_connection, migrations_dir)


def _resolve_cli_migrations_dir(argument: str | None) -> Path:
    if argument:
        return Path(argument)
    env_value = os.environ.get("MIGRATIONS_DIR")
    if env_value:
        return Path(env_value)
    return DEFAULT_MIGRATIONS_DIR


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="migrate",
        description="Apply pending PostgreSQL migrations from db/NNN_name.sql.",
    )
    parser.add_argument(
        "--database-url",
        default=None,
        help="PostgreSQL URL (defaults to the DATABASE_URL environment variable)",
    )
    parser.add_argument(
        "--migrations-dir",
        default=None,
        help=(
            "Directory containing NNN_name.sql files "
            "(defaults to MIGRATIONS_DIR or <script>/db)"
        ),
    )
    args = parser.parse_args(argv)

    database_url = args.database_url or os.environ.get("DATABASE_URL")
    if not database_url:
        print("error: DATABASE_URL is not set", file=sys.stderr)
        return 2

    migrations_dir = _resolve_cli_migrations_dir(args.migrations_dir)
    try:
        applied = migrate(database_url, migrations_dir)
    except MigrationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except Exception:  # Database errors should produce a clean CLI failure.
        # Driver errors may include the connection URL or password.  Never echo
        # unexpected exception text from the CLI.
        print(
            "error: migration failed: unexpected database error "
            "(details redacted)",
            file=sys.stderr,
        )
        return 1

    if applied:
        for version in applied:
            print(f"applied migration version {version}")
    else:
        print("no pending migrations")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
