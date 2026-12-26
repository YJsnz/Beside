"""Health endpoint tests for the SYS-01 FastAPI service."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
SERVER_DIR = ROOT / "software" / "server"
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from app import main as health_main  # noqa: E402


class FakeCursor:
    def __init__(self, connection: "FakeConnection") -> None:
        self.connection = connection

    def execute(self, query: str) -> None:
        self.connection.executed.append(query)
        if self.connection.query_error is not None:
            raise self.connection.query_error


class FakeConnection:
    def __init__(self, query_error: Exception | None = None) -> None:
        self.query_error = query_error
        self.executed: list[str] = []
        self.closed = False

    def cursor(self) -> FakeCursor:
        return FakeCursor(self)

    def close(self) -> None:
        self.closed = True


class HealthEndpointTests(unittest.TestCase):
    def setUp(self) -> None:
        self._database_url_was_set = "DATABASE_URL" in os.environ
        self._original_database_url = os.environ.get("DATABASE_URL")
        os.environ.pop("DATABASE_URL", None)
        self.addCleanup(self._restore_database_url)
        self.client = TestClient(health_main.app)

    def _restore_database_url(self) -> None:
        if self._database_url_was_set:
            os.environ["DATABASE_URL"] = self._original_database_url  # type: ignore[assignment]
        else:
            os.environ.pop("DATABASE_URL", None)

    def test_liveness_returns_200_without_database(self) -> None:
        with patch.object(
            health_main.psycopg,
            "connect",
            side_effect=AssertionError("liveness must not touch the database"),
        ):
            response = self.client.get("/health/live")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    def test_readiness_returns_503_when_database_url_is_missing(self) -> None:
        with patch.object(health_main.psycopg, "connect") as connect:
            response = self.client.get("/health/ready")

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"status": "unavailable"})
        connect.assert_not_called()

    def test_readiness_returns_sanitized_503_when_connection_fails(self) -> None:
        database_url = (
            "postgresql://health_user:super-secret-password@db.internal:5432/health"
        )
        os.environ["DATABASE_URL"] = database_url
        failure = RuntimeError(f"could not connect to {database_url}")

        with patch.object(
            health_main.psycopg, "connect", side_effect=failure
        ) as connect:
            response = self.client.get("/health/ready")

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"status": "unavailable"})
        connect.assert_called_once_with(database_url, connect_timeout=2)
        for secret in (
            "super-secret-password",
            "health_user",
            "db.internal",
            "postgresql://",
            "could not connect",
        ):
            self.assertNotIn(secret, response.text)

    def test_readiness_query_failure_closes_connection_and_returns_503(self) -> None:
        database_url = (
            "postgresql://health_user:super-secret-password@db.internal:5432/health"
        )
        os.environ["DATABASE_URL"] = database_url
        connection = FakeConnection(
            query_error=RuntimeError(f"query failed for {database_url}")
        )

        with patch.object(
            health_main.psycopg, "connect", return_value=connection
        ) as connect:
            response = self.client.get("/health/ready")

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"status": "unavailable"})
        self.assertEqual(connection.executed, ["SELECT 1"])
        self.assertTrue(connection.closed)
        connect.assert_called_once_with(database_url, connect_timeout=2)
        for secret in ("super-secret-password", "health_user", "db.internal"):
            self.assertNotIn(secret, response.text)

    def test_readiness_returns_200_when_database_check_succeeds(self) -> None:
        database_url = (
            "postgresql://health_user:super-secret-password@db.internal:5432/health"
        )
        os.environ["DATABASE_URL"] = database_url
        connection = FakeConnection()

        with patch.object(
            health_main.psycopg, "connect", return_value=connection
        ) as connect:
            response = self.client.get("/health/ready")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ready"})
        self.assertEqual(connection.executed, ["SELECT 1"])
        self.assertTrue(connection.closed)
        connect.assert_called_once_with(database_url, connect_timeout=2)
        self.assertNotIn("super-secret-password", response.text)


if __name__ == "__main__":
    unittest.main()
