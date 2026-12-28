"""Optional startup warmup for the resident ZipVoice model."""

import asyncio
import logging
import os

from . import zipvoice_engine

_log = logging.getLogger(__name__)
_WARMUP_TEXT = "我们一起读故事。"
_WARMUP_TIMEOUT = 45


def _warmup():
    settings = zipvoice_engine._settings(os.environ.get("BESIDE_TTS_VOICE_ID"))
    if settings is None:
        raise ValueError("unavailable")
    # Use the same model cache and generation lock as normal requests.
    zipvoice_engine._synthesize(settings, _WARMUP_TEXT)


async def warmup_zipvoice():
    """Return None when disabled, True on success, or False on failure."""
    if os.environ.get("BESIDE_TTS_BACKEND", "http").strip() != "zipvoice":
        return None
    try:
        await asyncio.wait_for(asyncio.to_thread(_warmup), timeout=_WARMUP_TIMEOUT)
    except Exception:
        # Provider errors can contain paths or other private configuration.
        _log.warning("ZipVoice warmup unavailable")
        return False
    _log.info("ZipVoice warmup completed")
    return True
