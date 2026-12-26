"""Tests for SYNC-02 reading event ingestion.

Standalone validation tests always run.  PostgreSQL integration tests are
skipped unless ``BESIDE_TEST_DATABASE_URL`` is set; they create an isolated
schema, apply ``software/server/db/001_core.sql``, and drop the schema on
cleanup.
"""

from __future__ import annotations

import os
import sys
import threading
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path

try:
    import psycopg
    from psycopg import sql as psycopg_sql
except Exception:  # pragma: no cover - optional for standalone validation tests
    psycopg = None
    psycopg_sql = None


def _find_repo_root():
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "software" / "server" / "db" / "001_core.sql").is_file():
            return parent
    raise RuntimeError("could not locate software/server/db/001_core.sql")


REPO_ROOT = _find_repo_root()
SERVER_DIR = REPO_ROOT / "software" / "server"
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from app.reading.events import (  # noqa: E402
    MAX_BATCH_SIZE,
    MAX_MS,
    MAX_SEQ,
    _validate_event,
    receive_batch,
)

BASELINE_PATH = REPO_ROOT / "software" / "server" / "db" / "001_core.sql"
DATABASE_URL = os.environ.get("BESIDE_TEST_DATABASE_URL")


def make_event(
    kind="started",
    *,
    event_id="ev-1",
    session_id="sess-1",
    profile_id="prof-a",
    seq=None,
    occurred_at="2025-01-01T00:00:00Z",
    payload=None,
):
    if seq is None:
        seq = 1 if kind == "started" else 2
    if payload is None:
        if kind == "started":
            payload = {"pack_id": "pack-1", "assignment_id": "assign-1"}
        elif kind in ("progress", "ended"):
            payload = {
                "segment_id": "seg-1",
                "offset_ms": 1000,
                "effective_ms": 500,
            }
        else:
            payload = {}
    else:
        payload = dict(payload)
    return {
        "event_id": event_id,
        "session_id": session_id,
        "profile_id": profile_id,
        "seq": seq,
        "kind": kind,
        "occurred_at": occurred_at,
        "payload": payload,
    }


def mutate(source, **changes):
    event = dict(source)
    if isinstance(source.get("payload"), dict):
        event["payload"] = dict(source["payload"])
    event.update(changes)
    return event


class _AutocommitStub:
    autocommit = True


