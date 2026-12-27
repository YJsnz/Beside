"""Optional, non-blocking rest prompts based on effective daily reading time."""
from datetime import date
import sqlite3


class RestAdvisory:
    """A prompt is offered at most once per child and local calendar day.

    The caller supplies effective reading time only and a verified local audio
    resolver. This class never pauses, locks or changes a reading session.
    """

    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.execute("""CREATE TABLE IF NOT EXISTS rest_advisories (
            child TEXT NOT NULL, day TEXT NOT NULL, outcome TEXT NOT NULL,
            PRIMARY KEY(child,day))""")
        self.db.commit()

    def check(self, child_id, day, effective_ms, limit_ms, *, resolve_authorized_audio, play):
        if (not isinstance(child_id, str) or not child_id.strip() or type(day) is not date
                or type(effective_ms) is not int or effective_ms < 0
                or type(limit_ms) is not int or limit_ms <= 0):
            raise ValueError("invalid daily reading totals")
        if effective_ms < limit_ms:
            return "below_limit"
        key = (child_id, day.isoformat())
        if self.db.execute("SELECT 1 FROM rest_advisories WHERE child=? AND day=?", key).fetchone():
            return "already_offered"
        audio = resolve_authorized_audio(child_id)
        if audio is None:
            return "no_authorized_audio"
        self.db.execute("INSERT INTO rest_advisories VALUES (?,?,'started')", key)
        self.db.commit()
        try:
            outcome = "played" if play(audio) is True else "interrupted"
        except Exception:
            outcome = "interrupted"
        self.db.execute("UPDATE rest_advisories SET outcome=? WHERE child=? AND day=?", (outcome, *key))
        self.db.commit()
        return outcome

    def close(self):
        self.db.close()
