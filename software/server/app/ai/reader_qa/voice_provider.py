"""Bounded OpenAI-compatible streaming PCM speech adapter."""

import asyncio
import os
from urllib.parse import urlsplit

import httpx

MAX_PCM_BYTES = 2_160_000  # 45 seconds, mono PCM16 at 24 kHz
MAX_CHUNK_BYTES = 32768
TOTAL_TIMEOUT = 45.0


class VoiceProviderError(Exception):
    """A sanitized configuration, transport or audio failure."""

    def __init__(self):
        super().__init__("voice provider unavailable")


def _settings(voice_id):
    url = os.environ.get("BESIDE_TTS_URL", "").strip()
    key = os.environ.get("BESIDE_TTS_KEY", "").strip()
    model = os.environ.get("BESIDE_TTS_MODEL", "").strip()
    voice = os.environ.get("BESIDE_TTS_VOICE", "").strip()
    bound_id = os.environ.get("BESIDE_TTS_VOICE_ID", "").strip()
    try:
        parsed = urlsplit(url)
        valid_url = (parsed.scheme == "https" and bool(parsed.hostname)
                     and parsed.username is None and parsed.password is None
                     and not parsed.fragment and bool(parsed.path)
                     and parsed.port != 0)
    except ValueError:
        valid_url = False
    if not (valid_url and key and model and voice and bound_id
            and isinstance(voice_id, str) and voice_id == bound_id):
        return None
    return url, key, model, voice


def configured(voice_id) -> bool:
    return _settings(voice_id) is not None


async def stream_pcm(voice_id, text):
    """Yield aligned PCM16LE frames as soon as the upstream supplies them."""
    settings = _settings(voice_id)
    if not settings or not isinstance(text, str) or not 1 <= len(text) <= 120 or not text.strip():
        raise VoiceProviderError()
    url, key, model, voice = settings
    try:
        text.encode("utf-8")
    except UnicodeError:
        raise VoiceProviderError() from None
    try:
        async with asyncio.timeout(TOTAL_TIMEOUT):
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(8.0, connect=5.0),
                follow_redirects=False, trust_env=False,
            ) as client:
                async with client.stream(
                    "POST", url,
                    headers={"Authorization": f"Bearer {key}", "Accept-Encoding": "identity"},
                    json={"model": model, "voice": voice, "input": text, "response_format": "pcm"},
                ) as response:
                    media_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
                    if (response.status_code != 200 or media_type not in
                            {"audio/pcm", "audio/x-pcm", "application/octet-stream"}
                            or response.headers.get("content-encoding", "identity").lower() != "identity"):
                        raise VoiceProviderError()
                    pending = b""
                    total = 0
                    async for data in response.aiter_raw():
                        total += len(data)
                        if total > MAX_PCM_BYTES:
                            raise VoiceProviderError()
                        data = pending + data
                        aligned = len(data) - len(data) % 2
                        for offset in range(0, aligned, MAX_CHUNK_BYTES):
                            yield data[offset:min(offset + MAX_CHUNK_BYTES, aligned)]
                        pending = data[aligned:]
                    if pending or total == 0:
                        raise VoiceProviderError()
    except (httpx.HTTPError, TimeoutError, ValueError):
        pass
    else:
        return
    # Raise outside the handler to avoid retaining upstream exception details.
    raise VoiceProviderError()
