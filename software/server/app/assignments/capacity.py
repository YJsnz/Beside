"""Allocate uncovered source intervals over the remaining readable days."""
from datetime import date, datetime, timezone
import json

from ..reading.summary import replay_coverage
from ..plans.service import _verify_publication_manifest
from .tiers import task_evidence
from .service import TaskDenied
from .service import TaskDenied


def allocate(segments, coverage, days, daily_ms):
    if type(daily_ms) is not int or daily_ms <= 0 or len(set(k for k, _ in segments)) != len(segments):
        raise ValueError("invalid capacity")
    remaining = []
    for key, duration in segments:
        if not isinstance(key, str) or type(duration) is not int or duration <= 0:
            raise ValueError("invalid segment")
        cursor = 0
        for start, end in sorted(coverage.get(key, [])):
            if type(start) is not int or type(end) is not int or not 0 <= start < end <= duration:
                raise ValueError("invalid coverage")
            if start > cursor:
                remaining.append((key, cursor, start))
            cursor = max(cursor, end)
        if cursor < duration:
            remaining.append((key, cursor, duration))
    total = sum(end - start for _, start, end in remaining)
    index = 0
    offset = remaining[0][1] if remaining else 0

    def take(budget):
        nonlocal index, offset
        spans = []
        while budget and index < len(remaining):
            key, _, end = remaining[index]
            stop = min(end, offset + budget)
            spans.append({"segmentId": key, "startMs": offset, "endMs": stop})
            budget -= stop - offset
            offset = stop
            if offset == end:
                index += 1
                offset = remaining[index][1] if index < len(remaining) else 0
        return spans

    result = []
    for i, day in enumerate(days):
        budget = min(daily_ms, (total + len(days) - i - 1) // (len(days) - i))
        spans = take(budget)
        total -= sum(s['endMs'] - s['startMs'] for s in spans)
        result.append({"date": day.isoformat(), "spans": spans})
    overflow = take(total)
    return {"days": result, "overflow": overflow, "overflowMs": sum(s['endMs'] - s['startMs'] for s in overflow)}


def task_capacity(conn, token, task, revision, assignment, days, minutes, today=None):
    today = today or datetime.now(timezone.utc).date()
    if (not isinstance(assignment, str) or not isinstance(days, list) or not 1 <= len(days) <= 31
            or type(minutes) is not int or not 1 <= minutes <= 120):
        raise ValueError("invalid schedule")
    try:
        parsed = [date.fromisoformat(d) for d in days]
    except (ValueError, TypeError):
        raise ValueError("invalid days") from None
    if any(d.isoformat() != raw for d, raw in zip(parsed, days)) or len(set(parsed)) != len(parsed):
        raise ValueError("invalid days")
    parsed = sorted(d for d in parsed if d >= today)
    with conn.transaction(), conn.cursor() as cur:
        evidence = task_evidence(conn, token, task, revision)
        if not any(a['assignmentId'] == assignment for a in evidence['assignments']):
            raise TaskDenied()
        cur.execute("""SELECT p.manifest_key,pub.manifest_bytes,pub.manifest_sha256,r.rules
            FROM assignments a JOIN task_revisions r ON r.task_id=a.task_id AND r.revision=a.revision
            JOIN story_packs p ON p.id=a.pack_id JOIN story_pack_publications pub ON pub.pack_id=p.id
            WHERE a.id=%s AND a.task_id=%s AND a.revision=%s FOR SHARE OF p,pub""", (assignment, task, revision))
        row = cur.fetchone()
        if not row:
            raise TaskDenied()
        manifest = {"manifest_key": row[0], "manifest_bytes": row[1], "manifest_sha256": row[2]}
        _verify_publication_manifest(manifest)
        raw = json.loads(bytes(row[1]))
        selected = row[3].get('segmentIds', [])
        durations = {}
        for segment in raw['segments']:
            audio = segment.get('audio') or {}
            start, end = audio.get('startMs'), audio.get('endMs')
            if type(start) is int and type(end) is int and 0 <= start < end:
                durations[segment['segmentId']] = end - start
        if not selected or any(type(durations.get(s)) is not int or durations[s] <= 0 for s in selected):
            raise ValueError("duration unavailable")
        cur.execute("SELECT id,started_at FROM reading_sessions WHERE assignment_id=%s", (assignment,))
        sessions = cur.fetchall()
        coverage = {}
        for session, started in sessions:
            cur.execute("SELECT seq,kind,occurred_at,payload FROM reading_events WHERE session_id=%s ORDER BY seq", (session,))
            for key, spans in replay_coverage(cur.fetchall(), started_at=started).items():
                coverage.setdefault(key, []).extend(spans)
        return allocate([(s, durations[s]) for s in selected], coverage, parsed, minutes * 60000)
