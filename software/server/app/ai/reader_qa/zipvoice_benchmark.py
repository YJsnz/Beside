"""Measure an explicitly configured generic phrase in a standalone process."""

import asyncio
import hashlib
import json
import os
import time

from . import zipvoice_engine as engine
from .zipvoice_warmup import prewarm_zipvoice_phrases, warmup_zipvoice


async def _measure(voice, phrase):
    start = time.perf_counter()
    first = None
    digest = hashlib.sha256()
    size = 0
    async for block in engine.stream_pcm(voice, phrase):
        if first is None:
            first = time.perf_counter() - start
        digest.update(block)
        size += len(block)
    return {"first_block_seconds": first, "elapsed_seconds": time.perf_counter() - start,
            "audio_seconds": size / 48000}, digest.digest()


async def benchmark():
    voice = os.environ.get("BESIDE_TTS_VOICE_ID")
    settings = await asyncio.to_thread(engine._settings, voice)
    phrases = sorted(engine._configured_phrases())
    if (os.environ.get("BESIDE_TTS_BACKEND", "http").strip() != "zipvoice" or settings is None
            or settings.steps != 4 or not phrases
            or abs(len(settings.reference_audio) / (2 * settings.reference_rate * settings.reference_channels) - 2.9) > 0.01
            or any(list(engine._sentences(p)) != [p] for p in phrases)):
        raise ValueError("requires a 2.90-second reference, four steps and configured single-sentence phrases")
    if not await warmup_zipvoice():
        raise ValueError("warmup failed")
    phrase = phrases[0]
    # This command is intended for a dedicated process, never a running service.
    with engine._cache_lock:
        engine._pcm_cache.clear()
    miss, _ = await _measure(voice, phrase)
    with engine._cache_lock:
        engine._pcm_cache.clear()
    await prewarm_zipvoice_phrases()
    if phrase not in engine._pcm_cache:
        raise ValueError("phrase prewarm failed")
    expected = hashlib.sha256(engine._pcm_cache[phrase]).digest()
    hit, actual = await _measure(voice, phrase)
    if expected != actual:
        raise ValueError("cached audio mismatch")
    return {"reference_seconds": 2.9, "steps": settings.steps, "threads": settings.threads,
            "prewarmed_phrases": len(engine._pcm_cache), "warm_model_cache_miss": miss,
            "prewarmed_cache_hit": hit}


if __name__ == "__main__":
    try:
        print(json.dumps(asyncio.run(benchmark()), indent=2))
    except ValueError:
        raise SystemExit("ZipVoice benchmark configuration or synthesis failed") from None
