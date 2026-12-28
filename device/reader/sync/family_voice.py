"""Explicit post-reading voice invitations and bounded in-memory delivery."""
import io
import json
import time
import uuid
import wave
from contextlib import closing

from .history_encouragement import EncouragementClient, _id
from . import https_client as https
from .voice_queue import VoiceShareQueue
from ..session.sharing_consent import ShareRequest, SharingConsent
from ..session.voice_invitation import VoiceClip, VoiceInvitation
from ..speech.endpoint import EndpointConfig, EndpointState, SpeechEndpoint


class FamilyVoiceClient(EncouragementClient):
    def _path(self, profile):
        if not _id(profile):
            raise ValueError("invalid profile")
        return "/v1/device/profiles/" + profile + "/family-voice"

    def grants(self, profile):
        result = self._request(self._path(profile) + "/grants")
        if type(result) is not dict or set(result) != {"items"} or type(result["items"]) is not list or len(result["items"]) > 100:
            raise ValueError("invalid grants")
        for item in result["items"]:
            if (type(item) is not dict or set(item) != {"id", "purpose"} or not _id(item["id"])
                    or item["purpose"] not in ("family_voice", "question_audio")):
                raise ValueError("invalid grant")
        return result["items"]

    def send(self, profile, grant, request, clip):
        if not all(_id(v) for v in (grant, request.session_id, request.action_id)) or clip.sample_rate != 16000:
            raise ValueError("invalid share")
        out = io.BytesIO()
        with wave.open(out, "wb") as wav:
            wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            wav.writeframes(clip.pcm)
        self.http.endpoint_url = self.base + self._path(profile) + "/grants/" + grant + "/sessions/" + request.session_id + "/shares/" + request.action_id
        try:
            raw = self.http._send({"Authorization": "Bearer " + self.http._obtain_token(),
                                   "Content-Type": "audio/wav", "Accept": "application/json"},
                                  out.getvalue(), method="PUT")
        except https.ReadingSyncError as exc:
            raise OSError("share unavailable") from exc
        data = json.loads(raw.decode(), object_pairs_hook=https._unique_object, parse_constant=https._reject_constant)
        if type(data) is not dict or set(data) != {"id", "actionId"} or not _id(data["id"]) or data["actionId"] != request.action_id:
            raise ValueError("invalid share acknowledgement")
        return request.action_id


def record_clip(microphone, cancel):
    """Capture at most ten seconds after a separate invitation was accepted."""
    endpoint = SpeechEndpoint(EndpointConfig(max_speech_ms=9800))
    pcm = bytearray()
    with closing(microphone.chunks(cancel=cancel)) as chunks:
        for chunk in chunks:
            if cancel.is_set():
                return None
            update = endpoint.feed(chunk)
            pcm.extend(update.pcm[:max(0, 320000 - len(pcm))])
            if update.terminal or len(pcm) == 320000:
                if update.state is EndpointState.COMPLETE or len(pcm) == 320000:
                    return VoiceClip(bytes(pcm), 16000) if pcm else None
                return None
    return None


class FamilyVoiceSession:
    """One finished reading identity owns all pending audio. Switching clears it."""
    def __init__(self, client, identity, *, clock=time.monotonic):
        self.client, self.identity, self.clock = client, identity, clock
        self.owner = None
        self.allowed_grants = {}
        self.consent = SharingConsent(identity, lambda r: r.action_id in self.allowed_grants)
        self.queue = VoiceShareQueue(self.consent, capacity=100)
        self.next_try = self.deadline = 0

    def offer(self, child, session, profile, confirm, capture):
        if self.identity() != (child, session):
            return 0
        self.clear()
        grants = self.client.grants(profile)
        self.owner = (child, session, profile)
        self.deadline = self.clock() + 180
        count = 0
        for purpose in ("family_voice", "question_audio"):
            ids = [g["id"] for g in grants if g["purpose"] == purpose]
            if not ids or self.identity() != (child, session):
                continue
            first = ShareRequest(child, session, uuid.uuid4().hex, purpose)
            self.allowed_grants[first.action_id] = ids[0]
            def confirm_live(_):
                if confirm(purpose) is not True:
                    return False
                return any(g["id"] == ids[0] and g["purpose"] == purpose for g in self.client.grants(profile))
            try:
                clip = VoiceInvitation(self.consent).record(first, confirm_child=confirm_live, capture=capture)
            except ValueError:
                self.consent.revoke(first)
                self.allowed_grants.pop(first.action_id, None)
                continue
            if clip is None:
                self.allowed_grants.pop(first.action_id, None)
                continue
            if self.queue.enqueue(first, clip):
                count += 1
            for gid in ids[1:]:
                request = ShareRequest(child, session, uuid.uuid4().hex, purpose)
                self.allowed_grants[request.action_id] = gid
                self.consent.decide(request, accepted=True)
                if self.queue.enqueue(request, clip):
                    count += 1
        if not count:
            self.clear()
        return count

    def tick(self):
        if self.owner is None:
            return 0
        child, session, profile = self.owner
        now = self.clock()
        if self.identity() != (child, session) or now > self.deadline:
            self.clear()
            return 0
        if now < self.next_try:
            return 0
        try:
            live = {g["id"]: g["purpose"] for g in self.client.grants(profile)}
        except Exception:
            self.next_try = now + 5
            return 0
        for action, gid in list(self.allowed_grants.items()):
            if gid not in live:
                del self.allowed_grants[action]
        def send(request, clip, *, idempotency_key):
            gid = self.allowed_grants.get(idempotency_key)
            if gid is None or live.get(gid) != request.purpose or self.identity() != (child, session):
                return None
            return self.client.send(profile, gid, request, clip)
        result = self.queue.flush_once(send)
        self.next_try = now + 5
        delivered = sum(v == "delivered" for v in result.values())
        if not any(v == "retry" for v in result.values()):
            self.clear()
        return delivered

    def clear(self):
        self.queue.clear()
        self.allowed_grants.clear()
        self.consent = SharingConsent(self.identity, lambda r: r.action_id in self.allowed_grants)
        self.queue = VoiceShareQueue(self.consent, capacity=100)
        self.owner = None
        self.next_try = self.deadline = 0
