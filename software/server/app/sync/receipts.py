"""Device acknowledgements for applied snapshots and installed class packs."""
import re
import uuid

from ..catalog import manifest_access
from ..devices import credentials


def acknowledge_snapshot(conn, token, cursor):
    if not isinstance(cursor, str) or not re.fullmatch(r"[a-f0-9]{32}", cursor):
        raise ValueError("invalid cursor")
    with conn.transaction(), conn.cursor() as cur:
        principal = credentials.authenticate_device(conn, token)
        if principal is None:
            raise manifest_access.ManifestCredentialInvalid("invalid credential")
        cur.execute("SELECT id FROM device_bindings WHERE id=%s AND ended_at IS NULL FOR SHARE",
                    (principal.binding_id,))
        if not cur.fetchone() or credentials.authenticate_device(conn, token) != principal:
            raise manifest_access.ManifestCredentialInvalid("credential changed")
        cur.execute("""UPDATE device_sync_snapshots SET acknowledged_at=COALESCE(acknowledged_at,now())
            WHERE binding_id=%s AND cursor_value=%s RETURNING cursor_value""", (principal.binding_id, cursor))
        if not cur.fetchone():
            raise manifest_access.ManifestNotFound("snapshot not found")
        return {"cursor": cursor}


def acknowledge_assignment(conn, token, assignment_id, profile_id, pack_id):
    for value in (assignment_id, profile_id, pack_id):
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", value):
            raise ValueError("invalid identifier")
    with conn.transaction(), conn.cursor() as cur:
        principal = credentials.authenticate_device(conn, token)
        if principal is None:
            raise manifest_access.ManifestCredentialInvalid("invalid credential")
        manifest_access.read_published_manifest(conn, principal, pack_id=pack_id,
            profile_id=profile_id, assignment_id=assignment_id)
        cur.execute("""SELECT child_id FROM assignments WHERE id=%s AND pack_id=%s""", (assignment_id, pack_id))
        row = cur.fetchone()
        if not row:
            raise manifest_access.ManifestNotFound("assignment not found")
        cur.execute("""INSERT INTO deliveries(id,assignment_id,profile_id,child_id,pack_id,status,ready_at)
            VALUES (%s,%s,%s,%s,%s,'ready',now())
            ON CONFLICT (assignment_id,profile_id) DO UPDATE
              SET status='ready',ready_at=COALESCE(deliveries.ready_at,now())
              WHERE deliveries.status<>'cancelled' RETURNING id""",
            (uuid.uuid4().hex, assignment_id, profile_id, row[0], pack_id))
        if not cur.fetchone():
            raise manifest_access.ManifestNotFound("delivery cancelled")
        # The logical acknowledgement identifies the assignment and the authenticated profile.
        return {"delivery_id": assignment_id, "status": "ready"}


def acknowledge_reminder(conn, token, reminder_id, outcome):
    if (not isinstance(reminder_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", reminder_id)
            or outcome not in ("played", "interrupted")):
        raise ValueError("invalid reminder receipt")
    with conn.transaction(), conn.cursor() as cur:
        principal = credentials.authenticate_device(conn, token)
        if principal is None:
            raise manifest_access.ManifestCredentialInvalid("invalid credential")
        cur.execute("""SELECT m.profile_id,m.assignment_id,m.pack_id,m.outcome FROM class_reminders m
            JOIN device_profiles p ON p.id=m.profile_id JOIN device_bindings b ON b.id=p.binding_id
            WHERE m.id=%s AND b.id=%s AND b.device_id=%s AND b.ended_at IS NULL AND p.ended_at IS NULL
            FOR UPDATE OF m FOR SHARE OF p,b""", (reminder_id, principal.binding_id, principal.device_id))
        row = cur.fetchone()
        if not row:
            raise manifest_access.ManifestNotFound("reminder not found")
        profile, assignment, pack, previous = row
        manifest_access.read_published_manifest(conn, principal, pack_id=pack, profile_id=profile, assignment_id=assignment)
        if previous is not None and previous != outcome:
            raise ValueError("conflicting reminder receipt")
        cur.execute("""UPDATE class_reminders SET outcome=%s,acknowledged_at=COALESCE(acknowledged_at,now())
            WHERE id=%s""", (outcome, reminder_id))
        return {"id": reminder_id, "outcome": outcome}
