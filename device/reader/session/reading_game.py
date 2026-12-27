"""Route registered game cards without changing the active book or child."""
from dataclasses import dataclass
import sqlite3


@dataclass(frozen=True)
class GameContext:
    child_id: str
    session_id: str
    book_id: str
    edition_id: str
    segment_id: str


@dataclass(frozen=True)
class GameResult:
    status: str
    feedback: str | None = None
    correct: bool | None = None


class ReadingGame:
    """Cards are registered separately from child and book cards.

    Questions must come from a verified content manifest. One answer is
    recorded per question and reading session, before feedback is returned.
    """

    def __init__(self, registry, path):
        self.registry = registry
        self.cards = {}
        self.active = None
        self.db = sqlite3.connect(path)
        self.db.execute("""CREATE TABLE IF NOT EXISTS game_answers (
            child TEXT, session TEXT, book TEXT, edition TEXT, question TEXT,
            card TEXT, correct INTEGER, PRIMARY KEY(child,session,book,edition,question))""")
        self.db.commit()

    def register(self, uid, option):
        if not isinstance(uid, bytes) or len(uid) not in (4, 7, 10) or not isinstance(option, str) or not option.strip():
            raise ValueError("invalid game card")
        if self.registry.resolve(uid) is not None or (uid in self.cards and self.cards[uid] != option):
            raise ValueError("card already bound")
        self.cards[uid] = option

    def recognizes(self, uid):
        return uid in self.cards

    def begin(self, question, context, *, book_id, edition_id):
        if (not isinstance(context, GameContext) or not all(isinstance(v, str) and v.strip() for v in
                (context.child_id, context.session_id, context.book_id, context.edition_id, context.segment_id))
                or (book_id, edition_id) != (context.book_id, context.edition_id)
                or question["segmentId"] != context.segment_id):
            raise ValueError("question outside current segment")
        options = frozenset(o["card"] for o in question["options"])
        accepted = frozenset(question["accepted"])
        if not accepted or not accepted <= options:
            raise ValueError("invalid accepted options")
        self.active = (context, question["id"], options, accepted,
                       question["correctFeedback"], question["retryFeedback"])

    def cancel(self):
        self.active = None

    def scan(self, uid, context):
        if uid not in self.cards:
            return None
        if self.registry.resolve(uid) is not None:
            raise ValueError("game card conflicts with identity registry")
        if not self.active or self.active[0] != context:
            self.active = None
            return GameResult("inactive")
        ctx, question, options, accepted, correct_feedback, retry_feedback = self.active
        option = self.cards[uid]
        if option not in options:
            return GameResult("invalid_option")
        correct = option in accepted
        key = (ctx.child_id, ctx.session_id, ctx.book_id, ctx.edition_id, question)
        cursor = self.db.execute("INSERT OR IGNORE INTO game_answers VALUES (?,?,?,?,?,?,?)",
                                 (*key, option, int(correct)))
        self.db.commit()
        self.active = None
        if not cursor.rowcount:
            return GameResult("already_answered")
        return GameResult("answered", correct_feedback if correct else retry_feedback, correct)

    def close(self):
        self.db.close()
