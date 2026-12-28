"""Synthetic READ-77 integration through real routes and the hybrid player."""

import json
import os
from pathlib import Path
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from device.reader.dialogue.dynamic_client import DynamicAnswerClient
from device.reader.dialogue.pending_questions import PendingQuestionStore
from device.reader.dialogue.prepared_voice import make_hybrid_answer_player
from device.reader.dialogue.spoken_question import handle_spoken_question
from software.server.app.ai.reader_qa import routes
from test_dynamic_answer_client import ChineseReader
from test_question_sync import FakeResponse
from test_reader_answer_routes import Connection, Provider
from test_spoken_question import Recognizer, Microphone, endpoint, make_binding


class SyntheticStream(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield b"\x12\x34" * 1600
        yield b"\x12\x34" * 1600


class VoiceEndToEndTests(unittest.TestCase):
    def test_two_turns_new_tickets_reuse_complete_audio(self):
        manifest = {"bookId": "book-1", "editionId": "ed-1", "packRevision": 3,
                    "narrationId": "voice-1",
                    "segments": [{"segmentId": "seg-1", "text": "风吹着纸船漂走。"},
                                 {"segmentId": "seg-2", "text": "纸船靠岸了。"}]}
        reader = ChineseReader()
        reader.manifest["narrationId"] = "voice-1"
        reader.installed_pack = SimpleNamespace(root=Path("."), manifest=dict(reader.manifest, assets=[]))
        model = Provider()
        async def generate(messages, **kwargs):
            model.calls.append(messages)
            return {"text": '{"answer":"风吹着纸船漂走。","citation":"seg-1"}'}
        model.generate = generate
        upstream_calls = []
        def upstream(request):
            upstream_calls.append(json.loads(request.content))
            return httpx.Response(200, headers={"content-type": "audio/pcm"}, stream=SyntheticStream())
        original_client = httpx.AsyncClient
        def speech_client(**kwargs):
            return original_client(transport=httpx.MockTransport(upstream), **kwargs)
        env = {"BESIDE_TTS_URL": "https://speech.example.test/v1/audio/speech",
               "BESIDE_TTS_KEY": "test-key", "BESIDE_TTS_MODEL": "test-model",
               "BESIDE_TTS_VOICE": "licensed-test-voice", "BESIDE_TTS_VOICE_ID": "voice-1"}
        app = FastAPI()
        app.include_router(routes.router)
        store = PendingQuestionStore(":memory:")
        self.addCleanup(store.close)
        routes._tickets.clear()
        self.addCleanup(routes._tickets.clear)
        tickets, voice_requests, first_write = [], [], []
        start = 0.0
        class Output:
            def __init__(self, **kwargs):
                pass
            def write(self, pcm):
                if pcm.startswith(b"\x12\x34") and len(first_write) < len(tickets):
                    first_write.append((time.perf_counter() - start) * 1000)
                self_test.assertTrue(reader.is_paused)
            def close(self):
                pass
            def abort(self):
                self_test.fail("unexpected playback abort")
        self_test = self
        with patch.dict(os.environ, env), \
             patch.object(routes.manifest_routes, "_open_connection", side_effect=Connection), \
             patch.object(routes.credentials, "authenticate_device", return_value=object()), \
             patch.object(routes.manifest_access, "read_published_manifest", return_value=json.dumps(manifest).encode()), \
             patch.object(routes, "make_provider", return_value=model), \
             patch.object(routes.voice_provider.httpx, "AsyncClient", speech_client), TestClient(app) as http:
            def transport(method, url, headers, body, timeout):
                path = "/v1/reader/" + url.rsplit("/", 1)[-1]
                data = json.loads(body)
                response = http.request(method, path, headers=headers, content=body)
                if path.endswith("/answer"):
                    tickets.append(response.json()["voice_ticket"])
                else:
                    voice_requests.append(data)
                return FakeResponse(response.status_code, response.content, {"Content-Type": response.headers.get("content-type", ""), "X-Beside-Voice-Id": response.headers.get("x-beside-voice-id", "")})
            client = DynamicAnswerClient("https://example.invalid", lambda: "A" * 43,
                                         transport=transport, voice_id="voice-1")
            player = make_hybrid_answer_player(reader, voice_id="voice-1",
                remote_voice=client.voice_synthesizer, output_factory=Output)
            elapsed = []
            for index in range(2):
                start = time.perf_counter()
                result = handle_spoken_question(reader, Recognizer("纸船为什么漂走"), Microphone(),
                    event_id=f"event-{index}", pending_store=store, upload_binding=make_binding(),
                    knowledge_entries=[], endpoint_factory=endpoint, dynamic_client=client, play_answer=player)
                elapsed.append((time.perf_counter() - start) * 1000)
                self.assertEqual(result.playback_status, "played")
                self.assertTrue(reader.is_playing)
            self.assertEqual(len(tickets), 2)
            self.assertNotEqual(*tickets)
            self.assertEqual(len(voice_requests), 1)
            self.assertEqual(voice_requests[0]["voice_ticket"], tickets[0])
            self.assertEqual(len(upstream_calls), 1)
            self.assertEqual(upstream_calls[0]["input"], "风吹着纸船漂走。")
            self.assertEqual(len(model.calls), 2)
            self.assertEqual(len(first_write), 2)
            print(f"模拟端到端首块 {first_write[0]:.1f} ms，缓存命中首块 {first_write[1]:.1f} ms，"
                  f"两次总耗时 {elapsed[0]:.1f}/{elapsed[1]:.1f} ms")


if __name__ == "__main__":
    unittest.main()
