"""Teacher-owned reading cycle targets for a task revision."""
from datetime import date
import json

from psycopg.rows import dict_row
from .groups import _task, _identifier
from .service import TaskDenied, TaskConflict
from ..plans.service import _verify_publication_manifest


def cycle(conn, token, task_id, revision, update=None):
    if not _identifier(task_id) or type(revision) is not int or revision < 1:
        raise ValueError("invalid task revision")
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        account, task = _task(conn, cur, token, task_id)
        cur.execute("""SELECT r.rules,p.manifest_key,pub.manifest_bytes,pub.manifest_sha256 FROM task_revisions r
            JOIN story_packs p ON p.id=r.pack_id JOIN story_pack_publications pub ON pub.pack_id=p.id
            WHERE r.task_id=%s AND r.revision=%s FOR SHARE OF p,pub""", (task_id, revision))
        source = cur.fetchone()
        if not source:
            raise TaskDenied()
        _verify_publication_manifest(source)
        manifest = json.loads(bytes(source['manifest_bytes']))
        selected = source['rules'].get('segmentIds', [])
        durations = {}
        for s in manifest['segments']:
            audio = s.get('audio') or {}
            a, b = audio.get('startMs'), audio.get('endMs')
            if type(a) is int and type(b) is int and 0 <= a < b:
                durations[s['segmentId']] = b-a
        resource_ms = sum(durations[s] for s in selected) if selected and all(s in durations for s in selected) else None
        cur.execute("SELECT revision,start_date,end_date,daily_minutes FROM task_reading_cycles WHERE task_id=%s AND task_revision=%s FOR UPDATE",
                    (task_id, revision))
        saved = cur.fetchone()
        if update is not None:
            expected, start, end, minutes = update
            try:
                a, b = date.fromisoformat(start), date.fromisoformat(end)
            except (TypeError, ValueError):
                raise ValueError("invalid cycle dates") from None
            if (type(expected) is not int or expected < 0 or a.isoformat() != start or b.isoformat() != end
                    or not 0 <= (b-a).days < 31 or type(minutes) is not int or not 1 <= minutes <= 120):
                raise ValueError("invalid cycle")
            if task['cancelled_at'] is not None or (saved['revision'] if saved else 0) != expected:
                raise TaskConflict()
            cur.execute("""INSERT INTO task_reading_cycles(task_id,task_revision,revision,start_date,end_date,daily_minutes,updated_by)
                VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (task_id,task_revision) DO UPDATE SET revision=EXCLUDED.revision,
                start_date=EXCLUDED.start_date,end_date=EXCLUDED.end_date,daily_minutes=EXCLUDED.daily_minutes,updated_by=EXCLUDED.updated_by""",
                (task_id, revision, expected+1, a, b, minutes, account))
            saved = {'revision': expected+1, 'start_date': a, 'end_date': b, 'daily_minutes': minutes}
        return {'resourceMs': resource_ms, 'cycle': None if not saved else {'revision': saved['revision'],
            'startDate': saved['start_date'].isoformat(), 'endDate': saved['end_date'].isoformat(),
            'dailyMinutes': saved['daily_minutes']}}
