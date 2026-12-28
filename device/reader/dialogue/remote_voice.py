"""Authorized, bounded streaming voice for a validated dynamic answer."""
from collections import OrderedDict
from dataclasses import dataclass
import json
import re
import time
import urllib.error
import urllib.request

from ..sync import https_client as https
from ..speech.sherpa_tts import PcmSpeech, TtsError

_TICKET = re.compile(r"[A-Za-z0-9_-]{43}\Z")
MAX_AUDIO = 24000 * 2 * 45
MAX_FRAME = 32768

@dataclass
class VoiceGrant:
    ticket: str
    voice_id: str
    scope: tuple
    retrieval: object
    used: bool = False

def valid_voice_id(value):
    return isinstance(value, str) and 1 <= len(value) <= 128 and value.isascii() and all(
        0x21 <= ord(c) <= 0x7e for c in value)

def voice_scope(snapshot, binding, text, voice_id):
    return (snapshot.child_id, snapshot.book_id, snapshot.edition_id, snapshot.pack_revision,
            snapshot.session_id, snapshot.current_segment_id, binding, text, voice_id)

def flow_scope(flow, voice_id):
    return (flow.child_id, flow.book_id, flow.edition_id, flow.pack_revision,
            flow.session_id, flow.segment_id, flow.upload_binding, flow.answer, voice_id)

class RemoteVoiceSynthesizer:
    """Only a freshly authorized dynamic result can access the in-memory cache."""
    def __init__(self, http, *, voice_id, max_entries=8, max_cache_bytes=2 * 1024 * 1024,
                 deadline_seconds=20, clock=time.monotonic):
        if not valid_voice_id(voice_id) or max_entries < 1 or max_cache_bytes < 1 or deadline_seconds <= 0:
            raise ValueError("invalid remote voice configuration")
        self.http, self.voice_id = http, voice_id
        self.max_entries, self.max_cache_bytes = max_entries, max_cache_bytes
        self.deadline_seconds, self.clock = deadline_seconds, clock
        self.cache = OrderedDict()
        self.url = http.endpoint_url.rsplit("/", 1)[0] + "/voice"

    def grant(self, ticket, voice_id, snapshot, binding, retrieval):
        if not isinstance(ticket, str) or not _TICKET.fullmatch(ticket) or voice_id != self.voice_id:
            raise https.ResponseValidationError("invalid voice authorization")
        return VoiceGrant(ticket, voice_id, voice_scope(snapshot, binding, retrieval.answer, voice_id), retrieval)

    def _open(self, body):
        headers = {"Authorization": "Bearer " + self.http._obtain_token(),
                   "Content-Type": "application/json", "Accept": "application/octet-stream"}
        try:
            if self.http._transport is not None:
                return self.http._transport("POST", self.url, headers, body, self.http.timeout)
            request = urllib.request.Request(self.url, data=body, headers=headers, method="POST")
            opener = self.http._opener
            if callable(getattr(opener, "open", None)):
                return opener.open(request, timeout=self.http.timeout)
            return opener(request, self.http.timeout)
        except urllib.error.HTTPError as exc:
            https._close_response(exc)
            raise self.http._failure_for_status(exc.code) from None
        except https._RedirectRejected as exc:
            raise https.RedirectError(exc.status_code) from None
        except https.ReadingSyncError:
            raise
        except Exception:
            raise https.NetworkError("voice request failed") from None

    def chunks(self, flow):
        grant = getattr(flow, "dynamic_voice", None)
        if (not isinstance(grant, VoiceGrant) or grant.retrieval is not flow.retrieval
                or grant.used or grant.voice_id != self.voice_id or grant.scope != flow_scope(flow, self.voice_id)):
            raise https.ResponseValidationError("voice authorization does not match answer")
        grant.used = True
        key = grant.scope
        if key in self.cache:
            pcm = self.cache.pop(key)
            self.cache[key] = pcm
            for offset in range(0, len(pcm), MAX_FRAME):
                yield PcmSpeech(24000, pcm[offset:offset + MAX_FRAME])
            return
        body = json.dumps({"voice_ticket": grant.ticket, "voice_id": self.voice_id}).encode("utf-8")
        deadline = self.clock() + self.deadline_seconds
        response = self._open(body)
        total = 0
        parts = []
        def read_exact(size):
            buf = bytearray()
            while len(buf) < size:
                if self.clock() >= deadline:
                    raise https.NetworkError("voice stream timed out")
                try:
                    chunk = response.read(size - len(buf))
                except Exception:
                    raise https.NetworkError("voice stream failed") from None
                if not isinstance(chunk, bytes) or not chunk or len(chunk) > size - len(buf):
                    raise https.ResponseValidationError("incomplete voice stream")
                buf.extend(chunk)
            return bytes(buf)
        try:
            status = https._extract_status(response)
            if status != 200:
                if status is None:
                    raise https.ResponseValidationError("invalid voice response")
                raise self.http._failure_for_status(status)
            headers = getattr(response, "headers", {})
            if (headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/octet-stream"
                    or headers.get("X-Beside-Voice-Id") != self.voice_id):
                raise https.ResponseValidationError("invalid voice response headers")
            while True:
                size = int.from_bytes(read_exact(4), "big")
                if size == 0:
                    if not total:
                        raise https.ResponseValidationError("empty voice stream")
                    break
                if size > MAX_FRAME or size % 2 or total + size > MAX_AUDIO:
                    raise https.ResponseValidationError("invalid voice frame")
                pcm = read_exact(size)
                total += size
                if total <= self.max_cache_bytes:
                    parts.append(pcm)
                else:
                    parts.clear()
                yield PcmSpeech(24000, pcm)
            # A terminator must be the final byte sequence in the response.
            try:
                tail = response.read(1)
            except Exception:
                raise https.NetworkError("voice stream failed") from None
            if tail != b"":
                raise https.ResponseValidationError("trailing voice data")
            if total <= self.max_cache_bytes:
                data = b"".join(parts)
                self.cache[key] = data
                self.cache.move_to_end(key)
                while len(self.cache) > self.max_entries or sum(map(len, self.cache.values())) > self.max_cache_bytes:
                    self.cache.popitem(last=False)
        finally:
            https._close_response(response)


class BoundRemoteTts:
    """Bind a single dynamic answer to the streaming player."""
    def __init__(self, synthesizer, flow):
        self.synthesizer, self.flow = synthesizer, flow

    def synthesize_chunks(self, text):
        if text != self.flow.answer:
            raise TtsError("voice answer mismatch")
        try:
            yield from self.synthesizer.chunks(self.flow)
        except https.ReadingSyncError:
            raise TtsError("remote voice unavailable") from None
