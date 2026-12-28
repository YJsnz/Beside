"""Class-scoped task tier settings with optimistic revisions."""
import re

from psycopg.rows import dict_row

from ..classrooms.service import _principal
from .service import TaskDenied, TaskConflict

TIERS = ("basic", "advanced", "high")


def _authorize(conn, cur, token, class_id):
    if not isinstance(class_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", class_id):
        raise ValueError("invalid class")
    account = _principal(conn, cur, "teacher", token)
    cur.execute("""SELECT id FROM teaching WHERE class_id=%s AND account_id=%s
        AND ended_at IS NULL FOR SHARE""", (class_id, account))
    if not cur.fetchone():
        raise TaskDenied()
    return account


def list_tiers(conn, token, class_id):
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        _authorize(conn, cur, token, class_id)
        cur.execute("""SELECT tier,difficulty,target_minutes,question_count,revision
            FROM class_task_tiers WHERE class_id=%s""", (class_id,))
        rows = {r['tier']: r for r in cur.fetchall()}
        return {"items": [{"tier": tier, "difficulty": rows[tier]['difficulty'],
            "targetMinutes": rows[tier]['target_minutes'], "questionCount": rows[tier]['question_count'],
            "revision": rows[tier]['revision']} for tier in TIERS if tier in rows]}


def save_tier(conn, token, class_id, tier, revision, difficulty, minutes, questions):
    if (tier not in TIERS or any(type(v) is not int for v in (revision, difficulty, minutes, questions))
            or revision < 0 or not 1 <= difficulty <= 5 or not 1 <= minutes <= 120 or not 0 <= questions <= 20):
        raise ValueError("invalid tier settings")
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        account = _authorize(conn, cur, token, class_id)
        cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s),hashtext(%s))", (class_id, tier))
        cur.execute("SELECT revision FROM class_task_tiers WHERE class_id=%s AND tier=%s FOR UPDATE", (class_id, tier))
        row = cur.fetchone()
        if (row['revision'] if row else 0) != revision:
            raise TaskConflict()
        new_revision = revision + 1
        cur.execute("""INSERT INTO class_task_tiers(class_id,tier,difficulty,target_minutes,question_count,revision,updated_by)
            VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (class_id,tier) DO UPDATE SET
            difficulty=EXCLUDED.difficulty,target_minutes=EXCLUDED.target_minutes,question_count=EXCLUDED.question_count,
            revision=EXCLUDED.revision,updated_by=EXCLUDED.updated_by,updated_at=now()""",
            (class_id, tier, difficulty, minutes, questions, new_revision, account))
        return {"tier": tier, "difficulty": difficulty, "targetMinutes": minutes,
                "questionCount": questions, "revision": new_revision}
