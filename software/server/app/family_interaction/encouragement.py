"""Private encouragements linked to a current, authorized history record."""
import re
import uuid
from psycopg.rows import dict_row

from ..dashboard.service import DashboardUnauthorized
from ..devices.credentials import authenticate_device
from ..discussions.service import _thread
from ..questions.answers import _principal

PHRASES = {
    "good_effort": "你认真阅读的样子真棒！",
    "keep_going": "继续加油，我陪着你！",
    "proud": "你做得很好，我为你高兴！",
}
COLUMNS = {"reading": "reading_id", "discussion": "discussion_id", "safety": "safety_id"}


def _id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value):
        raise ValueError("invalid identifier")
    return value


def _guardian(cur, account, child):
    cur.execute("""SELECT 1 FROM child_access a JOIN family_members m
        ON m.id=a.member_id AND m.family_id=a.family_id JOIN accounts u ON u.id=m.account_id
        WHERE a.child_id=%s AND a.role='guardian' AND m.account_id=%s
          AND m.ended_at IS NULL AND u.disabled_at IS NULL FOR SHARE OF a,m,u""", (child, account))
    if not cur.fetchone():
        raise PermissionError()


def _source(cur, account, child, kind, source):
    _guardian(cur, account, child)
    if kind == "discussion":
        with cur.connection.cursor(row_factory=dict_row) as scoped:
            _, scope = _thread(scoped, "parent", account, source)
        if scope["child_id"] != child:
            raise PermissionError()
    else:
        table = "reading_sessions" if kind == "reading" else "safety_completions"
        cur.execute(f"SELECT 1 FROM {table} WHERE id=%s AND child_id=%s FOR SHARE", (source, child))
        if not cur.fetchone():
            raise PermissionError()


def _status(cur, request_id):
    cur.execute("""SELECT outcome,count(*) FROM history_encouragement_deliveries
        WHERE encouragement_id=%s GROUP BY outcome""", (request_id,))
    counts = {row[0] or "pending": row[1] for row in cur.fetchall()}
    return {"id": request_id, "deliveries": counts}


def create_encouragement(conn, token, child, kind, source, phrase, request_key):
    _id(child); _id(source); _id(request_key)
    if not isinstance(kind, str) or not isinstance(phrase, str) or kind not in COLUMNS or phrase not in PHRASES:
        raise ValueError("invalid encouragement")
    with conn.transaction(), conn.cursor() as cur:
        account = _principal(conn, cur, "parent", token)
        _source(cur, account, child, kind, source)
        column = COLUMNS[kind]
        request_id = str(uuid.uuid4())
        cur.execute(f"""INSERT INTO history_encouragements
            (id,child_id,sender_id,request_key,{column},phrase) VALUES (%s,%s,%s,%s,%s,%s)
            ON CONFLICT (sender_id,request_key) DO NOTHING RETURNING id""",
            (request_id, child, account, request_key, source, phrase))
        if not cur.fetchone():
            cur.execute("""SELECT id,child_id,reading_id,discussion_id,safety_id,phrase
                FROM history_encouragements WHERE sender_id=%s AND request_key=%s""", (account, request_key))
            row = cur.fetchone()
            refs = dict(zip(COLUMNS, row[2:5]))
            if row[1] != child or refs[kind] != source or row[5] != phrase:
                raise RuntimeError("revision conflict")
            return _status(cur, row[0])
        cur.execute("""SELECT p.id FROM device_profiles p JOIN device_bindings b ON b.id=p.binding_id
            JOIN devices d ON d.id=b.device_id WHERE p.child_id=%s AND p.ended_at IS NULL
              AND b.ended_at IS NULL AND d.state='ready' FOR SHARE OF p,b,d""", (child,))
        profiles = [row[0] for row in cur.fetchall()]
        if not profiles:
            raise RuntimeError("revision conflict")
        for profile in profiles:
            cur.execute("""INSERT INTO history_encouragement_deliveries(encouragement_id,profile_id,child_id)
                VALUES (%s,%s,%s)""", (request_id, profile, child))
        return _status(cur, request_id)


def encouragement_status(conn, token, child, request_id):
    _id(child); _id(request_id)
    with conn.transaction(), conn.cursor() as cur:
        account = _principal(conn, cur, "parent", token)
        cur.execute("""SELECT reading_id,discussion_id,safety_id FROM history_encouragements
            WHERE id=%s AND child_id=%s AND sender_id=%s""", (request_id, child, account))
        row = cur.fetchone()
        if not row:
            raise PermissionError()
        kind, source = next((k, v) for k, v in zip(COLUMNS, row) if v)
        _source(cur, account, child, kind, source)
        return _status(cur, request_id)


def _profile(conn, cur, token, profile):
    _id(profile)
    principal = authenticate_device(conn, token)
    if principal is None:
        raise DashboardUnauthorized()
    cur.execute("""SELECT p.child_id FROM device_profiles p JOIN device_bindings b ON b.id=p.binding_id
        JOIN devices d ON d.id=b.device_id JOIN device_credentials c ON c.binding_id=b.id
        WHERE p.id=%s AND b.id=%s AND c.id=%s AND c.revoked_at IS NULL AND c.expires_at>now()
          AND p.ended_at IS NULL AND b.ended_at IS NULL AND d.state='ready'
        FOR SHARE OF p,b,d,c""", (profile, principal.binding_id, principal.credential_id))
    row = cur.fetchone()
    if not row:
        raise PermissionError()
    return row[0]


def _deliverable(cur, request_id, child):
    cur.execute("""SELECT sender_id,reading_id,discussion_id,safety_id,phrase
        FROM history_encouragements WHERE id=%s AND child_id=%s""", (request_id, child))
    row = cur.fetchone()
    if not row:
        raise PermissionError()
    kind, source = next((k, v) for k, v in zip(COLUMNS, row[1:4]) if v)
    _source(cur, row[0], child, kind, source)
    return row[4]


def pending_encouragements(conn, token, profile):
    with conn.transaction(), conn.cursor() as cur:
        child = _profile(conn, cur, token, profile)
        cur.execute("""SELECT d.encouragement_id FROM history_encouragement_deliveries d
            JOIN history_encouragements e ON e.id=d.encouragement_id
            WHERE d.profile_id=%s AND d.outcome IS NULL ORDER BY e.created_at,e.id""", (profile,))
        ids = [row[0] for row in cur.fetchall()]
        items = []
        for request_id in ids:
            try:
                phrase = _deliverable(cur, request_id, child)
            except PermissionError:
                continue
            items.append({"id": request_id, "text": PHRASES[phrase]})
        return {"items": items}


def acknowledge_encouragement(conn, token, profile, request_id, outcome):
    _id(request_id)
    if outcome not in ("played", "interrupted"):
        raise ValueError("invalid receipt")
    with conn.transaction(), conn.cursor() as cur:
        child = _profile(conn, cur, token, profile)
        cur.execute("""SELECT outcome FROM history_encouragement_deliveries
            WHERE encouragement_id=%s AND profile_id=%s AND child_id=%s FOR UPDATE""",
            (request_id, profile, child))
        row = cur.fetchone()
        if not row:
            raise PermissionError()
        _deliverable(cur, request_id, child)
        if row[0] is not None and row[0] != outcome:
            raise RuntimeError("revision conflict")
        cur.execute("""UPDATE history_encouragement_deliveries SET outcome=%s,
            acknowledged_at=COALESCE(acknowledged_at,now()) WHERE encouragement_id=%s AND profile_id=%s""",
            (outcome, request_id, profile))
        return {"id": request_id, "outcome": outcome}
