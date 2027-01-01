"""Independent public StoryPack review. Submitted assets are never published on intake."""

import hashlib
import json
from pathlib import Path
import re
import tempfile
import uuid

from ..auth import sessions
from ..dashboard.service import DashboardUnauthorized
from . import private_packs, publications


class ReviewConflict(ValueError):
    pass


def _principal(conn, cur, role, token):
    if role not in ("parent", "teacher"):
        raise DashboardUnauthorized()
    principal = sessions.authenticate_session(conn, role, token)
    if principal is None:
        raise DashboardUnauthorized()
    cur.execute("SELECT id FROM accounts WHERE id=%s FOR SHARE", (principal.account_id,))
    cur.execute("SELECT id FROM app_sessions WHERE id=%s FOR SHARE", (principal.session_id,))
    if sessions.authenticate_session(conn, role, token) != principal:
        raise DashboardUnauthorized()
    return principal


def _reviewer(conn, cur, token):
    principal = _principal(conn, cur, "teacher", token)
    cur.execute("SELECT 1 FROM story_content_reviewers WHERE account_id=%s AND enabled FOR SHARE", (principal.account_id,))
    if not cur.fetchone():
        raise PermissionError()
    return principal.account_id


def _reject_private_identity(cur, manifest):
    cur.execute("""SELECT 1 FROM story_packs s JOIN story_pack_publications p ON p.pack_id=s.id
        WHERE s.book_id=%s AND p.visibility<>'public' LIMIT 1""", (manifest["bookId"],))
    if cur.fetchone():
        raise ValueError("private book identity cannot be published")


def submit(conn, role, token, payload, *, confirmed, store_root):
    if confirmed is not True or not store_root:
        raise ValueError("confirmation and store required")
    with tempfile.TemporaryDirectory(prefix="beside-public-review-") as directory:
        root = Path(directory)
        private_packs._extract(payload, root)
        try:
            manifest = publications._validator.validate_manifest_file(root / "manifest.json", root=root, verify_files=True)
        except (OSError, publications.ManifestValidationError) as exc:
            raise ValueError("invalid manifest") from exc
        if (manifest["rights"]["scope"] != "public_library" or manifest["bookId"].startswith("private-")
                or manifest["editionId"].startswith("private-")):
            raise ValueError("separate public material required")
        raw = publications._canonical_manifest_bytes(manifest)
        digest = hashlib.sha256(raw).hexdigest()
        with conn.transaction(), conn.cursor() as cur:
            applicant = _principal(conn, cur, role, token).account_id
            _reject_private_identity(cur, manifest)
            expires = publications._parse_expires_at(manifest["rights"]["expiresAt"])
            publications._require_rights_unexpired(cur, expires)
            store = publications._prepare_store_root(store_root)
            publications._copy_verified_assets(manifest, root, store)
            request_id = str(uuid.uuid4())
            cur.execute("""INSERT INTO story_public_applications(id,applicant_id,manifest_bytes,manifest_sha256)
                VALUES (%s,%s,%s,%s) ON CONFLICT (applicant_id,manifest_sha256) DO NOTHING""",
                (request_id, applicant, raw, digest))
            cur.execute("""SELECT id,status FROM story_public_applications
                WHERE applicant_id=%s AND manifest_sha256=%s""", (applicant, digest))
            request_id, status = cur.fetchone()
            return {"applicationId": request_id, "status": status}


def inspect(conn, token, application_id):
    with conn.transaction(), conn.cursor() as cur:
        reviewer = _reviewer(conn, cur, token)
        cur.execute("""SELECT manifest_bytes,manifest_sha256,status FROM story_public_applications
            WHERE id=%s AND applicant_id<>%s""", (application_id, reviewer))
        row = cur.fetchone()
        if not row:
            raise PermissionError()
        raw = bytes(row[0])
        if hashlib.sha256(raw).hexdigest() != row[1]:
            raise ValueError("manifest integrity failure")
        return {"applicationId": application_id, "status": row[2], "manifest": json.loads(raw)}


