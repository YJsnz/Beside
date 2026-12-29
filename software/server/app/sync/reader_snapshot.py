"""Build a bounded snapshot of independently authorized reading sources."""

from datetime import timedelta
import json
import hashlib
import uuid

from ..ai.reader_qa.knowledge_export import export_knowledge
from ..catalog import manifest_access
from ..devices import credentials

MAX_GRANTS = 1000
MAX_PAGE_BYTES = 240 * 1024
OFFLINE_LEASE = timedelta(hours=1)


def reader_snapshot(connection, token, cursor=None, *, include_book_tags=False):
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
                SELECT g.id, p.id, p.child_id, g.pack_id, pub.expires_at,
                       NULL::text, NULL::text, NULL::timestamptz
                  FROM device_pack_grants g
                  JOIN device_profiles p ON p.id=g.profile_id
                  JOIN device_bindings b ON b.id=p.binding_id AND b.family_id=p.family_id
                  JOIN story_pack_publications pub ON pub.pack_id=g.pack_id
                 WHERE b.id=%s AND b.device_id=%s AND b.ended_at IS NULL
                   AND p.ended_at IS NULL AND g.revoked_at IS NULL AND g.granted_at <= now()
                UNION ALL
                SELECT a.id, p.id, p.child_id, a.pack_id, pub.expires_at,
                       a.id, NULL::text, g.expires_at
                  FROM assignments a
                  JOIN device_profiles p ON p.child_id=a.child_id
                  JOIN device_bindings b ON b.id=p.binding_id AND b.family_id=p.family_id
                  JOIN tasks t ON t.id=a.task_id AND t.class_id=a.class_id
                  JOIN enrollments e ON e.id=a.enrollment_id AND e.child_id=a.child_id
                    AND e.class_id=a.class_id
                  JOIN class_grants g ON g.id=a.feedback_grant_id
                    AND g.enrollment_id=e.id AND g.child_id=a.child_id
                    AND g.class_id=a.class_id AND g.purpose='task_feedback'
                  JOIN story_pack_publications pub ON pub.pack_id=a.pack_id
                 WHERE b.id=%s AND b.device_id=%s AND b.ended_at IS NULL
                   AND p.ended_at IS NULL AND t.cancelled_at IS NULL
                   AND e.status='active' AND a.status IN ('pending','reading')
                   AND g.revoked_at IS NULL AND g.granted_at <= now()
                   AND (g.expires_at IS NULL OR g.expires_at > now())
                UNION ALL
                SELECT d.id, p.id, p.child_id, d.pack_id, pub.expires_at,
                       NULL::text, d.id, NULL::timestamptz
                  FROM family_plan_deliveries d
                  JOIN device_profiles p ON p.id=d.profile_id AND p.child_id=d.child_id
                    AND p.family_id=d.family_id
                  JOIN device_bindings b ON b.id=p.binding_id AND b.family_id=p.family_id
                  JOIN family_plans fp ON fp.id=d.family_plan_id AND fp.family_id=d.family_id
                    AND fp.child_id=d.child_id
                  JOIN story_pack_publications pub ON pub.pack_id=d.pack_id
                 WHERE b.id=%s AND b.device_id=%s AND b.ended_at IS NULL
                   AND p.ended_at IS NULL AND fp.status='active' AND d.status <> 'cancelled'
                   AND d.revision=(SELECT max(r.revision) FROM family_plan_revisions r
                                    WHERE r.family_plan_id=d.family_plan_id)
                 ORDER BY 1, 2 LIMIT %s
            """, (principal.binding_id, principal.device_id,
                  principal.binding_id, principal.device_id,
                  principal.binding_id, principal.device_id, MAX_GRANTS + 1))
            candidates = cur.fetchall()
            cur.execute("SELECT expires_at, clock_timestamp() FROM device_credentials WHERE id=%s",
                        (principal.credential_id,))
            credential = cur.fetchone()
        if credential is None or len(candidates) > MAX_GRANTS:
            raise ValueError("snapshot unavailable")
        credential_expiry, now = credential
        changes, identities, authorized_assignments = [], set(), set()
        free_sources = set()
        for (grant_id, profile_id, child_id, pack_id, publication_expiry,
             assignment_id, delivery_id, grant_expiry) in candidates:
            try:
                raw = manifest_access.read_published_manifest(connection, principal,
                    pack_id=pack_id, profile_id=profile_id,
                    assignment_id=assignment_id, delivery_id=delivery_id)
            except manifest_access.ManifestNotFound:
                continue
            manifest = json.loads(raw)
            if grant_id in identities:
                raise ValueError("duplicate reading grant identity")
            identities.add(grant_id)
            expiry = min(t for t in (now + OFFLINE_LEASE, credential_expiry,
                                     publication_expiry, grant_expiry) if t is not None)
            if expiry <= now:
                continue
            knowledge = export_knowledge(connection, pack_id, manifest)["entries"]
            value = {"binding": {"child_id": child_id, "book_id": manifest["bookId"],
                "edition_id": manifest["editionId"], "pack_revision": manifest["packRevision"],
                "profile_id": profile_id, "pack_id": pack_id, "assignment_id": None},
                "expiresAtMs": int(expiry.timestamp() * 1000), "knowledge": knowledge}
            if assignment_id is not None or delivery_id is not None:
                with connection.cursor() as cur:
                    if assignment_id is not None:
                        cur.execute("""SELECT r.rules FROM assignments a JOIN task_revisions r
                            ON r.task_id=a.task_id AND r.revision=a.revision WHERE a.id=%s""", (assignment_id,))
                    else:
                        cur.execute("""SELECT r.rules FROM family_plan_deliveries d JOIN family_plan_revisions r
                            ON r.family_plan_id=d.family_plan_id AND r.revision=d.revision WHERE d.id=%s""", (delivery_id,))
                    row = cur.fetchone()
                selected = row[0].get("segmentIds") if row and isinstance(row[0], dict) else None
                order = [s["segmentId"] for s in manifest["segments"]]
                if not isinstance(selected, list) or not selected or any(s not in order for s in selected):
                    raise ValueError("invalid assigned segments")
                if selected != order:
                    value["segmentIds"] = [s for s in order if s in selected]
            if assignment_id is not None:
                with connection.cursor() as cur:
                    cur.execute("""SELECT g.id FROM assignments a JOIN class_grants g ON g.enrollment_id=a.enrollment_id
                        JOIN family_members m ON m.account_id=g.given_by AND m.ended_at IS NULL
                        JOIN child_access ca ON ca.member_id=m.id AND ca.child_id=a.child_id AND ca.role='guardian'
                        JOIN accounts u ON u.id=m.account_id AND u.disabled_at IS NULL
                        WHERE a.id=%s AND g.purpose='question_text' AND g.revoked_at IS NULL
                          AND g.granted_at<=now() AND (g.expires_at IS NULL OR g.expires_at>now())""", (assignment_id,))
                    sharing = cur.fetchone()
                if sharing:
                    value["teacherGrantId"] = sharing[0]
            if delivery_id is not None:
                value["binding"]["family_delivery_id"] = delivery_id
            if assignment_id is not None:
                value["binding"]["assignment_id"] = assignment_id
            if len(json.dumps(value, ensure_ascii=False).encode("utf-8")) > 65536:
                raise ValueError("grant exceeds device limit")
            changes.append({"kind": "grant", "id": grant_id, "value": value})
            if assignment_id is None and delivery_id is None:
                free_sources.add((profile_id, pack_id))
            if assignment_id is not None:
                authorized_assignments.add((assignment_id, profile_id))
        # Derived narration resources remain live-authorized by the class rules.
        # Their short offline leases are replaced on every snapshot.
        from ..assignments.narration_rules import entitlements
        with connection.cursor() as cur:
            cur.execute("""SELECT p.id,p.child_id FROM device_profiles p JOIN device_bindings b ON b.id=p.binding_id
                WHERE b.id=%s AND b.ended_at IS NULL AND p.ended_at IS NULL ORDER BY p.id""", (principal.binding_id,))
            profiles = cur.fetchall()
        for profile, child in profiles:
            options = {}
            for item in entitlements(connection, profile):
                options.setdefault(item["pack"], []).append(item)
            for pack, choices in options.items():
                if (profile, pack) in free_sources or len({x["mode"] for x in choices}) != 1:
                    continue
                with connection.cursor() as cur:
                    cur.execute("""SELECT expires_at FROM story_pack_publications WHERE pack_id=%s
                        AND visibility='public' AND published_at<=now() AND expires_at>now()""", (pack,))
                    publication = cur.fetchone()
                if not publication:
                    continue
                try:
                    raw = manifest_access.read_published_manifest(connection, principal, pack_id=pack, profile_id=profile)
                except manifest_access.ManifestNotFound:
                    continue
                manifest = json.loads(raw)
                leases = [min(t for t in (now + OFFLINE_LEASE, credential_expiry, publication[0], x["expiry"])
                              if t is not None) for x in choices]
                expiry = max(leases)
                if expiry <= now:
                    continue
                mode = choices[0]["mode"]
                key = json.dumps([child, manifest["bookId"], manifest["editionId"], manifest["packRevision"], mode],
                                 ensure_ascii=False, separators=(",", ":"))
                grant = "narration-" + hashlib.sha256((profile+"\0"+pack).encode()).hexdigest()
                value = {"binding": {"child_id": child, "book_id": manifest["bookId"],
                    "edition_id": manifest["editionId"], "pack_revision": manifest["packRevision"],
                    "profile_id": profile, "pack_id": pack, "assignment_id": None},
                    "expiresAtMs": int(expiry.timestamp()*1000), "narrationMode": mode,
                    "narrationBases": [list(pair) for pair in sorted({(x["basic"], x["base_edition"]) for x in choices})],
                    "knowledge": export_knowledge(connection, pack, manifest)["entries"]}
                if len(json.dumps(value, ensure_ascii=False).encode("utf-8")) > 65536:
                    raise ValueError("grant exceeds device limit")
                changes.append({"kind": "grant", "id": grant, "value": value})
                changes.append({"kind": "permission", "id": key,
                                "value": {"scope": key, "enabled": True, "expiresAt": expiry.timestamp()}})
        # A reminder is delivered only alongside a currently authorized assignment.
        with connection.cursor() as cur:
            cur.execute("""SELECT m.id,m.assignment_id,m.profile_id,m.due_at,m.expires_at,m.audio_id
                FROM class_reminders m JOIN device_profiles p ON p.id=m.profile_id
                JOIN device_bindings b ON b.id=p.binding_id
                JOIN assignments a ON a.id=m.assignment_id
                WHERE b.id=%s AND b.device_id=%s AND b.ended_at IS NULL AND p.ended_at IS NULL
                  AND a.status='pending' AND m.outcome IS NULL AND m.expires_at>now()
                  AND NOT EXISTS(SELECT 1 FROM reading_sessions r WHERE r.assignment_id=a.id)
                ORDER BY m.id LIMIT %s""", (principal.binding_id, principal.device_id, MAX_GRANTS + 1))
            reminders = cur.fetchall()
        if len(reminders) > MAX_GRANTS:
            raise ValueError("too many reminders")
        for id_, assignment_id, profile_id, due, expiry, audio in reminders:
            if (assignment_id, profile_id) not in authorized_assignments:
                continue
            changes.append({"kind": "reminder", "id": id_, "value": {"profileId": profile_id, "assignmentId": assignment_id,
                "status": "pending", "dueAtMs": int(due.timestamp() * 1000),
                "expiresAtMs": int(expiry.timestamp() * 1000), "audioId": audio}})
        if include_book_tags:
            # Tags never confer access. Only export mappings for currently authorized packs.
            packs = {}
            for change in changes:
                if change["kind"] != "grant":
                    continue
                value = change["value"]
                binding = value["binding"]
                pack = binding["pack_id"]
                if pack not in packs or packs[pack]["expiresAtMs"] < value["expiresAtMs"]:
                    packs[pack] = {"bookId": binding["book_id"], "editionId": binding["edition_id"],
                                   "packId": pack, "expiresAtMs": value["expiresAtMs"]}
            with connection.cursor() as cur:
                cur.execute("""SELECT t.uid_digest,t.pack_id FROM family_book_tags t
                    JOIN device_bindings b ON b.family_id=t.family_id
                    WHERE b.id=%s AND b.device_id=%s AND b.ended_at IS NULL AND t.pack_id=ANY(%s)
                    ORDER BY t.uid_digest LIMIT %s""",
                    (principal.binding_id, principal.device_id, list(packs), MAX_GRANTS + 1))
                tags = cur.fetchall()
            for digest, pack in tags:
                changes.append({"kind": "book_tag", "id": digest, "value": packs[pack]})
        if len(changes) > MAX_GRANTS:
            raise ValueError("snapshot exceeds device item limit")
        if credentials.authenticate_device(connection, token) != principal:
            raise manifest_access.ManifestCredentialInvalid("credential changed")
        page = {"version": 1, "scope": principal.binding_id, "mode": "snapshot",
                "fromCursor": cursor, "nextCursor": uuid.uuid4().hex, "changes": changes}
        if len(json.dumps(page, ensure_ascii=False).encode("utf-8")) > MAX_PAGE_BYTES:
            raise ValueError("snapshot exceeds device limit")
        with connection.cursor() as cur:
            cur.execute("""INSERT INTO device_sync_snapshots(binding_id,cursor_value)
                           VALUES (%s,%s)""", (principal.binding_id, page["nextCursor"]))
            cur.execute("""DELETE FROM device_sync_snapshots WHERE binding_id=%s AND cursor_value IN
                (SELECT cursor_value FROM device_sync_snapshots WHERE binding_id=%s
                 ORDER BY issued_at DESC, cursor_value DESC OFFSET 100)""",
                (principal.binding_id, principal.binding_id))
        return page
