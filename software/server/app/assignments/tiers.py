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


def task_evidence(conn, token, task_id, revision):
    if (not isinstance(task_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", task_id)
            or type(revision) is not int or revision < 1):
        raise ValueError("invalid task revision")
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT class_id FROM tasks WHERE id=%s FOR SHARE", (task_id,))
        task = cur.fetchone()
        if not task:
            raise TaskDenied()
        _authorize(conn, cur, token, task['class_id'])
        cur.execute("""SELECT r.pack_id,r.rules,COALESCE(c.category,'unclassified') AS category
            FROM task_revisions r LEFT JOIN story_pack_categories c ON c.pack_id=r.pack_id
            WHERE r.task_id=%s AND r.revision=%s""", (task_id, revision))
        settings = cur.fetchone()
        if not settings:
            raise TaskDenied()
        cur.execute("""SELECT a.id FROM assignments a JOIN enrollments e ON e.id=a.enrollment_id AND e.status='active'
            JOIN class_grants g ON g.id=a.feedback_grant_id AND g.revoked_at IS NULL
              AND g.granted_at<=now() AND (g.expires_at IS NULL OR g.expires_at>now())
            WHERE a.task_id=%s AND a.revision=%s AND a.status<>'cancelled' FOR SHARE OF a,e,g""", (task_id, revision))
        allowed = [r['id'] for r in cur.fetchall()]
        cur.execute("""SELECT a.id,a.child_id,a.status,COALESCE(sum(s.effective_ms),0) AS duration,
            COALESCE(sum(s.question_count),0) AS questions,count(rs.id) AS sessions
            FROM assignments a
            LEFT JOIN reading_sessions rs ON rs.assignment_id=a.id
            LEFT JOIN reading_session_summaries s ON s.session_id=rs.id
            WHERE a.id=ANY(%s) GROUP BY a.id,a.child_id,a.status ORDER BY a.id""", (allowed,))
        rows = cur.fetchall()
        items = [{"assignmentId": r['id'], "childId": r['child_id'], "status": r['status'],
                  "effectiveMs": int(r['duration']), "questions": int(r['questions']),
                  "sessions": int(r['sessions'])} for r in rows]
        policy = settings['rules'].get('tierPolicy') or {}
        return {"taskId": task_id, "revision": revision, "packId": settings['pack_id'],
                "category": settings['category'], "difficulty": policy.get('difficulty'),
                "tier": policy.get('tier'), "total": len(items),
                "completed": sum(i['status'] == 'completed' for i in items),
                "effectiveMs": sum(i['effectiveMs'] for i in items),
                "questions": sum(i['questions'] for i in items), "assignments": items}
