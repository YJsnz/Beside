"""Device dynamic answering uses scoped text and protects reading state."""

import json
from dataclasses import replace
import unittest

from device.reader.dialogue.dynamic_client import DynamicAnswerClient
from device.reader.dialogue.evidence import RetrievalStatus
from device.reader.dialogue.pending_questions import PendingQuestionStore
from device.reader.dialogue.question_flow import QuestionFlowStateError, UploadBindingMismatchError
from device.reader.dialogue.spoken_question import handle_spoken_question
from device.reader.sync import https_client as https
from test_question_sync import FakeResponse
from test_spoken_question import Reader, Recognizer, Microphone, endpoint, make_binding


class ChineseReader(Reader):
    def __init__(self):
        super().__init__()
        self._manifest = {"bookId": "book-1", "editionId": "ed-1", "packRevision": 3,
            "segments": [{"segmentId": "seg-1", "text": "风吹着纸船漂走。"},
                         {"segmentId": "seg-2", "text": "纸船靠岸了。"}]}

    @property
    def coverage(self):
        return {}


def response(status="answered", text="风吹着纸船漂走。", citations=None):
    return FakeResponse(body=json.dumps({"status": status, "text": text,
        "citations": ["seg-1"] if citations is None else citations, "elapsed_ms": 20}, ensure_ascii=False))


class DynamicClientTests(unittest.TestCase):
    def setUp(self):
        self.reader = ChineseReader()
        self.binding = make_binding()
        self.store = PendingQuestionStore(":memory:")
        self.addCleanup(self.store.close)
        self.requests = []

    def client(self, reply=None, action=None):
        def transport(method, url, headers, body, timeout):
            self.requests.append((method, url, headers, json.loads(body), timeout))
            if action:
                action()
            return reply or response()
        return DynamicAnswerClient("https://example.invalid/prefix", lambda: "test-token", transport=transport)

    def ask_spoken(self, client, play=None):
        return handle_spoken_question(self.reader, Recognizer("纸船为什么漂走"), Microphone(),
            event_id="turn-1", pending_store=self.store, upload_binding=self.binding,
            knowledge_entries=[], endpoint_factory=endpoint, dynamic_client=client, play_answer=play)

    def test_dynamic_answer_playback_and_minimal_payload(self):
        played = []
        def play(flow):
            self.assertTrue(self.reader.is_paused)
            played.append(flow.answer)
        result = self.ask_spoken(self.client(), play)
        self.assertEqual(result.flow.status, RetrievalStatus.ANSWERED)
        self.assertEqual(played, ["风吹着纸船漂走。"])
        self.assertTrue(self.reader.is_playing)
        self.assertIsNone(self.store.get("turn-1"))
        method, url, headers, data, _ = self.requests[0]
        self.assertEqual((method, url), ("POST", "https://example.invalid/prefix/v1/reader/answer"))
        self.assertEqual(data["assignment_id"], "assignment-1")
        self.assertNotIn("child_id", data)
        self.assertNotIn("segments", data)
        self.assertEqual(headers["Authorization"], "Bearer test-token")

    def test_failure_or_invalid_evidence_preserves_pending(self):
        for reply in (response("pending", None, []), response(text="纸船靠岸了。", citations=["seg-2"]),
                      FakeResponse(status=302), FakeResponse(body=b"invalid")):
            with self.subTest(reply=reply):
                result = self.ask_spoken(self.client(reply))
                self.assertEqual(result.flow.status, RetrievalStatus.PENDING)
                self.assertEqual(self.store.get("turn-1").question, "纸船为什么漂走")
                self.assertTrue(self.reader.is_playing)

    def test_switch_during_request_discards_result(self):
        client = self.client(action=lambda: self.reader.switch_child())
        with self.assertRaises(QuestionFlowStateError):
            self.ask_spoken(client)
        self.assertIsNone(self.store.get("turn-1"))
        self.assertFalse(self.reader.is_playing)

    def test_binding_and_configuration_fail_closed(self):
        with self.assertRaises(UploadBindingMismatchError):
            self.client().ask(self.reader, make_binding(child_id="other"), "为什么？")
        self.assertEqual(self.requests, [])
        with self.assertRaises(https.ClientConfigurationError):
            DynamicAnswerClient("http://example.invalid", lambda: "token")

    def test_family_scope_is_sent_and_conflicting_source_is_rejected(self):
        binding = replace(self.binding, assignment_id=None, family_delivery_id="delivery")
        client = self.client()
        client.ask(self.reader, binding, "纸船为什么漂走")
        self.assertEqual(self.requests[0][3]["delivery_id"], "delivery")
        self.assertNotIn("assignment_id", self.requests[0][3])
        client.delivery_id = "other"
        with self.assertRaises(https.RequestValidationError):
            client.ask(self.reader, binding, "纸船为什么漂走")
        self.assertEqual(len(self.requests), 1)

    def test_verified_rewrite_keeps_source_evidence_and_rejects_invalid_envelopes(self):
        payload = {"status": "answered", "text": "因为风吹着它，纸船才漂走了。",
                   "citations": ["seg-1"], "elapsed_ms": 25, "answer_kind": "grounded_rewrite"}
        def reply(data):
            return FakeResponse(body=json.dumps(data, ensure_ascii=False))
        result = self.client(reply(payload)).ask(self.reader, self.binding, "纸船为什么漂走")
        self.assertEqual(result.retrieval.answer, payload["text"])
        self.assertEqual(result.retrieval.matches[0].quote, "风吹着纸船漂走。")
        for changes in ({"answer_kind": "unknown"}, {"citations": ["seg-2"]},
                        {"text": "纸船\n漂走"}, {"status": "pending"}):
            with self.subTest(changes=changes), self.assertRaises(https.ResponseValidationError):
                self.client(reply(dict(payload, **changes))).ask(self.reader, self.binding, "问题")
        legacy = dict(payload)
        del legacy["answer_kind"]
        with self.assertRaises(https.ResponseValidationError):
            self.client(reply(legacy)).ask(self.reader, self.binding, "问题")

    def test_oversized_context_falls_back_without_network(self):
        self.reader._manifest["segments"][0]["text"] = "风" * 2401
        result = self.ask_spoken(self.client())
        self.assertEqual(result.flow.status, RetrievalStatus.PENDING)
        self.assertEqual(self.requests, [])
        self.assertIsNotNone(self.store.get("turn-1"))

if __name__ == "__main__":
    unittest.main()
