"""Private practice summaries and explicitly requested, memory-only consent clips."""

from contextlib import closing
from dataclasses import replace
import io
import json
import sqlite3
import wave

from .history_encouragement import EncouragementClient, _id
from ..speech.endpoint import EndpointConfig, EndpointState, SpeechEndpoint
from ..speech.reading_alignment import TimedText, align_reading, normalize
from ..speech.reading_summary import summarize_reading


def transcript_summary(target, transcript, audio_ms):
    """Estimate text coverage; unknown ASR confidence remains explicitly uncertain."""
    if (not isinstance(transcript, str) or not normalize(transcript) or type(audio_ms) is not int
            or not 0 < audio_ms <= 30000):
        raise ValueError("invalid practice transcript")
    spans = align_reading(target, [TimedText(transcript, 0, audio_ms, None)])
    # Text matches estimate coverage and pace, without implying pronunciation confidence.
    measured = tuple(replace(s, kind="match") if s.kind == "uncertain"
                     and s.target_end > s.target_start else s for s in spans)
    metric = summarize_reading(target, measured)
    uncertainty = summarize_reading(target, spans).uncertain_ranges
    ranges = [list(r) for r in uncertainty]
    while len(ranges) > 50:
        i = min(range(len(ranges) - 1), key=lambda n: ranges[n + 1][0] - ranges[n][1])
        ranges[i:i + 2] = [[ranges[i][0], ranges[i + 1][1]]]
    rate = metric.characters_per_minute
    return {"completion": metric.completion, "charactersPerMinute": rate if rate is None or rate <= 10000 else None,
            "coveredKeywords": [], "uncertainRanges": ranges,
            "repeatCount": 0, "pauseCount": 0}


class PracticeCaptureClient(EncouragementClient):
    def _path(self, profile):
        if not _id(profile):
            raise ValueError("invalid profile")
        return "/v1/device/profiles/" + profile + "/reading-practice"

    def _put(self, path, body, content_type):
        self.http.endpoint_url = self.base + path
        raw = self.http._send({"Authorization": "Bearer " + self.http._obtain_token(),
                               "Accept": "application/json", "Content-Type": content_type},
                              body, method="PUT")
        from . import https_client as https
        return json.loads(raw.decode("utf-8"), object_pairs_hook=https._unique_object,
                          parse_constant=https._reject_constant)

    def summary(self, profile, session, segment, value):
        if not _id(session) or not _id(segment):
            raise ValueError("invalid practice identity")
        result = self._put(self._path(profile) + "/" + session + "/" + segment + "/summary",
                           json.dumps(value, allow_nan=False).encode(), "application/json")
        if result != {"saved": True}:
            raise ValueError("invalid summary response")

    def consents(self, profile):
        result = self._request(self._path(profile) + "/consents")
        if type(result) is not dict or set(result) != {"items"} or type(result["items"]) is not list or len(result["items"]) > 100:
            raise ValueError("invalid consent list")
        for item in result["items"]:
            if (type(item) is not dict or set(item) != {"id", "sessionId", "segmentId", "maxSeconds",
                                                       "packId", "assignmentId", "text"}
                    or not all(_id(item[k]) for k in ("id", "sessionId", "segmentId", "packId", "assignmentId"))
                    or type(item["maxSeconds"]) is not int or not 1 <= item["maxSeconds"] <= 10
                    or not isinstance(item["text"], str) or not 1 <= len(item["text"]) <= 1000):
                raise ValueError("invalid consent")
        return result["items"]

    def upload(self, profile, consent_id, pcm, seconds):
        if (not _id(consent_id) or type(seconds) is not int or not 1 <= seconds <= 10
                or type(pcm) is not bytes or not 0 < len(pcm) <= seconds * 32000 or len(pcm) % 2):
            raise ValueError("invalid clip")
        out = io.BytesIO()
        with wave.open(out, "wb") as wav:
            wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            wav.writeframes(pcm)
        result = self._put(self._path(profile) + "/consents/" + consent_id + "/audio",
                           out.getvalue(), "audio/wav")
        if result != {"stored": True}:
            raise ValueError("invalid clip response")


