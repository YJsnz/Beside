"""Create and review private, page-linked OCR and question drafts locally."""

import argparse
import hashlib
import io
import json
from pathlib import Path

from PIL import Image, ImageOps

from ..importers import photo_draft


def _read_review(root):
    if root.is_symlink() or (root / "draft.json").is_symlink():
        raise ValueError("linked draft paths are not supported")
    data = json.loads((root / "draft.json").read_text(encoding="utf8"))
    if data.get("kind") != "ocr_review" or data.get("version") != 1:
        raise ValueError("invalid OCR draft")
    return data


def _engine():
    from rapidocr_onnxruntime import RapidOCR
    return RapidOCR()


def generate(photo_directory, output, *, engine=None):
    source = Path(photo_directory)
    photo_draft.status(source)
    manifest = photo_draft._load(source)
    engine = engine or _engine()
    pages = []
    for page in manifest["order"]:
        revisions = manifest["captures"].get(str(page), [])
        if not revisions:
            raise ValueError(f"missing page {page}")
        capture = revisions[-1]
        digest = capture["sha256"]
        if capture["file"] not in (f"images/{digest}.jpg", f"images/{digest}.png"):
            raise ValueError("invalid image reference")
        raw = (source / capture["file"]).read_bytes()
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("image changed")
        with Image.open(io.BytesIO(raw)) as image:
            image = ImageOps.exif_transpose(image).convert("RGB")
            width, height = image.size
            encoded = io.BytesIO()
            image.save(encoded, format="PNG")
        result, _ = engine(encoded.getvalue())
        blocks = []
        for index, (box, text, confidence) in enumerate(result or [], 1):
            if not isinstance(text, str) or not text.strip() or not 0 <= float(confidence) <= 1:
                raise ValueError("invalid OCR result")
            points = [[round(float(x), 2), round(float(y), 2)] for x, y in box]
            if len(points) != 4 or any(not (0 <= x <= width and 0 <= y <= height) for x, y in points):
                raise ValueError("invalid OCR coordinates")
            blocks.append({"id": f"p{page}-r{capture['revision']}-b{index}", "box": points,
                           "confidence": round(float(confidence), 4), "original": text,
                           "corrected": None, "reviewed": False,
                           "question": f"请说说第{page}页第{index}处文字的内容。", "answer": text,
                           "questionReviewed": False})
        pages.append({"page": page, "revision": capture["revision"], "sha256": digest,
                      "image": capture["file"], "width": width, "height": height, "blocks": blocks})
    root = Path(output)
    root.mkdir(parents=True, exist_ok=False)
    data = {"version": 1, "kind": "ocr_review", "status": "private_draft", "bookId": manifest["bookId"],
            "editionId": manifest["editionId"], "pages": pages}
    photo_draft._save(root, data)
    return data


def review(directory, block_id, *, correction=None, question=None, answer=None, approve=False):
    root = Path(directory)
    with photo_draft._locked(root):
        data = _read_review(root)
        matches = [b for page in data["pages"] for b in page["blocks"] if b["id"] == block_id]
        if len(matches) != 1:
            raise ValueError("unknown block")
        block = matches[0]
        for value in (correction, question, answer):
            if value is not None and (not isinstance(value, str) or not 1 <= len(value.strip()) <= 4000):
                raise ValueError("invalid review text")
        if correction is not None:
            if block["answer"] == (block["corrected"] or block["original"]):
                block["answer"] = correction.strip()
            block["corrected"] = correction.strip()
            block["reviewed"] = block["questionReviewed"] = False
        if question is not None or answer is not None:
            if question is not None:
                block["question"] = question.strip()
            if answer is not None:
                block["answer"] = answer.strip()
            block["questionReviewed"] = False
        if approve:
            block["reviewed"] = True
            block["questionReviewed"] = True
        photo_draft._save(root, data)
    return block


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("generate")
    create.add_argument("photos"); create.add_argument("output")
    edit = commands.add_parser("review")
    edit.add_argument("directory"); edit.add_argument("block")
    edit.add_argument("--correction"); edit.add_argument("--question"); edit.add_argument("--answer")
    edit.add_argument("--approve", action="store_true")
    args = parser.parse_args()
    try:
        result = generate(args.photos, args.output) if args.command == "generate" else review(
            args.directory, args.block, correction=args.correction, question=args.question,
            answer=args.answer, approve=args.approve)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (OSError, ValueError, KeyError, TypeError, ImportError) as exc:
        parser.exit(1, f"处理失败：{exc}\n")


if __name__ == "__main__":
    main()
