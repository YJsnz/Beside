"""Deterministic PCM endpoint tests and optional K1 sample validation."""

import os
from pathlib import Path
import struct
import sys
import unittest
import wave

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from device.reader.speech.endpoint import EndpointConfig, EndpointState, SpeechEndpoint


def frames(amplitude, count):
    return struct.pack("<h", amplitude) * 320 * count


CONFIG = EndpointConfig(rms_threshold=300, preroll_ms=40, min_voice_ms=60,
                        silence_ms=80, wait_ms=400, max_speech_ms=400)


class EndpointTests(unittest.TestCase):
    def test_preroll_voice_and_silence_with_arbitrary_chunks(self):
        data = frames(0, 5) + frames(1000, 4) + frames(0, 6) + frames(1000, 2)
        expected = frames(0, 2) + frames(1000, 4) + frames(0, 4)
        for size in (2, 222, 640, 3200, len(data)):
            with self.subTest(size=size):
                endpoint = SpeechEndpoint(CONFIG)
                output = bytearray()
                for pos in range(0, len(data), size):
                    update = endpoint.feed(data[pos:pos + size])
                    output.extend(update.pcm)
                    if update.terminal:
                        break
                self.assertEqual(endpoint.state, EndpointState.COMPLETE)
                self.assertEqual(bytes(output), expected)
                with self.assertRaises(ValueError):
                    endpoint.feed(b"ab")
                self.assertEqual(endpoint.finish().pcm, b"")

    def test_clicks_do_not_start_and_wait_times_out(self):
        endpoint = SpeechEndpoint(CONFIG)
        update = endpoint.feed((frames(1000, 2) + frames(0, 1)) * 7)
        self.assertEqual(update.state, EndpointState.NO_SPEECH)
        self.assertEqual(update.pcm, b"")

    def test_limit_and_manual_finish(self):
        endpoint = SpeechEndpoint(CONFIG)
        update = endpoint.feed(frames(1000, 30))
        self.assertEqual(update.state, EndpointState.LIMIT)
        self.assertEqual(len(update.pcm), 20 * 640)
        endpoint = SpeechEndpoint(CONFIG)
        endpoint.feed(frames(1000, 3) + b"ab")
        self.assertEqual(endpoint.finish().pcm, b"ab")
        self.assertEqual(endpoint.state, EndpointState.COMPLETE)
        self.assertEqual(SpeechEndpoint(CONFIG).finish().state, EndpointState.NO_SPEECH)

    def test_invalid_input_and_configuration(self):
        for kwargs in ({"rms_threshold": 0}, {"min_voice_ms": 21},
                       {"wait_ms": 0}, {"max_speech_ms": 30000}, {"silence_ms": True}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                EndpointConfig(**kwargs)
        endpoint = SpeechEndpoint(CONFIG)
        for data in (b"x", bytearray(b"ab"), None):
            with self.assertRaises(ValueError):
                endpoint.feed(data)
        self.assertEqual(endpoint.feed(b"").state, EndpointState.WAITING)

    def test_threshold_and_silence_reset(self):
        endpoint = SpeechEndpoint(CONFIG)
        self.assertEqual(endpoint.feed(frames(299, 3)).state, EndpointState.WAITING)
        self.assertEqual(endpoint.feed(frames(300, 3)).state, EndpointState.SPEECH)
        self.assertEqual(endpoint.feed(frames(0, 3)).state, EndpointState.SPEECH)
        self.assertEqual(endpoint.feed(frames(300, 1)).state, EndpointState.SPEECH)
        self.assertEqual(endpoint.feed(frames(0, 4)).state, EndpointState.COMPLETE)


@unittest.skipUnless(os.environ.get("BESIDE_ZIPFORMER_ROOT"), "K1 sample required")
class SampleTests(unittest.TestCase):
    def test_official_sample_endpoint_is_chunk_independent(self):
        root = Path(os.environ["BESIDE_ZIPFORMER_ROOT"])
        with wave.open(str(root / "model/test.wav"), "rb") as wav:
            self.assertEqual((wav.getframerate(), wav.getnchannels(), wav.getsampwidth()), (16000, 1, 2))
            pcm = wav.readframes(wav.getnframes())
        pcm += bytes(32000)
        results = []
        for size in (320, 3200, 16000):
            endpoint = SpeechEndpoint()
            output = bytearray()
            for pos in range(0, len(pcm), size):
                update = endpoint.feed(pcm[pos:pos + size])
                output.extend(update.pcm)
                if update.terminal:
                    break
            self.assertEqual(endpoint.state, EndpointState.COMPLETE)
            self.assertTrue(output)
            results.append(bytes(output))
        self.assertEqual(results[0], results[1])
        self.assertEqual(results[1], results[2])


if __name__ == "__main__":
    unittest.main()
