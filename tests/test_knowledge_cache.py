import json
from dataclasses import replace
import unittest

from device.reader.dialogue.knowledge_cache import KnowledgeCache
from device.reader.dialogue.question_flow import UploadBinding
from device.reader.sync.https_client import AuthenticationError, ResponseValidationError, NetworkError
from test_question_sync import FakeResponse

MANIFEST = {"bookId": "book", "editionId": "ed", "packRevision": 1,
            "segments": [{"segmentId": "seg", "text": "荷叶挡住了纸船。"}]}
ENTRY = {"id": "qa", "segmentId": "seg", "questions": ["谁挡住了纸船"],
         "answer": "荷叶挡住了纸船。", "quote": "荷叶挡住了纸船。", "reviewReference": "review"}


class KnowledgeCacheTests(unittest.TestCase):
    def setUp(self):
        self.binding = UploadBinding("child", "book", "ed", 1, "profile", "pack")
        self.now = 10
        self.response = {"version": 1, "packId": "pack", "bookId": "book", "editionId": "ed",
                         "packRevision": 1, "entries": [ENTRY]}
        self.status = 200
        self.error = False
        self.sent = []

        def transport(method, url, headers, body, timeout):
            self.sent.append(json.loads(body))
            if self.error:
                raise OSError()
            return FakeResponse(self.status, json.dumps(self.response, ensure_ascii=False))

        self.cache = KnowledgeCache(":memory:", "https://example.invalid", lambda: "token",
            ttl=20, clock=lambda: self.now, transport=transport)

    def tearDown(self):
        self.cache.close()

    def test_refresh_offline_expiry_and_permission(self):
        self.assertEqual(self.cache.refresh(self.binding, MANIFEST), [ENTRY])
        self.assertEqual(self.sent, [{"profile_id": "profile", "pack_id": "pack"}])
        self.error = True
        with self.assertRaises(NetworkError):
            self.cache.refresh(self.binding, MANIFEST)
        self.assertEqual(self.cache.get(self.binding, authorized=True), (ENTRY,))
        self.now = 30
        self.assertEqual(self.cache.get(self.binding, authorized=True), ())
        self.now = 10
        self.error = False
        self.cache.refresh(self.binding, MANIFEST)
        self.assertEqual(self.cache.get(self.binding, authorized=False), ())
        self.assertEqual(self.cache.get(self.binding, authorized=True), ())

    def test_revocation_and_invalid_response_clear_cache(self):
        self.cache.refresh(self.binding, MANIFEST)
        self.status = 404
        with self.assertRaises(Exception):
            self.cache.refresh(self.binding, MANIFEST)
        self.assertEqual(self.cache.get(self.binding, authorized=True), ())
        self.status = 200
        self.cache.refresh(self.binding, MANIFEST)
        self.response = dict(self.response, packId="other")
        with self.assertRaises(ResponseValidationError):
            self.cache.refresh(self.binding, MANIFEST)
        self.assertEqual(self.cache.get(self.binding, authorized=True), ())

    def test_bad_citation_rejected(self):
        self.response["entries"] = [dict(ENTRY, quote="不存在的内容")]
        with self.assertRaises(ResponseValidationError):
            self.cache.refresh(self.binding, MANIFEST)

    def test_family_cache_isolated_from_free_and_other_deliveries(self):
        family = replace(self.binding, family_delivery_id="delivery")
        self.cache.refresh(family, MANIFEST)
        self.assertEqual(self.sent[-1]["delivery_id"], "delivery")
        self.assertEqual(self.cache.get(family, authorized=True), (ENTRY,))
        self.assertEqual(self.cache.get(self.binding, authorized=True), ())
        self.assertEqual(self.cache.get(replace(family, family_delivery_id="other"), authorized=True), ())
        with self.assertRaises(ValueError):
            self.cache.refresh(family, MANIFEST, delivery_id="other")
