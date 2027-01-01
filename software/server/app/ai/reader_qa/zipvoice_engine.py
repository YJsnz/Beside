"""Optional, resident ZipVoice engine. Configuration is explicit and immutable per model."""

import asyncio
from collections import OrderedDict
from dataclasses import dataclass
import hashlib
import hmac
import importlib.util
import json
import os
from pathlib import Path
import re
import threading
import wave


@dataclass(frozen=True)
class Settings:
    voice_id: str
    model_dir: Path
    vocoder: Path
    english_lexicon: Path | None
    reference_sha: str
    reference_text: str
    reference_audio: bytes
    reference_rate: int
    reference_channels: int
    threads: int
    steps: int
    model_signature: tuple = ()


def _settings(voice_id):
    try:
        if not voice_id or voice_id != os.environ.get("BESIDE_TTS_VOICE_ID"):
            return None
        threads = int(os.environ.get("BESIDE_ZIPVOICE_THREADS", "2"))
        steps = int(os.environ.get("BESIDE_ZIPVOICE_STEPS", "4"))
        if not 1 <= threads <= 16 or steps not in (2, 4):
            return None
        if importlib.util.find_spec("sherpa_onnx") is None or importlib.util.find_spec("numpy") is None:
            return None
        model = Path(os.environ["BESIDE_ZIPVOICE_MODEL_DIR"]).resolve()
        vocoder = Path(os.environ["BESIDE_ZIPVOICE_VOCODER"]).resolve()
        ref_path = Path(os.environ["BESIDE_ZIPVOICE_REFERENCE"]).resolve()
        english = os.environ.get("BESIDE_ZIPVOICE_EN_LEXICON")
        english = Path(english).resolve() if english else None
        files = (model / "tokens.txt", model / "encoder.int8.onnx",
                 model / "decoder.int8.onnx", model / "lexicon.txt", vocoder)
        if not all(p.is_file() for p in files):
            return None
        if english and not english.is_file():
            return None
        signature = tuple((p.stat().st_size, p.stat().st_mtime_ns)
                          for p in (*files, *((english,) if english else ())))
        manifest = json.loads(ref_path.read_text(encoding="utf-8-sig"))
        if manifest["id"] != voice_id:
            return None
        audio_path = (ref_path.parent / manifest["audio"]).resolve()
        if not audio_path.is_relative_to(ref_path.parent):
            return None
        # Bound the reference before reading it into memory.
        if audio_path.stat().st_size > 16 * 1024 * 1024:
            return None
        wav_bytes = audio_path.read_bytes()
        digest = hashlib.sha256(wav_bytes).hexdigest()
        if digest != manifest["sha256"]:
            return None
        # An optional deployment pin is independent of the editable manifest.
        pin = os.environ.get("BESIDE_ZIPVOICE_REFERENCE_SHA256")
        if pin is not None and (not re.fullmatch(r"[0-9a-fA-F]{64}", pin)
                                or not hmac.compare_digest(digest, pin.lower())):
            return None
        import io
        with wave.open(io.BytesIO(wav_bytes), "rb") as wav:
            rate, channels = wav.getframerate(), wav.getnchannels()
            if (wav.getsampwidth() != 2 or channels not in (1, 2) or not 8000 <= rate <= 96000
                    or wav.getnframes() <= 0
                    or (rate, channels, 2, wav.getnframes()) !=
                    (manifest["sampleRate"], manifest["channels"], manifest["sampleWidth"], manifest["frames"])):
                return None
            pcm = wav.readframes(wav.getnframes())
            if len(pcm) != wav.getnframes() * channels * 2:
                return None
        text = manifest["text"]
        if not isinstance(text, str) or not text.strip() or len(text) > 500:
            return None
        return Settings(voice_id, model, vocoder, english, digest, text, pcm, rate, channels, threads, steps, signature)
    except (OSError, KeyError, TypeError, ValueError, wave.Error):
        return None


def configured(voice_id):
    return _settings(voice_id) is not None


