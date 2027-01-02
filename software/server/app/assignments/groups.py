"""Audited manual regrouping of pending classroom assignments."""
import hashlib
import json
import re
import uuid

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from ..classrooms.service import _principal
from ..plans.service import _verify_publication_manifest
from .service import TaskDenied, TaskConflict
from .tiers import TIERS


def _identifier(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,100}", value) is not None


def _list(values):
    return (isinstance(values, list) and 0 < len(values) <= 1000
            and all(_identifier(v) for v in values) and len(set(values)) == len(values))


def _task(conn, cur, token, task_id):
    account = _principal(conn, cur, "teacher", token)
    cur.execute("""SELECT t.class_id,t.cancelled_at,h.id AS teacher_id FROM tasks t
        JOIN teaching h ON h.class_id=t.class_id AND h.account_id=%s AND h.ended_at IS NULL
        WHERE t.id=%s FOR UPDATE OF t FOR SHARE OF h""", (account, task_id))
    task = cur.fetchone()
    if not task:
        raise TaskDenied()
    return account, task


def regroup(conn, token, task_id, revision, request_key, assignments, tier, tier_revision, segments, reason):
    if (not _identifier(task_id) or not _identifier(request_key) or type(revision) is not int or revision < 1
            or not _list(assignments) or not _list(segments) or tier not in TIERS
            or type(tier_revision) is not int or tier_revision < 1
            or not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 500 or not reason.isprintable()):
        raise ValueError("invalid group decision")
    reason = reason.strip()
    fingerprint = hashlib.sha256(json.dumps([task_id, revision, sorted(assignments), tier, tier_revision, segments, reason],
        ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        account, task = _task(conn, cur, token, task_id)
        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (account + ':' + request_key,))
        cur.execute("SELECT id,target_revision,fingerprint FROM task_group_decisions WHERE teacher_account_id=%s AND request_key=%s",
                    (account, request_key))
        previous = cur.fetchone()
        if previous:
            if previous['fingerprint'] != fingerprint:
                raise TaskConflict()
            return {"decisionId": previous['id'], "revision": previous['target_revision']}
        if task['cancelled_at'] is not None:
            raise TaskConflict()
        cur.execute("SELECT pack_id,rules FROM task_revisions WHERE task_id=%s AND revision=%s", (task_id, revision))
        source = cur.fetchone()
        if not source:
            raise TaskDenied()
        cur.execute("""SELECT p.manifest_key,pub.manifest_bytes,pub.manifest_sha256 FROM story_packs p
            JOIN story_pack_publications pub ON pub.pack_id=p.id WHERE p.id=%s
            AND (pub.visibility='public' OR (pub.visibility='class' AND pub.class_id=%s))
            AND pub.published_at<=now() AND pub.expires_at>now() FOR SHARE OF p,pub""", (source['pack_id'], task['class_id']))
        publication = cur.fetchone()
        if not publication:
            raise TaskDenied()
        _verify_publication_manifest(publication)
        order = source['rules'].get('segmentIds', [])
        if [s for s in order if s in set(segments)] != segments:
            raise ValueError("segments must follow source order")
        cur.execute("""SELECT difficulty,target_minutes,question_count,revision FROM class_task_tiers
            WHERE class_id=%s AND tier=%s FOR SHARE""", (task['class_id'], tier))
        setting = cur.fetchone()
        if not setting or setting['revision'] != tier_revision:
            raise TaskConflict()
        cur.execute("""SELECT a.id,a.child_id,a.enrollment_id,a.feedback_grant_id,a.status
            FROM assignments a JOIN enrollments e ON e.id=a.enrollment_id AND e.status='active'
            JOIN class_grants g ON g.id=a.feedback_grant_id AND g.revoked_at IS NULL
              AND g.granted_at<=now() AND (g.expires_at IS NULL OR g.expires_at>now())
            WHERE a.task_id=%s AND a.revision=%s AND a.id=ANY(%s) FOR UPDATE OF a FOR SHARE OF e,g""",
            (task_id, revision, assignments))
        recipients = cur.fetchall()
        if len(recipients) != len(assignments):
            raise TaskDenied()
        if any(a['status'] != 'pending' for a in recipients):
            raise TaskConflict()
        cur.execute("SELECT 1 FROM reading_sessions WHERE assignment_id=ANY(%s) LIMIT 1", (assignments,))
        if cur.fetchone():
            raise TaskConflict()
        policy = {"tier": tier, "revision": setting['revision'], "difficulty": setting['difficulty'],
                  "targetMinutes": setting['target_minutes'], "questionCount": setting['question_count']}
        decision = uuid.uuid4().hex
        rules = dict(source['rules'], segmentIds=segments, tierPolicy=policy, manualGroup=decision)
        cur.execute("SELECT max(revision)+1 AS n FROM task_revisions WHERE task_id=%s", (task_id,))
        target = cur.fetchone()['n']
        cur.execute("""INSERT INTO task_revisions(task_id,revision,class_id,author_teaching_id,pack_id,rules)
            VALUES (%s,%s,%s,%s,%s,%s)""", (task_id, target, task['class_id'], task['teacher_id'], source['pack_id'], Jsonb(rules)))
        cur.execute("""INSERT INTO task_reading_cycles(task_id,task_revision,revision,start_date,end_date,daily_minutes,updated_by)
            SELECT task_id,%s,1,start_date,end_date,daily_minutes,%s FROM task_reading_cycles
            WHERE task_id=%s AND task_revision=%s""", (target, account, task_id, revision))
        cur.execute("""INSERT INTO task_group_decisions(id,task_id,source_revision,target_revision,teacher_account_id,
            request_key,fingerprint,reason,before_policy,after_policy) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (decision, task_id, revision, target, account, request_key, fingerprint, reason,
             Jsonb(source['rules'].get('tierPolicy')), Jsonb(policy)))
        cur.execute("UPDATE assignments SET status='cancelled' WHERE id=ANY(%s)", (assignments,))
        cur.execute("UPDATE deliveries SET status='cancelled' WHERE assignment_id=ANY(%s)", (assignments,))
        for recipient in recipients:
            new = uuid.uuid4().hex
            cur.execute("""INSERT INTO assignments(id,task_id,revision,pack_id,class_id,child_id,enrollment_id,feedback_grant_id)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""", (new, task_id, target, source['pack_id'], task['class_id'],
                recipient['child_id'], recipient['enrollment_id'], recipient['feedback_grant_id']))
            cur.execute("INSERT INTO task_group_members VALUES (%s,%s,%s)", (decision, recipient['id'], new))
            cur.execute("""SELECT p.id FROM device_profiles p JOIN device_bindings b ON b.id=p.binding_id
                JOIN devices d ON d.id=b.device_id WHERE p.child_id=%s AND p.ended_at IS NULL
                AND b.ended_at IS NULL AND d.state='ready' ORDER BY p.id FOR SHARE OF p,b,d""", (recipient['child_id'],))
            for profile in cur.fetchall():
                cur.execute("""INSERT INTO deliveries(id,assignment_id,profile_id,child_id,pack_id,status)
                    VALUES (%s,%s,%s,%s,%s,'queued')""", (uuid.uuid4().hex, new, profile['id'], recipient['child_id'], source['pack_id']))
        return {"decisionId": decision, "revision": target}


def group_history(conn, token, task_id):
    if not _identifier(task_id):
        raise ValueError("invalid task")
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        _task(conn, cur, token, task_id)
        cur.execute("""SELECT d.id,d.source_revision,d.target_revision,d.reason,d.before_policy,d.after_policy,
            count(m.previous_assignment_id) AS members FROM task_group_decisions d
            JOIN task_group_members m ON m.decision_id=d.id
            JOIN assignments a ON a.id=m.new_assignment_id
            LEFT JOIN enrollments e ON e.id=a.enrollment_id AND e.status='active'
            LEFT JOIN class_grants g ON g.id=a.feedback_grant_id AND g.revoked_at IS NULL
              AND g.granted_at<=now() AND (g.expires_at IS NULL OR g.expires_at>now())
            WHERE d.task_id=%s GROUP BY d.id
            HAVING count(*)=count(*) FILTER (WHERE e.id IS NOT NULL AND g.id IS NOT NULL)
            ORDER BY d.target_revision""", (task_id,))
        return {"items": [{"id": r['id'], "sourceRevision": r['source_revision'], "targetRevision": r['target_revision'],
            "reason": r['reason'], "beforePolicy": r['before_policy'], "afterPolicy": r['after_policy'],
            "members": r['members']} for r in cur.fetchall()]}
