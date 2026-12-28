"""Resolve reading access from the current synchronized authorization replica."""

import sqlite3
import time

from ..dialogue.question_flow import UploadBinding
from ..planner.source import ReadingSourceCandidate
from ..planner.source_grants import SourceGrant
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
                        if (set(value) - {"segmentIds"} != {"binding", "expiresAtMs", "knowledge"}
                                or type(value["expiresAtMs"]) is not int or value["expiresAtMs"] <= 0
                                or not isinstance(value["knowledge"], list)
                                or len(value["knowledge"]) > 1000
                                or not all(isinstance(item, dict) for item in value["knowledge"])):
                            raise ValueError("invalid reading grant")
                        segments = value.get("segmentIds", [])
                        if (not isinstance(segments, list) or len(segments) > 1000 or
                                any(not isinstance(s, str) or not s for s in segments)
                                or len(set(segments)) != len(segments)):
                            raise ValueError("invalid reading segments")
                        binding = UploadBinding(**value["binding"])
                        SourceGrant(grant_id, self._candidate(binding))
                        key = (binding.child_id, binding.profile_id, binding.pack_id,
                               binding.assignment_id, binding.family_delivery_id)
                        if key in grants:
                            raise ValueError("duplicate reading source")
                        grants[key] = (value["expiresAtMs"], BookAccess(binding, tuple(value["knowledge"]), grant_id, tuple(segments)))
                self._grants, self._version = grants, version
            now_ms = self.clock() * 1000
            return {key: access for key, (expiry, access) in self._grants.items() if expiry > now_ms}
        except (ValueError, TypeError, KeyError, sqlite3.Error):
            self._version, self._grants = None, {}
            return {}

    def authorize_child(self, child_id):
        return any(key[0] == child_id for key in self._current())

    @staticmethod
    def _candidate(binding):
        scope = (binding.child_id, binding.profile_id, binding.pack_id)
        if binding.family_delivery_id is not None:
            return ReadingSourceCandidate.family_delivery(*scope, binding.family_delivery_id)
        if binding.assignment_id is not None:
            return ReadingSourceCandidate.class_assignment(*scope, binding.assignment_id)
        return ReadingSourceCandidate.free(*scope)

    def source_grants(self, child_id, book_id):
        """Return current independently scoped candidates and their grant identities."""
        return tuple(SourceGrant(access.grant_id, self._candidate(access.binding))
                     for access in self._current().values()
                     if (access.binding.child_id, access.binding.book_id) == (child_id, book_id))

    def access_for_grant(self, child_id, book_id, grant_id):
        return next((access for access in self._current().values()
                     if (access.binding.child_id, access.binding.book_id, access.grant_id)
                     == (child_id, book_id, grant_id)), None)

    def resolve_access(self, child_id, book_id):
        matches = [access for access in self._current().values()
                   if (access.binding.child_id, access.binding.book_id) == (child_id, book_id)]
        # The legacy host cannot yet carry family scope through pending questions.
        if len(matches) != 1 or matches[0].binding.family_delivery_id is not None:
            return None
        return matches[0]

    def grants(self):
        return tuple(self._current().values())