def inbox(conn, token):
    with conn.transaction(), conn.cursor() as cur:
        reviewer = _reviewer(conn, cur, token)
        cur.execute("""SELECT id,manifest_bytes,manifest_sha256 FROM story_public_applications
            WHERE status='pending' AND applicant_id<>%s ORDER BY created_at,id LIMIT 100""", (reviewer,))
        result = []
        for application_id, raw, digest in cur.fetchall():
            raw = bytes(raw)
            if hashlib.sha256(raw).hexdigest() != digest:
                raise ValueError("manifest integrity failure")
            result.append({"applicationId": application_id, "title": json.loads(raw)["title"]})
        return {"items": result}


def own_status(conn, role, token, application_id):
    with conn.transaction(), conn.cursor() as cur:
        applicant = _principal(conn, cur, role, token).account_id
        cur.execute("""SELECT status,review_reason,published_pack_id FROM story_public_applications
            WHERE id=%s AND applicant_id=%s""", (application_id, applicant))
        row = cur.fetchone()
        if not row:
            raise PermissionError()
        return {"applicationId": application_id, "status": row[0], "reason": row[1], "packId": row[2]}


def read_asset(conn, token, application_id, digest, store_root):
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest) or not store_root:
        raise ValueError("invalid asset")
    manifest = inspect(conn, token, application_id)["manifest"]
    asset = next((a for a in manifest["assets"] if a["sha256"] == digest), None)
    if not asset:
        raise PermissionError()
    path = Path(store_root) / digest
    if not publications._existing_asset_matches(path, digest, asset["size"]):
        raise ValueError("asset unavailable")
    return path.read_bytes()


def decide(conn, token, application_id, *, decision, reference, reason, rights_verified, privacy_verified, store_root):
    if (decision not in ("approve", "reject") or not isinstance(reference, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", reference) or not isinstance(reason, str)
            or not 1 <= len(reason.strip()) <= 1000 or type(rights_verified) is not bool
            or type(privacy_verified) is not bool or (decision == "approve" and not (rights_verified and privacy_verified))):
        raise ValueError("explicit review evidence required")
    with conn.transaction(), conn.cursor() as cur:
        reviewer = _reviewer(conn, cur, token)
        cur.execute("""SELECT applicant_id,manifest_bytes,manifest_sha256,status FROM story_public_applications
            WHERE id=%s FOR UPDATE""", (application_id,))
        row = cur.fetchone()
        if not row or row[0] == reviewer:
            raise PermissionError()
        if row[3] != "pending":
            raise ReviewConflict("application already reviewed")
        raw = bytes(row[1])
        if hashlib.sha256(raw).hexdigest() != row[2]:
            raise ValueError("manifest integrity failure")
        pack_id = None
        if decision == "approve":
            if not store_root:
                raise ValueError("store required")
            manifest = json.loads(raw)
            if manifest["rights"]["scope"] != "public_library":
                raise ValueError("invalid public scope")
            _reject_private_identity(cur, manifest)
            manifest["rights"]["reviewReference"] = reference
            with tempfile.TemporaryDirectory(prefix="beside-approved-") as directory:
                root = Path(directory)
                for asset in manifest["assets"]:
                    source = Path(store_root) / asset["sha256"]
                    if not publications._existing_asset_matches(source, asset["sha256"], asset["size"]):
                        raise ValueError("asset unavailable")
                    target = root.joinpath(*asset["path"].split("/"))
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(source.read_bytes())
                path = root / "manifest.json"
                path.write_bytes(publications._canonical_manifest_bytes(manifest))
                pack_id = publications.publish_story_pack(conn, path, root, store_root, "public", None, reference)
        status = "approved" if decision == "approve" else "rejected"
        cur.execute("""UPDATE story_public_applications SET status=%s,reviewer_id=%s,review_reference=%s,
            review_reason=%s,rights_verified=%s,privacy_verified=%s,published_pack_id=%s,reviewed_at=now()
            WHERE id=%s""", (status, reviewer, reference, reason.strip(), rights_verified, privacy_verified, pack_id, application_id))
        return {"applicationId": application_id, "status": status, "packId": pack_id}
