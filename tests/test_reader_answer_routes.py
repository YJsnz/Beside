"""Authenticated reader-answer route with isolated authorization and provider fakes."""

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from software.server.app.ai.reader_qa import routes
from software.server.app.catalog import manifest_access

TOKEN = "A" * 43
MANIFEST = {"bookId": "b", "editionId": "e", "packRevision": 1,
            "segments": [{"segmentId": "s1", "text": "纸船落水了。"},
                         {"segmentId": "s2", "text": "风吹着纸船漂走。"},
                         {"segmentId": "s3", "text": "纸船靠岸了。"}]}
PAYLOAD = {"profile_id": "profile", "pack_id": "pack", "segment_id": "s2",
           "read_segment_ids": ["s1"], "question_text": "纸船为什么漂走？"}

class Connection:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True

class Provider:
    def __init__(self):
        self.calls = []

    async def __aenter__(self): return self
    async def __aexit__(self, *args): pass

    async def generate(self, messages, **kwargs):
        self.calls.append(messages)
        return {"text": '{"answer":"风吹着纸船漂走。","citation":"s2"}'}

class ReaderAnswerRouteTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.include_router(routes.router)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.connections = []
        self.provider = Provider()

        def connect():
            connection = Connection()
            self.connections.append(connection)
            return connection

        for target, value in (("manifest_routes._open_connection", connect),
                              ("credentials.authenticate_device", lambda *args: object()),
                              ("manifest_access.read_published_manifest", lambda *a, **k: json.dumps(MANIFEST).encode()),
                              ("make_provider", lambda: self.provider)):
            patcher = patch("software.server.app.ai.reader_qa.routes." + target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def post(self, payload=PAYLOAD, token=TOKEN):
        return self.client.post("/v1/reader/answer", json=payload, headers={"Authorization": "Bearer " + token})

    def test_answer_rechecks_authorization_and_limits_prompt(self):
        response = self.post()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.json()["text"], "风吹着纸船漂走。")
        self.assertEqual(len(self.connections), 2)
        self.assertTrue(all(c.closed for c in self.connections))
        self.assertNotIn("靠岸", self.provider.calls[0][1]["content"])

    def test_revocation_during_generation_suppresses_answer(self):
        with patch.object(routes.manifest_access, "read_published_manifest", side_effect=[
                json.dumps(MANIFEST).encode(), manifest_access.ManifestNotFound()]):
            response = self.post()
        self.assertEqual(response.status_code, 404)
        self.assertNotIn("风吹", response.text)

    def test_invalid_requests_and_auth_never_call_model(self):
        self.assertEqual(self.post(token="bad").status_code, 401)
        for changes in ({"read_segment_ids": ["unknown"]}, {"segment_id": "unknown"},
                        {"question_text": "问" * 501}, {"assignment_id": "a", "delivery_id": "d"},
                        {"read_segment_ids": ["s1", "s1"]}, {"extra": "x"}):
            with self.subTest(changes=changes):
                self.assertEqual(self.post(dict(PAYLOAD, **changes)).status_code, 400)
        self.assertEqual(self.provider.calls, [])
        with patch.object(routes.credentials, "authenticate_device", return_value=None):
            self.assertEqual(self.post().status_code, 401)

    def test_body_bounds_and_duplicate_keys(self):
        headers = {"Authorization": "Bearer " + TOKEN}
        self.assertEqual(self.client.post("/v1/reader/answer", content=b"x" * 8193, headers=headers).status_code, 413)
        self.assertEqual(self.client.post("/v1/reader/answer", content=b'{"a":1,"a":2}', headers=headers).status_code, 400)

    def test_main_app_registers_route(self):
        server = str(Path(__file__).resolve().parents[1] / "software/server")
        if server not in sys.path:
            sys.path.insert(0, server)
        from app.main import app
        self.assertIn("/v1/reader/answer", app.openapi()["paths"])

if __name__ == "__main__":
    unittest.main()
