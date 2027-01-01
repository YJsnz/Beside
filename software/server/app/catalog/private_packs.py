"""Import an explicitly confirmed StoryPack into one family's private library."""

import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import tempfile
import zipfile

from ..auth import sessions
from ..dashboard.service import DashboardUnauthorized
from . import publications

MAX_UPLOAD = 16 * 1024 * 1024
MAX_EXPANDED = 64 * 1024 * 1024
MAX_FILES = 256


def _extract(payload, root):
    if not isinstance(payload, bytes) or not 0 < len(payload) <= MAX_UPLOAD:
        raise ValueError("invalid archive size")
    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            entries = archive.infolist()
            if not 1 <= len(entries) <= MAX_FILES or sum(e.file_size for e in entries) > MAX_EXPANDED:
                raise ValueError("archive exceeds limits")
            seen = set()
            for entry in entries:
                name = entry.filename
                parts = name.split("/")
                mode = entry.external_attr >> 16
                if (not name or "\\" in name or ":" in name or "\x00" in name or entry.is_dir()
                        or any(p in ("", ".", "..") or p.endswith((" ", ".")) for p in parts)
                        or stat.S_ISLNK(mode) or entry.flag_bits & 1 or name.casefold() in seen):
                    raise ValueError("invalid archive member")
                seen.add(name.casefold())
                target = root.joinpath(*PurePosixPath(name).parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(entry) as source, target.open("xb") as output:
                    remaining = entry.file_size
                    while chunk := source.read(64 * 1024):
                        remaining -= len(chunk)
                        if remaining < 0:
                            raise ValueError("archive size mismatch")
                        output.write(chunk)
                    if remaining:
                        raise ValueError("archive size mismatch")
    except (zipfile.BadZipFile, NotImplementedError, OSError) as exc:
        raise ValueError("invalid archive") from exc


def _scoped_id(family, original):
    return hashlib.sha256((family + "\0" + original).encode("utf8")).hexdigest()


def create_private_pack(conn, token, family_id, payload, *, confirmed, store_root):
    if confirmed is not True or not isinstance(family_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", family_id):
        raise ValueError("invalid private import request")
    if not store_root:
        raise RuntimeError("asset store unavailable")
    with tempfile.TemporaryDirectory(prefix="beside-private-") as directory:
        root = Path(directory)
        _extract(payload, root)
        manifest_file = root / "manifest.json"
        try:
            manifest = publications._validator.validate_manifest_file(manifest_file, root=root, verify_files=True)
        except (OSError, publications.ManifestValidationError) as exc:
            raise ValueError("invalid manifest") from exc
        if manifest["rights"]["scope"] != "family_private":
            raise ValueError("private rights scope required")
        with conn.transaction():
            principal = sessions.authenticate_session(conn, "parent", token)
            if principal is None:
                raise DashboardUnauthorized()
            with conn.cursor() as cur:
                cur.execute("SELECT id FROM accounts WHERE id=%s FOR SHARE", (principal.account_id,))
                cur.execute("SELECT id FROM app_sessions WHERE id=%s FOR SHARE", (principal.session_id,))
                if sessions.authenticate_session(conn, "parent", token) != principal:
                    raise DashboardUnauthorized()
                cur.execute("""SELECT m.id FROM family_members m JOIN accounts a ON a.id=m.account_id
                    WHERE m.family_id=%s AND m.account_id=%s AND m.ended_at IS NULL
                      AND a.disabled_at IS NULL AND EXISTS
                      (SELECT 1 FROM child_access ca WHERE ca.member_id=m.id AND ca.family_id=m.family_id
                         AND ca.role='guardian') FOR SHARE OF m,a""", (family_id, principal.account_id))
                if cur.fetchone() is None:
                    raise PermissionError()
            # Keep private identities distinct even when two families import the same source.
            manifest["bookId"] = "private-book-" + _scoped_id(family_id, manifest["bookId"])
            manifest["editionId"] = "private-edition-" + _scoped_id(family_id, manifest["editionId"])
            manifest_file.write_text(json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")), encoding="utf8")
            digest = hashlib.sha256(manifest_file.read_bytes()).hexdigest()
            pack_id = publications.publish_story_pack(conn, manifest_file, root, store_root, "family", family_id,
                f"private-consent:{principal.account_id}:{digest}")
            return {"packId": pack_id, "bookId": manifest["bookId"], "editionId": manifest["editionId"],
                    "visibility": "family"}
