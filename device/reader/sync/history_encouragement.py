"""Play live-authorized history encouragement on the idle audio owner."""
from concurrent.futures import ThreadPoolExecutor
import json
import re
import sqlite3
from time import monotonic

from . import https_client as https

PHRASES = frozenset(("你认真阅读的样子真棒！", "继续加油，我陪着你！", "你做得很好，我为你高兴！"))


def _id(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value) is not None


class EncouragementClient:
    def __init__(self, base_url, token_provider):
        self.http = https.ReadingHttpsClient(base_url, token_provider, timeout=3)
        self.base = self.http.endpoint_url[:-len(https.ENDPOINT_PATH)]

    def _request(self, path, body=None):
        self.http.endpoint_url = self.base + path
        headers = {"Authorization": "Bearer " + self.http._obtain_token(),
                   "Accept": "application/json", "Content-Type": "application/json"}
        raw = self.http._send(headers, json.dumps(body).encode() if body is not None else b"",
                              method="POST" if body is not None else "GET")
        return json.loads(raw.decode("utf-8"), object_pairs_hook=https._unique_object,
                          parse_constant=https._reject_constant)

    def fetch(self, profile):
        if not _id(profile):
            raise ValueError("invalid profile")
        page = self._request("/v1/device/profiles/" + profile + "/history-encouragements")
        if (not isinstance(page, dict) or set(page) != {"items"} or not isinstance(page["items"], list)
                or len(page["items"]) > 1000):
            raise ValueError("invalid encouragement list")
        for item in page["items"]:
            if (not isinstance(item, dict) or set(item) != {"id", "text"} or not _id(item["id"])
                    or not isinstance(item["text"], str) or item["text"] not in PHRASES):
                raise ValueError("invalid encouragement")
        return page["items"]

    def acknowledge(self, profile, request_id, outcome):
        if not _id(profile) or not _id(request_id) or outcome not in ("played", "interrupted"):
            raise ValueError("invalid receipt")
        result = self._request("/v1/device/profiles/" + profile + "/history-encouragements/" +
                               request_id + "/receipt", {"outcome": outcome})
        if result != {"id": request_id, "outcome": outcome}:
            raise ValueError("invalid receipt response")
        return True


class IdleEncouragements:
    """Network I/O runs off the audio thread. Only a fresh live response may play."""
    def __init__(self, path, scope, access, client, play, *, clock=monotonic, executor=None):
        self.scope, self.access, self.client, self.play, self.clock = scope, access, client, play, clock
        self.executor = executor or ThreadPoolExecutor(max_workers=1, thread_name_prefix="encouragement")
        self.db = sqlite3.connect(path)
        self.db.execute("""CREATE TABLE IF NOT EXISTS encouragement_receipts (
            scope TEXT NOT NULL, profile TEXT NOT NULL, id TEXT NOT NULL, outcome TEXT NOT NULL,
            acknowledged INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(scope,profile,id))""")
        self.db.execute("UPDATE encouragement_receipts SET outcome='interrupted' WHERE scope=? AND outcome='started'",
                        (scope,))
        self.db.commit()
        self.job = None
        self.next_try = 0

    def _profiles(self, child):
        return sorted({g.binding.profile_id for g in self.access.grants()
                       if g.binding.child_id == child and _id(g.binding.profile_id)})

    def tick(self, child, *, idle):
        if not idle or not child:
            return 0
        profiles = self._profiles(child)
        now = self.clock()
        if self.job is not None:
            future, kind, owner, profile, stamp, key, outcome = self.job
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
                    self.db.execute("""UPDATE encouragement_receipts SET acknowledged=1
                        WHERE scope=? AND profile=? AND id=?""", (self.scope, profile, key))
                    self.db.commit()
                self.next_try = now if result is True else now + 30
                return 0
            if owner != child or profile not in profiles or not 0 <= now - stamp <= 5:
                self.next_try = 0
                return 0
            for item in result:
                if self.db.execute("""SELECT 1 FROM encouragement_receipts
                    WHERE scope=? AND profile=? AND id=?""", (self.scope, profile, item["id"])).fetchone():
                    continue
                self.db.execute("""INSERT INTO encouragement_receipts(scope,profile,id,outcome)
                    VALUES (?,?,?,'started')""", (self.scope, profile, item["id"]))
                self.db.commit()
                try:
                    outcome = "interrupted" if self.play(item["text"]) is False else "played"
                except Exception:
                    outcome = "interrupted"
                self.db.execute("""UPDATE encouragement_receipts SET outcome=?
                    WHERE scope=? AND profile=? AND id=?""", (outcome, self.scope, profile, item["id"]))
                self.db.commit()
                self.next_try = 0
                return 1
            self.next_try = now + 30
            return 0
        if now < self.next_try or not profiles:
            return 0
        for profile in profiles:
            row = self.db.execute("""SELECT id,outcome FROM encouragement_receipts
                WHERE scope=? AND profile=? AND acknowledged=0 AND outcome IN ('played','interrupted')
                ORDER BY id LIMIT 1""", (self.scope, profile)).fetchone()
            if row:
                key, outcome = row
                self.job = (self.executor.submit(self.client.acknowledge, profile, key, outcome),
                            "ack", child, profile, now, key, outcome)
                return 0
        # A binding has at most one active profile for a child.
        profile = profiles[0]
        self.job = (self.executor.submit(self.client.fetch, profile), "fetch", child, profile, now, None, None)
        return 0

    def close(self):
        self.executor.shutdown(wait=True, cancel_futures=True)
        self.db.close()
