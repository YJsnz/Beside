"""FAM-02 family creation and guardian removal tests.

Integration tests run only when BESIDE_TEST_DATABASE_URL is set.  Each run uses
a fresh isolated PostgreSQL schema with migrations 001 through 007 applied.
Non-database validation tests run without a database.
"""

from __future__ import annotations

import os
import sys
import threading
import time
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SERVER_DIR = ROOT / "software" / "server"
DB_DIR = SERVER_DIR / "db"
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from app.auth import passwords  # noqa: E402

try:
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import make_conninfo

    PSYCOPG_AVAILABLE = True
except ImportError:  # pragma: no cover - depends on test environment
    psycopg = None
    sql = None
    make_conninfo = None
    PSYCOPG_AVAILABLE = False

try:
    from fastapi.testclient import TestClient

    FASTAPI_AVAILABLE = True
except ImportError:  # pragma: no cover - depends on test environment
    TestClient = None
    FASTAPI_AVAILABLE = False

if PSYCOPG_AVAILABLE and FASTAPI_AVAILABLE:
    try:
        from app import main as family_main  # noqa: E402
        from app.auth import sessions  # noqa: E402
        from app.families import routes as family_routes  # noqa: E402
        from app.families import service as family_service  # noqa: E402

        SERVER_AVAILABLE = True
    except ImportError:  # pragma: no cover - depends on test environment
        family_main = None
        sessions = None
        family_routes = None
        family_service = None
        SERVER_AVAILABLE = False
else:  # pragma: no cover - depends on test environment
    family_main = None
    sessions = None
    family_routes = None
    family_service = None
    SERVER_AVAILABLE = False

TEST_DATABASE_URL = os.environ.get("BESIDE_TEST_DATABASE_URL")
MIGRATIONS = (
    "001_core.sql",
    "002_reading_summary.sql",
    "003_device_credentials.sql",
    "004_device_pack_grants.sql",
    "005_reviewed_reader_knowledge.sql",
    "006_app_sessions.sql",
    "007_family_creation.sql",
)
ALL_TABLES = (
    "family_creation_requests",
    "auth_login_attempts",
    "app_sessions",
    "account_password_credentials",
    "reviewed_reader_knowledge_questions",
    "reviewed_reader_knowledge",
    "reviewed_reader_segments",
    "device_pack_grants",
    "device_credentials",
    "reading_session_summaries",
    "notification_outbox",
    "changes",
    "sync_heads",
    "reading_events",
    "reading_sessions",
    "deliveries",
    "assignments",
    "task_revisions",
    "tasks",
    "class_grants",
    "enrollments",
    "class_invites",
    "invitation_children",
    "family_invitations",
    "device_profiles",
    "device_bindings",
    "pairing_challenges",
    "devices",
    "child_access",
    "children",
    "family_members",
    "families",
    "accounts",
    "teaching",
    "classrooms",
    "schools",
    "story_packs",
)


class FakeConnection:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


@unittest.skipUnless(
    SERVER_AVAILABLE,
    "FastAPI/psycopg test dependencies are not installed; "
    "skipping route validation tests",
)
class FamilyRouteValidationTests(unittest.TestCase):
    def setUp(self):
        self._database_url_was_set = "DATABASE_URL" in os.environ
        self._original_database_url = os.environ.get("DATABASE_URL")
        os.environ.pop("DATABASE_URL", None)
        self.addCleanup(self._restore_database_url)
        self.client = TestClient(family_main.app)
        self.auth = {"Authorization": "Bearer " + "A" * 43}

    def _restore_database_url(self):
        if self._database_url_was_set:
            os.environ["DATABASE_URL"] = self._original_database_url  # type: ignore[assignment]
        else:
            os.environ.pop("DATABASE_URL", None)

    def test_missing_or_malformed_bearer_returns_401_without_database(self):
        bad_headers = (
            {},
            {"Authorization": ""},
            {"Authorization": "Bearer"},
            {"Authorization": "Bearer a b"},
            {"Authorization": "Basic dXNlcjpwYXNz"},
        )
        with mock.patch.object(
            family_routes.psycopg,
            "connect",
            side_effect=AssertionError("missing bearer must not touch db"),
        ):
            for headers in bad_headers:
                with self.subTest(headers=headers):
                    created = self.client.post(
                        "/v1/families",
                        json={
                            "family_label": "Family",
                            "child_nickname": "Kid",
                        },
                        headers={**headers, "Idempotency-Key": "key-1"},
                    )
                    removed = self.client.delete(
                        "/v1/families/fam/children/child/guardians/member",
                        headers=headers,
                    )
                    for response in (created, removed):
                        self.assertEqual(response.status_code, 401)
                        self.assertEqual(
                            response.headers.get("www-authenticate"), "Bearer"
                        )

    def test_malformed_payloads_and_keys_return_400_without_database(self):
        malformed_bodies = (
            b"",
            b"{",
            b"[]",
            b"null",
            b'{"family_label": "Family"}',
            b'{"child_nickname": "Kid"}',
            b'{"family_label": "Family", "child_nickname": "Kid", "extra": 1}',
            b'{"family_label": "Family", "family_label": "Other", '
            b'"child_nickname": "Kid"}',
            b'{"family_label": 1, "child_nickname": "Kid"}',
            b'{"family_label": "Family", "child_nickname": 1}',
            b'{"family_label": "Fam\\u0000ily", "child_nickname": "Kid"}',
            b'{"family_label": "Family", "child_nickname": "Ki\\nd"}',
            b'{"family_label": "   ", "child_nickname": "Kid"}',
            b'{"family_label": "Family", "child_nickname": ""}',
            b'{"family_label": "Family", "child_nickname": NaN}',
        )
        with mock.patch.object(
            family_routes.psycopg,
            "connect",
            side_effect=AssertionError("malformed body must not touch db"),
        ):
            for body in malformed_bodies:
                with self.subTest(body=body):
                    response = self.client.post(
                        "/v1/families",
                        content=body,
                        headers={
                            **self.auth,
                            "Content-Type": "application/json",
                            "Idempotency-Key": "key-1",
                        },
                    )
                    self.assertEqual(response.status_code, 400)

            overlong_label = (
                b'{"family_label":"'
                + ("x" * (family_service.MAX_FAMILY_LABEL_LENGTH + 1)).encode()
                + b'","child_nickname":"Kid"}'
            )
            overlong_nickname = (
                b'{"family_label":"Family","child_nickname":"'
                + ("x" * (family_service.MAX_CHILD_NICKNAME_LENGTH + 1)).encode()
                + b'"}'
            )
            for body in (overlong_label, overlong_nickname):
                response = self.client.post(
                    "/v1/families",
                    content=body,
                    headers={
                        **self.auth,
                        "Content-Type": "application/json",
                        "Idempotency-Key": "key-1",
                    },
                )
                self.assertEqual(response.status_code, 400)

            valid_body = b'{"family_label":"Family","child_nickname":"Kid"}'
            for key_headers in (
                {},
                {"Idempotency-Key": ""},
                {"Idempotency-Key": "  "},
                {"Idempotency-Key": "a" * 201},
            ):
                response = self.client.post(
                    "/v1/families",
                    content=valid_body,
                    headers={
                        **self.auth,
                        "Content-Type": "application/json",
                        **key_headers,
                    },
                )
                self.assertEqual(response.status_code, 400)

            oversized = (
                b'{"family_label":"'
                + b"x" * 20000
                + b'","child_nickname":"Kid"}'
            )
            response = self.client.post(
                "/v1/families",
                content=oversized,
                headers={
                    **self.auth,
                    "Content-Type": "application/json",
                    "Idempotency-Key": "key-1",
                },
            )
            self.assertEqual(response.status_code, 413)

    def test_invalid_path_ids_return_400_without_database(self):
        with mock.patch.object(
            family_routes.psycopg,
            "connect",
            side_effect=AssertionError("invalid path must not touch db"),
        ):
            response = self.client.delete(
                "/v1/families/" + "x" * 200 + "/children/child/guardians/member",
                headers=self.auth,
            )
            self.assertEqual(response.status_code, 400)

    def test_missing_database_url_returns_sanitized_503(self):
        with mock.patch.object(
            family_routes.psycopg,
            "connect",
            side_effect=AssertionError("missing URL must not connect"),
        ):
            created = self.client.post(
                "/v1/families",
                json={"family_label": "Family", "child_nickname": "Kid"},
                headers={**self.auth, "Idempotency-Key": "key-1"},
            )
            removed = self.client.delete(
                "/v1/families/fam/children/child/guardians/member",
                headers=self.auth,
            )
        for response in (created, removed):
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.json(), {"detail": "service unavailable"})
            self.assertNotIn("DATABASE_URL", response.text)


