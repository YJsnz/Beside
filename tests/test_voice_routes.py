"""Voice tickets authorize only the verified answer and its published narration."""

import json
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from software.server.app.ai.reader_qa import routes
from software.server.app.catalog import manifest_access
from tests.test_reader_answer_routes import Connection, MANIFEST, PAYLOAD, Provider, TOKEN


class VoiceRouteTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.include_router(routes.router)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.manifest = dict(MANIFEST, narrationId="voice-1")
        self.provider = Provider()
        self.calls = []

        async def stream(voice_id, text):
            self.calls.append((voice_id, text))
            yield b"ab" * 20000
            yield b"cd"

        for target, value in (
            ("manifest_routes._open_connection", Connection),
            ("credentials.authenticate_device", lambda *args: object()),
            ("manifest_access.read_published_manifest", lambda *a, **k: json.dumps(self.manifest).encode()),
            ("make_provider", lambda: self.provider),
            ("voice_provider.configured", lambda voice: voice == "voice-1"),
            ("voice_provider.stream_pcm", stream),
        ):
            p = patch("software.server.app.ai.reader_qa.routes." + target, value)
            p.start()
            self.addCleanup(p.stop)
        routes._tickets.clear()
        self.addCleanup(routes._tickets.clear)

    def answer(self, **changes):
        return self.client.post("/v1/reader/answer", json=dict(PAYLOAD, voice_id="voice-1", **changes),
                                headers={"Authorization": "Bearer " + TOKEN})

    def voice(self, ticket, voice="voice-1", token=TOKEN, **extra):
        return self.client.post("/v1/reader/voice",
            json=dict(voice_ticket=ticket, voice_id=voice, **extra),
            headers={"Authorization": "Bearer " + token})

    def ticket(self):
        result = self.answer().json()
        self.assertEqual(result["voice_id"], "voice-1")
        self.assertEqual(len(result["voice_ticket"]), 43)
        return result["voice_ticket"]

    def test_stream_frames_and_single_use(self):
        ticket = self.ticket()
        response = self.voice(ticket)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "application/octet-stream")
        self.assertEqual(response.headers["x-beside-voice-id"], "voice-1")
        self.assertEqual(response.headers["cache-control"], "no-store")
        raw = response.content
        frames = []
        while raw:
            size = int.from_bytes(raw[:4], "big")
            raw = raw[4:]
            if size == 0:
                self.assertEqual(raw, b"")
                break
            self.assertLessEqual(size, 32768)
            self.assertEqual(size % 2, 0)
            frames.append(raw[:size])
            raw = raw[size:]
        else:
            self.fail("missing end marker")
        self.assertEqual(b"".join(frames), b"ab" * 20000 + b"cd")
        self.assertEqual(self.calls, [("voice-1", "风吹着纸船漂走。")])
        self.assertEqual(self.voice(ticket).status_code, 404)

    def test_wrong_device_voice_and_text_rejected(self):
        ticket = self.ticket()
        self.assertEqual(self.voice(ticket, token="B" * 43).status_code, 404)
        self.assertEqual(self.voice(ticket, voice="voice-2").status_code, 404)
        self.assertEqual(self.voice(ticket, text="任意文本").status_code, 400)
        self.assertEqual(self.voice(ticket, token="bad").status_code, 401)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.voice(ticket).status_code, 200)

    def test_revocation_and_narration_change(self):
        ticket = self.ticket()
        with patch.object(routes.manifest_access, "read_published_manifest", side_effect=manifest_access.ManifestNotFound()):
            self.assertEqual(self.voice(ticket).status_code, 404)
        ticket = self.ticket()
        self.manifest["narrationId"] = "voice-2"
        self.assertEqual(self.voice(ticket).status_code, 404)
        self.assertEqual(self.calls, [])

    def test_credential_revoked(self):
        ticket = self.ticket()
        with patch.object(routes.credentials, "authenticate_device", return_value=None):
            self.assertEqual(self.voice(ticket).status_code, 401)
        self.assertEqual(self.calls, [])

    def test_no_ticket_without_matching_configured_voice(self):
        self.manifest["narrationId"] = "voice-2"
        self.assertNotIn("voice_ticket", self.answer().json())
        self.manifest["narrationId"] = "voice-1"
        with patch.object(routes.voice_provider, "configured", return_value=False):
            self.assertNotIn("voice_ticket", self.answer().json())

    def test_expiration_and_configuration_change(self):
        ticket = self.ticket()
        with patch.object(routes.time, "monotonic", return_value=float("inf")):
            self.assertEqual(self.voice(ticket).status_code, 404)
        ticket = self.ticket()
        with patch.object(routes.voice_provider, "configured", return_value=False):
            self.assertEqual(self.voice(ticket).status_code, 503)

    def test_invalid_pcm_never_has_end_marker(self):
        async def invalid(*args):
            yield b"ab"
            yield b"x"

        async def collect():
            frames = []
            with self.assertRaises(ValueError):
                async for frame in routes._voice_frames("voice-1", "text"):
                    frames.append(frame)
            self.assertEqual(frames, [b"\x00\x00\x00\x02ab"])

        import asyncio
        with patch.object(routes.voice_provider, "stream_pcm", invalid):
            asyncio.run(collect())


if __name__ == "__main__":
    unittest.main()
