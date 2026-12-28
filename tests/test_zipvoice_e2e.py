"""Opt-in local ZipVoice integration; uses synthetic text and simulated output."""

import json
import os
from pathlib import Path
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from device.reader.dialogue.dynamic_client import DynamicAnswerClient
from device.reader.dialogue.pending_questions import PendingQuestionStore
from device.reader.dialogue.prepared_voice import make_hybrid_answer_player
from device.reader.dialogue.spoken_question import handle_spoken_question
from software.server.app.ai.reader_qa import routes, zipvoice_engine
from test_dynamic_answer_client import ChineseReader
from test_question_sync import FakeResponse
from test_reader_answer_routes import Connection, Provider
from test_spoken_question import Recognizer, Microphone, endpoint, make_binding


@unittest.skipUnless(os.environ.get("BESIDE_TEST_ZIPVOICE") == "1", "opt-in local ZipVoice required")
class LocalZipVoiceEndToEndTests(unittest.TestCase):
    def test_cold_and_cached_turn(self):
        voice = os.environ.get("BESIDE_TTS_VOICE_ID")
        self.assertEqual(os.environ.get("BESIDE_TTS_BACKEND"), "zipvoice")
        self.assertTrue(voice and zipvoice_engine.configured(voice), "local ZipVoice configuration unavailable")
        manifest = {"bookId": "book-1", "editionId": "ed-1", "packRevision": 3,
                    "narrationId": voice,
                    "segments": [{"segmentId": "seg-1", "text": "风吹着纸船漂走。"},
                                 {"segmentId": "seg-2", "text": "纸船靠岸了。"}]}
        reader = ChineseReader()
        reader.manifest["narrationId"] = voice
        reader.installed_pack = SimpleNamespace(root=Path("."), manifest=dict(reader.manifest, assets=[]))
        model = Provider()
        async def generate(messages, **kwargs):
            model.calls.append(messages)
            return {"text": '{"answer":"风吹着纸船漂走。","citation":"seg-1"}'}
        model.generate = generate
        app = FastAPI()
        app.include_router(routes.router)
        store = PendingQuestionStore(":memory:")
        self.addCleanup(store.close)
        routes._tickets.clear()
        self.addCleanup(routes._tickets.clear)
        tickets, voice_requests, writes = [], [], []
        start = 0.0

        class Output:
            def __init__(self, **kwargs):
                self.rate = kwargs["sample_rate"]
            def write(self, pcm):
                if self.rate == 24000 and len(writes) < len(tickets):
                    writes.append((time.perf_counter() - start) * 1000)
                self_test.assertTrue(pcm and reader.is_paused)
            def close(self):
                pass
            def abort(self):
                self_test.fail("unexpected output abort")
        self_test = self
        with patch.object(routes.manifest_routes, "_open_connection", side_effect=Connection), \
             patch.object(routes.credentials, "authenticate_device", return_value=object()), \
             patch.object(routes.manifest_access, "read_published_manifest", return_value=json.dumps(manifest).encode()), \
             patch.object(routes, "make_provider", return_value=model), \
             patch.object(zipvoice_engine, "_model", None), \
             patch.object(zipvoice_engine, "_model_settings", None), \
             patch.object(zipvoice_engine, "_reference", None), TestClient(app) as http:
            def transport(method, url, headers, body, timeout):
                path = "/v1/reader/" + url.rsplit("/", 1)[-1]
                response = http.request(method, path, headers=headers, content=body)
                if path.endswith("/answer"):
                    tickets.append(response.json()["voice_ticket"])
                else:
                    voice_requests.append(json.loads(body))
                return FakeResponse(response.status_code, response.content, {
                    "Content-Type": response.headers.get("content-type", ""),
                    "X-Beside-Voice-Id": response.headers.get("x-beside-voice-id", "")})
            client = DynamicAnswerClient("https://example.invalid", lambda: "A" * 43,
                                         transport=transport, voice_id=voice)
            player = make_hybrid_answer_player(reader, voice_id=voice,
                remote_voice=client.voice_synthesizer, output_factory=Output)
            elapsed = []
            for index in range(2):
                start = time.perf_counter()
                result = handle_spoken_question(reader, Recognizer("纸船为什么漂走"), Microphone(),
                    event_id=f"zipvoice-{index}", pending_store=store, upload_binding=make_binding(),
                    knowledge_entries=[], endpoint_factory=endpoint, dynamic_client=client, play_answer=player)
                elapsed.append((time.perf_counter() - start) * 1000)
                self.assertEqual(result.playback_status, "played")
                self.assertTrue(reader.is_playing)
            self.assertNotEqual(*tickets)
            self.assertEqual(len(voice_requests), 1)
            self.assertEqual(len(writes), 2)
            print(f"Local ZipVoice cold/cache first output {writes[0]:.1f}/{writes[1]:.1f} ms, "
                  f"total {elapsed[0]:.1f}/{elapsed[1]:.1f} ms (TestClient buffered, simulated output)")


if __name__ == "__main__":
    unittest.main()
