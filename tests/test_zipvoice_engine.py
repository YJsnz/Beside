"""Offline checks for reference integrity, sentence streaming and model reuse."""

import asyncio
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
import wave

from software.server.app.ai.reader_qa import zipvoice_engine as engine


class ZipVoiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.model = root / "model"
        self.model.mkdir()
        for name in ("tokens.txt", "encoder.int8.onnx", "decoder.int8.onnx", "lexicon.txt"):
            (self.model / name).touch()
        vocoder = root / "vocos.onnx"
        vocoder.touch()
        audio = root / "reference.wav"
        with wave.open(str(audio), "wb") as wav:
            wav.setparams((2, 2, 48000, 0, "NONE", "not compressed"))
            wav.writeframes(b"\x01\x00\x02\x00" * 100)
        self.manifest = root / "reference.json"
        self.reference = {"id": "voice", "audio": audio.name, "text": "你好呀。",
                          "sha256": hashlib.sha256(audio.read_bytes()).hexdigest(),
                          "sampleRate": 48000, "channels": 2, "sampleWidth": 2, "frames": 100}
        self.manifest.write_text(json.dumps(self.reference), encoding="utf-8")
        env = {"BESIDE_TTS_VOICE_ID": "voice", "BESIDE_ZIPVOICE_MODEL_DIR": str(self.model),
               "BESIDE_ZIPVOICE_VOCODER": str(vocoder), "BESIDE_ZIPVOICE_REFERENCE": str(self.manifest)}
        self.env = patch.dict(os.environ, env, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.spec = patch.object(engine.importlib.util, "find_spec", return_value=object())
        self.spec.start()
        self.addCleanup(self.spec.stop)

    def test_reference_and_id_are_bound(self):
        self.assertTrue(engine.configured("voice"))
        self.assertFalse(engine.configured("other"))
        self.reference["sha256"] = "0" * 64
        self.manifest.write_text(json.dumps(self.reference), encoding="utf-8")
        self.assertFalse(engine.configured("voice"))

    def test_reference_path_and_metadata_rejected(self):
        for changes in ({"audio": "../reference.wav"}, {"channels": 1}, {"id": "other"}, {"text": ""}):
            with self.subTest(changes=changes):
                self.manifest.write_text(json.dumps(dict(self.reference, **changes)), encoding="utf-8")
                self.assertFalse(engine.configured("voice"))

    def test_reference_pin_rejects_replacement_even_with_updated_manifest(self):
        original = self.reference["sha256"]
        with patch.dict(os.environ, {"BESIDE_ZIPVOICE_REFERENCE_SHA256": original.upper()}):
            self.assertTrue(engine.configured("voice"))
            audio = self.manifest.parent / self.reference["audio"]
            with wave.open(str(audio), "wb") as wav:
                wav.setparams((2, 2, 48000, 0, "NONE", "not compressed"))
                wav.writeframes(b"\x03\x00\x04\x00" * 100)
            self.reference["sha256"] = hashlib.sha256(audio.read_bytes()).hexdigest()
            self.manifest.write_text(json.dumps(self.reference), encoding="utf-8")
            self.assertFalse(engine.configured("voice"))
        for pin in ("", "invalid", "0" * 64):
            with patch.dict(os.environ, {"BESIDE_ZIPVOICE_REFERENCE_SHA256": pin}):
                self.assertFalse(engine.configured("voice"))

    def test_thread_and_step_configuration(self):
        with patch.dict(os.environ, {"BESIDE_ZIPVOICE_THREADS": "4", "BESIDE_ZIPVOICE_STEPS": "2"}):
            settings = engine._settings("voice")
            self.assertEqual((settings.threads, settings.steps), (4, 2))
        for key, value in (("BESIDE_ZIPVOICE_THREADS", "0"), ("BESIDE_ZIPVOICE_STEPS", "3"),
                           ("BESIDE_ZIPVOICE_THREADS", "invalid")):
            with patch.dict(os.environ, {key: value}):
                self.assertFalse(engine.configured("voice"))

    def test_sentence_stream_runs_off_loop_and_keeps_order(self):
        calls = []

        def synth(settings, sentence):
            import threading
            calls.append((sentence, threading.current_thread().name))
            return b"ab" * 20000

        async def collect():
            blocks = [block async for block in engine.stream_pcm("voice", "纸船漂走了。它靠岸了！")]
            self.assertEqual([len(b) for b in blocks], [32768, 7232, 32768, 7232])

        with patch.object(engine, "_synthesize", synth):
            asyncio.run(collect())
        self.assertEqual([s for s, _ in calls], ["纸船漂走了。", "它靠岸了！"])
        self.assertTrue(all(name != "MainThread" for _, name in calls))

    def test_long_sentence_and_invalid_text(self):
        self.assertTrue(all(len(s) <= 48 for s in engine._sentences("船" * 120)))
        for text in ("", " " * 5, "船" * 121):
            with self.assertRaises(ValueError):
                list(engine._sentences(text))

    @unittest.skipUnless(importlib.util.find_spec("numpy"), "numpy 未安装")
    def test_resident_model_reuses_generation_and_converts_pcm(self):
        import numpy as np
        models = []

        class Config:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

            def validate(self):
                return True

        class Generation:
            def __init__(self):
                self.extra = {}

        class Model:
            sample_rate = 24000

            def __init__(self, config):
                models.append(self)

            def generate(self, text, config):
                self.reference = config.reference_audio
                return types.SimpleNamespace(sample_rate=24000, samples=np.array([0, 0.5, -1]))

        sherpa = types.SimpleNamespace(OfflineTtsConfig=Config, OfflineTtsModelConfig=Config,
            OfflineTtsZipvoiceModelConfig=Config, GenerationConfig=Generation, OfflineTts=Model)
        with patch.dict(sys.modules, {"sherpa_onnx": sherpa}), patch.multiple(
                engine, _model=None, _model_settings=None, _reference=None):
            settings = engine._settings("voice")
            self.assertEqual(engine._synthesize(settings, "你好。"), b"\x00\x00\x00\x40\x00\x80")
            engine._synthesize(settings, "再见。")
            self.assertEqual(len(models), 1)
            self.assertEqual(len(models[0].reference), 100)


if __name__ == "__main__":
    unittest.main()
