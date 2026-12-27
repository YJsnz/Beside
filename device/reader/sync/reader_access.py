"""Resolve reading access from the current synchronized authorization replica."""

import sqlite3
import time

from ..dialogue.question_flow import UploadBinding
from ..runtime import BookAccess


class ReplicaReaderAccess:
    """Read grant items on the reading thread, rechecking changes and expiry.

    Grant values contain binding, expiresAtMs and optional knowledge. They must
    originate from the authenticated synchronization channel. Invalid replicas
    deny access. The caller owns and closes the replica.
    """

    def __init__(self, replica, *, clock=time.time):
        self.replica, self.clock = replica, clock
        self._version, self._grants = None, {}

    def _current(self):
        try:
            version = (self.replica.db.execute("PRAGMA data_version").fetchone()[0], self.replica.cursor)
            if version != self._version:
                grants = {}
                if self.replica.cursor is not None:
                    for grant_id, value in self.replica.items("grant"):
                        if (set(value) != {"binding", "expiresAtMs", "knowledge"}
                                or type(value["expiresAtMs"]) is not int or value["expiresAtMs"] <= 0
                                or not isinstance(value["knowledge"], list)
                                or len(value["knowledge"]) > 1000
                                or not all(isinstance(item, dict) for item in value["knowledge"])):
                            raise ValueError("invalid reading grant")
                        binding = UploadBinding(**value["binding"])
                        key = (binding.child_id, binding.book_id)
                        if key in grants:
                            raise ValueError("ambiguous reading grant")
                        grants[key] = (value["expiresAtMs"], BookAccess(binding, tuple(value["knowledge"]), grant_id))
                self._grants, self._version = grants, version
            now_ms = self.clock() * 1000
            return {key: access for key, (expiry, access) in self._grants.items() if expiry > now_ms}
        except (ValueError, TypeError, KeyError, sqlite3.Error):
            self._version, self._grants = None, {}
            return {}

    def authorize_child(self, child_id):
        return any(child == child_id for child, _ in self._current())

    def resolve_access(self, child_id, book_id):
        return self._current().get((child_id, book_id))

    def grants(self):
        return tuple(self._current().values())
