"""Connect device transport to the real FastAPI route using synthetic content."""

import json
import unittest
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from device.reader.dialogue.dynamic_client import DynamicAnswerClient
from device.reader.dialogue.evidence import RetrievalStatus
from device.reader.dialogue.pending_questions import PendingQuestionStore
from device.reader.dialogue.spoken_question import handle_spoken_question
from device.reader.dialogue.tts_answer_player import TtsAnswerPlayer, current_answer_guard
from device.reader.speech.sherpa_tts import PcmSpeech
from software.server.app.ai.reader_qa import routes
from test_dynamic_answer_client import ChineseReader
from test_question_sync import FakeResponse
from test_reader_answer_routes import Connection, Provider
from test_spoken_question import Recognizer, Microphone, endpoint, make_binding


class ReaderDynamicEndToEndTests(unittest.TestCase):
    def test_verified_rewrite_is_synthesized_and_reading_resumes(self):
        manifest = {"bookId": "book-1", "editionId": "ed-1", "packRevision": 3,
                    "segments": [{"segmentId": "seg-1", "text": "风吹着纸船漂走。"},
                                 {"segmentId": "seg-2", "text": "纸船靠岸了。"}]}
        provider = Provider()
        replies = iter(['{"answer":"因为风吹着它，纸船才漂走了。","citation":"seg-1"}',
                        '{"supported":true}'])
        async def generate(messages, **kwargs):
            return {"text": next(replies)}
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
            reader, store = ChineseReader(), PendingQuestionStore(":memory:")
            tts, output = Mock(spec=["synthesize"]), Mock()
            tts.synthesize.return_value = PcmSpeech(16000, b"\x01\x00" * 400)
            output.close.side_effect = lambda: self.assertTrue(reader.is_paused)
            player = TtsAnswerPlayer(tts, is_current=current_answer_guard(reader), output_factory=lambda **kw: output)
            try:
                result = handle_spoken_question(reader, Recognizer("纸船为什么漂走"), Microphone(),
                    event_id="event", pending_store=store, upload_binding=make_binding(), knowledge_entries=[],
                    endpoint_factory=endpoint, dynamic_client=client, play_answer=player)
                self.assertEqual(result.flow.answer, "因为风吹着它，纸船才漂走了。")
                tts.synthesize.assert_called_once_with(result.flow.answer)
                output.close.assert_called_once()
                self.assertTrue(reader.is_playing)
            finally:
                store.close()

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
