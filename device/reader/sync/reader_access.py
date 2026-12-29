"""Resolve reading access from the current synchronized authorization replica."""

import sqlite3
import time

from ..dialogue.question_flow import UploadBinding
from ..planner.source import ReadingSourceCandidate
from ..planner.source_grants import SourceGrant
from ..planner.edition_access import EditionAccess, EditionScope, NARRATION_MODES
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
                        if (set(value) - {"segmentIds", "narrationMode", "narrationBases", "teacherGrantId"} != {"binding", "expiresAtMs", "knowledge"}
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
                        teacher_grant = value.get("teacherGrantId")
                        if teacher_grant is not None and (binding.assignment_id is None or not isinstance(teacher_grant, str)
                                or not 1 <= len(teacher_grant) <= 128 or any(not 0x21 <= ord(c) <= 0x7e for c in teacher_grant)):
                            raise ValueError("invalid teacher grant")
                        mode = value.get("narrationMode")
                        if mode is not None and (mode not in NARRATION_MODES or binding.assignment_id is not None
                                                 or binding.family_delivery_id is not None):
                            raise ValueError("invalid narration grant")
                        bases = value.get("narrationBases", [])
                        if (not isinstance(bases, list) or len(bases) > 1000 or bool(bases) != (mode is not None)
                                or any(not isinstance(pair, list) or len(pair) != 2 or
                                       any(not isinstance(x, str) or not x or len(x) > 128 for x in pair) for pair in bases)):
                            raise ValueError("invalid narration base")
                        SourceGrant(grant_id, self._candidate(binding))
                        key = (binding.child_id, binding.profile_id, binding.pack_id,
                               binding.assignment_id, binding.family_delivery_id)
                        if key in grants:
                            raise ValueError("duplicate reading source")
                        grants[key] = (value["expiresAtMs"], BookAccess(binding, tuple(value["knowledge"]), grant_id,
                            tuple(segments), mode, tuple(map(tuple, bases)), teacher_grant))
                self._grants, self._version = grants, version
            now_ms = self.clock() * 1000
            gate = EditionAccess(self.replica, clock=self.clock)
            return {key: access for key, (expiry, access) in self._grants.items() if expiry > now_ms and
                    (access.narration_mode is None or gate.allowed(EditionScope(access.binding.child_id,
                     access.binding.book_id, access.binding.edition_id, access.binding.pack_revision, access.narration_mode)))}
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
