"""Import photographed pages into a private, revisioned local draft."""

import argparse
from contextlib import contextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import re
import tempfile
import warnings

from PIL import Image, UnidentifiedImageError

MAX_PAGES = 200
MAX_BYTES = 30 * 1024 * 1024
MAX_PIXELS = 40_000_000


def _label(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value):
        raise ValueError("invalid identifier")
    return value


def _save(root, draft):
    fd, name = tempfile.mkstemp(prefix="draft-", suffix=".tmp", dir=root)
    try:
        with os.fdopen(fd, "w", encoding="utf8") as out:
            json.dump(draft, out, ensure_ascii=False, indent=2)
            out.write("\n")
        os.replace(name, root / "draft.json")
    finally:
        if os.path.exists(name):
            os.unlink(name)


@contextmanager
def _locked(root):
    lock = root / ".edit-lock"
    fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    try:
        yield
    finally:
        lock.unlink()


def _load(root):
    if root.is_symlink() or (root / "images").is_symlink() or (root / "draft.json").is_symlink():
        raise ValueError("linked draft paths are not supported")
    draft = json.loads((root / "draft.json").read_text(encoding="utf8"))
    if draft.get("version") != 1 or not 1 <= draft.get("expectedPages", 0) <= MAX_PAGES:
        raise ValueError("invalid draft")
    return draft


def initialize(directory, *, book_id, edition_id, authorization_reference, pages):
    for value in (book_id, edition_id, authorization_reference):
        _label(value)
    if type(pages) is not int or not 1 <= pages <= MAX_PAGES:
        raise ValueError("invalid page count")
    root = Path(directory)
    root.mkdir(parents=True, exist_ok=False)
    (root / "images").mkdir()
    _save(root, {"version": 1, "status": "private_draft", "bookId": book_id, "editionId": edition_id,
                 "authorizationReference": authorization_reference, "expectedPages": pages,
                 "order": list(range(1, pages + 1)), "captures": {}})


def _image(path):
    path = Path(path)
    if not path.is_file() or path.stat().st_size > MAX_BYTES:
        raise ValueError("image unavailable or too large")
    raw = path.read_bytes()
    if len(raw) > MAX_BYTES:
        raise ValueError("image too large")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(raw)) as image:
                fmt, size = image.format, image.size
                if fmt not in ("JPEG", "PNG") or not 0 < size[0] * size[1] <= MAX_PIXELS:
                    raise ValueError("unsupported image")
                image.verify()
            with Image.open(io.BytesIO(raw)) as image:
                image.load()
                orientation = image.getexif().get(274, 1)
    except (OSError, SyntaxError, UnidentifiedImageError, Image.DecompressionBombError,
            Image.DecompressionBombWarning) as exc:
        raise ValueError("invalid image") from exc
    return raw, fmt.lower(), size, orientation if orientation in range(1, 9) else 1


def capture(directory, page, photo):
    root = Path(directory)
    raw, fmt, size, orientation = _image(photo)
    digest = hashlib.sha256(raw).hexdigest()
    with _locked(root):
        draft = _load(root)
        if type(page) is not int or not 1 <= page <= draft["expectedPages"]:
            raise ValueError("invalid page")
        revisions = draft["captures"].setdefault(str(page), [])
        if revisions and revisions[-1]["sha256"] == digest:
            return revisions[-1]
        if len(revisions) >= 20:
            raise ValueError("too many retakes")
        name = digest + (".jpg" if fmt == "jpeg" else ".png")
        target = root / "images" / name
        if target.is_symlink():
            raise ValueError("linked image is not supported")
        if target.exists():
            if hashlib.sha256(target.read_bytes()).hexdigest() != digest:
                raise ValueError("stored image mismatch")
        else:
            with target.open("xb") as out:
                out.write(raw)
        record = {"revision": len(revisions) + 1, "sha256": digest, "file": "images/" + name,
                  "width": size[0], "height": size[1], "orientation": orientation}
        revisions.append(record)
        _save(root, draft)
        return record


def reorder(directory, order):
    root = Path(directory)
    with _locked(root):
        draft = _load(root)
        if (type(order) is not list or any(type(p) is not int for p in order)
                or sorted(order) != list(range(1, draft["expectedPages"] + 1))):
            raise ValueError("order must contain every page exactly once")
        draft["order"] = order
        _save(root, draft)


def import_batch(directory, first_page, photos):
    """Import in caller-supplied order; failed pages can be retried individually."""
    root = Path(directory)
    draft = _load(root)
    if (type(first_page) is not int or not isinstance(photos, (list, tuple)) or not photos
            or first_page < 1 or first_page + len(photos) - 1 > draft["expectedPages"]):
        raise ValueError("batch exceeds page range")
    imported, failed = [], []
    for page, photo in enumerate(photos, first_page):
        try:
            capture(root, page, photo)
            imported.append(page)
        except (OSError, ValueError):
            failed.append(page)
    return {"imported": imported, "failed": failed}


def status(directory):
    root = Path(directory)
    draft = _load(root)
    missing, retakes, duplicates, hashes = [], [], [], {}
    for page in draft["order"]:
        revisions = draft["captures"].get(str(page), [])
        if not revisions:
            missing.append(page)
            continue
        if len(revisions) > 1:
            retakes.append(page)
        current = revisions[-1]
        digest = current["sha256"]
        if not re.fullmatch(r"[0-9a-f]{64}", digest) or current["file"] not in (
                f"images/{digest}.jpg", f"images/{digest}.png"):
            raise ValueError("invalid image reference")
        image = root / current["file"]
        if image.is_symlink() or hashlib.sha256(image.read_bytes()).hexdigest() != digest:
            raise ValueError("stored image mismatch")
        if digest in hashes:
            duplicates.append([hashes[digest], page])
        else:
            hashes[digest] = page
    return {"order": draft["order"], "missing": missing, "retaken": retakes, "duplicateContent": duplicates}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init")
    init.add_argument("directory"); init.add_argument("--book-id", required=True)
    init.add_argument("--edition-id", required=True); init.add_argument("--authorization-reference", required=True)
    init.add_argument("--pages", type=int, required=True)
    add = commands.add_parser("capture")
    add.add_argument("directory"); add.add_argument("page", type=int); add.add_argument("photo")
    batch = commands.add_parser("batch")
    batch.add_argument("directory"); batch.add_argument("first_page", type=int); batch.add_argument("photos", nargs="+")
    order = commands.add_parser("order")
    order.add_argument("directory"); order.add_argument("pages", type=int, nargs="+")
    show = commands.add_parser("status"); show.add_argument("directory")
    args = parser.parse_args()
    try:
        if args.command == "init":
            initialize(args.directory, book_id=args.book_id, edition_id=args.edition_id,
                       authorization_reference=args.authorization_reference, pages=args.pages)
        elif args.command == "capture":
            capture(args.directory, args.page, args.photo)
        elif args.command == "batch":
            result = import_batch(args.directory, args.first_page, args.photos)
            print(json.dumps(result, ensure_ascii=False))
            if result["failed"]:
                raise SystemExit(1)
        elif args.command == "order":
            reorder(args.directory, args.pages)
        else:
            print(json.dumps(status(args.directory), ensure_ascii=False, indent=2))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f"导入失败：{exc}\n")


if __name__ == "__main__":
    main()