@unittest.skipUnless(
    TEST_DATABASE_URL,
    "BESIDE_TEST_DATABASE_URL is not set; skipping PostgreSQL integration tests",
)
@unittest.skipUnless(
    PSYCOPG_AVAILABLE and SERVER_AVAILABLE,
    "psycopg/FastAPI test dependencies are not installed; "
    "skipping PostgreSQL integration tests",
)
class FamilyCreationIntegrationTests(unittest.TestCase):
    PASSWORD = "Correct-Horse-Battery-Staple-1!"

    @classmethod
    def setUpClass(cls):
        cls.schema = f"beside_fam02_{uuid.uuid4().hex[:16]}"
        cls.admin = psycopg.connect(TEST_DATABASE_URL, autocommit=True)
        cls.admin.execute(
            sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(cls.schema))
        )
        cls.admin.execute(
            sql.SQL("SET search_path TO {}").format(sql.Identifier(cls.schema))
        )
        for migration in MIGRATIONS:
            script = (DB_DIR / migration).read_text(encoding="utf-8")
            with cls.admin.cursor() as cur:
                cur.execute(script)
                while cur.nextset():
                    pass
        cls.api_database_url = make_conninfo(
            TEST_DATABASE_URL,
            options=f"-csearch_path={cls.schema}",
        )

    @classmethod
    def tearDownClass(cls):
        admin = getattr(cls, "admin", None)
        if admin is None:
            return
        try:
            admin.execute(
                sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(
                    sql.Identifier(cls.schema)
                )
            )
        finally:
            admin.close()

    def setUp(self):
        self.admin.execute(
            sql.SQL("SET search_path TO {}").format(sql.Identifier(self.schema))
        )
        self.admin.execute(
            "TRUNCATE TABLE "
            + ", ".join(ALL_TABLES)
            + " RESTART IDENTITY CASCADE"
        )
        self._database_url_was_set = "DATABASE_URL" in os.environ
        self._original_database_url = os.environ.get("DATABASE_URL")
        os.environ["DATABASE_URL"] = self.api_database_url
        self.addCleanup(self._restore_database_url)
        self.conn = self._connect(autocommit=True)
        self.addCleanup(self.conn.close)
        self.client = TestClient(family_main.app)

    def _restore_database_url(self):
        if self._database_url_was_set:
            os.environ["DATABASE_URL"] = self._original_database_url  # type: ignore[assignment]
        else:
            os.environ.pop("DATABASE_URL", None)

    def _connect(self, *, autocommit: bool = True):
        conn = psycopg.connect(TEST_DATABASE_URL, autocommit=autocommit)
        conn.execute(
            sql.SQL("SET search_path TO {}").format(sql.Identifier(self.schema))
        )
        if not autocommit:
            conn.commit()
        return conn

    def _create_account(self, auth_subject=None, *, disabled=False):
        account_id = str(uuid.uuid4())
        if auth_subject is None:
            auth_subject = f"user-{uuid.uuid4().hex}"
        self.conn.execute(
            "INSERT INTO accounts (id, auth_subject, disabled_at) "
            "VALUES (%s, %s, %s)",
            (
                account_id,
                auth_subject,
                datetime.now(timezone.utc) if disabled else None,
            ),
        )
        return account_id, auth_subject

    def _login(self, application, auth_subject, password):
        return self.client.post(
            f"/v1/auth/{application}/login",
            json={"auth_subject": auth_subject, "password": password},
        )

    def _parent_session(self):
        account_id, auth_subject = self._create_account()
        passwords.set_account_password(
            self.conn, auth_subject, self.PASSWORD
        )
        response = self._login("parent", auth_subject, self.PASSWORD)
        self.assertEqual(response.status_code, 200)
        return account_id, auth_subject, response.json()["token"]

    def _bearer(self, token):
        return {"Authorization": f"Bearer {token}"}

    def _post_family(
        self,
        token,
        idempotency_key,
        family_label="The Family",
        child_nickname="Little Reader",
        client=None,
    ):
        client = client or self.client
        return client.post(
            "/v1/families",
            json={
                "family_label": family_label,
                "child_nickname": child_nickname,
            },
            headers={
                **self._bearer(token),
                "Idempotency-Key": idempotency_key,
            },
        )

    def _delete_guardian(
        self, token, family_id, child_id, member_id, client=None
    ):
        client = client or self.client
        return client.delete(
            f"/v1/families/{family_id}/children/{child_id}"
            f"/guardians/{member_id}",
            headers=self._bearer(token),
        )

    def _add_member(
        self, family_id, account_id, *, is_admin=False, ended=False
    ):
        member_id = str(uuid.uuid4())
        self.conn.execute(
            """
            INSERT INTO family_members
                (id, family_id, account_id, is_admin, ended_at)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (
                member_id,
                family_id,
                account_id,
                is_admin,
                datetime.now(timezone.utc) if ended else None,
            ),
        )
        return member_id

    def _add_child(self, family_id, nickname="Second Child"):
        child_id = str(uuid.uuid4())
        self.conn.execute(
            "INSERT INTO children (id, family_id, nickname) VALUES (%s, %s, %s)",
            (child_id, family_id, nickname),
        )
        return child_id

    def _add_access(self, member_id, child_id, family_id, role="guardian"):
        self.conn.execute(
            """
            INSERT INTO child_access (member_id, child_id, family_id, role)
            VALUES (%s, %s, %s, %s)
            """,
            (member_id, child_id, family_id, role),
        )

    def _count(self, table, where="TRUE", params=()):
        return self.conn.execute(
            f"SELECT count(*) FROM {table} WHERE {where}", params
        ).fetchone()[0]

    def test_create_family_is_idempotent_and_transactional(self):
        account_id, _, token = self._parent_session()

        response = self._post_family(token, "family-key-1", "My Family", "Kid One")
        self.assertEqual(response.status_code, 201)
        payload = response.json()
        self.assertEqual(set(payload), {"family_id", "member_id", "child_id"})
        family_id = payload["family_id"]
        member_id = payload["member_id"]
        child_id = payload["child_id"]

        self.assertEqual(
            self.conn.execute(
                "SELECT id, label FROM families"
            ).fetchall(),
            [(family_id, "My Family")],
        )
        self.assertEqual(
            self.conn.execute(
                """
                SELECT id, family_id, account_id, is_admin, ended_at
                FROM family_members
                """
            ).fetchall(),
            [(member_id, family_id, account_id, True, None)],
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT id, family_id, nickname FROM children"
            ).fetchall(),
            [(child_id, family_id, "Kid One")],
        )
        self.assertEqual(
            self.conn.execute(
                """
                SELECT member_id, child_id, family_id, role
                FROM child_access
                """
            ).fetchall(),
            [(member_id, child_id, family_id, "guardian")],
        )
        request_row = self.conn.execute(
            """
            SELECT account_id, idempotency_key, request_fingerprint,
                   family_id, member_id, child_id
            FROM family_creation_requests
            """
        ).fetchone()
        self.assertIsNotNone(request_row)
        self.assertEqual(request_row[0], account_id)
        self.assertEqual(request_row[1], "family-key-1")
        self.assertRegex(request_row[2], r"^[0-9a-f]{64}$")
        self.assertEqual(request_row[3:], (family_id, member_id, child_id))

        # Same account, same key and same content returns the original IDs and
        # creates no additional rows.
        retry = self._post_family(
            token, "family-key-1", "My Family", "Kid One"
        )
        self.assertEqual(retry.status_code, 201)
        self.assertEqual(retry.json(), payload)
        self.assertEqual(self._count("families"), 1)
        self.assertEqual(self._count("family_members"), 1)
        self.assertEqual(self._count("children"), 1)
        self.assertEqual(self._count("child_access"), 1)
        self.assertEqual(self._count("family_creation_requests"), 1)

        # Same key with different content conflicts without changing anything.
        conflict = self._post_family(
            token, "family-key-1", "Other Family", "Kid One"
        )
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(
            conflict.json(), {"detail": "idempotency conflict"}
        )
        self.assertNotIn("Other Family", conflict.text)
        self.assertEqual(self._count("families"), 1)
        self.assertEqual(self._count("family_members"), 1)
        self.assertEqual(self._count("children"), 1)
        self.assertEqual(self._count("child_access"), 1)
        self.assertEqual(self._count("family_creation_requests"), 1)

        # The same idempotency key is independent for another account.
        other_account_id, _, other_token = self._parent_session()
        other = self._post_family(
            other_token, "family-key-1", "My Family", "Kid One"
        )
        self.assertEqual(other.status_code, 201)
        other_payload = other.json()
        self.assertNotEqual(other_payload["family_id"], family_id)
        self.assertEqual(self._count("families"), 2)
        self.assertEqual(self._count("family_creation_requests"), 2)
        self.assertNotEqual(other_account_id, account_id)

    def test_teacher_and_revoked_sessions_cannot_access_families(self):
        account_id, auth_subject, parent_token = self._parent_session()
        teacher_login = self._login(
            "teacher", auth_subject, self.PASSWORD
        )
        self.assertEqual(teacher_login.status_code, 200)
        teacher_token = teacher_login.json()["token"]

        teacher_create = self._post_family(teacher_token, "teacher-key")
        self.assertEqual(teacher_create.status_code, 401)
        self.assertEqual(
            teacher_create.headers.get("www-authenticate"), "Bearer"
        )
        teacher_delete = self._delete_guardian(
            teacher_token, "fam", "child", "member"
        )
        self.assertEqual(teacher_delete.status_code, 401)
        self.assertEqual(self._count("families"), 0)

        created = self._post_family(parent_token, "parent-key")
        self.assertEqual(created.status_code, 201)
        payload = created.json()

        # Logout invalidates the presented parent session immediately.
        logout = self.client.post(
            "/v1/auth/parent/logout", headers=self._bearer(parent_token)
        )
        self.assertEqual(logout.status_code, 200)
        self.assertEqual(
            self._post_family(parent_token, "parent-key-2").status_code, 401
        )
        self.assertEqual(
            self._delete_guardian(
                parent_token,
                payload["family_id"],
                payload["child_id"],
                payload["member_id"],
            ).status_code,
            401,
        )
        self.assertEqual(
            self._count(
                "child_access",
                "family_id = %s",
                (payload["family_id"],),
            ),
            1,
        )

        # Disabling the account invalidates sessions even for existing families.
        fresh_token = self._login(
            "parent", auth_subject, self.PASSWORD
        ).json()["token"]
        self.conn.execute(
            "UPDATE accounts SET disabled_at = now() WHERE id = %s",
            (account_id,),
        )
        self.assertEqual(
            self._post_family(fresh_token, "parent-key-3").status_code, 401
        )
        self.assertEqual(
            self._delete_guardian(
                fresh_token,
                payload["family_id"],
                payload["child_id"],
                payload["member_id"],
            ).status_code,
            401,
        )
        self.assertEqual(
            self._count(
                "child_access",
                "family_id = %s",
                (payload["family_id"],),
            ),
            1,
        )

    def test_create_family_rejects_invalid_input_without_rows(self):
        _, _, token = self._parent_session()
        malformed = (
            {"family_label": "", "child_nickname": "Kid"},
            {"family_label": "Family", "child_nickname": "   "},
            {"family_label": "Family", "child_nickname": "Ki\x00d"},
            {"family_label": "Fam\nily", "child_nickname": "Kid"},
            {"family_label": 123, "child_nickname": "Kid"},
            {
                "family_label": "x"
                * (family_service.MAX_FAMILY_LABEL_LENGTH + 1),
                "child_nickname": "Kid",
            },
            {
                "family_label": "Family",
                "child_nickname": "x"
                * (family_service.MAX_CHILD_NICKNAME_LENGTH + 1),
            },
        )
        for body in malformed:
            with self.subTest(body=body):
                response = self.client.post(
                    "/v1/families",
                    json=body,
                    headers={
                        **self._bearer(token),
                        "Idempotency-Key": f"key-{uuid.uuid4().hex}",
                    },
                )
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json(), {"detail": "invalid request"})
        self.assertEqual(self._count("families"), 0)
        self.assertEqual(self._count("family_members"), 0)
        self.assertEqual(self._count("children"), 0)
        self.assertEqual(self._count("child_access"), 0)
        self.assertEqual(self._count("family_creation_requests"), 0)

    def test_guardian_removal_rules_and_scoping(self):
        account_a, _, token_a = self._parent_session()
        created = self._post_family(
            token_a, "scope-key", "Scope Family", "Main Child"
        )
        self.assertEqual(created.status_code, 201)
        payload = created.json()
        family_id = payload["family_id"]
        member_a = payload["member_id"]
        child_main = payload["child_id"]
        child_other = self._add_child(family_id, "Other Child")

        # A second guardian for the main child, also guardian of another child.
        account_b, _, token_b = self._parent_session()
        member_b = self._add_member(family_id, account_b)
        self._add_access(member_b, child_main, family_id)
        self._add_access(member_b, child_other, family_id)

        # A companion cannot remove guardians.
        account_c, _, token_c = self._parent_session()
        member_c = self._add_member(family_id, account_c)
        self._add_access(member_c, child_main, family_id, role="companion")
        forbidden = self._delete_guardian(
            token_c, family_id, child_main, member_a
        )
        self.assertEqual(forbidden.status_code, 403)
        self.assertEqual(self._count("child_access", "member_id = %s", (member_a,)), 1)

        # B removes A for the main child.  B's family membership stays and B's
        # access to the other child is untouched.
        removed = self._delete_guardian(
            token_b, family_id, child_main, member_a
        )
        self.assertEqual(removed.status_code, 200)
        self.assertEqual(removed.json(), {"status": "removed"})
        self.assertEqual(
            self._count(
                "child_access",
                "family_id = %s AND child_id = %s AND member_id = %s",
                (family_id, child_main, member_a),
            ),
            0,
        )
        self.assertEqual(
            self._count(
                "child_access",
                "family_id = %s AND child_id = %s AND member_id = %s",
                (family_id, child_other, member_a),
            ),
            0,
        )
        self.assertEqual(
            self._count(
                "child_access",
                "family_id = %s AND child_id = %s AND member_id = %s",
                (family_id, child_other, member_b),
            ),
            1,
        )
        member_rows = self.conn.execute(
            "SELECT id, ended_at FROM family_members "
            "WHERE family_id = %s ORDER BY id",
            (family_id,),
        ).fetchall()
        self.assertEqual(len(member_rows), 3)
        self.assertTrue(all(row[1] is None for row in member_rows))
        self.assertIn(member_a, {row[0] for row in member_rows})

        # B is now the last effective guardian for the main child.
        last = self._delete_guardian(
            token_b, family_id, child_main, member_b
        )
        self.assertEqual(last.status_code, 409)
        self.assertEqual(last.json(), {"detail": "last guardian"})
        self.assertEqual(
            self._count(
                "child_access",
                "family_id = %s AND child_id = %s AND member_id = %s "
                "AND role = 'guardian'",
                (family_id, child_main, member_b),
            ),
            1,
        )

        # Removing an ended member's stale guardian relation does not count as
        # removing an effective guardian.
        account_d, _, token_d = self._parent_session()
        ended_member = self._add_member(
            family_id, account_d, ended=True
        )
        self._add_access(ended_member, child_main, family_id)
        stale = self._delete_guardian(
            token_b, family_id, child_main, ended_member
        )
        self.assertEqual(stale.status_code, 200)
        self.assertEqual(
            self._count(
                "child_access",
                "family_id = %s AND child_id = %s AND member_id = %s",
                (family_id, child_main, ended_member),
            ),
            0,
        )
        self.assertEqual(
            self._count(
                "child_access",
                "family_id = %s AND child_id = %s AND member_id = %s",
                (family_id, child_main, member_b),
            ),
            1,
        )

        # A member whose guardian relation was already removed cannot act on a
        # later request even though their login session is still valid.
        self._add_access(member_a, child_main, family_id)
        self.conn.execute(
            "DELETE FROM child_access WHERE member_id = %s AND child_id = %s",
            (member_a, child_main),
        )
        stale_actor = self._delete_guardian(
            token_a, family_id, child_main, member_b
        )
        self.assertEqual(stale_actor.status_code, 403)

        # Cross-family access is rejected, and a child/family mismatch is not
        # found; nothing is changed.
        other_family = self._post_family(
            token_d, "other-family-key", "Other Family", "Other Kid"
        )
        self.assertEqual(other_family.status_code, 201)
        other_payload = other_family.json()
        cross_family = self._delete_guardian(
            token_d,
            family_id,
            child_main,
            member_b,
        )
        self.assertEqual(cross_family.status_code, 403)
        reverse_cross_family = self._delete_guardian(
            token_b,
            other_payload["family_id"],
            other_payload["child_id"],
            other_payload["member_id"],
        )
        self.assertEqual(reverse_cross_family.status_code, 403)
        mismatched = self._delete_guardian(
            token_b,
            family_id,
            other_payload["child_id"],
            member_b,
        )
        self.assertEqual(mismatched.status_code, 404)
        missing_member = self._delete_guardian(
            token_b, family_id, child_main, str(uuid.uuid4())
        )
        self.assertEqual(missing_member.status_code, 404)
        self.assertEqual(
            self._count(
                "child_access",
                "family_id = %s AND child_id = %s AND member_id = %s",
                (family_id, child_main, member_b),
            ),
            1,
        )
        self.assertEqual(
            self._count(
                "child_access",
                "family_id = %s AND child_id = %s AND member_id = %s",
                (
                    other_payload["family_id"],
                    other_payload["child_id"],
                    other_payload["member_id"],
                ),
            ),
            1,
        )

    def test_concurrent_creation_with_same_key_creates_one_family(self):
        _, _, token = self._parent_session()
        workers = 6
        barrier = threading.Barrier(workers)
        outcomes = []
        errors = []
        lock = threading.Lock()

        def worker():
            client = TestClient(family_main.app)
            try:
                barrier.wait(timeout=5)
                response = self._post_family(
                    token,
                    "concurrent-key",
                    "Concurrent Family",
                    "Concurrent Kid",
                    client=client,
                )
                with lock:
                    outcomes.append((response.status_code, response.json()))
            except BaseException as exc:  # noqa: BLE001
                with lock:
                    errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(workers)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
            self.assertFalse(thread.is_alive())

        self.assertEqual(errors, [])
        self.assertEqual(len(outcomes), workers)
        self.assertTrue(all(status == 201 for status, _ in outcomes))
        payloads = [payload for _, payload in outcomes]
        self.assertTrue(all(payload == payloads[0] for payload in payloads))
        self.assertEqual(self._count("families"), 1)
        self.assertEqual(self._count("family_members"), 1)
        self.assertEqual(self._count("children"), 1)
        self.assertEqual(self._count("child_access"), 1)
        self.assertEqual(self._count("family_creation_requests"), 1)

    def test_concurrent_creation_with_same_key_and_different_content_conflicts(self):
        _, _, token = self._parent_session()
        barrier = threading.Barrier(2)
        outcomes = []
        errors = []
        lock = threading.Lock()

        def worker(label):
            client = TestClient(family_main.app)
            try:
                barrier.wait(timeout=5)
                response = self._post_family(
                    token,
                    "conflict-key",
                    label,
                    "Shared Kid",
                    client=client,
                )
                with lock:
                    outcomes.append(
                        (response.status_code, response.json())
                    )
            except BaseException as exc:  # noqa: BLE001
                with lock:
                    errors.append(exc)

        threads = [
            threading.Thread(target=worker, args=("Family One",)),
            threading.Thread(target=worker, args=("Family Two",)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
            self.assertFalse(thread.is_alive())

        self.assertEqual(errors, [])
        statuses = sorted(status for status, _ in outcomes)
        self.assertEqual(statuses, [201, 409])
        conflict_payload = next(
            payload for status, payload in outcomes if status == 409
        )
        self.assertEqual(
            conflict_payload, {"detail": "idempotency conflict"}
        )
        self.assertEqual(self._count("families"), 1)
        self.assertEqual(self._count("family_members"), 1)
        self.assertEqual(self._count("children"), 1)
        self.assertEqual(self._count("child_access"), 1)
        self.assertEqual(self._count("family_creation_requests"), 1)

    def test_concurrent_guardian_removal_keeps_one_effective_guardian(self):
        account_a, _, token_a = self._parent_session()
        created = self._post_family(
            token_a, "remove-key", "Guardian Family", "Kid"
        )
        self.assertEqual(created.status_code, 201)
        payload = created.json()
        family_id = payload["family_id"]
        child_id = payload["child_id"]
        member_a = payload["member_id"]

        account_b, _, token_b = self._parent_session()
        member_b = self._add_member(family_id, account_b)
        self._add_access(member_b, child_id, family_id)

        barrier = threading.Barrier(2)
        outcomes = []
        errors = []
        lock = threading.Lock()

        def worker(token, target_member):
            client = TestClient(family_main.app)
            try:
                barrier.wait(timeout=5)
                response = self._delete_guardian(
                    token,
                    family_id,
                    child_id,
                    target_member,
                    client=client,
                )
                with lock:
                    outcomes.append((response.status_code, response.json()))
            except BaseException as exc:  # noqa: BLE001
                with lock:
                    errors.append(exc)

        threads = [
            threading.Thread(target=worker, args=(token_a, member_b)),
            threading.Thread(target=worker, args=(token_b, member_a)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
            self.assertFalse(thread.is_alive())

        self.assertEqual(errors, [])
        self.assertEqual(
            sorted(status for status, _ in outcomes), [200, 403]
        )
        self.assertEqual(
            self._count(
                "child_access",
                "family_id = %s AND child_id = %s AND role = 'guardian'",
                (family_id, child_id),
            ),
            1,
        )
        self.assertEqual(
            self._count("family_members", "family_id = %s", (family_id,)),
            2,
        )
        self.assertEqual(
            self._count(
                "family_members",
                "family_id = %s AND ended_at IS NULL",
                (family_id,),
            ),
            2,
        )

    def test_database_blocks_last_guardian_role_downgrade_and_rolls_back(self):
        _, _, token = self._parent_session()
        created = self._post_family(
            token, "downgrade-key", "Downgrade Family", "Main Child"
        )
        self.assertEqual(created.status_code, 201)
        payload = created.json()
        family_id = payload["family_id"]
        child_main = payload["child_id"]
        member_a = payload["member_id"]
        child_other = self._add_child(family_id, "Other Child")
        self._add_access(member_a, child_other, family_id)

        account_b, _ = self._create_account()
        member_b = self._add_member(family_id, account_b)
        self._add_access(member_b, child_other, family_id)

        # Downgrading every guardian relation of A in one statement must fail
        # because child_main would lose its only effective guardian, and the
        # whole statement must roll back (child_other keeps A as guardian too).
        conn = self._connect(autocommit=False)
        self.addCleanup(conn.close)
        with self.assertRaises(psycopg.errors.CheckViolation):
            conn.execute(
                """
                UPDATE child_access
                SET role = 'companion'
                WHERE family_id = %s
                  AND member_id = %s
                """,
                (family_id, member_a),
            )
        conn.rollback()
        self.assertEqual(
            self._count(
                "child_access",
                "family_id = %s AND member_id = %s AND role = 'guardian'",
                (family_id, member_a),
            ),
            2,
        )

        # Downgrading A on child_other is allowed because B remains guardian.
        self.conn.execute(
            """
            UPDATE child_access
            SET role = 'companion'
            WHERE family_id = %s
              AND child_id = %s
              AND member_id = %s
            """,
            (family_id, child_other, member_a),
        )
        self.assertEqual(
            self._count(
                "child_access",
                "family_id = %s AND child_id = %s AND member_id = %s "
                "AND role = 'companion'",
                (family_id, child_other, member_a),
            ),
            1,
        )

        # B is now the last effective guardian for child_other and cannot be
        # downgraded either; the failed statement leaves B's role unchanged.
        with self.assertRaises(psycopg.errors.CheckViolation):
            conn.execute(
                """
                UPDATE child_access
                SET role = 'companion'
                WHERE family_id = %s
                  AND child_id = %s
                  AND member_id = %s
                """,
                (family_id, child_other, member_b),
            )
        conn.rollback()
        self.assertEqual(
            self._count(
                "child_access",
                "family_id = %s AND child_id = %s AND member_id = %s "
                "AND role = 'guardian'",
                (family_id, child_other, member_b),
            ),
            1,
        )

    def test_database_blocks_ending_last_guardian_member_and_rolls_back(self):
        _, _, token = self._parent_session()
        created = self._post_family(
            token, "member-end-key", "Member End Family", "Main Child"
        )
        self.assertEqual(created.status_code, 201)
        payload = created.json()
        family_id = payload["family_id"]
        child_main = payload["child_id"]
        member_a = payload["member_id"]
        child_other = self._add_child(family_id, "Other Child")
        self._add_access(member_a, child_other, family_id)

        account_b, _ = self._create_account()
        member_b = self._add_member(family_id, account_b)
        self._add_access(member_b, child_other, family_id)

        # Ending A would leave child_main without an effective guardian even
        # though child_other still has B.  The update must fail and roll back.
        conn = self._connect(autocommit=False)
        self.addCleanup(conn.close)
        with self.assertRaises(psycopg.errors.CheckViolation):
            conn.execute(
                """
                UPDATE family_members
                SET ended_at = now()
                WHERE id = %s
                """,
                (member_a,),
            )
        conn.rollback()
        self.assertEqual(
            self._count(
                "family_members",
                "id = %s AND ended_at IS NULL",
                (member_a,),
            ),
            1,
        )
        self.assertEqual(
            self._count(
                "child_access",
                "family_id = %s AND member_id = %s AND role = 'guardian'",
                (family_id, member_a),
            ),
            2,
        )

        # Once B also guards child_main, every child of A has another active
        # guardian, so ending A is allowed.
        self._add_access(member_b, child_main, family_id)
        self.conn.execute(
            "UPDATE family_members SET ended_at = now() WHERE id = %s",
            (member_a,),
        )
        self.assertEqual(
            self._count(
                "family_members",
                "id = %s AND ended_at IS NOT NULL",
                (member_a,),
            ),
            1,
        )
        for child_id in (child_main, child_other):
            self.assertEqual(
                self._count(
                    "child_access AS ca JOIN family_members AS fm "
                    "ON fm.id = ca.member_id "
                    "AND fm.family_id = ca.family_id",
                    "ca.family_id = %s AND ca.child_id = %s "
                    "AND ca.role = 'guardian' AND fm.ended_at IS NULL",
                    (family_id, child_id),
                ),
                1,
            )

    def test_database_blocks_child_access_identity_transfer(self):
        _, _, token = self._parent_session()
        created = self._post_family(
            token, "identity-child-access-key", "Identity Family", "Main Child"
        )
        self.assertEqual(created.status_code, 201)
        payload = created.json()
        family_id = payload["family_id"]
        child_main = payload["child_id"]
        member_a = payload["member_id"]
        child_other = self._add_child(family_id, "Other Child")

        other_family = self._post_family(
            token, "identity-child-access-other", "Other Family", "Other Kid"
        )
        self.assertEqual(other_family.status_code, 201)
        other_family_id = other_family.json()["family_id"]

        account_b, _ = self._create_account()
        member_b = self._add_member(family_id, account_b)

        original = (family_id, child_main, member_a)
        conn = self._connect(autocommit=False)
        self.addCleanup(conn.close)

        # Moving the only guardian relation to another child, member or family
        # must be rejected so neither the authorization nor the child's last
        # effective guardian can be transferred away.
        attempts = (
            (
                "UPDATE child_access SET child_id = %s "
                "WHERE family_id = %s AND child_id = %s AND member_id = %s",
                (child_other, *original),
            ),
            (
                "UPDATE child_access SET member_id = %s "
                "WHERE family_id = %s AND child_id = %s AND member_id = %s",
                (member_b, *original),
            ),
            (
                "UPDATE child_access SET family_id = %s "
                "WHERE family_id = %s AND child_id = %s AND member_id = %s",
                (other_family_id, *original),
            ),
        )
        for statement, params in attempts:
            with self.subTest(statement=statement):
                with self.assertRaises(psycopg.errors.CheckViolation):
                    conn.execute(statement, params)
                conn.rollback()
                self.assertEqual(
                    self._count(
                        "child_access AS ca JOIN family_members AS fm "
                        "ON fm.id = ca.member_id "
                        "AND fm.family_id = ca.family_id",
                        "ca.family_id = %s AND ca.child_id = %s "
                        "AND ca.member_id = %s AND ca.role = 'guardian' "
                        "AND fm.ended_at IS NULL",
                        original,
                    ),
                    1,
                )

    def test_database_blocks_family_member_identity_transfer(self):
        account_a, _, token_a = self._parent_session()
        created = self._post_family(
            token_a, "identity-member-key", "Identity Family", "Main Child"
        )
        self.assertEqual(created.status_code, 201)
        payload = created.json()
        family_id = payload["family_id"]
        child_id = payload["child_id"]
        member_a = payload["member_id"]

        account_b, _ = self._create_account()
        _, _, token_c = self._parent_session()
        other_family = self._post_family(
            token_c, "identity-member-other", "Other Family", "Other Kid"
        )
        self.assertEqual(other_family.status_code, 201)
        other_family_id = other_family.json()["family_id"]

        conn = self._connect(autocommit=False)
        self.addCleanup(conn.close)

        # Reassigning a member to another account, family or id must be
        # rejected so existing authorizations cannot be transferred and the
        # member cannot escape the last-guardian checks.
        attempts = (
            (
                "UPDATE family_members SET account_id = %s WHERE id = %s",
                (account_b, member_a),
            ),
            (
                "UPDATE family_members SET family_id = %s WHERE id = %s",
                (other_family_id, member_a),
            ),
            (
                "UPDATE family_members SET id = %s WHERE id = %s",
                (str(uuid.uuid4()), member_a),
            ),
        )
        for statement, params in attempts:
            with self.subTest(statement=statement):
                with self.assertRaises(psycopg.errors.CheckViolation):
                    conn.execute(statement, params)
                conn.rollback()
                self.assertEqual(
                    self.conn.execute(
                        "SELECT id, family_id, account_id "
                        "FROM family_members WHERE id = %s",
                        (member_a,),
                    ).fetchall(),
                    [(member_a, family_id, account_a)],
                )
                self.assertEqual(
                    self._count(
                        "child_access AS ca JOIN family_members AS fm "
                        "ON fm.id = ca.member_id "
                        "AND fm.family_id = ca.family_id",
                        "ca.family_id = %s AND ca.child_id = %s "
                        "AND ca.member_id = %s AND ca.role = 'guardian' "
                        "AND fm.account_id = %s AND fm.ended_at IS NULL",
                        (family_id, child_id, member_a, account_a),
                    ),
                    1,
                )

    def test_concurrent_member_end_and_role_downgrade_keep_guardian(self):
        _, _, token = self._parent_session()
        created = self._post_family(
            token, "db-concurrency-key", "DB Concurrency Family", "Main Child"
        )
        self.assertEqual(created.status_code, 201)
        payload = created.json()
        family_id = payload["family_id"]
        member_a = payload["member_id"]
        child_main = payload["child_id"]
        child_other = self._add_child(family_id, "Other Child")
        self._add_access(member_a, child_other, family_id)

        account_b, _ = self._create_account()
        member_b = self._add_member(family_id, account_b)
        self._add_access(member_b, child_main, family_id)
        self._add_access(member_b, child_other, family_id)

        barrier = threading.Barrier(2)
        outcomes = []
        errors = []
        lock = threading.Lock()

        def role_worker():
            conn = self._connect(autocommit=False)
            try:
                barrier.wait(timeout=5)
                conn.execute(
                    """
                    UPDATE child_access
                    SET role = 'companion'
                    WHERE family_id = %s
                      AND member_id = %s
                    """,
                    (family_id, member_a),
                )
                conn.commit()
                outcome = "role_changed"
            except psycopg.errors.CheckViolation:
                conn.rollback()
                outcome = "role_blocked"
            except BaseException as exc:  # noqa: BLE001
                conn.rollback()
                with lock:
                    errors.append(exc)
                return
            finally:
                conn.close()
            with lock:
                outcomes.append(outcome)

        def end_worker():
            conn = self._connect(autocommit=False)
            try:
                barrier.wait(timeout=5)
                conn.execute(
                    """
                    UPDATE family_members
                    SET ended_at = now()
                    WHERE id = %s
                    """,
                    (member_b,),
                )
                conn.commit()
                outcome = "member_ended"
            except psycopg.errors.CheckViolation:
                conn.rollback()
                outcome = "member_end_blocked"
            except BaseException as exc:  # noqa: BLE001
                conn.rollback()
                with lock:
                    errors.append(exc)
                return
            finally:
                conn.close()
            with lock:
                outcomes.append(outcome)

        threads = [
            threading.Thread(target=role_worker),
            threading.Thread(target=end_worker),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
            self.assertFalse(thread.is_alive(), "trigger worker deadlocked")

        self.assertEqual(errors, [])
        self.assertEqual(
            len(outcomes), 2
        )
        self.assertEqual(
            sum(
                outcome in ("role_changed", "member_ended")
                for outcome in outcomes
            ),
            1,
        )
        self.assertEqual(
            sum(
                outcome in ("role_blocked", "member_end_blocked")
                for outcome in outcomes
            ),
            1,
        )
        for child_id in (child_main, child_other):
            self.assertEqual(
                self._count(
                    "child_access AS ca JOIN family_members AS fm "
                    "ON fm.id = ca.member_id "
                    "AND fm.family_id = ca.family_id",
                    "ca.family_id = %s AND ca.child_id = %s "
                    "AND ca.role = 'guardian' AND fm.ended_at IS NULL",
                    (family_id, child_id),
                ),
                1,
            )

    def test_revocation_between_authentication_and_lock_rejects_operation(self):
        def revoke(mode, account_id, auth_subject, token):
            if mode == "logout":
                response = self.client.post(
                    "/v1/auth/parent/logout",
                    headers=self._bearer(token),
                )
                self.assertEqual(response.status_code, 200)
            elif mode == "disable":
                self.conn.execute(
                    "UPDATE accounts SET disabled_at = now() WHERE id = %s",
                    (account_id,),
                )
            else:
                passwords.set_account_password(
                    self.conn, auth_subject, "Rotated-Password-2!"
                )

        def run_paused(operation, revoke_callback):
            auth_returned = threading.Event()
            release = threading.Event()
            original_auth = family_routes.authenticate_parent_session
            outcome = {}
            errors = []

            def paused_auth(conn, token):
                result = original_auth(conn, token)
                auth_returned.set()
                if not release.wait(timeout=10):
                    raise RuntimeError("timed out waiting to release auth")
                return result

            def worker():
                client = TestClient(family_main.app)
                try:
                    outcome["response"] = operation(client)
                except BaseException as exc:  # noqa: BLE001
                    errors.append(exc)

            with mock.patch.object(
                family_routes,
                "authenticate_parent_session",
                side_effect=paused_auth,
            ):
                thread = threading.Thread(target=worker)
                thread.start()
                try:
                    self.assertTrue(
                        auth_returned.wait(timeout=10),
                        "authentication did not return before revocation",
                    )
                    revoke_callback()
                finally:
                    release.set()
                    thread.join(timeout=30)
            self.assertFalse(thread.is_alive())
            self.assertEqual(errors, [])
            return outcome["response"]

        for mode in ("logout", "disable", "rotation"):
            with self.subTest(mode=mode, operation="create"):
                account_id, auth_subject, token = self._parent_session()
                families_before = self._count("families")
                requests_before = self._count("family_creation_requests")
                key = f"paused-create-{mode}-{uuid.uuid4().hex}"

                response = run_paused(
                    lambda client: self._post_family(
                        token, key, "Paused Family", "Kid", client=client
                    ),
                    lambda: revoke(mode, account_id, auth_subject, token),
                )
                self.assertEqual(response.status_code, 401)
                self.assertEqual(
                    response.headers.get("www-authenticate"), "Bearer"
                )
                self.assertEqual(self._count("families"), families_before)
                self.assertEqual(
                    self._count("family_creation_requests"),
                    requests_before,
                )

            with self.subTest(mode=mode, operation="delete"):
                account_id, auth_subject, token = self._parent_session()
                created = self._post_family(
                    token, f"paused-seed-{mode}", "Seed Family", "Kid"
                )
                self.assertEqual(created.status_code, 201)
                payload = created.json()
                other_account, _ = self._create_account()
                target_member = self._add_member(
                    payload["family_id"], other_account
                )
                self._add_access(
                    target_member, payload["child_id"], payload["family_id"]
                )

                response = run_paused(
                    lambda client: self._delete_guardian(
                        token,
                        payload["family_id"],
                        payload["child_id"],
                        target_member,
                        client=client,
                    ),
                    lambda: revoke(mode, account_id, auth_subject, token),
                )
                self.assertEqual(response.status_code, 401)
                self.assertEqual(
                    response.headers.get("www-authenticate"), "Bearer"
                )
                self.assertEqual(
                    self._count(
                        "child_access",
                        "family_id = %s AND child_id = %s AND member_id = %s",
                        (
                            payload["family_id"],
                            payload["child_id"],
                            target_member,
                        ),
                    ),
                    1,
                )

    def test_revocation_waits_for_held_family_operation_locks(self):
        for mode in ("logout", "disable", "rotation"):
            for operation_kind in ("create", "delete"):
                with self.subTest(mode=mode, operation=operation_kind):
                    account_id, auth_subject, token = self._parent_session()
                    operation_paused = threading.Event()
                    release_operation = threading.Event()
                    revoke_started = threading.Event()
                    revoke_finished = threading.Event()
                    result = {}
                    errors = []
                    result_lock = threading.Lock()

                    if operation_kind == "create":
                        key = f"lock-{mode}-{uuid.uuid4().hex}"
                        original = family_routes.create_family
                        patch_name = "create_family"
                        expected_status = 201

                        def operation_call(client):
                            return self._post_family(
                                token,
                                key,
                                "Locked Family",
                                "Kid",
                                client=client,
                            )
                    else:
                        created = self._post_family(
                            token,
                            f"lock-seed-{mode}-{uuid.uuid4().hex}",
                            "Lock Seed Family",
                            "Kid",
                        )
                        self.assertEqual(created.status_code, 201)
                        seed = created.json()
                        other_account, _ = self._create_account()
                        target_member = self._add_member(
                            seed["family_id"], other_account
                        )
                        self._add_access(
                            target_member,
                            seed["child_id"],
                            seed["family_id"],
                        )
                        original = family_routes.remove_guardian
                        patch_name = "remove_guardian"
                        expected_status = 200

                        def operation_call(client):
                            return self._delete_guardian(
                                token,
                                seed["family_id"],
                                seed["child_id"],
                                target_member,
                                client=client,
                            )

                    def paused_operation(*args, **kwargs):
                        operation_paused.set()
                        if not release_operation.wait(timeout=10):
                            raise RuntimeError("timed out waiting to release")
                        return original(*args, **kwargs)

                    def operation_worker():
                        client = TestClient(family_main.app)
                        try:
                            response = operation_call(client)
                            with result_lock:
                                result["response"] = response
                        except BaseException as exc:  # noqa: BLE001
                            with result_lock:
                                errors.append(exc)

                    def revoke_worker():
                        conn = self._connect(autocommit=True)
                        try:
                            pid = conn.execute(
                                "SELECT pg_backend_pid()"
                            ).fetchone()[0]
                            with result_lock:
                                result["revoke_pid"] = pid
                            revoke_started.set()
                            if mode == "logout":
                                ok = sessions.revoke_session(
                                    conn, "parent", token
                                )
                            elif mode == "disable":
                                cur = conn.execute(
                                    """
                                    UPDATE accounts
                                    SET disabled_at = now()
                                    WHERE id = %s
                                    """,
                                    (account_id,),
                                )
                                ok = cur.rowcount == 1
                            else:
                                passwords.set_account_password(
                                    conn,
                                    auth_subject,
                                    "Rotated-Password-3!",
                                )
                                ok = True
                            with result_lock:
                                result["revoke_ok"] = ok
                        except BaseException as exc:  # noqa: BLE001
                            with result_lock:
                                errors.append(exc)
                        finally:
                            conn.close()
                            revoke_finished.set()

                    with mock.patch.object(
                        family_routes,
                        patch_name,
                        side_effect=paused_operation,
                    ):
                        operation_thread = threading.Thread(
                            target=operation_worker
                        )
                        revoke_thread = threading.Thread(
                            target=revoke_worker
                        )
                        try:
                            operation_thread.start()
                            self.assertTrue(
                                operation_paused.wait(timeout=10),
                                "operation did not acquire locks",
                            )
                            revoke_thread.start()
                            self.assertTrue(
                                revoke_started.wait(timeout=10),
                                "revocation did not start",
                            )
                            deadline = time.monotonic() + 10
                            blocked_on_lock = False
                            while time.monotonic() < deadline:
                                if revoke_finished.is_set():
                                    break
                                row = self.conn.execute(
                                    """
                                    SELECT wait_event_type
                                    FROM pg_stat_activity
                                    WHERE pid = %s
                                    """,
                                    (result["revoke_pid"],),
                                ).fetchone()
                                if row is not None and row[0] == "Lock":
                                    blocked_on_lock = True
                                    break
                                time.sleep(0.01)
                            self.assertFalse(
                                revoke_finished.is_set(),
                                "revocation committed while operation held locks",
                            )
                            self.assertTrue(
                                blocked_on_lock,
                                "revocation did not wait for family operation lock",
                            )
                            release_operation.set()
                            operation_thread.join(timeout=30)
                            self.assertFalse(operation_thread.is_alive())
                            revoke_thread.join(timeout=30)
                            self.assertFalse(revoke_thread.is_alive())
                        finally:
                            release_operation.set()
                            if operation_thread.is_alive():
                                operation_thread.join(timeout=30)
                            if revoke_thread.is_alive():
                                revoke_thread.join(timeout=30)

                    self.assertEqual(errors, [])
                    self.assertEqual(
                        result["response"].status_code, expected_status
                    )
                    self.assertTrue(result.get("revoke_ok"))

                    # The business write committed before revocation took
                    # effect, and the old token is now rejected.
                    if operation_kind == "create":
                        self.assertEqual(
                            self._count(
                                "family_creation_requests",
                                "account_id = %s AND idempotency_key = %s",
                                (account_id, key),
                            ),
                            1,
                        )
                    else:
                        self.assertEqual(
                            self._count(
                                "child_access",
                                "family_id = %s AND child_id = %s "
                                "AND member_id = %s",
                                (
                                    seed["family_id"],
                                    seed["child_id"],
                                    target_member,
                                ),
                            ),
                            0,
                        )
                    after = self._post_family(
                        token,
                        f"after-revoke-{mode}-{uuid.uuid4().hex}",
                    )
                    self.assertEqual(after.status_code, 401)


if __name__ == "__main__":
    unittest.main()