class ValidationTests(unittest.TestCase):
    def test_requires_autocommit_connection(self):
        class Manual:
            autocommit = False

        class Missing:
            pass

        with self.assertRaises(ValueError):
            receive_batch(Manual(), "dev-a", [])
        with self.assertRaises(ValueError):
            receive_batch(Missing(), "dev-a", [])
        with self.assertRaises(ValueError):
            receive_batch(_AutocommitStub(), "dev-a", [], allow_free_pack=123)

    def test_batch_shape_bounds_and_device_id(self):
        stub = _AutocommitStub()
        self.assertEqual(receive_batch(stub, "dev-a", []), [])
        self.assertEqual(receive_batch(stub, "dev-a", ()), [])

        too_many = [{} for _ in range(MAX_BATCH_SIZE + 1)]
        with self.assertRaises(ValueError):
            receive_batch(stub, "dev-a", too_many)
        for bad_batch in ({}, "events", None, 42):
            with self.assertRaises(ValueError):
                receive_batch(stub, "dev-a", bad_batch)
        for bad_device in ("", "x" * 129, "bad id", "bad\nid", 123, None):
            with self.assertRaises(ValueError):
                receive_batch(stub, bad_device, [])

        exactly_max = receive_batch(stub, "dev-a", [{} for _ in range(MAX_BATCH_SIZE)])
        self.assertEqual(len(exactly_max), MAX_BATCH_SIZE)
        self.assertTrue(all(row["status"] == "invalid" for row in exactly_max))

    def test_invalid_envelopes_are_per_event_invalid(self):
        stub = _AutocommitStub()
        base = make_event()

        invalid_events = [
            "not-a-dict",
            None,
            [],
            {},
            mutate(base, extra="field"),
            {key: value for key, value in base.items() if key != "payload"},
            mutate(base, event_id=""),
            mutate(base, event_id=123),
            mutate(base, event_id="x" * 129),
            mutate(base, event_id="bad id"),
            mutate(base, event_id="bad\x00id"),
            mutate(base, session_id=""),
            mutate(base, session_id="x" * 129),
            mutate(base, profile_id="x" * 129),
            mutate(base, seq=True),
            mutate(base, seq=0),
            mutate(base, seq=-1),
            mutate(base, seq=1.0),
            mutate(base, seq=MAX_SEQ + 1),
            mutate(base, seq="1"),
            mutate(base, kind="paused"),
            mutate(base, kind=None),
            mutate(base, occurred_at="2025-01-01T00:00:00"),
            mutate(base, occurred_at="not-a-timestamp"),
            mutate(base, occurred_at="2025-01-01"),
            mutate(base, occurred_at=1735689600),
            mutate(base, occurred_at="2025-01-01T00:00:00Z "),
            mutate(base, occurred_at="2025-01-01T00:00:00Z" + "0" * 80),
            mutate(base, payload=[]),
            mutate(base, payload="payload"),
            mutate(base, kind="started", seq=2),
            mutate(base, payload={}),
            mutate(base, payload={"pack_id": "pack-1", "extra": 1}),
            mutate(base, payload={"pack_id": ""}),
            mutate(base, payload={"pack_id": 123}),
            mutate(base, payload={"pack_id": "pack-1", "assignment_id": None}),
            mutate(base, payload={"pack_id": "pack-1", "assignment_id": ""}),
            mutate(base, payload={"pack_id": "pack-1", "assignment_id": 5}),
            make_event(
                "progress",
                payload={"segment_id": "seg-1", "offset_ms": 0},
            ),
            make_event(
                "progress",
                payload={
                    "segment_id": "seg-1",
                    "offset_ms": 0,
                    "effective_ms": 0,
                    "extra": 1,
                },
            ),
            make_event(
                "progress",
                payload={"segment_id": "", "offset_ms": 0, "effective_ms": 0},
            ),
            make_event(
                "progress",
                payload={"segment_id": 1, "offset_ms": 0, "effective_ms": 0},
            ),
            make_event(
                "progress",
                payload={"segment_id": "seg-1", "offset_ms": -1, "effective_ms": 0},
            ),
            make_event(
                "progress",
                payload={"segment_id": "seg-1", "offset_ms": True, "effective_ms": 0},
            ),
            make_event(
                "progress",
                payload={"segment_id": "seg-1", "offset_ms": 1.5, "effective_ms": 0},
            ),
            make_event(
                "progress",
                payload={"segment_id": "seg-1", "offset_ms": "0", "effective_ms": 0},
            ),
            make_event(
                "progress",
                payload={
                    "segment_id": "seg-1",
                    "offset_ms": MAX_MS + 1,
                    "effective_ms": 0,
                },
            ),
            make_event(
                "progress",
                payload={"segment_id": "seg-1", "offset_ms": 0, "effective_ms": -1},
            ),
            make_event(
                "progress",
                seq=1,
                payload={"segment_id": "seg-1", "offset_ms": 0, "effective_ms": 0},
            ),
            make_event("ended", seq=1),
            make_event(
                "ended",
                payload={"segment_id": "seg-1", "offset_ms": 0, "effective_ms": -5},
            ),
            make_event("question", seq=1, payload={}),
            make_event("question", payload={"text": "secret"}),
            make_event("question", payload={"x": 1}),
            mutate(make_event("question"), payload=None),
        ]

        results = receive_batch(stub, "dev-a", invalid_events)
        self.assertEqual(len(results), len(invalid_events))
        for index, result in enumerate(results):
            self.assertEqual(
                result["status"],
                "invalid",
                msg="event at index %d should be invalid" % index,
            )

        bad_ts = receive_batch(
            stub, "dev-a", [mutate(base, occurred_at="not-a-timestamp")]
        )
        self.assertEqual(
            bad_ts, [{"event_id": "ev-1", "status": "invalid"}]
        )

    def test_valid_envelopes_normalize_without_database(self):
        started = _validate_event(
            make_event(
                occurred_at="2025-01-01T01:30:00+01:30",
                payload={"assignment_id": "assign-1", "pack_id": "pack-1"},
            )
        )
        self.assertIsNotNone(started)
        self.assertEqual(
            started["occurred_at"],
            datetime(2025, 1, 1, 0, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(
            started["payload"],
            {"pack_id": "pack-1", "assignment_id": "assign-1"},
        )

        free_started = _validate_event(
            make_event(payload={"pack_id": "pack-1"})
        )
        self.assertIsNotNone(free_started)
        self.assertEqual(free_started["payload"], {"pack_id": "pack-1"})

        progress = _validate_event(
            make_event(
                "progress",
                occurred_at="2025-01-01T00:00:00Z",
                payload={"segment_id": "seg-1", "offset_ms": 0, "effective_ms": 0},
            )
        )
        self.assertIsNotNone(progress)
        self.assertEqual(progress["payload"]["offset_ms"], 0)

        question = _validate_event(make_event("question"))
        self.assertIsNotNone(question)
        self.assertEqual(question["payload"], {})


TRUNCATE_TABLES = (
    "accounts, families, family_members, children, child_access, devices, "
    "pairing_challenges, device_bindings, device_profiles, schools, "
    "classrooms, teaching, family_invitations, invitation_children, "
    "class_invites, enrollments, class_grants, story_packs, tasks, "
    "task_revisions, assignments, deliveries, reading_sessions, "
    "reading_events, sync_heads, changes, notification_outbox"
)


@unittest.skipUnless(
    DATABASE_URL and psycopg is not None,
    "BESIDE_TEST_DATABASE_URL not set (or psycopg unavailable)",
)
class ReadingEventsIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema = "beside_sync02_" + uuid.uuid4().hex[:16]
        baseline_sql = BASELINE_PATH.read_text(encoding="utf-8")
        with psycopg.connect(DATABASE_URL, autocommit=True) as conn:
            conn.execute(
                psycopg_sql.SQL("CREATE SCHEMA {}").format(
                    psycopg_sql.Identifier(cls.schema)
                )
            )
            conn.execute(
                psycopg_sql.SQL("SET search_path TO {}").format(
                    psycopg_sql.Identifier(cls.schema)
                )
            )
            conn.execute(baseline_sql)

    @classmethod
    def tearDownClass(cls):
        with psycopg.connect(DATABASE_URL, autocommit=True) as conn:
            conn.execute(
                psycopg_sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(
                    psycopg_sql.Identifier(cls.schema)
                )
            )

    def setUp(self):
        self.conn = psycopg.connect(DATABASE_URL, autocommit=True)
        self.conn.execute(
            psycopg_sql.SQL("SET search_path TO {}").format(
                psycopg_sql.Identifier(self.schema)
            )
        )
        self.conn.execute("TRUNCATE TABLE " + TRUNCATE_TABLES + " CASCADE")

    def tearDown(self):
        self.conn.close()

    def _seed_basic(self):
        with self.conn.transaction():
            self.conn.execute(
                "INSERT INTO accounts (id, auth_subject) VALUES (%s, %s)",
                ("acct-1", "auth-1"),
            )
            self.conn.execute(
                "INSERT INTO families (id, label) VALUES (%s, %s)",
                ("fam-1", "Family"),
            )
            self.conn.execute(
                "INSERT INTO children (id, family_id, nickname) VALUES (%s, %s, %s)",
                ("child-1", "fam-1", "Kid"),
            )
            self.conn.execute(
                """
                INSERT INTO devices (id, bootstrap_ref, state)
                VALUES (%s, %s, 'ready')
                """,
                ("dev-a", "bootstrap-dev-a"),
            )
            self.conn.execute(
                """
                INSERT INTO device_bindings (id, device_id, family_id)
                VALUES (%s, %s, %s)
                """,
                ("bind-a", "dev-a", "fam-1"),
            )
            self.conn.execute(
                """
                INSERT INTO device_profiles
                    (id, binding_id, child_id, family_id)
                VALUES (%s, %s, %s, %s)
                """,
                ("prof-a", "bind-a", "child-1", "fam-1"),
            )
            self.conn.execute(
                """
                INSERT INTO story_packs
                    (id, book_id, edition_id, revision, manifest_key)
                VALUES (%s, %s, %s, %s, %s)
                """,
                ("pack-1", "book-1", "edition-1", 1, "manifest-pack-1"),
            )
            self.conn.execute(
                "INSERT INTO classrooms (id, name) VALUES (%s, %s)",
                ("class-1", "Class"),
            )
            self.conn.execute(
                """
                INSERT INTO teaching (id, account_id, class_id, role)
                VALUES (%s, %s, %s, %s)
                """,
                ("teach-1", "acct-1", "class-1", "lead"),
            )
            self.conn.execute(
                "INSERT INTO tasks (id, class_id) VALUES (%s, %s)",
                ("task-1", "class-1"),
            )
            self.conn.execute(
                """
                INSERT INTO task_revisions
                    (task_id, revision, class_id, author_teaching_id,
                     pack_id, rules)
                VALUES (%s, %s, %s, %s, %s, '{}'::jsonb)
                """,
                ("task-1", 1, "class-1", "teach-1", "pack-1"),
            )
            self.conn.execute(
                """
                INSERT INTO enrollments (id, child_id, class_id, status)
                VALUES (%s, %s, %s, 'active')
                """,
                ("enroll-1", "child-1", "class-1"),
            )
            self.conn.execute(
                """
                INSERT INTO class_grants
                    (id, enrollment_id, child_id, class_id, purpose, given_by)
                VALUES (%s, %s, %s, %s, 'task_feedback', %s)
                """,
                ("grant-1", "enroll-1", "child-1", "class-1", "acct-1"),
            )
            self.conn.execute(
                """
                INSERT INTO assignments
                    (id, task_id, revision, pack_id, class_id, child_id,
                     enrollment_id, feedback_grant_id)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    "assign-1",
                    "task-1",
                    1,
                    "pack-1",
                    "class-1",
                    "child-1",
                    "enroll-1",
                    "grant-1",
                ),
            )

    def _add_device_profile(
        self, device_id, binding_id, profile_id, child_id="child-1"
    ):
        with self.conn.transaction():
            self.conn.execute(
                """
                INSERT INTO devices (id, bootstrap_ref, state)
                VALUES (%s, %s, 'ready')
                """,
                (device_id, "bootstrap-" + device_id),
            )
            self.conn.execute(
                """
                INSERT INTO device_bindings (id, device_id, family_id)
                VALUES (%s, %s, %s)
                """,
                (binding_id, device_id, "fam-1"),
            )
            self.conn.execute(
                """
                INSERT INTO device_profiles
                    (id, binding_id, child_id, family_id)
                VALUES (%s, %s, %s, %s)
                """,
                (profile_id, binding_id, child_id, "fam-1"),
            )

    def _add_pack(self, pack_id):
        with self.conn.transaction():
            self.conn.execute(
                """
                INSERT INTO story_packs
                    (id, book_id, edition_id, revision, manifest_key)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (
                    pack_id,
                    "book-" + pack_id,
                    "edition-1",
                    1,
                    "manifest-" + pack_id,
                ),
            )

    def _receive(self, device_id, events, **kwargs):
        return receive_batch(self.conn, device_id, events, **kwargs)

    def test_started_duplicate_and_all_kinds(self):
        self._seed_basic()
        started = make_event()
        self.assertEqual(
            self._receive("dev-a", [started]),
            [{"event_id": "ev-1", "status": "accepted"}],
        )
        self.assertEqual(
            self._receive("dev-a", [started]),
            [{"event_id": "ev-1", "status": "duplicate"}],
        )

        session = self.conn.execute(
            """
            SELECT profile_id, child_id, pack_id, assignment_id,
                   started_at, ended_at
              FROM reading_sessions
             WHERE id = %s
            """,
            ("sess-1",),
        ).fetchone()
        self.assertIsNotNone(session)
        self.assertEqual(session[0], "prof-a")
        self.assertEqual(session[1], "child-1")
        self.assertEqual(session[2], "pack-1")
        self.assertEqual(session[3], "assign-1")
        self.assertEqual(session[4], datetime(2025, 1, 1, tzinfo=timezone.utc))
        self.assertIsNone(session[5])

        progress = make_event("progress", event_id="ev-2", seq=2)
        self.assertEqual(
            self._receive("dev-a", [progress])[0]["status"], "accepted"
        )
        self.assertEqual(
            self._receive("dev-a", [progress])[0]["status"], "duplicate"
        )
        ended = make_event("ended", event_id="ev-3", seq=3)
        self.assertEqual(
            self._receive("dev-a", [ended])[0]["status"], "accepted"
        )
        question = make_event("question", event_id="ev-4", seq=4)
        self.assertEqual(
            self._receive("dev-a", [question])[0]["status"], "accepted"
        )

        ended_at = self.conn.execute(
            "SELECT ended_at FROM reading_sessions WHERE id = %s",
            ("sess-1",),
        ).fetchone()[0]
        self.assertIsNone(ended_at)
        count = self.conn.execute(
            "SELECT count(*) FROM reading_events"
        ).fetchone()[0]
        self.assertEqual(count, 4)

    def test_missing_start_is_retryable(self):
        self._seed_basic()
        progress = make_event(
            "progress", event_id="ev-p", session_id="sess-missing", seq=2
        )
        question = make_event(
            "question", event_id="ev-q", session_id="sess-missing", seq=3
        )
        self.assertEqual(
            self._receive("dev-a", [progress])[0]["status"], "retry"
        )
        self.assertEqual(
            self._receive("dev-a", [question])[0]["status"], "retry"
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM reading_sessions"
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM reading_events"
            ).fetchone()[0],
            0,
        )

    def test_duplicate_canonical_fields_and_conflicts(self):
        self._seed_basic()
        started = make_event(
            occurred_at="2025-01-01T01:00:00+01:00",
            payload={"assignment_id": "assign-1", "pack_id": "pack-1"},
        )
        self.assertEqual(
            self._receive("dev-a", [started])[0]["status"], "accepted"
        )
        equivalent_retry = make_event(
            occurred_at="2025-01-01T00:00:00Z",
            payload={"pack_id": "pack-1", "assignment_id": "assign-1"},
        )
        self.assertEqual(
            self._receive("dev-a", [equivalent_retry])[0]["status"],
            "duplicate",
        )

        progress = make_event("progress", event_id="ev-p", seq=2)
        self.assertEqual(
            self._receive("dev-a", [progress])[0]["status"], "accepted"
        )
        self.assertEqual(
            self._receive("dev-a", [progress])[0]["status"], "duplicate"
        )

        changed_payload = mutate(
            progress,
            payload={
                "segment_id": "seg-1",
                "offset_ms": 1001,
                "effective_ms": 500,
            },
        )
        self.assertEqual(
            self._receive("dev-a", [changed_payload])[0]["status"], "conflict"
        )

        same_seq_new_event = mutate(progress, event_id="ev-p2")
        self.assertEqual(
            self._receive("dev-a", [same_seq_new_event])[0]["status"],
            "conflict",
        )

        different_start = make_event(
            event_id="ev-s2", occurred_at="2025-01-01T00:00:01Z"
        )
        self.assertEqual(
            self._receive("dev-a", [different_start])[0]["status"], "conflict"
        )
        same_start_new_event = make_event(event_id="ev-s3")
        self.assertEqual(
            self._receive("dev-a", [same_start_new_event])[0]["status"],
            "conflict",
        )

        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM reading_sessions"
            ).fetchone()[0],
            1,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM reading_events"
            ).fetchone()[0],
            2,
        )

    def test_cross_device_is_forbidden(self):
        self._seed_basic()
        self._add_device_profile("dev-b", "bind-b", "prof-b")
        started = make_event()
        self.assertEqual(
            self._receive("dev-a", [started])[0]["status"], "accepted"
        )

        foreign_profile = make_event(
            "progress",
            event_id="ev-p1",
            session_id="sess-1",
            profile_id="prof-a",
            seq=2,
        )
        self.assertEqual(
            self._receive("dev-b", [foreign_profile])[0]["status"], "forbidden"
        )

        own_profile_foreign_session = make_event(
            "progress",
            event_id="ev-p2",
            session_id="sess-1",
            profile_id="prof-b",
            seq=2,
        )
        self.assertEqual(
            self._receive("dev-b", [own_profile_foreign_session])[0]["status"],
            "forbidden",
        )

        wrong_profile_for_device = make_event(
            "progress",
            event_id="ev-p3",
            session_id="sess-1",
            profile_id="prof-b",
            seq=2,
        )
        self.assertEqual(
            self._receive("dev-a", [wrong_profile_for_device])[0]["status"],
            "forbidden",
        )

        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM reading_sessions"
            ).fetchone()[0],
            1,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM reading_events"
            ).fetchone()[0],
            1,
        )

    def test_revoked_profile_binding_and_device_are_forbidden(self):
        self._seed_basic()

        self.conn.execute(
            "UPDATE device_profiles SET ended_at = now() WHERE id = %s",
            ("prof-a",),
        )
        self.assertEqual(
            self._receive(
                "dev-a",
                [make_event(event_id="ev-1", session_id="sess-1")],
            )[0]["status"],
            "forbidden",
        )
        self.conn.execute(
            "UPDATE device_profiles SET ended_at = NULL WHERE id = %s",
            ("prof-a",),
        )

        self.conn.execute(
            "UPDATE device_bindings SET ended_at = now() WHERE id = %s",
            ("bind-a",),
        )
        self.assertEqual(
            self._receive(
                "dev-a",
                [make_event(event_id="ev-2", session_id="sess-2")],
            )[0]["status"],
            "forbidden",
        )
        self.conn.execute(
            "UPDATE device_bindings SET ended_at = NULL WHERE id = %s",
            ("bind-a",),
        )

        self.conn.execute(
            "UPDATE devices SET state = 'lost' WHERE id = %s",
            ("dev-a",),
        )
        self.assertEqual(
            self._receive(
                "dev-a",
                [make_event(event_id="ev-3", session_id="sess-3")],
            )[0]["status"],
            "forbidden",
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM reading_sessions"
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM reading_events"
            ).fetchone()[0],
            0,
        )

    def test_assignment_grants_and_free_pack_authorization(self):
        self._seed_basic()
        self._add_pack("pack-free")

        def started(event_id, session_id, payload):
            return make_event(
                "started",
                event_id=event_id,
                session_id=session_id,
                payload=payload,
            )

        free_only = started(
            "ev-f1", "sess-f1", {"pack_id": "pack-free"}
        )
        self.assertEqual(
            self._receive("dev-a", [free_only])[0]["status"], "forbidden"
        )
        self.assertEqual(
            self._receive(
                "dev-a", [free_only], allow_free_pack=lambda *args: False
            )[0]["status"],
            "forbidden",
        )

        calls = []

        def allow(conn_arg, device_id, profile_id, pack_id):
            calls.append((conn_arg, device_id, profile_id, pack_id))
            return True

        self.assertEqual(
            self._receive("dev-a", [free_only], allow_free_pack=allow)[0][
                "status"
            ],
            "accepted",
        )
        self.assertEqual(
            calls, [(self.conn, "dev-a", "prof-a", "pack-free")]
        )
        free_session = self.conn.execute(
            "SELECT pack_id, assignment_id FROM reading_sessions WHERE id=%s",
            ("sess-f1",),
        ).fetchone()
        self.assertEqual(free_session, ("pack-free", None))

        bad_assignment = started(
            "ev-bad",
            "sess-bad",
            {"pack_id": "pack-1", "assignment_id": "assign-missing"},
        )
        self.assertEqual(
            self._receive(
                "dev-a", [bad_assignment], allow_free_pack=allow
            )[0]["status"],
            "forbidden",
        )
        self.assertEqual(
            calls, [(self.conn, "dev-a", "prof-a", "pack-free")]
        )

        attempts = iter(range(100, 200))

        def attempt():
            number = next(attempts)
            return started(
                "ev-a%d" % number,
                "sess-a%d" % number,
                {"pack_id": "pack-1", "assignment_id": "assign-1"},
            )

        self.conn.execute(
            "UPDATE class_grants SET revoked_at = now() WHERE id = %s",
            ("grant-1",),
        )
        self.assertEqual(
            self._receive("dev-a", [attempt()])[0]["status"], "forbidden"
        )
        self.conn.execute(
            "UPDATE class_grants SET revoked_at = NULL WHERE id = %s",
            ("grant-1",),
        )

        self.conn.execute(
            "UPDATE enrollments SET status = 'ended' WHERE id = %s",
            ("enroll-1",),
        )
        self.assertEqual(
            self._receive("dev-a", [attempt()])[0]["status"], "forbidden"
        )
        self.conn.execute(
            "UPDATE enrollments SET status = 'active' WHERE id = %s",
            ("enroll-1",),
        )

        self.conn.execute(
            "UPDATE tasks SET cancelled_at = now() WHERE id = %s",
            ("task-1",),
        )
        self.assertEqual(
            self._receive("dev-a", [attempt()])[0]["status"], "forbidden"
        )
        self.conn.execute(
            "UPDATE tasks SET cancelled_at = NULL WHERE id = %s",
            ("task-1",),
        )

        self.conn.execute(
            "UPDATE assignments SET status = 'cancelled' WHERE id = %s",
            ("assign-1",),
        )
        self.assertEqual(
            self._receive("dev-a", [attempt()])[0]["status"], "forbidden"
        )
        self.conn.execute(
            "UPDATE assignments SET status = 'completed' WHERE id = %s",
            ("assign-1",),
        )
        self.assertEqual(
            self._receive("dev-a", [attempt()])[0]["status"], "forbidden"
        )
        self.conn.execute(
            "UPDATE assignments SET status = 'pending' WHERE id = %s",
            ("assign-1",),
        )

        self.conn.execute(
            """
            UPDATE class_grants
               SET granted_at = now() - interval '2 hours',
                   expires_at = now() - interval '1 hour'
             WHERE id = %s
            """,
            ("grant-1",),
        )
        self.assertEqual(
            self._receive("dev-a", [attempt()])[0]["status"], "forbidden"
        )
        self.conn.execute(
            """
            UPDATE class_grants
               SET granted_at = now(),
                   expires_at = NULL
             WHERE id = %s
            """,
            ("grant-1",),
        )

        self.assertEqual(
            self._receive("dev-a", [attempt()])[0]["status"], "accepted"
        )

    def test_free_start_requires_permission_even_with_valid_assignment(self):
        self._seed_basic()
        free_start = make_event(
            "started",
            event_id="ev-free-denied",
            session_id="sess-free-denied",
            payload={"pack_id": "pack-1"},
        )
        self.assertEqual(
            self._receive("dev-a", [free_start])[0]["status"], "forbidden"
        )

        calls = []

        def deny(*args):
            calls.append(args)
            return False

        self.assertEqual(
            self._receive(
                "dev-a", [free_start], allow_free_pack=deny
            )[0]["status"],
            "forbidden",
        )
        self.assertEqual(calls, [(self.conn, "dev-a", "prof-a", "pack-1")])
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM reading_sessions"
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM reading_events"
            ).fetchone()[0],
            0,
        )

    def test_permitted_free_start_with_valid_assignment_stores_null_assignment(
        self,
    ):
        self._seed_basic()
        free_start = make_event(
            "started",
            event_id="ev-free-ok",
            session_id="sess-free-ok",
            payload={"pack_id": "pack-1"},
        )
        calls = []

        def allow(*args):
            calls.append(args)
            return True

        self.assertEqual(
            self._receive(
                "dev-a", [free_start], allow_free_pack=allow
            )[0]["status"],
            "accepted",
        )
        self.assertEqual(calls, [(self.conn, "dev-a", "prof-a", "pack-1")])
        session = self.conn.execute(
            """
            SELECT pack_id, assignment_id
              FROM reading_sessions
             WHERE id = %s
            """,
            ("sess-free-ok",),
        ).fetchone()
        self.assertEqual(session, ("pack-1", None))

    def test_concurrent_duplicate_start_with_independent_connections(self):
        self._seed_basic()
        started = make_event(
            event_id="ev-concurrent",
            session_id="sess-concurrent",
        )
        barrier = threading.Barrier(2)
        results = [None, None]
        errors = []

        def worker(index):
            conn = psycopg.connect(DATABASE_URL, autocommit=True)
            try:
                conn.execute(
                    psycopg_sql.SQL("SET search_path TO {}").format(
                        psycopg_sql.Identifier(self.schema)
                    )
                )
                barrier.wait(timeout=10)
                results[index] = receive_batch(conn, "dev-a", [started])
            except BaseException as exc:
                errors.append(exc)
            finally:
                conn.close()

        threads = [
            threading.Thread(target=worker, args=(index,))
            for index in range(2)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(errors, [])
        statuses = sorted(result[0]["status"] for result in results)
        self.assertEqual(statuses, ["accepted", "duplicate"])
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM reading_sessions"
            ).fetchone()[0],
            1,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM reading_events"
            ).fetchone()[0],
            1,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT assignment_id FROM reading_sessions WHERE id = %s",
                ("sess-concurrent",),
            ).fetchone(),
            ("assign-1",),
        )

    def test_conflict_rolls_back_new_session_and_batch_is_per_event(self):
        self._seed_basic()
        first = make_event(
            event_id="ev-shared", session_id="sess-old"
        )
        self.assertEqual(
            self._receive("dev-a", [first])[0]["status"], "accepted"
        )

        conflicting = make_event(
            event_id="ev-shared", session_id="sess-new"
        )
        self.assertEqual(
            self._receive("dev-a", [conflicting])[0]["status"], "conflict"
        )
        sessions = self.conn.execute(
            "SELECT id FROM reading_sessions ORDER BY id"
        ).fetchall()
        self.assertEqual([row[0] for row in sessions], ["sess-old"])
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM reading_events"
            ).fetchone()[0],
            1,
        )

        batch = [
            make_event(event_id="ev-b1", session_id="sess-b1"),
            {"not": "an event"},
            make_event(event_id="ev-b1", session_id="sess-b2"),
            make_event(
                "progress",
                event_id="ev-bp",
                session_id="sess-b1",
                seq=2,
            ),
        ]
        results = self._receive("dev-a", batch)
        self.assertEqual(
            [row["status"] for row in results],
            ["accepted", "invalid", "conflict", "accepted"],
        )
        sessions = self.conn.execute(
            "SELECT id FROM reading_sessions ORDER BY id"
        ).fetchall()
        self.assertEqual(
            [row[0] for row in sessions], ["sess-b1", "sess-old"]
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM reading_events"
            ).fetchone()[0],
            3,
        )


if __name__ == "__main__":
    unittest.main()
