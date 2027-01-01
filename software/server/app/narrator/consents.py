"""Voice owner confirmation is separate from family and child permissions."""

import hashlib
import json
import uuid

from ..ai.parent_assistant.sessions import _guardian
from ..questions.answers import _id

PURPOSE = "reading_narration"


def scope_digest(child, owner, packs):
    value = [child, owner, PURPOSE, sorted(packs)]
    return hashlib.sha256(json.dumps(value, ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()


def _guardian_member(cur, member, family, child):
    cur.execute("""SELECT 1 FROM family_members m JOIN child_access a ON a.member_id=m.id AND a.family_id=m.family_id
        JOIN accounts u ON u.id=m.account_id WHERE m.id=%s AND m.family_id=%s AND a.child_id=%s
        AND a.role='guardian' AND m.ended_at IS NULL AND u.disabled_at IS NULL FOR SHARE OF m,a,u""",
        (member, family, child))
    if not cur.fetchone():
        raise PermissionError("guardian unavailable")


def _pack(cur, pack, family):
    cur.execute("""SELECT manifest_bytes,manifest_sha256 FROM story_pack_publications
        WHERE pack_id=%s AND (visibility='public' OR (visibility='family' AND family_id=%s))
        AND published_at<=clock_timestamp() AND expires_at>clock_timestamp() FOR SHARE""", (pack, family))
    row = cur.fetchone()
    if not row or hashlib.sha256(bytes(row[0])).hexdigest() != row[1]:
        raise PermissionError("book unavailable")


def request_consent(conn, token, child, owner, packs, purpose):
    _id(child); _id(owner)
    if purpose != PURPOSE or type(packs) is not list or not 1 <= len(packs) <= 20:
        raise ValueError("invalid consent scope")
    for pack in packs:
        _id(pack)
    if len(set(packs)) != len(packs):
        raise ValueError("duplicate book")
    with conn.transaction(), conn.cursor() as cur:
        requester, family = _guardian(conn, cur, token, child)
        _guardian_member(cur, owner, family, child)
        for pack in sorted(packs):
            _pack(cur, pack, family)
        cid = str(uuid.uuid4())
        digest = scope_digest(child, owner, packs)
        cur.execute("""INSERT INTO narrator_consents(id,child_id,family_id,owner_member_id,requester_member_id,purpose,scope_sha256)
            VALUES (%s,%s,%s,%s,%s,%s,%s)""", (cid, child, family, owner, requester, purpose, digest))
        for pack in sorted(packs):
            cur.execute("INSERT INTO narrator_consent_packs VALUES (%s,%s)", (cid, pack))
        return {"id": cid, "scopeSha256": digest, "status": "pending"}


def _get(cur, child, cid):
    cur.execute("""SELECT family_id,owner_member_id,scope_sha256,confirmed_at,revoked_at
        FROM narrator_consents WHERE id=%s AND child_id=%s FOR UPDATE""", (cid, child))
    row = cur.fetchone()
    if not row:
        raise PermissionError("consent unavailable")
    cur.execute("SELECT pack_id FROM narrator_consent_packs WHERE consent_id=%s ORDER BY pack_id", (cid,))
    packs = [r[0] for r in cur.fetchall()]
    if not packs or scope_digest(child, row[1], packs) != row[2]:
        raise PermissionError("scope unavailable")
    return row, packs


def authorized_pack(cur, child, cid, pack):
    """Internal gate. Caller must independently authenticate the device and child."""
    for value in (child, cid, pack):
        _id(value)
    row, packs = _get(cur, child, cid)
    if row[3] is None or row[4] is not None or pack not in packs:
        raise PermissionError("narration consent unavailable")
    _guardian_member(cur, row[1], row[0], child)
    _pack(cur, pack, row[0])


def confirm_consent(conn, token, child, cid, digest):
    _id(cid)
    with conn.transaction(), conn.cursor() as cur:
        member, family = _guardian(conn, cur, token, child)
        row, packs = _get(cur, child, cid)
        if row[0] != family or row[1] != member or row[4] is not None or digest != row[2]:
            raise PermissionError("owner confirmation required")
        _guardian_member(cur, member, family, child)
        for pack in packs:
            _pack(cur, pack, family)
        if row[3] is None:
            cur.execute("UPDATE narrator_consents SET confirmed_at=clock_timestamp() WHERE id=%s", (cid,))
        return {"id": cid, "status": "confirmed"}


def revoke_consent(conn, token, child, cid):
    _id(cid)
    with conn.transaction(), conn.cursor() as cur:
        _, family = _guardian(conn, cur, token, child)
        row, _ = _get(cur, child, cid)
        if row[0] != family:
            raise PermissionError("consent unavailable")
        if row[4] is None:
            cur.execute("UPDATE narrator_consents SET revoked_at=clock_timestamp() WHERE id=%s", (cid,))
        return {"id": cid, "status": "revoked"}


def list_consents(conn, token, child):
    with conn.transaction(), conn.cursor() as cur:
        member, family = _guardian(conn, cur, token, child)
        cur.execute("""SELECT m.id FROM family_members m JOIN child_access a ON a.member_id=m.id AND a.family_id=m.family_id
            JOIN accounts u ON u.id=m.account_id WHERE m.family_id=%s AND a.child_id=%s AND a.role='guardian'
            AND m.ended_at IS NULL AND u.disabled_at IS NULL ORDER BY m.id FOR SHARE OF m,a,u""", (family, child))
        owners = [{"memberId": row[0], "isSelf": row[0] == member, "label": "监护人 " + str(i + 1)}
                  for i, row in enumerate(cur.fetchall())]
        cur.execute("""SELECT id,owner_member_id,scope_sha256,confirmed_at,revoked_at,
            EXISTS (SELECT 1 FROM narrator_samples s WHERE s.consent_id=narrator_consents.id) FROM narrator_consents
            WHERE child_id=%s AND family_id=%s ORDER BY created_at DESC,id LIMIT 100""", (child, family))
        rows = cur.fetchall()
        items = []
        for cid, owner, digest, confirmed, revoked, sample_ready in rows:
            cur.execute("SELECT pack_id FROM narrator_consent_packs WHERE consent_id=%s ORDER BY pack_id", (cid,))
            items.append({"id": cid, "ownerMemberId": owner, "isOwner": member == owner, "purpose": PURPOSE,
                          "packIds": [r[0] for r in cur.fetchall()], "scopeSha256": digest,
                          "sampleReady": sample_ready, "status": "revoked" if revoked else "confirmed" if confirmed else "pending"})
        return {"owners": owners, "items": items}