class PracticeOutbox:
    """Persist only derived metrics. Recheck local grants before every upload."""
    def __init__(self, path, scope):
        self.db = sqlite3.connect(path)
        self.scope = scope
        self.db.execute("""CREATE TABLE IF NOT EXISTS practice_outbox (
            scope TEXT, profile TEXT, session TEXT, segment TEXT, child TEXT, grant_id TEXT,
            assignment TEXT, payload TEXT NOT NULL, sent INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(scope,profile,session,segment))""")
        self.db.commit()

    def add(self, access, session, segment, value):
        b = access.binding
        if (not b.assignment_id or not access.grant_id or
                not all(_id(v) for v in (b.profile_id, session, segment, b.child_id, access.grant_id, b.assignment_id))
                or (access.segment_ids and segment not in access.segment_ids)):
            return False
        self.db.execute("""INSERT OR IGNORE INTO practice_outbox
            (scope,profile,session,segment,child,grant_id,assignment,payload) VALUES (?,?,?,?,?,?,?,?)""",
            (self.scope, b.profile_id, session, segment, b.child_id, access.grant_id, b.assignment_id,
             json.dumps(value, ensure_ascii=False, allow_nan=False)))
        self.db.commit()
        return True

    def flush(self, access, client):
        sent = 0
        rows = self.db.execute("""SELECT profile,session,segment,child,grant_id,assignment,payload
            FROM practice_outbox WHERE scope=? AND sent=0 ORDER BY rowid LIMIT 100""", (self.scope,)).fetchall()
        grants = access.grants()
        for profile, session, segment, child, grant, assignment, payload in rows:
            if not any(g.grant_id == grant and g.binding.child_id == child and g.binding.profile_id == profile
                       and g.binding.assignment_id == assignment
                       and (not g.segment_ids or segment in g.segment_ids) for g in grants):
                continue
            try:
                client.summary(profile, session, segment, json.loads(payload))
            except Exception:
                continue
            self.db.execute("""UPDATE practice_outbox SET sent=1
                WHERE scope=? AND profile=? AND session=? AND segment=?""", (self.scope, profile, session, segment))
            self.db.commit()
            sent += 1
        return sent

    def close(self):
        self.db.close()

    def pending(self):
        return self.db.execute("SELECT count(*) FROM practice_outbox WHERE scope=? AND sent=0",
                               (self.scope,)).fetchone()[0]


def capture_authorized_clip(client, grants, child, consent_id, microphone, announce, cancel):
    """Run only on an explicit local command while idle. Never write PCM to disk."""
    if not _id(consent_id) or not child or not callable(announce):
        return False
    for grant in grants:
        b = grant.binding
        if b.child_id != child or not b.assignment_id:
            continue
        for item in client.consents(b.profile_id):
            if (item["id"] != consent_id or item["packId"] != b.pack_id or item["assignmentId"] != b.assignment_id
                    or (grant.segment_ids and item["segmentId"] not in grant.segment_ids)):
                continue
            seconds = item["maxSeconds"]
            if cancel.is_set():
                return False
            announce("请跟读这句话。" + item["text"] + "。听到开始跟读后再说。")
            if cancel.is_set():
                return False
            announce("开始跟读。")
            if cancel.is_set() or item not in client.consents(b.profile_id):
                return False
            endpoint = SpeechEndpoint(EndpointConfig(max_speech_ms=max(120, seconds * 1000 - 200)))
            pcm = bytearray()
            with closing(microphone.chunks(cancel=cancel)) as chunks:
                for chunk in chunks:
                    if cancel.is_set():
                        return False
                    update = endpoint.feed(chunk)
                    if update.pcm:
                        pcm.extend(update.pcm[:max(0, seconds * 32000 - len(pcm))])
                    if update.terminal or len(pcm) >= seconds * 32000:
                        if update.state is not EndpointState.COMPLETE and len(pcm) < seconds * 32000:
                            return False
                        break
            if not pcm or cancel.is_set():
                return False
            # Recheck immediately before upload; server also checks revocation atomically.
            if item not in client.consents(b.profile_id):
                return False
            client.upload(b.profile_id, consent_id, bytes(pcm), seconds)
            return True
    return False