def _sentences(text):
    if not isinstance(text, str) or not text.strip() or len(text) > 120:
        raise ValueError("invalid text")
    text.encode("utf-8")
    # Preserve punctuation with its sentence. Split long sentences at commas first.
    for sentence in re.findall(r"[^。！？!?；;]+[。！？!?；;]?", text.strip()):
        while len(sentence) > 48:
            cuts = [i + 1 for i, char in enumerate(sentence[:48]) if char in "，,、 "]
            cut = cuts[-1] if cuts else 48
            yield sentence[:cut]
            sentence = sentence[cut:]
        if sentence.strip():
            yield sentence


_model_lock = threading.Lock()
_model = None
_model_settings = None
_reference = None
_cache_lock = threading.Lock()
_cache_settings = None
_pcm_cache = OrderedDict()
_CACHE_LIMIT = 32


def _configured_phrases():
    """Only explicitly configured short generic phrases may be cached."""
    try:
        values = json.loads(os.environ.get("BESIDE_ZIPVOICE_CACHE_PHRASES", "[]"))
    except (ValueError, TypeError):
        return frozenset()
    if not isinstance(values, list) or len(values) > _CACHE_LIMIT:
        return frozenset()
    if any(not isinstance(v, str) or not v.strip() or len(v) > 48 for v in values):
        return frozenset()
    if any(list(_sentences(v)) != [v] for v in values):
        return frozenset()
    return frozenset(values)


def _cached_synthesize(settings, sentence):
    global _cache_settings
    phrases = _configured_phrases()
    with _cache_lock:
        identity = (settings, phrases)
        if _cache_settings != identity:
            _pcm_cache.clear()
            _cache_settings = identity
        if sentence in _pcm_cache:
            _pcm_cache.move_to_end(sentence)
            return _pcm_cache[sentence]
        pcm = _synthesize(settings, sentence)
        if sentence in phrases:
            _pcm_cache[sentence] = pcm
            while len(_pcm_cache) > _CACHE_LIMIT:
                _pcm_cache.popitem(last=False)
        return pcm


def _synthesize(settings, sentence):
    global _model, _model_settings, _reference
    # sherpa's model and generation config are shared and accessed serially.
    with _model_lock:
        import numpy as np
        import sherpa_onnx as so

        if _model is None or _model_settings != settings:
            directory = settings.model_dir
            lexicons = [str(directory / "lexicon.txt")]
            if settings.english_lexicon:
                lexicons.append(str(settings.english_lexicon))
            config = so.OfflineTtsConfig(model=so.OfflineTtsModelConfig(
                zipvoice=so.OfflineTtsZipvoiceModelConfig(
                    tokens=str(directory / "tokens.txt"), encoder=str(directory / "encoder.int8.onnx"),
                    decoder=str(directory / "decoder.int8.onnx"), lexicon=",".join(lexicons),
                    vocoder=str(settings.vocoder)), debug=False, num_threads=settings.threads, provider="cpu"))
            if not config.validate():
                raise ValueError("invalid model")
            model = so.OfflineTts(config)
            if model.sample_rate != 24000:
                raise ValueError("invalid sample rate")
            reference = np.frombuffer(settings.reference_audio, dtype="<i2").astype(np.float32)
            if settings.reference_channels == 2:
                reference = reference.reshape(-1, 2).mean(axis=1)
            _reference = reference / 32768.0
            _model, _model_settings = model, settings
        gen = so.GenerationConfig()
        gen.reference_audio = _reference
        gen.reference_sample_rate = settings.reference_rate
        gen.reference_text = settings.reference_text
        gen.num_steps = settings.steps
        gen.extra["min_char_in_sentence"] = "30"
        audio = _model.generate(sentence, gen)
        samples = np.asarray(audio.samples, dtype=np.float32)
        if audio.sample_rate != 24000 or samples.ndim != 1 or not len(samples) or not np.isfinite(samples).all():
            raise ValueError("invalid audio")
        return (np.clip(samples, -1, 32767 / 32768) * 32768).astype("<i2").tobytes()


async def stream_pcm(voice_id, text):
    settings = await asyncio.to_thread(_settings, voice_id)
    if settings is None:
        raise ValueError("voice unavailable")
    async with asyncio.timeout(45):
        for sentence in _sentences(text):
            pcm = await asyncio.to_thread(_cached_synthesize, settings, sentence)
            for offset in range(0, len(pcm), 32768):
                yield pcm[offset:offset + 32768]
