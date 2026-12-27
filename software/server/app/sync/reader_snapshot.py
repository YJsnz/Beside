"""Build an authenticated, bounded snapshot of free-reading grants."""

from datetime import timedelta
import json
import uuid

from ..ai.reader_qa.knowledge_export import export_knowledge
from ..catalog import manifest_access
from ..devices import credentials

MAX_GRANTS = 1000
MAX_PAGE_BYTES = 240 * 1024
OFFLINE_LEASE = timedelta(hours=1)


def reader_snapshot(connection, token, cursor=None):
    """Return a replacement snapshot for the credential's binding only.

    Every candidate goes through the same authorization and manifest integrity
    checks as a download. No client-supplied scope or profile is trusted.
    """
    with connection.transaction():
        principal = credentials.authenticate_device(connection, token)
        if principal is None:
            raise manifest_access.ManifestCredentialInvalid("invalid credential")
        with connection.cursor() as cur:
            cur.execute("""
                SELECT g.id, p.id, p.child_id, g.pack_id, pub.expires_at
                  FROM device_pack_grants g
                  JOIN device_profiles p ON p.id=g.profile_id
                  JOIN device_bindings b ON b.id=p.binding_id AND b.family_id=p.family_id
                  JOIN story_pack_publications pub ON pub.pack_id=g.pack_id
                 WHERE b.id=%s AND b.device_id=%s AND b.ended_at IS NULL
                   AND p.ended_at IS NULL AND g.revoked_at IS NULL AND g.granted_at <= now()
                 ORDER BY g.id LIMIT %s
            """, (principal.binding_id, principal.device_id, MAX_GRANTS + 1))
            candidates = cur.fetchall()
            cur.execute("SELECT expires_at, clock_timestamp() FROM device_credentials WHERE id=%s",
                        (principal.credential_id,))
            credential = cur.fetchone()
        if credential is None or len(candidates) > MAX_GRANTS:
            raise ValueError("snapshot unavailable")
        credential_expiry, now = credential
        changes, identities = [], set()
        for grant_id, profile_id, child_id, pack_id, publication_expiry in candidates:
            try:
                raw = manifest_access.read_published_manifest(connection, principal,
                    pack_id=pack_id, profile_id=profile_id)
            except manifest_access.ManifestNotFound:
                continue
            manifest = json.loads(raw)
            identity = (child_id, manifest["bookId"])
            if identity in identities:
                raise ValueError("ambiguous reading grant")
            identities.add(identity)
            expiry = min(now + OFFLINE_LEASE, credential_expiry, publication_expiry)
            if expiry <= now:
                continue
            knowledge = export_knowledge(connection, pack_id, manifest)["entries"]
            value = {"binding": {"child_id": child_id, "book_id": manifest["bookId"],
                "edition_id": manifest["editionId"], "pack_revision": manifest["packRevision"],
                "profile_id": profile_id, "pack_id": pack_id, "assignment_id": None},
                "expiresAtMs": int(expiry.timestamp() * 1000), "knowledge": knowledge}
            if len(json.dumps(value, ensure_ascii=False).encode("utf-8")) > 65536:
                raise ValueError("grant exceeds device limit")
            changes.append({"kind": "grant", "id": grant_id, "value": value})
        if credentials.authenticate_device(connection, token) != principal:
            raise manifest_access.ManifestCredentialInvalid("credential changed")
        page = {"version": 1, "scope": principal.binding_id, "mode": "snapshot",
                "fromCursor": cursor, "nextCursor": uuid.uuid4().hex, "changes": changes}
        if len(json.dumps(page, ensure_ascii=False).encode("utf-8")) > MAX_PAGE_BYTES:
            raise ValueError("snapshot exceeds device limit")
        return page
