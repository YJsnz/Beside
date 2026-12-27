from contextlib import nullcontext
import json
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from software.server.app.ai.reader_qa import routes
from device.reader.dialogue.knowledge_cache import KnowledgeCache
from device.reader.dialogue.evidence import EvidenceIndex, RetrievalStatus
from device.reader.dialogue.question_flow import UploadBinding
from test_knowledge_cache import MANIFEST, ENTRY
from test_question_sync import FakeResponse


class Cursor:
    def __init__(self, rows):
        self.rows = rows
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def execute(self, sql, params):
        assert "k.pack_id=%s" in sql and params == ("pack", 1001)
    def fetchall(self): return self.rows


class Connection:
    def __init__(self, rows):
        self.rows = rows
    def transaction(self): return nullcontext()
    def cursor(self): return Cursor(self.rows)
    def close(self): pass


class KnowledgeRouteTests(unittest.TestCase):
    def setUp(self):
        self.rows = [("qa", "seg", ENTRY["answer"], ENTRY["quote"], MANIFEST["segments"][0]["text"],
                      "review", ENTRY["questions"])]
        app = FastAPI()
        app.include_router(routes.router)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        for target, value in (
            ("manifest_routes._open_connection", lambda: Connection(self.rows)),
            ("credentials.authenticate_device", lambda *a: object()),
            ("manifest_access.read_published_manifest", lambda *a, **k: json.dumps(MANIFEST).encode())):
            patcher = patch("software.server.app.ai.reader_qa.routes." + target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_export_refresh_and_removal_end_to_end(self):
        def transport(method, url, headers, body, timeout):
            response = self.client.post("/v1/reader/knowledge", headers=headers, content=body)
            return FakeResponse(response.status_code, response.content)

        cache = KnowledgeCache(":memory:", "https://example.invalid", lambda: "A" * 43, transport=transport)
        binding = UploadBinding("child", "book", "ed", 1, "profile", "pack")
        try:
            result = cache.refresh(binding, MANIFEST)
            self.assertEqual(result, [ENTRY])
            self.assertEqual(cache.get(binding, authorized=True), (ENTRY,))
            index = EvidenceIndex(MANIFEST["segments"], cache.get(binding, authorized=True),
                                  default_book_id="book", default_edition_id="ed")
            answer = index.retrieve_spoken(query="谁挡住了纸船", current_segment_id="seg", book_id="book",
                                           edition_id="ed", visible_segment_ids=[])
            self.assertEqual(answer.status, RetrievalStatus.ANSWERED)
            self.rows.clear()
            self.assertEqual(cache.refresh(binding, MANIFEST), [])
            self.assertEqual(cache.get(binding, authorized=True), ())
        finally:
            cache.close()

    def test_auth_scope_and_source_mismatch(self):
        headers = {"Authorization": "Bearer " + "A" * 43}
        payload = {"profile_id": "profile", "pack_id": "pack"}
        self.assertEqual(self.client.post("/v1/reader/knowledge", json=payload).status_code, 401)
        self.assertEqual(self.client.post("/v1/reader/knowledge", headers=headers,
            json=dict(payload, assignment_id="a", delivery_id="d")).status_code, 400)
        with patch.object(routes.manifest_access, "read_published_manifest",
                          side_effect=routes.manifest_access.ManifestNotFound()):
            self.assertEqual(self.client.post("/v1/reader/knowledge", headers=headers, json=payload).status_code, 404)
        self.rows[0] = (*self.rows[0][:4], "different source", *self.rows[0][5:])
        self.assertEqual(self.client.post("/v1/reader/knowledge", headers=headers, json=payload).status_code, 503)
