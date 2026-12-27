"""End-to-end reading upload integration tests against PostgreSQL and FastAPI.

These tests are gated on ``BESIDE_TEST_DATABASE_URL``.  Each test creates an
isolated PostgreSQL schema, applies migrations 001-004 into that schema,
seeds a synthetic active device/binding/profile and story pack, issues a
credential and free-reading grant through the trusted server helpers, and
drives the real device-side reader/journal/bridge/upload client against the
real FastAPI endpoint using an injected in-process TestClient transport.  No
external network service is used.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from urllib.parse import urlsplit

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from device.reader.library.installer import PackInstaller
from device.reader.session.offline_reader import OfflineReader
from device.reader.sync.https_client import (
    AuthenticationError,
    NetworkError,
    ReadingHttpsClient,
)
from device.reader.sync.reader_bridge import ReaderBridge
from device.reader.sync.reading_journal import ReadingJournal

try:
    from test_offline_reader import build_pack_zip, make_pcm_and_wav, segment
except ImportError:  # pragma: no cover - when imported as tests.test_reading_end_to_end
    from tests.test_offline_reader import build_pack_zip, make_pcm_and_wav, segment

TEST_DATABASE_URL = os.environ.get("BESIDE_TEST_DATABASE_URL", "").strip()
DB_DIR = REPO_ROOT / "software" / "server" / "db"
MIGRATION_FILES = (
    "001_core.sql",
    "002_reading_summary.sql",
    "003_device_credentials.sql",
    "004_device_pack_grants.sql",
    "005_reviewed_reader_knowledge.sql",
    "006_app_sessions.sql",
    "007_family_creation.sql",
    "008_pairing_challenges.sql",
    "009_pairing_confirmation.sql",
    "010_device_wipe_requests.sql",
    "011_story_pack_publications.sql",
)

READING_URL = "https://reading.test"
ENDPOINT_URL = READING_URL + "/v1/events/batches"

FAMILY_ID = "family-e2e"
CHILD_ID = "child-e2e"
DEVICE_ID = "device-e2e"
BINDING_ID = "binding-e2e"
PROFILE_ID = "profile-e2e"
PACK_ID = "pack-e2e"
BOOK_ID = "book-e2e"
EDITION_ID = "edition-e2e"
PACK_REVISION = 1
GRANT_ID = "grant-e2e"
SEGMENT_ID = "seg-e2e"
QUESTION_EVENT_ID = "question-e2e-1"

EXPECTED_EVENT_KINDS = [
    "started",
    "coverage",
    "progress",
    "coverage",
    "progress",
    "question",
    "coverage",
    "progress",
    "coverage",
    "progress",
    "ended",
]
EXPECTED_EFFECTIVE_MS = 400
EXPECTED_QUESTION_COUNT = 1


class _TransportResponse:
    """Minimal bounded response object expected by ``ReadingHttpsClient``."""

    def __init__(self, response) -> None:
        self.status_code = response.status_code
        self.headers = response.headers
        self._body = bytes(response.content)
        self._offset = 0

    def read(self, amount: int = -1) -> bytes:
        if amount is None or amount < 0:
            amount = len(self._body) - self._offset
        chunk = self._body[self._offset : self._offset + amount]
        self._offset += len(chunk)
        return chunk

    def close(self) -> None:
        pass


class _TestClientTransport:
    """In-process transport bridging the HTTPS client to a FastAPI TestClient."""

    def __init__(self, client, *, drop_first_response: bool = False) -> None:
        self._client = client
        self.drop_first_response = drop_first_response
        self.calls: list[dict] = []

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append(
            {
                "method": method,
                "url": url,
                "headers": dict(headers),
                "body": body,
                "timeout": timeout,
            }
        )
        if method != "POST":
            raise AssertionError(f"unexpected HTTP method: {method!r}")
        path = urlsplit(url).path
        response = self._client.post(path, content=body, headers=headers)
        if self.drop_first_response:
            self.drop_first_response = False
            # The server request already ran and committed; lose the response
            # before the client can parse or acknowledge it.
            raise ConnectionError("simulated lost response after server commit")
        return _TransportResponse(response)


@unittest.skipUnless(
    TEST_DATABASE_URL, "BESIDE_TEST_DATABASE_URL is not set"
)
class ReadingEndToEndTests(unittest.TestCase):
    maxDiff = None

    def setUp(self) -> None:
        base_url = os.environ.get("BESIDE_TEST_DATABASE_URL", "").strip()
        if not base_url:
            self.skipTest("BESIDE_TEST_DATABASE_URL is not set")

        import psycopg
        from psycopg import sql

        self._psycopg = psycopg
        self._sql = sql
        self._base_url = base_url

        # Register the filesystem cleanup before any setup work so partial
        # setup failures still remove every created file.
        self.root = (
            Path(tempfile.gettempdir())
            / f"reading-e2e-{uuid.uuid4().hex}"
        )
        self.root.mkdir(parents=True, exist_ok=False)
        self.addCleanup(shutil.rmtree, self.root, True)

        try:
            admin = psycopg.connect(base_url, autocommit=True)
        except Exception as exc:
            self.skipTest(
                "BESIDE_TEST_DATABASE_URL is unavailable: "
                f"{type(exc).__name__}"
            )
        self._admin = admin
        self.addCleanup(self._close_quietly, admin)

        self._schema = f"beside_e2e_{uuid.uuid4().hex[:16]}"
        # Registered before creating the schema so a failure after CREATE
        # still drops it.
        self.addCleanup(self._drop_schema)
        with admin.cursor() as cur:
            cur.execute(
                sql.SQL("CREATE SCHEMA {}").format(
                    sql.Identifier(self._schema)
                )
            )

        self._database_url = self._schema_conninfo(
            base_url, self._schema
        )
        conn = psycopg.connect(self._database_url, autocommit=True)
        self._conn = conn
        self.addCleanup(self._close_quietly, conn)

        self._apply_migrations(conn)
        self._seed(conn)
        self._issue_credentials_and_grant(conn)

        self.library = self.root / "library"
        self.library.mkdir()
        self.progress_db = self.root / "progress.sqlite3"
        self.journal_path = self.root / "journal.sqlite3"
        self._install_pack()

    # ------------------------------------------------------------------
    # PostgreSQL schema/setup helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _schema_conninfo(base_url: str, schema: str) -> str:
        from psycopg.conninfo import conninfo_to_dict, make_conninfo

        existing = conninfo_to_dict(base_url).get("options") or ""
        option = f"-c search_path={schema}"
        if existing:
            option = f"{existing} {option}"
        return make_conninfo(base_url, options=option)

    def _close_quietly(self, conn) -> None:
        try:
            conn.close()
        except Exception:
            pass

    def _drop_schema(self) -> None:
        schema = getattr(self, "_schema", None)
        psycopg = getattr(self, "_psycopg", None)
        base_url = getattr(self, "_base_url", None)
        if not schema or psycopg is None or not base_url:
            return
        connection = None
        try:
            connection = psycopg.connect(base_url, autocommit=True)
            with connection.cursor() as cur:
                cur.execute(
                    self._sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(
                        self._sql.Identifier(schema)
                    )
                )
        except Exception:
            pass
        finally:
            if connection is not None:
                self._close_quietly(connection)

    def _apply_migrations(self, conn) -> None:
        for filename in MIGRATION_FILES:
            statement = (DB_DIR / filename).read_text(encoding="utf-8")
            with conn.cursor() as cur:
                cur.execute(statement)

    def _seed(self, conn) -> None:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO families (id, label) VALUES (%s, %s)",
                (FAMILY_ID, "Synthetic E2E Family"),
            )
            cur.execute(
                "INSERT INTO children (id, family_id, nickname) "
                "VALUES (%s, %s, %s)",
                (CHILD_ID, FAMILY_ID, "Synthetic E2E Child"),
            )
            cur.execute(
                "INSERT INTO devices (id, bootstrap_ref, state) "
                "VALUES (%s, %s, %s)",
                (DEVICE_ID, "bootstrap-e2e", "ready"),
            )
            cur.execute(
                "INSERT INTO device_bindings (id, device_id, family_id) "
                "VALUES (%s, %s, %s)",
                (BINDING_ID, DEVICE_ID, FAMILY_ID),
            )
            cur.execute(
                "INSERT INTO device_profiles "
                "(id, binding_id, child_id, family_id) "
                "VALUES (%s, %s, %s, %s)",
                (PROFILE_ID, BINDING_ID, CHILD_ID, FAMILY_ID),
            )
            manifest = {
                "manifestVersion": 1,
                "assets": [
                    {
                        "path": "audio/e2e.wav",
                        "size": 1,
                        "sha256": "0" * 64,
                        "durationMs": 1000,
                    }
                ],
                "segments": [
                    {
                        "segmentId": SEGMENT_ID,
                        "page": 1,
                        "audio": {
                            "asset": "audio/e2e.wav",
                            "startMs": 0,
                            "endMs": EXPECTED_EFFECTIVE_MS,
                        },
                    }
                ],
            }
            manifest_bytes = json.dumps(
                manifest,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
                allow_nan=False,
            ).encode("utf-8")
            manifest_sha256 = hashlib.sha256(manifest_bytes).hexdigest()
            cur.execute(
                "INSERT INTO story_packs "
                "(id, book_id, edition_id, revision, manifest_key) "
                "VALUES (%s, %s, %s, %s, %s)",
                (
                    PACK_ID,
                    BOOK_ID,
                    EDITION_ID,
                    PACK_REVISION,
                    manifest_sha256,
                ),
            )
            cur.execute(
                """
                INSERT INTO story_pack_publications
                    (pack_id, manifest_bytes, manifest_sha256, visibility,
                     family_id, review_reference, expires_at)
                VALUES (%s, %s, %s, 'public', NULL, 'e2e', %s)
                """,
                (
                    PACK_ID,
                    manifest_bytes,
                    manifest_sha256,
                    datetime.now(timezone.utc) + timedelta(days=30),
                ),
            )

    def _issue_credentials_and_grant(self, conn) -> None:
        from software.server.app.catalog.device_grants import (
            grant_device_pack,
        )
        from software.server.app.devices.credentials import (
            authenticate_device,
            issue_device_credential,
        )

        expires_at = datetime.now(timezone.utc) + timedelta(hours=1)
        self._token = issue_device_credential(
            conn,
            DEVICE_ID,
            BINDING_ID,
            expires_at=expires_at,
        )
        principal = authenticate_device(conn, self._token)
        self.assertIsNotNone(principal)
        self._credential_id = principal.credential_id
        self.assertEqual(
            grant_device_pack(conn, GRANT_ID, PROFILE_ID, PACK_ID),
            GRANT_ID,
        )

    def _install_pack(self) -> None:
        _pcm, wav = make_pcm_and_wav(frames=1000, rate=1000)
        zip_path = build_pack_zip(
            self.root,
            book_id=BOOK_ID,
            edition_id=EDITION_ID,
            revision=PACK_REVISION,
            assets=[("audio/e2e.wav", wav, 1000)],
            segments=[
                segment(
                    SEGMENT_ID,
                    asset="audio/e2e.wav",
                    start_ms=0,
                    end_ms=EXPECTED_EFFECTIVE_MS,
                )
            ],
            zip_name="e2e-pack.zip",
        )
        PackInstaller(self.library).install(zip_path)

    # ------------------------------------------------------------------
    # Device-side helpers
    # ------------------------------------------------------------------
    def _make_reader(self, *, session_id: str):
        chunks: list[bytes] = []
        reader = OfflineReader(
            library_root=self.library,
            book_id=BOOK_ID,
            edition_id=EDITION_ID,
            pack_revision=PACK_REVISION,
            child_id=CHILD_ID,
            session_id=session_id,
            sqlite_path=self.progress_db,
            sink=chunks.append,
            chunk_frames=100,
        )
        self.addCleanup(reader.close)
        return reader, chunks

    def _make_journal(self) -> ReadingJournal:
        journal = ReadingJournal(self.journal_path)
        self.addCleanup(journal.close)
        return journal

    def _make_bridge(self, reader, journal) -> ReaderBridge:
        return ReaderBridge(
            reader,
            journal,
            profile_id=PROFILE_ID,
            pack_id=PACK_ID,
            progress_interval_ms=100,
        )

    def _run_full_reading(self, *, session_id: str):
        reader, chunks = self._make_reader(session_id=session_id)
        journal = self._make_journal()
        bridge = self._make_bridge(reader, journal)

        self.assertTrue(bridge.start())
        self.assertEqual(chunks, [])
        for _ in range(2):
            self.assertEqual(bridge.step(), 100)
        self.assertTrue(bridge.record_child_question(QUESTION_EVENT_ID))
        self.assertEqual(bridge.step(), 100)
        self.assertEqual(bridge.step(), 100)
        self.assertTrue(bridge.finish())
        self.assertTrue(reader.is_exited)
        self.assertEqual(reader.facts["effective_ms"], EXPECTED_EFFECTIVE_MS)
        self.assertEqual(
            reader.facts["question_count"], EXPECTED_QUESTION_COUNT
        )

        events = journal.pending()
        self.assertEqual(
            [event["kind"] for event in events], EXPECTED_EVENT_KINDS
        )
        self.assertEqual(events[0]["payload"], {"pack_id": PACK_ID})
        self.assertEqual(
            events[1]["payload"],
            {"segment_id": SEGMENT_ID, "start_ms": 0, "end_ms": 100},
        )
        self.assertEqual(
            events[2]["payload"],
            {"segment_id": SEGMENT_ID, "offset_ms": 100, "effective_ms": 100},
        )
        self.assertEqual(
            events[3]["payload"],
            {"segment_id": SEGMENT_ID, "start_ms": 100, "end_ms": 200},
        )
        self.assertEqual(
            events[4]["payload"],
            {"segment_id": SEGMENT_ID, "offset_ms": 200, "effective_ms": 200},
        )
        self.assertEqual(events[5]["payload"], {})
        self.assertEqual(
            events[6]["payload"],
            {"segment_id": SEGMENT_ID, "start_ms": 200, "end_ms": 300},
        )
        self.assertEqual(
            events[7]["payload"],
            {"segment_id": SEGMENT_ID, "offset_ms": 300, "effective_ms": 300},
        )
        self.assertEqual(
            events[8]["payload"],
            {"segment_id": SEGMENT_ID, "start_ms": 300, "end_ms": 400},
        )
        self.assertEqual(
            events[9]["payload"],
            {"segment_id": SEGMENT_ID, "offset_ms": 400, "effective_ms": 400},
        )
        self.assertEqual(
            events[10]["payload"],
            {"segment_id": SEGMENT_ID, "offset_ms": 400, "effective_ms": 400},
        )
        return reader, journal, events

    # ------------------------------------------------------------------
    # HTTP/FastAPI bridge and DB assertion helpers
    # ------------------------------------------------------------------
    def _make_transport(self, *, drop_first_response: bool = False):
        from fastapi.testclient import TestClient
        from software.server.app.main import app

        test_client = TestClient(app)
        self.addCleanup(test_client.close)
        return _TestClientTransport(
            test_client, drop_first_response=drop_first_response
        )

    def _make_client(self, transport) -> ReadingHttpsClient:
        return ReadingHttpsClient(
            READING_URL,
            lambda: self._token,
            transport=transport,
        )

    def _sync_once(self, client: ReadingHttpsClient, journal: ReadingJournal):
        with mock.patch.dict(
            os.environ, {"DATABASE_URL": self._database_url}
        ):
            return client.sync_once(journal)

    def _summary_row(self, session_id: str):
        with self._conn.cursor() as cur:
            cur.execute(
                """
                SELECT last_contiguous_seq, effective_ms, question_count,
                       latest_segment_id, latest_offset_ms, ended,
                       invalid_seq
                  FROM reading_session_summaries
                 WHERE session_id = %s
                """,
                (session_id,),
            )
            return cur.fetchone()

    def _event_count(self, session_id: str) -> int:
        with self._conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM reading_events WHERE session_id = %s",
                (session_id,),
            )
            return cur.fetchone()[0]

    def _event_kinds(self, session_id: str) -> list[str]:
        with self._conn.cursor() as cur:
            cur.execute(
                "SELECT kind FROM reading_events "
                "WHERE session_id = %s ORDER BY seq",
                (session_id,),
            )
            return [row[0] for row in cur.fetchall()]

    def _session_ended_at(self, session_id: str):
        with self._conn.cursor() as cur:
            cur.execute(
                "SELECT ended_at FROM reading_sessions WHERE id = %s",
                (session_id,),
            )
            row = cur.fetchone()
            self.assertIsNotNone(row)
            return row[0]

    def _assert_full_summary(self, session_id: str, sequence_count: int):
        self.assertEqual(
            self._summary_row(session_id),
            (
                sequence_count,
                EXPECTED_EFFECTIVE_MS,
                EXPECTED_QUESTION_COUNT,
                SEGMENT_ID,
                EXPECTED_EFFECTIVE_MS,
                True,
                None,
            ),
        )

    def _assert_started_only_summary(self, session_id: str):
        self.assertEqual(
            self._summary_row(session_id),
            (1, 0, 0, None, None, False, None),
        )
        self.assertIsNone(self._session_ended_at(session_id))

    # ------------------------------------------------------------------
    # End-to-end scenarios
    # ------------------------------------------------------------------
    def test_full_reading_upload_summary_and_journal_ack(self):
        session_id = "session-e2e-main"
        _reader, journal, events = self._run_full_reading(
            session_id=session_id
        )
        expected_ids = [event["event_id"] for event in events]

        transport = self._make_transport()
        client = self._make_client(transport)
        result = self._sync_once(client, journal)

        self.assertEqual(
            result.outcomes,
            {event_id: "accepted" for event_id in expected_ids},
        )
        self.assertEqual(result.acknowledged, expected_ids)
        self.assertEqual(result.preserved, [])
        self.assertTrue(result.all_acknowledged)
        self.assertEqual(journal.pending(), [])

        self.assertEqual(len(transport.calls), 1)
        call = transport.calls[0]
        self.assertEqual(call["method"], "POST")
        self.assertEqual(call["url"], ENDPOINT_URL)
        self.assertEqual(
            call["headers"].get("Authorization"),
            "Bearer " + self._token,
        )
        self.assertIsInstance(call["body"], bytes)

        self.assertEqual(self._event_count(session_id), len(events))
        self.assertEqual(
            self._event_kinds(session_id), EXPECTED_EVENT_KINDS
        )
        self._assert_full_summary(session_id, len(events))
        expected_ended_at = datetime.fromisoformat(
            events[-1]["occurred_at"].replace("Z", "+00:00")
        )
        self.assertEqual(
            self._session_ended_at(session_id), expected_ended_at
        )

    def test_lost_response_after_commit_retry_is_duplicate_no_double_count(
        self,
    ):
        session_id = "session-e2e-retry"
        _reader, journal, events = self._run_full_reading(
            session_id=session_id
        )
        expected_ids = [event["event_id"] for event in events]

        transport = self._make_transport(drop_first_response=True)
        client = self._make_client(transport)

        with self.assertRaises(NetworkError):
            self._sync_once(client, journal)

        # The server committed the entire batch before the response was lost.
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(self._event_count(session_id), len(events))
        self.assertEqual(
            self._event_kinds(session_id), EXPECTED_EVENT_KINDS
        )
        self._assert_full_summary(session_id, len(events))
        # No acknowledgement happened because the response never arrived.
        self.assertEqual(journal.pending(), events)

        retry = self._sync_once(client, journal)

        self.assertEqual(len(transport.calls), 2)
        self.assertEqual(
            retry.outcomes,
            {event_id: "duplicate" for event_id in expected_ids},
        )
        self.assertEqual(retry.acknowledged, expected_ids)
        self.assertEqual(retry.preserved, [])
        self.assertTrue(retry.all_acknowledged)
        self.assertEqual(journal.pending(), [])

        # Retrying duplicates neither duplicates rows nor double-counts the
        # summary's effective time / question count.
        self.assertEqual(self._event_count(session_id), len(events))
        self.assertEqual(
            self._event_kinds(session_id), EXPECTED_EVENT_KINDS
        )
        self._assert_full_summary(session_id, len(events))

    def test_revoked_grant_blocks_next_upload_without_ack(self):
        from software.server.app.catalog.device_grants import (
            revoke_device_pack,
        )

        session_id = "session-e2e-grant"
        reader, _chunks = self._make_reader(session_id=session_id)
        journal = self._make_journal()
        bridge = self._make_bridge(reader, journal)
        transport = self._make_transport()
        client = self._make_client(transport)

        self.assertTrue(bridge.start())
        started_events = journal.pending()
        self.assertEqual(
            [event["kind"] for event in started_events], ["started"]
        )
        first = self._sync_once(client, journal)
        self.assertEqual(
            first.outcomes,
            {started_events[0]["event_id"]: "accepted"},
        )
        self.assertEqual(journal.pending(), [])

        self.assertEqual(bridge.step(), 100)
        progress_events = journal.pending()
        self.assertEqual(
            [event["kind"] for event in progress_events],
            ["coverage", "progress"],
        )
        progress_ids = [event["event_id"] for event in progress_events]

        self.assertTrue(revoke_device_pack(self._conn, GRANT_ID))

        blocked = self._sync_once(client, journal)

        self.assertEqual(
            blocked.outcomes,
            {event_id: "forbidden" for event_id in progress_ids},
        )
        self.assertEqual(blocked.acknowledged, [])
        self.assertEqual(blocked.preserved, progress_ids)
        self.assertFalse(blocked.all_acknowledged)
        self.assertEqual(journal.pending(), progress_events)
        self.assertEqual(self._event_count(session_id), 1)
        self.assertEqual(self._event_kinds(session_id), ["started"])
        self._assert_started_only_summary(session_id)

    def test_revoked_credential_blocks_next_upload_without_ack(self):
        from software.server.app.devices.credentials import (
            revoke_device_credential,
        )

        session_id = "session-e2e-credential"
        reader, _chunks = self._make_reader(session_id=session_id)
        journal = self._make_journal()
        bridge = self._make_bridge(reader, journal)
        transport = self._make_transport()
        client = self._make_client(transport)

        self.assertTrue(bridge.start())
        started_events = journal.pending()
        self.assertEqual(
            [event["kind"] for event in started_events], ["started"]
        )
        first = self._sync_once(client, journal)
        self.assertEqual(
            first.outcomes,
            {started_events[0]["event_id"]: "accepted"},
        )
        self.assertEqual(journal.pending(), [])

        self.assertEqual(bridge.step(), 100)
        progress_events = journal.pending()
        self.assertEqual(
            [event["kind"] for event in progress_events],
            ["coverage", "progress"],
        )

        self.assertTrue(
            revoke_device_credential(self._conn, self._credential_id)
        )

        with self.assertRaises(AuthenticationError) as raised:
            self._sync_once(client, journal)
        self.assertEqual(raised.exception.status_code, 401)
        self.assertEqual(len(transport.calls), 2)
        self.assertEqual(journal.pending(), progress_events)
        self.assertEqual(self._event_count(session_id), 1)
        self.assertEqual(self._event_kinds(session_id), ["started"])
        self._assert_started_only_summary(session_id)


if __name__ == "__main__":
    unittest.main()
