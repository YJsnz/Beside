"""Connect device transport to the real FastAPI route using synthetic content."""

import json
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from device.reader.dialogue.dynamic_client import DynamicAnswerClient
from device.reader.dialogue.evidence import RetrievalStatus
from device.reader.dialogue.pending_questions import PendingQuestionStore
from device.reader.dialogue.spoken_question import handle_spoken_question
from software.server.app.ai.reader_qa import routes
from test_dynamic_answer_client import ChineseReader
from test_question_sync import FakeResponse
from test_reader_answer_routes import Connection, Provider
from test_spoken_question import Recognizer, Microphone, endpoint, make_binding


class ReaderDynamicEndToEndTests(unittest.TestCase):
    def test_device_to_authorized_model_and_playback(self):
        manifest = {"bookId": "book-1", "editionId": "ed-1", "packRevision": 3,
                    "segments": [{"segmentId": "seg-1", "text": "风吹着纸船漂走。"},
                                 {"segmentId": "seg-2", "text": "纸船靠岸了。"}]}
        provider = Provider()
        async def generate(messages, **kwargs):
            self.assertNotIn("靠岸", messages[1]["content"])
            return {"text": '{"answer":"风吹着纸船漂走。","citation":"seg-1"}'}
        provider.generate = generate
        app = FastAPI()
        app.include_router(routes.router)
        with patch.object(routes.manifest_routes, "_open_connection", side_effect=Connection), \
             patch.object(routes.credentials, "authenticate_device", return_value=object()), \
             patch.object(routes.manifest_access, "read_published_manifest", return_value=json.dumps(manifest).encode()), \
             patch.object(routes, "make_provider", return_value=provider), TestClient(app) as http:
            def transport(method, url, headers, body, timeout):
                reply = http.request(method, "/v1/reader/answer", headers=headers, content=body)
                return FakeResponse(reply.status_code, reply.content)

            client = DynamicAnswerClient("https://example.invalid", lambda: "A" * 43, transport=transport)
            reader, store, played = ChineseReader(), PendingQuestionStore(":memory:"), []
            try:
                result = handle_spoken_question(reader, Recognizer("纸船为什么漂走"), Microphone(),
                    event_id="event", pending_store=store, upload_binding=make_binding(), knowledge_entries=[],
                    endpoint_factory=endpoint, dynamic_client=client, play_answer=lambda flow: played.append(flow.answer))
                self.assertEqual(result.flow.status, RetrievalStatus.ANSWERED)
                self.assertEqual(played, ["风吹着纸船漂走。"])
                self.assertTrue(reader.is_playing)
                self.assertIsNone(store.get("event"))
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
