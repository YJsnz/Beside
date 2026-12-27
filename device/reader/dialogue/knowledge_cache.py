"""Refresh reviewed knowledge for an authorized installed pack."""
import json
import sqlite3
import time

from ..sync import https_client as https
from .evidence import EvidenceIndex
from .question_flow import UploadBinding


class KnowledgeCache:
    def __init__(self, path, base_url, token_provider, *, ttl=3600, clock=time.time, transport=None):
        if type(ttl) is not int or not 1 <= ttl <= 86400:
            raise ValueError("invalid knowledge cache lifetime")
        self.http = https.ReadingHttpsClient(base_url, token_provider, transport=transport)
        self.http.endpoint_url = self.http.endpoint_url[:-len(https.ENDPOINT_PATH)] + "/v1/reader/knowledge"
        self.ttl, self.clock = ttl, clock
        self.db = sqlite3.connect(path)
        self.db.execute("""CREATE TABLE IF NOT EXISTS reader_knowledge_cache (
            scope TEXT PRIMARY KEY, issued REAL NOT NULL, expires REAL NOT NULL, payload TEXT NOT NULL)""")
        self.db.commit()

    @staticmethod
    def _scope(binding, delivery_id):
        if not isinstance(binding, UploadBinding) or (binding.assignment_id and delivery_id):
            raise ValueError("invalid knowledge scope")
        return json.dumps([binding.child_id, binding.profile_id, binding.pack_id, binding.book_id,
            binding.edition_id, binding.pack_revision, binding.assignment_id, delivery_id], separators=(",", ":"))

    def invalidate(self, binding, *, delivery_id=None):
        self.db.execute("DELETE FROM reader_knowledge_cache WHERE scope=?", (self._scope(binding, delivery_id),))
        self.db.commit()

    def refresh(self, binding, manifest, *, delivery_id=None):
        scope = self._scope(binding, delivery_id)
        payload = {"profile_id": binding.profile_id, "pack_id": binding.pack_id}
        if binding.assignment_id:
            payload["assignment_id"] = binding.assignment_id
        if delivery_id:
            payload["delivery_id"] = delivery_id
        headers = {"Authorization": "Bearer " + self.http._obtain_token(),
                   "Content-Type": "application/json", "Accept": "application/json"}
        try:
            body = self.http._send(headers, json.dumps(payload).encode("utf-8"))
        except https.HttpStatusError as error:
            if error.status_code in (401, 403, 404):
                self.invalidate(binding, delivery_id=delivery_id)
            raise
        try:
            data = json.loads(body.decode("utf-8"), object_pairs_hook=https._unique_object,
                              parse_constant=https._reject_constant)
            if (not isinstance(data, dict) or set(data) != {
                    "version", "packId", "bookId", "editionId", "packRevision", "entries"}
                    or type(data["version"]) is not int or data["version"] != 1
                    or type(data["packRevision"]) is not int
                    or (data["packId"], data["bookId"], data["editionId"], data["packRevision"]) !=
                       (binding.pack_id, binding.book_id, binding.edition_id, binding.pack_revision)
                    or (manifest["bookId"], manifest["editionId"], manifest["packRevision"]) !=
                       (binding.book_id, binding.edition_id, binding.pack_revision)
                    or not isinstance(data["entries"], list) or len(data["entries"]) > 1000):
                raise ValueError()
            EvidenceIndex(manifest["segments"], data["entries"], default_book_id=binding.book_id,
                          default_edition_id=binding.edition_id)
        except (ValueError, TypeError, KeyError, UnicodeError, RecursionError):
            self.invalidate(binding, delivery_id=delivery_id)
            raise https.ResponseValidationError("invalid knowledge response") from None
        now = self.clock()
        self.db.execute("INSERT OR REPLACE INTO reader_knowledge_cache VALUES (?,?,?,?)",
                        (scope, now, now + self.ttl, json.dumps(data["entries"], ensure_ascii=False)))
        self.db.commit()
        return data["entries"]

    def get(self, binding, *, authorized, delivery_id=None):
        if authorized is not True:
            self.invalidate(binding, delivery_id=delivery_id)
            return ()
        row = self.db.execute("SELECT issued,expires,payload FROM reader_knowledge_cache WHERE scope=?",
                              (self._scope(binding, delivery_id),)).fetchone()
        if not row:
            return ()
        if not row[0] <= self.clock() < row[1]:
            self.invalidate(binding, delivery_id=delivery_id)
            return ()
        return tuple(json.loads(row[2]))

    def close(self):
        self.db.close()
