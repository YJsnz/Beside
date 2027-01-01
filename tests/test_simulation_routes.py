import hashlib
import json
from contextlib import nullcontext
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "software/server"))
from app.ai.followup import simulation_access as access, simulation_routes as routes
from app.ai.followup.question_drafts import BookEdition, Paragraph
from app.ai.followup.simulated_questions import SimulatedQuestion, SimulationUnavailable


class SimulationRouteTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.include_router(routes.router)
        self.client = TestClient(app)
        self.scope = ("book", BookEdition("edition", "1", (Paragraph("s1", "小船漂走了。"),)), "digest")
        self.item = SimulatedQuestion("book", "edition", "1", "s1", "船去哪了？", "漂走了。")
        self.url = "/v1/children/child/simulated-questions"
        self.body = {"packId": "pack", "segmentId": "s1"}
        self.headers = {"Authorization": "Bearer test-token"}

    def test_authorizes_before_and_after_generation(self):
        provider = AsyncMock()
        with patch.object(routes, "_scope", return_value=self.scope) as scope, \
             patch.object(routes, "DeepSeekTextProvider", return_value=provider), \
             patch.object(routes, "generate_simulated_questions", new=AsyncMock(return_value=(self.item,))):
            response = self.client.post(self.url, json=self.body, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["simulated"])
        self.assertTrue(response.json()["items"][0]["simulated"])
        self.assertEqual(scope.call_count, 2)
        self.assertEqual(scope.call_args.args, ("test-token", "child", "pack", "s1"))
        self.assertEqual(response.headers["cache-control"], "no-store")

    def test_revocation_and_missing_auth_do_not_return_results(self):
        with patch.object(routes, "_scope", side_effect=[self.scope, PermissionError()]), \
             patch.object(routes, "DeepSeekTextProvider", return_value=AsyncMock()), \
             patch.object(routes, "generate_simulated_questions", new=AsyncMock(return_value=(self.item,))):
            self.assertEqual(self.client.post(self.url, json=self.body, headers=self.headers).status_code, 403)
        with patch.object(routes, "_scope") as scope:
            self.assertEqual(self.client.post(self.url, json=self.body).status_code, 401)
            self.assertEqual(self.client.post(self.url, json={"packId": "pack"}, headers=self.headers).status_code, 400)
            scope.assert_not_called()

    def test_provider_failure_is_retryable(self):
        with patch.object(routes, "_scope", return_value=self.scope), \
             patch.object(routes, "DeepSeekTextProvider", return_value=AsyncMock()), \
             patch.object(routes, "generate_simulated_questions", new=AsyncMock(side_effect=SimulationUnavailable())):
            response = self.client.post(self.url, json=self.body, headers=self.headers)
        self.assertEqual(response.status_code, 503)
        self.assertTrue(response.json()["retryable"])

    def test_scope_verifies_manifest_and_selected_segment(self):
        manifest = {"bookId": "book", "editionId": "edition", "packRevision": 1,
                    "segments": [{"segmentId": "s1", "text": "小船漂走了。"}]}
        raw = json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        digest = hashlib.sha256(raw).hexdigest()

        class Cursor:
            def execute(self, query, params):
                self.params = params

            def fetchone(self):
                return ("book", "edition", 1, digest, raw, digest)

        cur = Cursor()

        class Connection:
            def transaction(self):
                return nullcontext()

            def cursor(self):
                return nullcontext(cur)

        with patch.object(access, "_guardian", return_value=("member", "family")):
            book, edition, _ = access.authorized_simulation_scope(Connection(), "token", "child", "pack", "s1")
            self.assertEqual((book, edition.paragraphs[0].paragraph_id), ("book", "s1"))
            self.assertEqual(cur.params, ("pack", "family"))
            with self.assertRaises(ValueError):
                access.authorized_simulation_scope(Connection(), "token", "child", "pack", "other")
