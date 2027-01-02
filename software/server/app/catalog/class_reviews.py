"""Class-only teaching submissions and independently authorized review."""
import hashlib
import json
from pathlib import Path
import re
import tempfile
import uuid

from . import private_packs, public_reviews, publications


def _teacher(conn, cur, token, class_id, *, reviewer=False):
    if not isinstance(class_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", class_id):
        raise ValueError("invalid class")
    principal = public_reviews._principal(conn, cur, "teacher", token)
    cur.execute("""SELECT id FROM teaching WHERE class_id=%s AND account_id=%s
        AND ended_at IS NULL FOR SHARE""", (class_id, principal.account_id))
    if not cur.fetchone():
        raise PermissionError()
    if reviewer:
        cur.execute("""SELECT 1 FROM story_class_reviewers WHERE class_id=%s AND account_id=%s
            AND enabled FOR SHARE""", (class_id, principal.account_id))
        if not cur.fetchone():
            raise PermissionError()
    return principal.account_id


def _identity(class_id, original):
    return hashlib.sha256((class_id + "\0" + original).encode("utf8")).hexdigest()


def submit(conn, token, class_id, payload, *, confirmed, store_root):
    if confirmed is not True or not store_root:
        raise ValueError("confirmation and store required")
    with tempfile.TemporaryDirectory(prefix="beside-class-review-") as directory:
        root = Path(directory)
        private_packs._extract(payload, root)
        try:
            manifest = publications._validator.validate_manifest_file(root / "manifest.json", root=root, verify_files=True)
        except (OSError, publications.ManifestValidationError) as exc:
            raise ValueError("invalid manifest") from exc
        if (manifest["rights"]["scope"] != "class_teaching" or
                any(manifest[k].startswith(("private-", "class-")) for k in ("bookId", "editionId"))):
            raise ValueError("separate teaching material required")
        with conn.transaction(), conn.cursor() as cur:
            applicant = _teacher(conn, cur, token, class_id)
            public_reviews._reject_private_identity(cur, manifest)
            publications._require_rights_unexpired(cur, publications._parse_expires_at(manifest["rights"]["expiresAt"]))
            manifest["bookId"] = "class-book-" + _identity(class_id, manifest["bookId"])
            manifest["editionId"] = "class-edition-" + _identity(class_id, manifest["editionId"])
            raw = publications._canonical_manifest_bytes(manifest)
            digest = hashlib.sha256(raw).hexdigest()
            publications._copy_verified_assets(manifest, root, publications._prepare_store_root(store_root))
            cur.execute("""INSERT INTO story_class_applications(id,class_id,applicant_id,manifest_bytes,manifest_sha256)
                VALUES (%s,%s,%s,%s,%s) ON CONFLICT (class_id,applicant_id,manifest_sha256) DO NOTHING""",
                (str(uuid.uuid4()), class_id, applicant, raw, digest))
            cur.execute("""SELECT id,status FROM story_class_applications
                WHERE class_id=%s AND applicant_id=%s AND manifest_sha256=%s""", (class_id, applicant, digest))
            application, status = cur.fetchone()
            return {"applicationId": application, "status": status}


def status(conn, token, class_id, application_id):
    with conn.transaction(), conn.cursor() as cur:
        applicant = _teacher(conn, cur, token, class_id)
        cur.execute("""SELECT status,review_reason,published_pack_id FROM story_class_applications
            WHERE id=%s AND class_id=%s AND applicant_id=%s""", (application_id, class_id, applicant))
        row = cur.fetchone()
        if not row:
            raise PermissionError()
        return {"applicationId": application_id, "status": row[0], "reason": row[1], "packId": row[2]}


def _manifest(raw, digest):
    raw = bytes(raw)
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("manifest integrity failure")
    return json.loads(raw)


def inbox(conn, token, class_id):
    with conn.transaction(), conn.cursor() as cur:
        reviewer = _teacher(conn, cur, token, class_id, reviewer=True)
        cur.execute("""SELECT id,manifest_bytes,manifest_sha256 FROM story_class_applications
            WHERE class_id=%s AND applicant_id<>%s AND status='pending' ORDER BY created_at,id LIMIT 100""",
            (class_id, reviewer))
        return {"items": [{"applicationId": i, "title": _manifest(raw, digest)["title"]}
                          for i, raw, digest in cur.fetchall()]}


def inspect(conn, token, class_id, application_id):
    with conn.transaction(), conn.cursor() as cur:
        reviewer = _teacher(conn, cur, token, class_id, reviewer=True)
        cur.execute("""SELECT manifest_bytes,manifest_sha256,status FROM story_class_applications
            WHERE id=%s AND class_id=%s AND applicant_id<>%s""", (application_id, class_id, reviewer))
        row = cur.fetchone()
        if not row:
            raise PermissionError()
        return {"applicationId": application_id, "status": row[2], "manifest": _manifest(row[0], row[1])}


def read_asset(conn, token, class_id, application_id, digest, store_root):
    manifest = inspect(conn, token, class_id, application_id)["manifest"]
    asset = next((a for a in manifest["assets"] if a["sha256"] == digest), None)
    if not asset or not store_root:
        raise PermissionError()
    path = Path(store_root) / asset["sha256"]
    if not publications._existing_asset_matches(path, digest, asset["size"]):
        raise ValueError("asset unavailable")
    return path.read_bytes()


def decide(conn, token, class_id, application_id, *, decision, reference, reason,
           rights_verified, privacy_verified, store_root):
    if (decision not in ("approve", "reject") or not isinstance(reference, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", reference) or not isinstance(reason, str)
            or not 1 <= len(reason.strip()) <= 1000 or type(rights_verified) is not bool
            or type(privacy_verified) is not bool or (decision == "approve" and not (rights_verified and privacy_verified))):
        raise ValueError("explicit review evidence required")
    with conn.transaction(), conn.cursor() as cur:
        reviewer = _teacher(conn, cur, token, class_id, reviewer=True)
        cur.execute("""SELECT applicant_id,manifest_bytes,manifest_sha256,status FROM story_class_applications
            WHERE id=%s AND class_id=%s FOR UPDATE""", (application_id, class_id))
        row = cur.fetchone()
        if not row or row[0] == reviewer:
            raise PermissionError()
        if row[3] != "pending":
            raise public_reviews.ReviewConflict("application already reviewed")
        manifest = _manifest(row[1], row[2])
        pack_id = None
        if decision == "approve":
            if not store_root or manifest["rights"]["scope"] != "class_teaching":
                raise ValueError("invalid teaching scope")
            manifest["rights"]["reviewReference"] = reference
            with tempfile.TemporaryDirectory(prefix="beside-class-approved-") as directory:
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
                pack_id = publications.publish_story_pack(conn, path, root, store_root, "class", None, reference, class_id=class_id)
        status_value = "approved" if decision == "approve" else "rejected"
        cur.execute("""UPDATE story_class_applications SET status=%s,reviewer_id=%s,review_reference=%s,
            review_reason=%s,rights_verified=%s,privacy_verified=%s,published_pack_id=%s,reviewed_at=now()
            WHERE id=%s""", (status_value, reviewer, reference, reason.strip(), rights_verified, privacy_verified,
                               pack_id, application_id))
        return {"applicationId": application_id, "status": status_value, "packId": pack_id}
