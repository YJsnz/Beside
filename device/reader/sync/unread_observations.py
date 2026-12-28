"""Report connected days only after checking the local reading journal."""
from contextlib import closing
from pathlib import Path
import sqlite3

from .history_encouragement import EncouragementClient, _id


class UnreadObservationClient(EncouragementClient):
    def observe(self, profile, complete):
        if not _id(profile) or type(complete) is not bool:
            raise ValueError("invalid observation")
        result = self._request("/v1/device/profiles/"+profile+"/unread-observation",
                               {"journalComplete": complete})
        if type(result) is not dict or set(result) != {"day"} or not isinstance(result["day"], str):
            raise ValueError("invalid observation response")
        return result["day"]


def report_unread_observations(journal_path, access, client):
    path = Path(journal_path)
    profiles = {g.binding.profile_id for g in access.grants() if _id(g.binding.profile_id)}
    pending = set()
    if path.is_file():
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
            pending = {r[0] for r in db.execute(
                "SELECT DISTINCT profile_id FROM reading_event_journal WHERE acknowledged=0")}
    for profile in sorted(profiles):
        client.observe(profile, profile not in pending)
