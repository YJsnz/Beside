"""Read only dashboard projections, scoped to the current application account."""
from datetime import datetime, timedelta, timezone
import json
import re

from ..auth.sessions import authenticate_session
from ..plans.service import _verify_publication_manifest
from ..reading.events import _selected_coverage_complete


class DashboardUnauthorized(Exception):
    """The application session is no longer valid."""


def timeline_page(cur, child_id, now, before=None, limit=50):
    """Read a stable, bounded page of one child's recent reading sessions."""
    if before is not None and (not isinstance(before, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", before)):
        raise ValueError("invalid timeline cursor")
    cutoff = now - timedelta(days=7)
    boundary = None
    if before:
        cur.execute("""SELECT started_at,id FROM reading_sessions
            WHERE child_id=%s AND id=%s AND started_at>=%s AND started_at<=%s""", (child_id, before, cutoff, now))
        boundary = cur.fetchone()
        if not boundary:
            raise ValueError("invalid timeline cursor")
    cur.execute("""
        SELECT s.id,p.book_id,s.pack_id,s.started_at,COALESCE(r.ended,false),COALESCE(r.effective_ms,0),
          CASE WHEN s.assignment_id IS NOT NULL THEN 'class' WHEN s.family_plan_id IS NOT NULL THEN 'family'
               ELSE 'free' END, a.status
        FROM reading_sessions s JOIN story_packs p ON p.id=s.pack_id
        LEFT JOIN reading_session_summaries r ON r.session_id=s.id
        LEFT JOIN assignments a ON a.id=s.assignment_id
        WHERE s.child_id=%s AND s.started_at>=%s AND s.started_at<=%s
          AND (%s::timestamptz IS NULL OR (s.started_at,s.id)<(%s::timestamptz,%s::text))
        ORDER BY s.started_at DESC,s.id DESC LIMIT %s
    """, (child_id, cutoff, now, boundary[0] if boundary else None,
          boundary[0] if boundary else None, boundary[1] if boundary else None, limit + 1))
    rows = cur.fetchall()
    items = [{"id": i, "bookId": book, "packId": pack, "startedAt": started.isoformat(),
              "finished": ended, "effectiveMs": int(ms), "source": source, "taskResult": status}
             for i, book, pack, started, ended, ms, source, status in rows[:limit]]
    return {"items": items, "nextBefore": items[-1]["id"] if len(rows) > limit else None}


def parent_timeline(conn, token, child_id, before=None, now=None):
    if not isinstance(child_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", child_id):
        raise ValueError("invalid child")
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    with conn.transaction(), conn.cursor() as cur:
        authorize_parent_child(conn, cur, token, child_id)
        return timeline_page(cur, child_id, now, before)


def authorize_parent_child(conn, cur, token, child_id):
    if not isinstance(child_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", child_id):
        raise ValueError("invalid child")
    principal = authenticate_session(conn, "parent", token)
    if principal is None:
        raise DashboardUnauthorized()
    cur.execute("SELECT id FROM accounts WHERE id=%s FOR SHARE", (principal.account_id,))
    cur.execute("SELECT id FROM app_sessions WHERE id=%s FOR SHARE", (principal.session_id,))
    if authenticate_session(conn, "parent", token) != principal:
        raise DashboardUnauthorized()
    cur.execute("""SELECT 1 FROM child_access a JOIN family_members m
        ON m.id=a.member_id AND m.family_id=a.family_id WHERE a.child_id=%s
        AND m.account_id=%s AND m.ended_at IS NULL FOR SHARE OF a,m""", (child_id, principal.account_id))
    if not cur.fetchone():
        raise PermissionError()


def dashboard(conn, application, token, now=None):
    """Return only currently authorized data. Weeks start Monday in UTC."""
    if application not in ("parent", "teacher"):
        raise DashboardUnauthorized()
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    monday = now.date() - timedelta(days=now.weekday())
    start = datetime.combine(monday, datetime.min.time(), timezone.utc)
    with conn.transaction(), conn.cursor() as cur:
        principal = authenticate_session(conn, application, token)
        if principal is None:
            raise DashboardUnauthorized()
        # Serialize with account disable and session revocation.
        cur.execute("SELECT id FROM accounts WHERE id=%s FOR SHARE", (principal.account_id,))
        cur.execute("SELECT id FROM app_sessions WHERE id=%s FOR SHARE", (principal.session_id,))
        if authenticate_session(conn, application, token) != principal:
            raise DashboardUnauthorized()
        result = {"application": application, "weekStart": monday.isoformat(),
                  "children": [], "classes": [], "packs": []}
        if application == "parent":
            result["accountId"] = principal.account_id
            cur.execute("""
                SELECT f.id,f.label FROM families f JOIN family_members m ON m.family_id=f.id
                WHERE m.account_id=%s AND m.is_admin AND m.ended_at IS NULL
                ORDER BY f.id LIMIT 100
            """, (principal.account_id,))
            families = cur.fetchall()
            result["families"] = []
            for family_id, label in families:
                cur.execute("""
                    SELECT c.id,c.nickname FROM children c
                    JOIN child_access a ON a.child_id=c.id AND a.family_id=c.family_id
                    JOIN family_members m ON m.id=a.member_id AND m.family_id=a.family_id
                    WHERE c.family_id=%s AND m.account_id=%s AND m.is_admin
                      AND m.ended_at IS NULL AND a.role='guardian' ORDER BY c.id
                """, (family_id, principal.account_id))
                family_children = [{"id": i, "nickname": n} for i, n in cur.fetchall()]
                for child in family_children:
                    cur.execute("""SELECT m.id,m.account_id FROM child_access a
                        JOIN family_members m ON m.id=a.member_id AND m.family_id=a.family_id
                        WHERE a.child_id=%s AND a.family_id=%s AND a.role='companion'
                        AND m.ended_at IS NULL ORDER BY m.id""", (child["id"], family_id))
                    child["companions"] = [{"memberId": i, "accountId": account} for i, account in cur.fetchall()]
                cur.execute("""
                    SELECT p.id,p.device_id,b.id
                    FROM pairing_challenges p JOIN family_members m ON m.id=p.claimed_by
                    LEFT JOIN pairing_confirmations c ON c.challenge_id=p.id
                    LEFT JOIN device_bindings b ON b.id=c.binding_id AND b.ended_at IS NULL
                    WHERE m.family_id=%s AND m.ended_at IS NULL AND m.is_admin
                      AND ((p.consumed_at IS NULL AND p.invalidated_at IS NULL AND p.expires_at>now())
                           OR b.id IS NOT NULL)
                    ORDER BY p.expires_at DESC LIMIT 100
                """, (family_id,))
                rows = cur.fetchall()
                devices = []
                for challenge, device, binding in rows:
                    enabled = []
                    if binding:
                        cur.execute("""SELECT child_id FROM device_profiles
                            WHERE binding_id=%s AND ended_at IS NULL""", (binding,))
                        enabled = [r[0] for r in cur.fetchall()]
                    devices.append({"challengeId": challenge, "deviceId": device,
                        "status": "bound" if binding else "pending", "bindingId": binding or "",
                        "enabledChildIds": [c["id"] for c in family_children if c["id"] in enabled]})
                result["families"].append({"id": family_id, "label": label, "devices": devices,
                                           "children": family_children})
        cur.execute("""
            SELECT s.id,s.manifest_key,p.manifest_bytes,p.manifest_sha256,p.family_id,p.class_id
            FROM story_packs s JOIN story_pack_publications p ON p.pack_id=s.id
            WHERE p.published_at<=now() AND p.expires_at>now() AND (p.visibility='public' OR
                (%s='parent' AND p.visibility='family' AND EXISTS (
                    SELECT 1 FROM family_members m JOIN child_access a ON a.member_id=m.id AND a.family_id=m.family_id
                    WHERE m.family_id=p.family_id AND m.account_id=%s AND m.ended_at IS NULL AND a.role='guardian')) OR
                (%s='teacher' AND p.visibility='class' AND EXISTS (
                    SELECT 1 FROM teaching h WHERE h.class_id=p.class_id AND h.account_id=%s AND h.ended_at IS NULL)))
            ORDER BY (p.visibility='family') DESC, s.id LIMIT 100
        """, (application, principal.account_id, application, principal.account_id))
        for pack_id, key, raw, digest, family_id, class_id in cur.fetchall():
            publication = {"manifest_key": key, "manifest_bytes": raw, "manifest_sha256": digest}
            segments = _verify_publication_manifest(publication)
            manifest = json.loads(bytes(raw))
            item = {"id": pack_id, "title": str(manifest.get("title") or manifest.get("bookId") or pack_id),
                                    "segmentIds": list(segments), "segments": [
                                        {"id": s["segmentId"], "page": s.get("page", 1), "text": s.get("text", "")}
                                        for s in manifest["segments"]]}
            if family_id is not None:
                item["familyId"] = family_id
            if class_id is not None:
                item["classId"] = class_id
            result["packs"].append(item)
        if application == "parent":
            cur.execute("""
                SELECT c.id, c.nickname, bool_or(a.role='guardian') FROM children c
                JOIN child_access a ON a.child_id=c.id AND a.family_id=c.family_id
                JOIN family_members m ON m.id=a.member_id AND m.family_id=a.family_id
                WHERE m.account_id=%s AND m.ended_at IS NULL
                GROUP BY c.id,c.nickname ORDER BY c.id LIMIT 100
            """, (principal.account_id,))
            children = cur.fetchall()
            for child_id, nickname, can_encourage in children:
                cur.execute("""
                    SELECT (s.started_at AT TIME ZONE 'UTC')::date,
                           COALESCE(sum(r.effective_ms),0), COALESCE(sum(r.question_count),0)
                    FROM reading_sessions s JOIN reading_session_summaries r ON r.session_id=s.id
                    WHERE s.child_id=%s AND s.started_at >= %s AND s.started_at < %s
                    GROUP BY 1
                """, (child_id, start, start + timedelta(days=7)))
                days = [0] * 7
                questions = 0
                for day, ms, count in cur.fetchall():
                    days[(day - monday).days] = int(ms)
                    questions += int(count)
                cur.execute("""
                    SELECT s.id, p.book_id, s.started_at, r.ended, r.effective_ms
                    FROM reading_sessions s JOIN story_packs p ON p.id=s.pack_id
                    LEFT JOIN reading_session_summaries r ON r.session_id=s.id
                    WHERE s.child_id=%s ORDER BY s.started_at DESC, s.id LIMIT 10
                """, (child_id,))
                recent = [{"id": i, "bookId": b, "startedAt": t.isoformat(),
                           "finished": bool(end), "effectiveMs": int(ms or 0)}
                          for i, b, t, end, ms in cur.fetchall()]
                timeline = timeline_page(cur, child_id, now)
                cur.execute("""
                    SELECT p.id,r.pack_id,r.start_date,r.end_date,r.revision,r.rules
                    FROM family_plans p JOIN family_plan_revisions r ON r.family_plan_id=p.id
                    WHERE p.child_id=%s AND p.status='active'
                      AND r.revision=(SELECT max(v.revision) FROM family_plan_revisions v
                                      WHERE v.family_plan_id=p.id)
                    ORDER BY r.created_at DESC LIMIT 20
                """, (child_id,))
                plans = [{"id": i, "packId": p, "startDate": a.isoformat(), "endDate": b.isoformat(),
                          "revision": rev, "segmentIds": rules["segmentIds"]}
                         for i, p, a, b, rev, rules in cur.fetchall()]
                for plan in plans:
                    cur.execute("""
                        SELECT s.id,s.started_at,COALESCE(r.ended,false)
                        FROM reading_sessions s
                        LEFT JOIN reading_session_summaries r ON r.session_id=s.id
                        WHERE s.family_plan_id=%s AND s.family_plan_revision=%s
                          AND s.child_id=%s AND s.pack_id=%s
                    """, (plan["id"], plan["revision"], child_id, plan["packId"]))
                    sessions = cur.fetchall()
                    ended = [(sid, start) for sid, start, finished in sessions if finished]
                    complete = _selected_coverage_complete(cur, plan["packId"], plan["segmentIds"], ended)
                    plan["readingStatus"] = "completed" if complete else "reading" if sessions else "pending"
                cur.execute("""SELECT e.id,c.name,e.status,EXISTS (
                    SELECT 1 FROM class_grants g WHERE g.enrollment_id=e.id AND g.purpose='question_text'
                    AND g.revoked_at IS NULL AND g.granted_at<=now()
                    AND (g.expires_at IS NULL OR g.expires_at>now())) FROM enrollments e
                    JOIN classrooms c ON c.id=e.class_id WHERE e.child_id=%s
                      AND e.status IN ('pending','active')
                      AND EXISTS (SELECT 1 FROM child_access a JOIN family_members m ON m.id=a.member_id
                        WHERE a.child_id=e.child_id AND a.role='guardian' AND m.account_id=%s
                          AND m.ended_at IS NULL) ORDER BY e.id""", (child_id, principal.account_id))
                enrollments = [{"id": i, "className": n, "status": s, "questionGranted": granted}
                               for i, n, s, granted in cur.fetchall()]
                result["children"].append({"id": child_id, "nickname": nickname, "canEncourage": can_encourage,
                    "daysMs": days, "questions": questions, "recent": recent, "plans": plans,
                    "timeline": timeline["items"], "timelineNext": timeline["nextBefore"],
                    "enrollments": enrollments})
        else:
            cur.execute("""
                SELECT c.id,c.name FROM classrooms c JOIN teaching t ON t.class_id=c.id
                WHERE t.account_id=%s AND t.ended_at IS NULL ORDER BY c.id LIMIT 100
            """, (principal.account_id,))
            classes = cur.fetchall()
            cur.execute("""SELECT i.id,c.name FROM class_teacher_invitations i
                JOIN classrooms c ON c.id=i.class_id JOIN teaching t ON t.id=i.issuer_id
                JOIN teacher_qualifications q ON q.account_id=i.recipient_id AND q.revoked_at IS NULL
                WHERE i.recipient_id=%s AND i.accepted_at IS NULL AND i.revoked_at IS NULL
                  AND i.expires_at>now() AND t.ended_at IS NULL ORDER BY i.id LIMIT 100""", (principal.account_id,))
            result["accountId"] = principal.account_id
            result["teacherInvitations"] = [{"id": i, "className": name} for i, name in cur.fetchall()]
            for class_id, name in classes:
                cur.execute("""SELECT role='lead' FROM teaching WHERE class_id=%s AND account_id=%s
                    AND ended_at IS NULL""", (class_id, principal.account_id))
                is_lead = cur.fetchone()[0]
                teachers = []
                if is_lead:
                    cur.execute("""SELECT id,account_id,role FROM teaching WHERE class_id=%s
                        AND ended_at IS NULL ORDER BY role,id""", (class_id,))
                    teachers = [{"id": i, "accountId": a, "role": r} for i, a, r in cur.fetchall()]
                cur.execute("""
                    SELECT v.task_id,v.revision,r.pack_id,r.rules,count(*),count(*) FILTER (WHERE v.status='completed'),
                           count(*) FILTER (WHERE v.status='reading')
                    FROM teaching_progress v JOIN task_revisions r ON r.task_id=v.task_id AND r.revision=v.revision
                    WHERE v.teacher_account_id=%s AND v.class_id=%s AND v.status<>'cancelled'
                    GROUP BY v.task_id,v.revision,r.pack_id,r.rules ORDER BY v.task_id,v.revision DESC LIMIT 100
                """, (principal.account_id, class_id))
                tasks = [{"id": i, "revision": rev, "packId": pack, "total": n, "completed": done,
                          "reading": reading, "segmentIds": rules.get("segmentIds", []),
                          "dueDate": rules.get("dueDate"), "activityMode": rules.get("activityMode", "reading")}
                         for i, rev, pack, rules, n, done, reading in cur.fetchall()]
                cur.execute("""
                    SELECT a.task_id,a.revision,r.pack_id,r.rules,count(*),
                           count(*) FILTER (WHERE a.status='completed'),
                           count(*) FILTER (WHERE a.status='reading')
                    FROM assignments a JOIN tasks t ON t.id=a.task_id AND t.cancelled_at IS NOT NULL
                    JOIN task_revisions r ON r.task_id=a.task_id AND r.revision=a.revision
                    JOIN enrollments e ON e.id=a.enrollment_id AND e.status='active'
                    JOIN class_grants g ON g.id=a.feedback_grant_id AND g.revoked_at IS NULL
                    WHERE a.class_id=%s AND (g.expires_at IS NULL OR g.expires_at>now())
                      AND EXISTS (SELECT 1 FROM teaching h WHERE h.class_id=a.class_id
                        AND h.account_id=%s AND h.ended_at IS NULL)
                    GROUP BY a.task_id,a.revision,r.pack_id,r.rules
                    ORDER BY a.task_id,a.revision DESC LIMIT 100
                """, (class_id, principal.account_id))
                tasks.extend({"id": i, "revision": rev, "packId": pack, "total": n, "completed": done,
                              "reading": reading, "segmentIds": rules.get("segmentIds", []),
                              "dueDate": rules.get("dueDate"), "activityMode": rules.get("activityMode", "reading"),
                              "cancelled": True}
                             for i, rev, pack, rules, n, done, reading in cur.fetchall())
                # Batch student details for the already-authorized task projection.
                details = {(task["id"], task["revision"]): [] for task in tasks}
                if details:
                    cur.execute("""SELECT task_id,max(revision) FROM task_revisions
                        WHERE task_id=ANY(%s) GROUP BY task_id""",
                        (list({task["id"] for task in tasks}),))
                    revisions = dict(cur.fetchall())
                    cur.execute("""
                        SELECT a.task_id,a.revision,c.id,c.nickname,a.status,
                          (SELECT count(*) FROM deliveries d JOIN device_profiles p ON p.id=d.profile_id
                            JOIN device_bindings b ON b.id=p.binding_id AND b.ended_at IS NULL
                            WHERE d.assignment_id=a.id AND d.status<>'cancelled' AND p.ended_at IS NULL),
                          (SELECT count(*) FROM deliveries d JOIN device_profiles p ON p.id=d.profile_id
                            JOIN device_bindings b ON b.id=p.binding_id AND b.ended_at IS NULL
                            WHERE d.assignment_id=a.id AND d.status='ready' AND p.ended_at IS NULL),
                          (SELECT max(s.acknowledged_at) FROM device_profiles p
                            JOIN device_bindings b ON b.id=p.binding_id AND b.ended_at IS NULL
                            JOIN device_sync_snapshots s ON s.binding_id=b.id
                            WHERE p.child_id=a.child_id AND p.ended_at IS NULL),
                          COALESCE((SELECT jsonb_agg(jsonb_build_object('status',d.status,'lastSyncAt',
                            (SELECT max(s.acknowledged_at) FROM device_sync_snapshots s WHERE s.binding_id=p.binding_id))
                            ORDER BY d.id) FROM deliveries d JOIN device_profiles p ON p.id=d.profile_id
                            JOIN device_bindings b ON b.id=p.binding_id AND b.ended_at IS NULL
                            WHERE d.assignment_id=a.id AND d.status<>'cancelled' AND p.ended_at IS NULL), '[]'::jsonb)
                        FROM assignments a
                        JOIN children c ON c.id=a.child_id
                        JOIN enrollments e ON e.id=a.enrollment_id AND e.status='active'
                        JOIN class_grants g ON g.id=a.feedback_grant_id AND g.revoked_at IS NULL
                        WHERE a.task_id=ANY(%s) AND a.class_id=%s
                          AND (g.expires_at IS NULL OR g.expires_at>now())
                          AND EXISTS (SELECT 1 FROM teaching h WHERE h.class_id=a.class_id
                            AND h.account_id=%s AND h.ended_at IS NULL)
                        ORDER BY c.nickname,c.id
                    """, (list({task["id"] for task in tasks}), class_id, principal.account_id))
                    for task_id, revision, child, nickname, status, total, ready, last_sync, devices in cur.fetchall():
                        if (task_id, revision) in details:
                            details[(task_id, revision)].append({"childId": child, "nickname": nickname, "status": status,
                                "deliveryCount": total, "readyCount": ready,
                                "lastSyncAt": last_sync.isoformat() if last_sync else None, "devices": devices})
                for task in tasks:
                    task["students"] = details[(task["id"], task["revision"])]
                    task["currentRevision"] = revisions[task["id"]]
                cur.execute("""SELECT e.id,c.nickname,e.status,c.id FROM enrollments e
                    JOIN children c ON c.id=e.child_id WHERE e.class_id=%s
                      AND e.status IN ('pending','active')
                      AND EXISTS (SELECT 1 FROM class_grants g WHERE g.enrollment_id=e.id
                        AND g.purpose='task_feedback' AND g.revoked_at IS NULL
                        AND g.granted_at<=now() AND (g.expires_at IS NULL OR g.expires_at>now()))
                      AND EXISTS (SELECT 1 FROM teaching t WHERE t.class_id=e.class_id
                        AND t.account_id=%s AND t.ended_at IS NULL AND (e.status='active' OR t.role='lead'))
                    ORDER BY e.id""", (class_id, principal.account_id))
                enrollments = [{"id": i, "nickname": n, "status": s, "childId": child} for i, n, s, child in cur.fetchall()]
                result["classes"].append({"id": class_id, "name": name, "tasks": tasks, "enrollments": enrollments,
                                          "isLead": is_lead, "teachers": teachers})
        return result
