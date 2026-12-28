"""Remote voice authorization, streaming and bounded cache regression tests."""
from dataclasses import replace
import io
import json
from types import SimpleNamespace
import unittest

from device.reader.dialogue.dynamic_client import DynamicAnswerClient
from device.reader.dialogue.remote_voice import BoundRemoteTts, MAX_FRAME
from device.reader.dialogue.tts_answer_player import TtsAnswerPlayer
from device.reader.speech.sherpa_tts import TtsError
from device.reader.sync import https_client as https
from test_dynamic_answer_client import ChineseReader
from test_spoken_question import make_binding

VOICE = "approved-storyteller-reference-v1"
TICKET = "A" * 43

class Response(io.BytesIO):
    def __init__(self, body, status=200, headers=None):
        super().__init__(body)
        self.status = status
        self.headers = headers if headers is not None else {
            "Content-Type": "application/octet-stream", "X-Beside-Voice-Id": VOICE}

def frame(pcm):
    return len(pcm).to_bytes(4, "big") + pcm

class RemoteVoiceTests(unittest.TestCase):
    def setUp(self):
        self.reader = ChineseReader()
        self.reader._manifest["narrationId"] = VOICE
        self.binding = make_binding()
        self.calls = []
        self.audio = frame(b"abcd") + frame(b"efgh") + bytes(4)
        self.headers = None
        self.status = 200
        self.answer_extra = {"voice_ticket": TICKET, "voice_id": VOICE}
        self.responses = []
        def transport(method, url, headers, body, timeout):
            data = json.loads(body)
            self.calls.append((method, url, headers, data))
            if url.endswith("/answer"):
                response = Response(json.dumps({"status": "answered", "text": "风吹着纸船漂走。",
                    "citations": ["seg-1"], "elapsed_ms": 20, **self.answer_extra},
                    ensure_ascii=False).encode())
            else:
                response = Response(self.audio, self.status, self.headers)
            self.responses.append(response)
            return response
        self.client = DynamicAnswerClient("https://example.invalid/prefix", lambda: "token",
                                          transport=transport, voice_id=VOICE)

    def flow(self):
        result = self.client.ask(self.reader, self.binding, "纸船为什么漂走")
        snapshot = __import__("device.reader.dialogue.question_flow", fromlist=["_capture_reader_state"])._capture_reader_state(self.reader)
        return SimpleNamespace(child_id=snapshot.child_id, book_id=snapshot.book_id,
            edition_id=snapshot.edition_id, pack_revision=snapshot.pack_revision,
            session_id=snapshot.session_id, segment_id=snapshot.current_segment_id,
            upload_binding=self.binding, answer=result.retrieval.answer, retrieval=result.retrieval,
            dynamic_voice=result.voice, is_answered=True)

    def chunks(self, flow):
        return list(self.client.voice_synthesizer.chunks(flow))

    def test_stream_and_fresh_authorization_for_cache(self):
        first = self.flow()
        self.assertEqual(self.calls[0][3]["voice_id"], VOICE)
        chunks = self.chunks(first)
        self.assertEqual([c.pcm for c in chunks], [b"abcd", b"efgh"])
        self.assertEqual([c.sample_rate for c in chunks], [24000, 24000])
        method, url, headers, body = self.calls[1]
        self.assertEqual((method, url), ("POST", "https://example.invalid/prefix/v1/reader/voice"))
        self.assertEqual(headers["Authorization"], "Bearer token")
        self.assertEqual(body, {"voice_ticket": TICKET, "voice_id": VOICE})
        with self.assertRaises(https.ResponseValidationError):
            self.chunks(first)
        second = self.flow()
        self.assertEqual([c.pcm for c in self.chunks(second)], [b"abcdefgh"])
        self.assertEqual(len(self.calls), 3)
        self.assertTrue(all(r.closed for r in self.responses))

    def test_scope_and_result_identity(self):
        flow = self.flow()
        for attr, value in (("session_id", "other"), ("child_id", "other"), ("pack_revision", 99),
                            ("segment_id", "other"), ("answer", "changed"),
                            ("upload_binding", replace(self.binding, assignment_id="other")),
                            ("retrieval", object())):
            altered = SimpleNamespace(**vars(flow))
            setattr(altered, attr, value)
            with self.subTest(attr=attr), self.assertRaises(https.ResponseValidationError):
                self.chunks(altered)
        self.assertEqual(len(self.calls), 1)

    def test_invalid_or_missing_ticket(self):
        for extra in ({"voice_ticket": "bad", "voice_id": VOICE}, {"voice_ticket": TICKET},
                      {"voice_ticket": TICKET, "voice_id": "other"}):
            self.answer_extra = extra
            with self.subTest(extra=extra), self.assertRaises(https.ResponseValidationError):
                self.flow()
        self.answer_extra = {}
        flow = self.flow()
        self.assertIsNone(flow.dynamic_voice)
        with self.assertRaises(https.ResponseValidationError):
            self.chunks(flow)

    def test_bad_stream_never_cached(self):
        for audio in (b"", bytes(4), frame(b"abc"), frame(b"ab") + b"\0",
                      (MAX_FRAME + 2).to_bytes(4, "big"), frame(b"ab") + bytes(4) + b"x"):
            self.audio = audio
            with self.subTest(audio=audio[:10]), self.assertRaises(https.ResponseValidationError):
                self.chunks(self.flow())
            self.assertFalse(self.client.voice_synthesizer.cache)
            self.assertTrue(self.responses[-1].closed)

    def test_status_and_headers_fail_closed(self):
        for status, headers in ((302, None), (403, None), (200, {"Content-Type": "text/plain"}),
                                (200, {"Content-Type": "application/octet-stream", "X-Beside-Voice-Id": "other"})):
            self.status, self.headers = status, headers
            with self.subTest(status=status, headers=headers), self.assertRaises(https.ReadingSyncError):
                self.chunks(self.flow())
            self.assertTrue(self.responses[-1].closed)
            self.assertFalse(self.client.voice_synthesizer.cache)

    def test_playback_starts_before_end_and_closes_on_switch(self):
        flow = self.flow()
        writes = []
        state = [True]
        class Output:
            def __init__(self, **kwargs):
                pass
            def write(self, pcm):
                writes.append(pcm)
                state[0] = False
            def abort(self):
                writes.append("abort")
            def close(self):
                writes.append("close")
        player = TtsAnswerPlayer(BoundRemoteTts(self.client.voice_synthesizer, flow),
                                is_current=lambda _: state[0], output_factory=Output)
        from device.reader.dialogue.question_flow import QuestionFlowStateError
        with self.assertRaises(QuestionFlowStateError):
            player(flow)
        self.assertEqual(writes, [b"abcd", "abort"])
        self.assertTrue(self.responses[-1].closed)
        self.assertFalse(self.client.voice_synthesizer.cache)

    def test_partial_stream_error_is_reported_as_started(self):
        self.audio = frame(b"abcd") + b"\0"
        flow = self.flow()
        class Output:
            def __init__(self, **kwargs): pass
            def write(self, pcm): pass
            def abort(self): pass
            def close(self): pass
        player = TtsAnswerPlayer(BoundRemoteTts(self.client.voice_synthesizer, flow),
                                is_current=lambda _: True, output_factory=Output)
        with self.assertRaises(TtsError) as caught:
            player(flow)
        self.assertTrue(caught.exception.started)
        self.assertFalse(self.client.voice_synthesizer.cache)

if __name__ == "__main__":
    unittest.main()
