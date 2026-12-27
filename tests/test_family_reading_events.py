"""SR-01 family delivery reading-event authorization tests.

Standalone validation tests always run.  PostgreSQL integration tests are
skipped unless ``BESIDE_TEST_DATABASE_URL`` is set; they create an isolated
temporary schema migrated from 001 through 014, mirroring the existing family
plan and reading event fixtures.  All data is synthetic.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVER_DIR = ROOT / "software" / "server"
DB_DIR = SERVER_DIR / "db"
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

try:
    import psycopg
    from psycopg.rows import dict_row

    PSYCOPG_AVAILABLE = True
except ImportError:  # pragma: no cover - depends on test environment
    psycopg = None
    dict_row = None
    PSYCOPG_AVAILABLE = False

from app.reading import events  # noqa: E402
from app.reading.events import (  # noqa: E402
    _validate_event,
    receive_batch,
)

SERVER_AVAILABLE = False
if PSYCOPG_AVAILABLE:
    try:
        from app.plans import lifecycle, service

        SERVER_AVAILABLE = True
    except ImportError:  # pragma: no cover - depends on test environment
        lifecycle = None
        service = None

MIGRATIONS = (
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
    "012_question_requests.sql",
    "013_family_plans.sql",
    "014_family_plan_requests.sql",
)

T0 = "2026-02-01T10:00:00Z"
T1 = "2026-02-01T10:00:10Z"
T2 = "2026-02-01T10:00:20Z"
T3 = "2026-02-01T10:00:30Z"


def _database_url():
    value = os.environ.get("BESIDE_TEST_DATABASE_URL")
    if value is not None and value.strip():
        return value.strip()
    return None


def _now():
    return datetime.now(timezone.utc)


def _make_event(
    kind="started",
    *,
    event_id="ev-1",
    session_id="sess-1",
    profile_id="prof-a",
    seq=None,
    occurred_at=T0,
    payload=None,
):
    if seq is None:
        seq = 1 if kind == "started" else 2
    if payload is None:
        if kind == "started":
            payload = {"pack_id": "pack-1", "family_delivery_id": "delivery-1"}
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


class _AutocommitStub:
    autocommit = True


class FamilyStartedValidationTests(unittest.TestCase):
    def test_family_delivery_started_payload_is_accepted_and_normalized(self):
        event = _validate_event(
            _make_event(
                payload={
                    "family_delivery_id": "delivery-1",
                    "pack_id": "pack-1",
                }
            )
        )
        self.assertIsNotNone(event)
        self.assertEqual(
            event["payload"],
            {"pack_id": "pack-1", "family_delivery_id": "delivery-1"},
        )
        self.assertEqual(
            list(event["payload"].keys()),
            ["pack_id", "family_delivery_id"],
        )

    def test_legacy_assignment_and_free_payloads_are_unchanged(self):
        class_event = _validate_event(
            _make_event(
                payload={"pack_id": "pack-1", "assignment_id": "assign-1"}
            )
        )
        self.assertIsNotNone(class_event)
        self.assertEqual(
            class_event["payload"],
            {"pack_id": "pack-1", "assignment_id": "assign-1"},
        )
        free_event = _validate_event(
            _make_event(payload={"pack_id": "pack-1"})
        )
        self.assertIsNotNone(free_event)
        self.assertEqual(free_event["payload"], {"pack_id": "pack-1"})

    def test_simultaneous_assignment_and_family_delivery_is_invalid(self):
        raw = _make_event(
            payload={
                "pack_id": "pack-1",
                "assignment_id": "assign-1",
                "family_delivery_id": "delivery-1",
            }
        )
        self.assertIsNone(_validate_event(raw))
        result = receive_batch(_AutocommitStub(), "dev-a", [raw])
        self.assertEqual(result, [{"event_id": "ev-1", "status": "invalid"}])

    def test_invalid_family_delivery_ids_are_invalid(self):
        bad_values = (
            None,
            "",
            " ",
            "bad id",
            "bad\nid",
            "x" * 129,
            42,
            True,
            ["delivery-1"],
            {"id": "delivery-1"},
        )
        for bad in bad_values:
            with self.subTest(family_delivery_id=bad):
                raw = _make_event(
                    payload={"pack_id": "pack-1", "family_delivery_id": bad}
                )
                self.assertIsNone(_validate_event(raw))
                self.assertEqual(
                    receive_batch(_AutocommitStub(), "dev-a", [raw]),
                    [{"event_id": "ev-1", "status": "invalid"}],
                )


@unittest.skipUnless(
    PSYCOPG_AVAILABLE and SERVER_AVAILABLE,
    "psycopg/server dependencies are not installed; skipping family reading "
    "event integration tests",
)
class FamilyReadingEventsIntegrationTests(unittest.TestCase):
    def setUp(self):
        url = _database_url()
        if url is None:
            self.skipTest("BESIDE_TEST_DATABASE_URL is required")
        schema = "sr01_" + uuid.uuid4().hex
        try:
            admin = psycopg.connect(url, autocommit=True)
        except Exception as exc:
            self.skipTest(f"PostgreSQL unavailable: {exc}")

        self.addCleanup(self._drop_schema, admin, schema)
        admin.execute(f'CREATE SCHEMA "{schema}"')
        admin.execute(f'SET search_path TO "{schema}", public')
        for migration in MIGRATIONS:
            admin.execute(
                (DB_DIR / migration).read_text(encoding="utf-8")
            )

        self.schema = schema
        self.url = url
        self.admin = admin
        self.conn = self._connect()
        self.addCleanup(self.conn.close)

    @staticmethod
    def _drop_schema(admin, schema):
        try:
            admin.execute("SET search_path TO public")
            admin.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        finally:
            admin.close()

    def _connect(self):
        conn = psycopg.connect(self.url, autocommit=True)
        conn.execute(f'SET search_path TO "{self.schema}", public')
        return conn

    def _query_one(self, sql, params=()):
        with self.conn.cursor(row_factory=dict_row) as cur:
            cur.execute(sql, params)
            return cur.fetchone()

    def _query_all(self, sql, params=()):
        with self.conn.cursor(row_factory=dict_row) as cur:
            cur.execute(sql, params)
            return cur.fetchall()

    def _scalar(self, sql, params=()):
        with self.conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchone()[0]

    def _create_account(self, *, disabled=False):
        account_id = str(uuid.uuid4())
        self.conn.execute(
            """
            INSERT INTO accounts (id, auth_subject, disabled_at)
            VALUES (%s, %s, %s)
            """,
            (
                account_id,
                f"user-{uuid.uuid4().hex}",
                _now() if disabled else None,
            ),
        )
        return account_id

    def _create_family(self, label="Reading Family"):
        family_id = str(uuid.uuid4())
        self.conn.execute(
            "INSERT INTO families (id, label) VALUES (%s, %s)",
            (family_id, label),
        )
        return family_id

    def _create_child(self, family_id, nickname="Kid"):
        child_id = str(uuid.uuid4())
        self.conn.execute(
            "INSERT INTO children (id, family_id, nickname) VALUES (%s, %s, %s)",
            (child_id, family_id, nickname),
        )
        return child_id

    def _add_guardian_account(self, family_id, child_id):
        account_id = self._create_account()
        member_id = str(uuid.uuid4())
        self.conn.execute(
            """
            INSERT INTO family_members
                (id, family_id, account_id, is_admin, ended_at)
            VALUES (%s, %s, %s, false, NULL)
            """,
            (member_id, family_id, account_id),
        )
        self.conn.execute(
            """
            INSERT INTO child_access
                (member_id, child_id, family_id, role)
            VALUES (%s, %s, %s, 'guardian')
            """,
            (member_id, child_id, family_id),
        )
        return account_id, member_id

    def _create_device_context(
        self,
        family_id,
        child_id,
        *,
        device_state="ready",
        binding_ended=False,
        profile_ended=False,
    ):
        device_id = str(uuid.uuid4())
        binding_id = str(uuid.uuid4())
        profile_id = str(uuid.uuid4())
        now = _now()
        self.conn.execute(
            "INSERT INTO devices (id, bootstrap_ref, state) VALUES (%s, %s, %s)",
            (device_id, f"boot-{uuid.uuid4().hex}", device_state),
        )
        self.conn.execute(
            """
            INSERT INTO device_bindings
                (id, device_id, family_id, bound_at, ended_at)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (
                binding_id,
                device_id,
                family_id,
                now,
                now if binding_ended else None,
            ),
        )
        self.conn.execute(
            """
            INSERT INTO device_profiles
                (id, binding_id, child_id, family_id, ended_at)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (
                profile_id,
                binding_id,
                child_id,
                family_id,
                now if profile_ended else None,
            ),
        )
        return {
            "device_id": device_id,
            "binding_id": binding_id,
            "profile_id": profile_id,
        }

    def _publish_pack(
        self,
        *,
        segment_ids=("seg-1", "seg-2"),
        visibility="public",
        family_id=None,
    ):
        manifest = {
            "manifestVersion": 1,
            "segments": [
                {"segmentId": segment_id, "page": index + 1}
                for index, segment_id in enumerate(segment_ids)
            ],
        }
        manifest_bytes = json.dumps(
            manifest,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
        digest = hashlib.sha256(manifest_bytes).hexdigest()
        pack_id = str(uuid.uuid4())
        self.conn.execute(
            """
            INSERT INTO story_packs
                (id, book_id, edition_id, revision, manifest_key)
            VALUES (%s, %s, %s, 1, %s)
            """,
            (
                pack_id,
                f"book-{uuid.uuid4().hex}",
                f"edition-{uuid.uuid4().hex}",
                digest,
            ),
        )
        self.conn.execute(
            """
            INSERT INTO story_pack_publications
                (pack_id, manifest_bytes, manifest_sha256, visibility,
                 family_id, review_reference, expires_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (
                pack_id,
                manifest_bytes,
                digest,
                visibility,
                family_id,
                "sr01-review",
                _now() + timedelta(days=3650),
            ),
        )
        return pack_id

    def _create_plan(
        self,
        account_id,
        child_id,
        pack_id,
        *,
        idempotency_key,
        segment_ids=("seg-1",),
    ):
        return service.create_family_plan(
            self.conn,
            account_id,
            idempotency_key,
            child_id,
            pack_id,
            segment_ids,
            date(2026, 2, 1),
            date(2026, 2, 28),
        )

    def _delivery_for(self, plan_id, profile_id, revision=1):
        row = self._query_one(
            """
            SELECT id, status
              FROM family_plan_deliveries
             WHERE family_plan_id = %s
               AND revision = %s
               AND profile_id = %s
            """,
            (plan_id, revision, profile_id),
        )
        self.assertIsNotNone(row)
        return row

    def _mark_ready(self, delivery_id):
        self.conn.execute(
            """
            UPDATE family_plan_deliveries
               SET status = 'ready'
             WHERE id = %s
            """,
            (delivery_id,),
        )

    def _create_assignment(self, account_id, child_id, pack_id):
        classroom_id = str(uuid.uuid4())
        teaching_id = str(uuid.uuid4())
        task_id = str(uuid.uuid4())
        enrollment_id = str(uuid.uuid4())
        grant_id = str(uuid.uuid4())
        assignment_id = str(uuid.uuid4())
        self.conn.execute(
            "INSERT INTO classrooms (id, name) VALUES (%s, %s)",
            (classroom_id, "Class"),
        )
        self.conn.execute(
            """
            INSERT INTO teaching (id, account_id, class_id, role)
            VALUES (%s, %s, %s, 'lead')
            """,
            (teaching_id, account_id, classroom_id),
        )
        self.conn.execute(
            "INSERT INTO tasks (id, class_id) VALUES (%s, %s)",
            (task_id, classroom_id),
        )
        self.conn.execute(
            """
            INSERT INTO task_revisions
                (task_id, revision, class_id, author_teaching_id,
                 pack_id, rules)
            VALUES (%s, 1, %s, %s, %s, '{}'::jsonb)
            """,
            (task_id, classroom_id, teaching_id, pack_id),
        )
        self.conn.execute(
            """
            INSERT INTO enrollments (id, child_id, class_id, status)
            VALUES (%s, %s, %s, 'active')
            """,
            (enrollment_id, child_id, classroom_id),
        )
        self.conn.execute(
            """
            INSERT INTO class_grants
                (id, enrollment_id, child_id, class_id, purpose, given_by)
            VALUES (%s, %s, %s, %s, 'task_feedback', %s)
            """,
            (grant_id, enrollment_id, child_id, classroom_id, account_id),
        )
        self.conn.execute(
            """
            INSERT INTO assignments
                (id, task_id, revision, pack_id, class_id, child_id,
                 enrollment_id, feedback_grant_id)
            VALUES (%s, %s, 1, %s, %s, %s, %s, %s)
            """,
            (
                assignment_id,
                task_id,
                pack_id,
                classroom_id,
                child_id,
                enrollment_id,
                grant_id,
            ),
        )
        return assignment_id

    def _receive(self, device_id, batch, **kwargs):
        return receive_batch(self.conn, device_id, batch, **kwargs)

    def _session(self, session_id):
        return self._query_one(
            """
            SELECT profile_id, child_id, pack_id, assignment_id,
                   family_plan_id, family_plan_revision, started_at, ended_at
              FROM reading_sessions
             WHERE id = %s
            """,
            (session_id,),
        )

    def _event_count(self, session_id=None):
        if session_id is None:
            return self._scalar("SELECT count(*) FROM reading_events")
        return self._scalar(
            "SELECT count(*) FROM reading_events WHERE session_id = %s",
            (session_id,),
        )

    def _seed_family_plan(self, *, ready=True, pack=None):
        family_id = self._create_family()
        child_id = self._create_child(family_id)
        account_id, _ = self._add_guardian_account(family_id, child_id)
        context = self._create_device_context(family_id, child_id)
        pack_id = pack if pack is not None else self._publish_pack()
        plan = self._create_plan(
            account_id,
            child_id,
            pack_id,
            idempotency_key=f"plan-{uuid.uuid4().hex}",
        )
        delivery = self._delivery_for(plan.family_plan_id, context["profile_id"])
        if ready:
            self._mark_ready(delivery["id"])
        return {
            "family_id": family_id,
            "child_id": child_id,
            "account_id": account_id,
            "pack_id": pack_id,
            "plan": plan,
            "delivery": delivery,
            **context,
        }

    def _started(self, seed, *, event_id="ev-1", session_id="sess-1",
                 delivery_id=None, pack_id=None, occurred_at=T0):
        return _make_event(
            "started",
            event_id=event_id,
            session_id=session_id,
            profile_id=seed["profile_id"],
            occurred_at=occurred_at,
            payload={
                "pack_id": pack_id or seed["pack_id"],
                "family_delivery_id": delivery_id or seed["delivery"]["id"],
            },
        )

    def _progress(self, seed, *, event_id="ev-2", session_id="sess-1",
                  seq=2, occurred_at=T1, effective_ms=500, offset_ms=1000):
        return _make_event(
            "progress",
            event_id=event_id,
            session_id=session_id,
            profile_id=seed["profile_id"],
            seq=seq,
            occurred_at=occurred_at,
            payload={
                "segment_id": "seg-1",
                "offset_ms": offset_ms,
                "effective_ms": effective_ms,
            },
        )

    def test_valid_family_start_and_subsequent_events_store_source_and_replay(
        self,
    ):
        seed = self._seed_family_plan()
        calls = []

        def allow(*args):
            calls.append(args)
            return True

        started = self._started(seed)
        result = self._receive(
            seed["device_id"], [started], allow_free_pack=allow
        )
        self.assertEqual(
            result, [{"event_id": "ev-1", "status": "accepted"}]
        )
        self.assertEqual(calls, [])

        session = self._session("sess-1")
        self.assertEqual(session["profile_id"], seed["profile_id"])
        self.assertEqual(session["child_id"], seed["child_id"])
        self.assertEqual(session["pack_id"], seed["pack_id"])
        self.assertIsNone(session["assignment_id"])
        self.assertEqual(
            session["family_plan_id"], seed["plan"].family_plan_id
        )
        self.assertEqual(session["family_plan_revision"], 1)
        self.assertIsNone(session["ended_at"])

        stored_payload = self._scalar(
            "SELECT payload FROM reading_events WHERE session_id = %s AND seq = 1",
            ("sess-1",),
        )
        self.assertEqual(
            stored_payload,
            {
                "pack_id": seed["pack_id"],
                "family_delivery_id": seed["delivery"]["id"],
            },
        )

        self.assertEqual(
            self._receive(
                seed["device_id"], [started], allow_free_pack=allow
            ),
            [{"event_id": "ev-1", "status": "duplicate"}],
        )
        canonical_retry = _make_event(
            "started",
            event_id="ev-1",
            session_id="sess-1",
            profile_id=seed["profile_id"],
            occurred_at="2026-02-01T12:00:00+02:00",
            payload={
                "family_delivery_id": seed["delivery"]["id"],
                "pack_id": seed["pack_id"],
            },
        )
        self.assertEqual(
            self._receive(
                seed["device_id"], [canonical_retry], allow_free_pack=allow
            ),
            [{"event_id": "ev-1", "status": "duplicate"}],
        )

        progress = self._progress(seed)
        question = _make_event(
            "question",
            event_id="ev-3",
            session_id="sess-1",
            profile_id=seed["profile_id"],
            seq=3,
            occurred_at=T2,
            payload={},
        )
        ended = _make_event(
            "ended",
            event_id="ev-4",
            session_id="sess-1",
            profile_id=seed["profile_id"],
            seq=4,
            occurred_at=T3,
            payload={
                "segment_id": "seg-1",
                "offset_ms": 1200,
                "effective_ms": 900,
            },
        )
        self.assertEqual(
            [
                row["status"]
                for row in self._receive(
                    seed["device_id"],
                    [progress, question, ended],
                    allow_free_pack=allow,
                )
            ],
            ["accepted", "accepted", "accepted"],
        )
        self.assertEqual(calls, [])
        self.assertEqual(
            self._receive(
                seed["device_id"], [progress], allow_free_pack=allow
            ),
            [{"event_id": "ev-2", "status": "duplicate"}],
        )
        summary = self._query_one(
            """
            SELECT last_contiguous_seq, effective_ms, question_count,
                   latest_segment_id, latest_offset_ms, ended, invalid_seq
              FROM reading_session_summaries
             WHERE session_id = %s
            """,
            ("sess-1",),
        )
        self.assertEqual(
            summary,
            {
                "last_contiguous_seq": 4,
                "effective_ms": 900,
                "question_count": 1,
                "latest_segment_id": "seg-1",
                "latest_offset_ms": 1200,
                "ended": True,
                "invalid_seq": None,
            },
        )
        self.assertEqual(self._event_count("sess-1"), 4)

    def test_cross_family_profile_pack_and_non_ready_delivery_are_rejected(
        self,
    ):
        seed = self._seed_family_plan()
        other_pack = self._publish_pack()

        # Wrong pack for the delivery.
        rejected = self._started(seed, session_id="sess-wrong-pack",
                                 pack_id=other_pack)
        self.assertEqual(
            self._receive(seed["device_id"], [rejected]),
            [{"event_id": "ev-1", "status": "forbidden"}],
        )

        # Unknown delivery id.
        missing = self._started(seed, session_id="sess-missing",
                                delivery_id=str(uuid.uuid4()))
        self.assertEqual(
            self._receive(seed["device_id"], [missing]),
            [{"event_id": "ev-1", "status": "forbidden"}],
        )

        # Cross-profile/child in the same family.
        sibling_child = self._create_child(seed["family_id"], "Sibling")
        sibling = self._create_device_context(
            seed["family_id"], sibling_child
        )
        sibling_start = self._started(seed, session_id="sess-sibling")
        sibling_start["profile_id"] = sibling["profile_id"]
        self.assertEqual(
            self._receive(sibling["device_id"], [sibling_start]),
            [{"event_id": "ev-1", "status": "forbidden"}],
        )

        # Cross-family context using the valid family delivery.
        other_family = self._create_family("Other Family")
        other_child = self._create_child(other_family, "Other Kid")
        self._add_guardian_account(other_family, other_child)
        foreign = self._create_device_context(other_family, other_child)
        foreign_start = self._started(seed, session_id="sess-foreign")
        foreign_start["profile_id"] = foreign["profile_id"]
        self.assertEqual(
            self._receive(foreign["device_id"], [foreign_start]),
            [{"event_id": "ev-1", "status": "forbidden"}],
        )

        # A queued (not ready) delivery is rejected.
        second_plan = self._create_plan(
            seed["account_id"],
            seed["child_id"],
            seed["pack_id"],
            idempotency_key=f"plan-{uuid.uuid4().hex}",
        )
        queued = self._delivery_for(
            second_plan.family_plan_id, seed["profile_id"]
        )
        self.assertEqual(queued["status"], "queued")
        queued_start = self._started(
            seed,
            session_id="sess-queued",
            delivery_id=queued["id"],
        )
        self.assertEqual(
            self._receive(seed["device_id"], [queued_start]),
            [{"event_id": "ev-1", "status": "forbidden"}],
        )

        # No rejected start created a session or event.
        self.assertEqual(
            self._scalar("SELECT count(*) FROM reading_sessions"), 0
        )
        self.assertEqual(
            self._scalar("SELECT count(*) FROM reading_events"), 0
        )

    def test_cancelled_plan_and_cancelled_delivery_reject_subsequent_events(
        self,
    ):
        # Cancelling the plan stops all subsequent events without free fallback.
        seed = self._seed_family_plan()
        self.assertEqual(
            self._receive(seed["device_id"], [self._started(seed)])[0][
                "status"
            ],
            "accepted",
        )
        result = lifecycle.cancel_family_plan(
            self.conn, seed["account_id"], seed["plan"].family_plan_id, 1
        )
        self.assertTrue(result.cancelled)
        calls = []

        def allow(*args):
            calls.append(args)
            return True

        progress = self._progress(seed)
        self.assertEqual(
            self._receive(
                seed["device_id"], [progress], allow_free_pack=allow
            ),
            [{"event_id": "ev-2", "status": "forbidden"}],
        )
        self.assertEqual(calls, [])
        self.assertEqual(self._event_count("sess-1"), 1)
        self.assertIsNone(self._session("sess-1")["ended_at"])

        # Replaying the started event after cancellation is rejected too.
        self.assertEqual(
            self._receive(seed["device_id"], [self._started(seed)])[0][
                "status"
            ],
            "forbidden",
        )

        # Cancelling only the delivery while its plan remains active rejects
        # subsequent events.
        second = self._seed_family_plan()
        self.assertEqual(
            self._receive(
                second["device_id"],
                [self._started(second, session_id="sess-2")],
            )[0]["status"],
            "accepted",
        )
        self.conn.execute(
            "UPDATE family_plan_deliveries SET status = 'cancelled' WHERE id = %s",
            (second["delivery"]["id"],),
        )
        self.assertEqual(
            self._receive(
                second["device_id"],
                [self._progress(second, session_id="sess-2")],
                allow_free_pack=allow,
            ),
            [{"event_id": "ev-2", "status": "forbidden"}],
        )
        self.assertEqual(self._event_count("sess-2"), 1)

    def test_revision_change_rejects_old_source_and_accepts_new_revision(self):
        seed = self._seed_family_plan()
        self.assertEqual(
            self._receive(seed["device_id"], [self._started(seed)])[0][
                "status"
            ],
            "accepted",
        )
        self.assertEqual(
            self._receive(seed["device_id"], [self._progress(seed)])[0][
                "status"
            ],
            "accepted",
        )

        updated = lifecycle.update_family_plan(
            self.conn,
            seed["account_id"],
            seed["plan"].family_plan_id,
            1,
            seed["pack_id"],
            ("seg-1",),
            date(2026, 3, 1),
            date(2026, 3, 31),
        )
        self.assertEqual(updated.revision, 2)
        self.assertIn(seed["delivery"]["id"], updated.cancelled_delivery_ids)

        # Old session and old delivery become stale after the revision change.
        stale_progress = self._progress(
            seed, event_id="ev-3", seq=3, occurred_at=T2
        )
        self.assertEqual(
            self._receive(seed["device_id"], [stale_progress]),
            [{"event_id": "ev-3", "status": "forbidden"}],
        )
        old_start = self._started(
            seed, event_id="ev-old", session_id="sess-old"
        )
        self.assertEqual(
            self._receive(seed["device_id"], [old_start]),
            [{"event_id": "ev-old", "status": "forbidden"}],
        )
        self.assertEqual(self._event_count("sess-1"), 2)
        self.assertIsNone(self._session("sess-old"))

        new_delivery = self._delivery_for(
            seed["plan"].family_plan_id, seed["profile_id"], revision=2
        )
        self._mark_ready(new_delivery["id"])
        new_start = self._started(
            seed,
            event_id="ev-new-1",
            session_id="sess-new",
            delivery_id=new_delivery["id"],
        )
        self.assertEqual(
            self._receive(seed["device_id"], [new_start]),
            [{"event_id": "ev-new-1", "status": "accepted"}],
        )
        new_session = self._session("sess-new")
        self.assertEqual(
            new_session["family_plan_id"], seed["plan"].family_plan_id
        )
        self.assertEqual(new_session["family_plan_revision"], 2)
        new_progress = self._progress(
            seed,
            event_id="ev-new-2",
            session_id="sess-new",
            seq=2,
            occurred_at=T2,
        )
        self.assertEqual(
            self._receive(seed["device_id"], [new_progress]),
            [{"event_id": "ev-new-2", "status": "accepted"}],
        )
        self.assertEqual(
            self._receive(seed["device_id"], [new_start]),
            [{"event_id": "ev-new-1", "status": "duplicate"}],
        )

    def test_revoked_device_context_and_credential_reject_subsequent_events(
        self,
    ):
        seed = self._seed_family_plan()
        self.assertEqual(
            self._receive(seed["device_id"], [self._started(seed)])[0][
                "status"
            ],
            "accepted",
        )
        progress = self._progress(seed)

        for mutate, restore, target_id in (
            (
                "UPDATE device_profiles SET ended_at = now() WHERE id = %s",
                "UPDATE device_profiles SET ended_at = NULL WHERE id = %s",
                seed["profile_id"],
            ),
            (
                "UPDATE device_bindings SET ended_at = now() WHERE id = %s",
                "UPDATE device_bindings SET ended_at = NULL WHERE id = %s",
                seed["binding_id"],
            ),
            (
                "UPDATE devices SET state = 'lost' WHERE id = %s",
                "UPDATE devices SET state = 'ready' WHERE id = %s",
                seed["device_id"],
            ),
        ):
            self.conn.execute(mutate, (target_id,))
            self.assertEqual(
                self._receive(seed["device_id"], [progress]),
                [{"event_id": "ev-2", "status": "forbidden"}],
            )
            self.assertEqual(self._event_count("sess-1"), 1)
            self.conn.execute(restore, (target_id,))

        credential_id = str(uuid.uuid4())
        self.conn.execute(
            """
            INSERT INTO device_credentials
                (id, device_id, binding_id, token_digest, expires_at)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (
                credential_id,
                seed["device_id"],
                seed["binding_id"],
                uuid.uuid4().hex,
                _now() + timedelta(days=365),
            ),
        )
        self.assertEqual(
            self._receive(
                seed["device_id"],
                [progress],
                credential_id=credential_id,
            ),
            [{"event_id": "ev-2", "status": "accepted"}],
        )
        self.conn.execute(
            "UPDATE device_credentials SET revoked_at = now() WHERE id = %s",
            (credential_id,),
        )
        next_progress = self._progress(
            seed, event_id="ev-3", seq=3, occurred_at=T2
        )
        self.assertEqual(
            self._receive(
                seed["device_id"],
                [next_progress],
                credential_id=credential_id,
            ),
            [{"event_id": "ev-3", "status": "forbidden"}],
        )
        self.assertEqual(self._event_count("sess-1"), 2)

    def test_conflicting_session_and_source_are_rejected_without_changes(
        self,
    ):
        seed = self._seed_family_plan()
        self.assertEqual(
            self._receive(seed["device_id"], [self._started(seed)])[0][
                "status"
            ],
            "accepted",
        )

        # A second family plan for the same child/pack/profile is a different
        # source and must conflict on the existing session id.
        second_plan = self._create_plan(
            seed["account_id"],
            seed["child_id"],
            seed["pack_id"],
            idempotency_key=f"plan-{uuid.uuid4().hex}",
        )
        other_delivery = self._delivery_for(
            second_plan.family_plan_id, seed["profile_id"]
        )
        self._mark_ready(other_delivery["id"])
        different_source = self._started(
            seed,
            event_id="ev-different-source",
            session_id="sess-1",
            delivery_id=other_delivery["id"],
        )
        self.assertEqual(
            self._receive(seed["device_id"], [different_source]),
            [{"event_id": "ev-different-source", "status": "conflict"}],
        )

        # A free start with the same session id conflicts with the family
        # source even when free permission would be granted.
        free_same_session = _make_event(
            "started",
            event_id="ev-free-conflict",
            session_id="sess-1",
            profile_id=seed["profile_id"],
            occurred_at=T0,
            payload={"pack_id": seed["pack_id"]},
        )
        self.assertEqual(
            self._receive(
                seed["device_id"],
                [free_same_session],
                allow_free_pack=lambda *args: True,
            ),
            [{"event_id": "ev-free-conflict", "status": "conflict"}],
        )

        # A class assignment start with the same session id also conflicts.
        assignment_id = self._create_assignment(
            seed["account_id"], seed["child_id"], seed["pack_id"]
        )
        class_same_session = _make_event(
            "started",
            event_id="ev-class-conflict",
            session_id="sess-1",
            profile_id=seed["profile_id"],
            occurred_at=T0,
            payload={
                "pack_id": seed["pack_id"],
                "assignment_id": assignment_id,
            },
        )
        self.assertEqual(
            self._receive(
                seed["device_id"],
                [class_same_session],
                allow_free_pack=lambda *args: True,
            ),
            [{"event_id": "ev-class-conflict", "status": "conflict"}],
        )

        # A different start timestamp for the same source identity conflicts.
        different_time = self._started(
            seed,
            event_id="ev-diff-time",
            session_id="sess-1",
            occurred_at=T1,
        )
        self.assertEqual(
            self._receive(seed["device_id"], [different_time]),
            [{"event_id": "ev-diff-time", "status": "conflict"}],
        )

        # Same session/seq but a different event id conflicts.
        different_event = self._started(
            seed, event_id="ev-diff-event", session_id="sess-1"
        )
        self.assertEqual(
            self._receive(seed["device_id"], [different_event]),
            [{"event_id": "ev-diff-event", "status": "conflict"}],
        )

        # A free session rejects a family start for the same session id.
        free_start = _make_event(
            "started",
            event_id="ev-free-1",
            session_id="sess-free",
            profile_id=seed["profile_id"],
            occurred_at=T0,
            payload={"pack_id": seed["pack_id"]},
        )
        self.assertEqual(
            self._receive(
                seed["device_id"],
                [free_start],
                allow_free_pack=lambda *args: True,
            ),
            [{"event_id": "ev-free-1", "status": "accepted"}],
        )
        family_on_free = self._started(
            seed, event_id="ev-family-free", session_id="sess-free"
        )
        self.assertEqual(
            self._receive(seed["device_id"], [family_on_free]),
            [{"event_id": "ev-family-free", "status": "conflict"}],
        )

        original = self._session("sess-1")
        self.assertEqual(
            original["family_plan_id"], seed["plan"].family_plan_id
        )
        self.assertEqual(original["family_plan_revision"], 1)
        self.assertIsNone(original["assignment_id"])
        self.assertEqual(self._event_count("sess-1"), 1)
        free_session = self._session("sess-free")
        self.assertIsNone(free_session["family_plan_id"])
        self.assertIsNone(free_session["family_plan_revision"])
        self.assertIsNone(free_session["assignment_id"])

    def test_legacy_class_and_free_sessions_remain_compatible(self):
        family_id = self._create_family()
        child_id = self._create_child(family_id)
        account_id, _ = self._add_guardian_account(family_id, child_id)
        context = self._create_device_context(family_id, child_id)
        pack_id = self._publish_pack()
        assignment_id = self._create_assignment(
            account_id, child_id, pack_id
        )

        class_start = _make_event(
            "started",
            event_id="ev-class-1",
            session_id="sess-class",
            profile_id=context["profile_id"],
            occurred_at=T0,
            payload={
                "pack_id": pack_id,
                "assignment_id": assignment_id,
            },
        )
        self.assertEqual(
            self._receive(context["device_id"], [class_start]),
            [{"event_id": "ev-class-1", "status": "accepted"}],
        )
        class_session = self._session("sess-class")
        self.assertEqual(class_session["assignment_id"], assignment_id)
        self.assertIsNone(class_session["family_plan_id"])
        self.assertIsNone(class_session["family_plan_revision"])
        class_progress = _make_event(
            "progress",
            event_id="ev-class-2",
            session_id="sess-class",
            profile_id=context["profile_id"],
            seq=2,
            occurred_at=T1,
            payload={
                "segment_id": "seg-1",
                "offset_ms": 10,
                "effective_ms": 10,
            },
        )
        self.assertEqual(
            self._receive(context["device_id"], [class_progress]),
            [{"event_id": "ev-class-2", "status": "accepted"}],
        )

        # A valid ready family delivery never silently authorizes a free start.
        plan = self._create_plan(
            account_id,
            child_id,
            pack_id,
            idempotency_key=f"plan-{uuid.uuid4().hex}",
        )
        delivery = self._delivery_for(plan.family_plan_id, context["profile_id"])
        self._mark_ready(delivery["id"])
        free_start = _make_event(
            "started",
            event_id="ev-free-1",
            session_id="sess-free",
            profile_id=context["profile_id"],
            occurred_at=T0,
            payload={"pack_id": pack_id},
        )
        self.assertEqual(
            self._receive(context["device_id"], [free_start]),
            [{"event_id": "ev-free-1", "status": "forbidden"}],
        )
        allowed = []
        self.assertEqual(
            self._receive(
                context["device_id"],
                [free_start],
                allow_free_pack=lambda *args: allowed.append(args) or True,
            ),
            [{"event_id": "ev-free-1", "status": "accepted"}],
        )
        self.assertEqual(len(allowed), 1)
        free_session = self._session("sess-free")
        self.assertIsNone(free_session["assignment_id"])
        self.assertIsNone(free_session["family_plan_id"])
        self.assertIsNone(free_session["family_plan_revision"])

        free_progress = _make_event(
            "progress",
            event_id="ev-free-2",
            session_id="sess-free",
            profile_id=context["profile_id"],
            seq=2,
            occurred_at=T1,
            payload={
                "segment_id": "seg-1",
                "offset_ms": 10,
                "effective_ms": 10,
            },
        )
        self.assertEqual(
            self._receive(
                context["device_id"],
                [free_progress],
                allow_free_pack=lambda *args: True,
            ),
            [{"event_id": "ev-free-2", "status": "accepted"}],
        )
        self.assertEqual(
            self._receive(
                context["device_id"],
                [free_progress],
                allow_free_pack=lambda *args: True,
            ),
            [{"event_id": "ev-free-2", "status": "duplicate"}],
        )
        free_progress_3 = _make_event(
            "progress",
            event_id="ev-free-3",
            session_id="sess-free",
            profile_id=context["profile_id"],
            seq=3,
            occurred_at=T2,
            payload={
                "segment_id": "seg-1",
                "offset_ms": 20,
                "effective_ms": 20,
            },
        )
        self.assertEqual(
            self._receive(
                context["device_id"],
                [free_progress_3],
                allow_free_pack=lambda *args: False,
            ),
            [{"event_id": "ev-free-3", "status": "forbidden"}],
        )

    def test_plan_cancel_and_family_start_serialize_without_deadlock(self):
        seed = self._seed_family_plan()
        connections = [self._connect(), self._connect()]
        for conn in connections:
            self.addCleanup(conn.close)
        barrier = threading.Barrier(2)

        def start_worker():
            barrier.wait(timeout=10)
            return receive_batch(
                connections[0], seed["device_id"], [self._started(seed)]
            )[0]["status"]

        def cancel_worker():
            barrier.wait(timeout=10)
            result = lifecycle.cancel_family_plan(
                connections[1],
                seed["account_id"],
                seed["plan"].family_plan_id,
                1,
            )
            return result.status

        with ThreadPoolExecutor(max_workers=2) as pool:
            start_future = pool.submit(start_worker)
            cancel_future = pool.submit(cancel_worker)
            start_status = start_future.result(timeout=30)
            cancel_status = cancel_future.result(timeout=30)

        self.assertIn(start_status, ("accepted", "forbidden"))
        self.assertEqual(cancel_status, "cancelled")
        session = self._session("sess-1")
        if start_status == "accepted":
            self.assertIsNotNone(session)
            self.assertEqual(
                session["family_plan_id"], seed["plan"].family_plan_id
            )
            self.assertEqual(self._event_count("sess-1"), 1)
        else:
            self.assertIsNone(session)
            self.assertEqual(self._event_count("sess-1"), 0)
        self.assertEqual(
            self._scalar(
                "SELECT status FROM family_plans WHERE id = %s",
                (seed["plan"].family_plan_id,),
            ),
            "cancelled",
        )

    def test_revision_update_and_family_start_serialize_without_deadlock(self):
        seed = self._seed_family_plan()
        connections = [self._connect(), self._connect()]
        for conn in connections:
            self.addCleanup(conn.close)
        barrier = threading.Barrier(2)

        def start_worker():
            barrier.wait(timeout=10)
            return receive_batch(
                connections[0], seed["device_id"], [self._started(seed)]
            )[0]["status"]

        def update_worker():
            barrier.wait(timeout=10)
            result = lifecycle.update_family_plan(
                connections[1],
                seed["account_id"],
                seed["plan"].family_plan_id,
                1,
                seed["pack_id"],
                ("seg-1",),
                date(2026, 4, 1),
                date(2026, 4, 30),
            )
            return result.revision

        with ThreadPoolExecutor(max_workers=2) as pool:
            start_future = pool.submit(start_worker)
            update_future = pool.submit(update_worker)
            start_status = start_future.result(timeout=30)
            revision = update_future.result(timeout=30)

        self.assertEqual(revision, 2)
        self.assertIn(start_status, ("accepted", "forbidden"))
        session = self._session("sess-1")
        if start_status == "accepted":
            self.assertIsNotNone(session)
            self.assertEqual(session["family_plan_revision"], 1)
            self.assertEqual(self._event_count("sess-1"), 1)
        else:
            self.assertIsNone(session)
            self.assertEqual(self._event_count("sess-1"), 0)

    def test_concurrent_duplicate_family_start_is_idempotent(self):
        seed = self._seed_family_plan()
        started = self._started(seed)
        connections = [self._connect(), self._connect()]
        for conn in connections:
            self.addCleanup(conn.close)
        barrier = threading.Barrier(2)
        results = [None, None]
        errors = []

        def worker(index):
            try:
                barrier.wait(timeout=10)
                results[index] = receive_batch(
                    connections[index], seed["device_id"], [started]
                )[0]["status"]
            except BaseException as exc:
                errors.append(exc)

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
        self.assertEqual(sorted(results), ["accepted", "duplicate"])
        self.assertEqual(
            self._scalar("SELECT count(*) FROM reading_sessions"), 1
        )
        self.assertEqual(
            self._scalar("SELECT count(*) FROM reading_events"), 1
        )
        session = self._session("sess-1")
        self.assertEqual(
            session["family_plan_id"], seed["plan"].family_plan_id
        )
        self.assertEqual(session["family_plan_revision"], 1)


if __name__ == "__main__":
    unittest.main()
