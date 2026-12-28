"""Live-authorized private voice replies. Persist receipts, never audio."""
from concurrent.futures import ThreadPoolExecutor
import io
import sqlite3
import wave
from time import monotonic

from .history_encouragement import EncouragementClient, _id

MAX_WAV = 324096


def decode_clip(raw):
    if not isinstance(raw, bytes) or not 44 <= len(raw) <= MAX_WAV:
        raise ValueError("invalid clip")
    try:
        with wave.open(io.BytesIO(raw), "rb") as wav:
            if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getcomptype()) != (1, 2, 16000, "NONE"):
                raise ValueError("invalid format")
            frames = wav.getnframes()
            if not 0 < frames <= 160000:
                raise ValueError("invalid duration")
            pcm = wav.readframes(frames)
            if len(pcm) != frames * 2:
                raise ValueError("truncated clip")
            return pcm
    except (wave.Error, EOFError) as exc:
        raise ValueError("invalid wav") from exc


class PracticeReplyClient(EncouragementClient):
    def _path(self, profile):
        if not _id(profile):
            raise ValueError("invalid profile")
        return "/v1/device/profiles/" + profile + "/reading-practice/replies"

    def prepare(self, profile, excluded):
        path = self._path(profile)
        page = self._request(path)
        if type(page) is not dict or set(page) != {"items"} or type(page["items"]) is not list or len(page["items"]) > 100:
            raise ValueError("invalid reply list")
        for item in page["items"]:
            if (type(item) is not dict or set(item) != {"id", "delivered"} or not _id(item["id"])
                    or type(item["delivered"]) is not bool):
                raise ValueError("invalid reply")
        for item in page["items"]:
            rid = item["id"]
            if rid in excluded:
                continue
            self.http.endpoint_url = self.base + path + "/" + rid + "/audio"
            raw = self.http._send({"Authorization": "Bearer " + self.http._obtain_token(), "Accept": "audio/wav"},
                                  b"", method="GET", max_response_bytes=MAX_WAV)
            pcm = decode_clip(raw)
            self.acknowledge(profile, rid, "delivered")
            return rid, pcm
        return None

    def acknowledge(self, profile, rid, outcome):
        if not _id(rid) or outcome not in ("delivered", "played", "interrupted"):
            raise ValueError("invalid receipt")
        result = self._request(self._path(profile) + "/" + rid + "/receipt", {"outcome": outcome})
        if result != {"outcome": outcome}:
            raise ValueError("invalid receipt response")
        return True


class IdlePracticeReplies:
    def __init__(self, path, scope, access, client, play, *, clock=monotonic, executor=None):
        self.scope, self.access, self.client, self.play, self.clock = scope, access, client, play, clock
        self.executor = executor or ThreadPoolExecutor(max_workers=1, thread_name_prefix="practice-reply")
        self.db = sqlite3.connect(path)
        self.db.execute("""CREATE TABLE IF NOT EXISTS replies (
            scope TEXT, profile TEXT, id TEXT, outcome TEXT NOT NULL, acknowledged INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(scope,profile,id))""")
        self.db.execute("UPDATE replies SET outcome='interrupted' WHERE scope=? AND outcome='started'", (scope,))
        self.db.commit()
        self.job = None
        self.next_try = 0

    def tick(self, child, *, idle):
        if not idle or not child:
            return 0
        profiles = sorted({g.binding.profile_id for g in self.access.grants()
                           if g.binding.child_id == child and _id(g.binding.profile_id)})
        now = self.clock()
        if self.job:
            future, kind, owner, profile, stamp, rid = self.job
            if not future.done():
                return 0
            self.job = None
            try:
                result = future.result()
            except Exception:
                self.next_try = now + 30
                return 0
            if kind == "ack":
                if result is True:
                    self.db.execute("UPDATE replies SET acknowledged=1 WHERE scope=? AND profile=? AND id=?",
                                    (self.scope, profile, rid))
                    self.db.commit()
                self.next_try = now if result is True else now + 30
                return 0
            if owner != child or profile not in profiles or not 0 <= now - stamp <= 5:
                self.next_try = 0
                return 0
            if result is None:
                self.next_try = now + 30
                return 0
            rid, pcm = result
            self.db.execute("INSERT OR IGNORE INTO replies(scope,profile,id,outcome) VALUES (?,?,?,'started')",
                            (self.scope, profile, rid))
            self.db.commit()
            try:
                outcome = "interrupted" if self.play(pcm) is False else "played"
            except Exception:
                outcome = "interrupted"
            self.db.execute("UPDATE replies SET outcome=? WHERE scope=? AND profile=? AND id=?",
                            (outcome, self.scope, profile, rid))
            self.db.commit()
            self.next_try = 0
            return 1
        if now < self.next_try or not profiles:
            return 0
        profile = profiles[0]
        rows = self.db.execute("SELECT id,outcome,acknowledged FROM replies WHERE scope=? AND profile=?",
                               (self.scope, profile)).fetchall()
        for rid, outcome, acked in rows:
            if not acked and outcome in ("played", "interrupted"):
                self.job = (self.executor.submit(self.client.acknowledge, profile, rid, outcome),
                            "ack", child, profile, now, rid)
                return 0
        excluded = {r[0] for r in rows}
        self.job = (self.executor.submit(self.client.prepare, profile, excluded), "prepare", child, profile, now, None)
        return 0

    def close(self):
        self.executor.shutdown(wait=True, cancel_futures=True)
        self.db.close()
