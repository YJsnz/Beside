"""Import an authorized electronic manuscript and aligned WAV into a private draft."""

import argparse
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import re
import wave

MAX_AUDIO_BYTES = 100 * 1024 * 1024
USES = {"text_import", "audio_import"}


def _id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value):
        raise ValueError("invalid identifier")
    return value


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def import_draft(source, output, *, expected_edition):
    source = Path(source).resolve(strict=True)
    if source.stat().st_size > 2 * 1024 * 1024:
        raise ValueError("manifest too large")
    data = json.loads(source.read_text(encoding="utf8"), object_pairs_hook=_unique)
    if set(data) != {"bookId", "editionId", "authorization", "audio", "segments"}:
        raise ValueError("invalid manifest fields")
    book, edition = _id(data["bookId"]), _id(data["editionId"])
    if edition != _id(expected_edition):
        raise ValueError("edition mismatch")
    rights = data["authorization"]
    if type(rights) is not dict or set(rights) != {"reference", "uses", "expiresAt"}:
        raise ValueError("invalid authorization")
    _id(rights["reference"])
    if type(rights["uses"]) is not list or not all(isinstance(v, str) for v in rights["uses"]) or not USES <= set(rights["uses"]):
        raise ValueError("import permission missing")
    try:
        expiry = datetime.fromisoformat(rights["expiresAt"].replace("Z", "+00:00"))
        if expiry.tzinfo is None or expiry <= datetime.now(timezone.utc):
            raise ValueError("authorization expired")
    except (AttributeError, TypeError) as exc:
        raise ValueError("invalid authorization expiry") from exc
    audio = data["audio"]
    if type(audio) is not dict or set(audio) != {"path", "sha256"}:
        raise ValueError("invalid audio metadata")
    relative = Path(audio["path"])
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError("invalid audio path")
    file = (source.parent / relative).resolve(strict=True)
    if not file.is_relative_to(source.parent) or not file.is_file() or file.stat().st_size > MAX_AUDIO_BYTES:
        raise ValueError("audio outside source or too large")
    raw = file.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if len(raw) > MAX_AUDIO_BYTES or digest != audio["sha256"]:
        raise ValueError("audio digest mismatch")
    try:
        with wave.open(io.BytesIO(raw), "rb") as wav:
            frames, rate = wav.getnframes(), wav.getframerate()
            if wav.getcomptype() != "NONE" or wav.getsampwidth() != 2 or wav.getnchannels() not in (1, 2) or not 8000 <= rate <= 96000:
                raise ValueError("unsupported audio")
            if frames <= 0 or len(wav.readframes(frames)) != frames * wav.getnchannels() * 2:
                raise ValueError("truncated audio")
    except (wave.Error, EOFError) as exc:
        raise ValueError("invalid audio") from exc
    segments = data["segments"]
    if type(segments) is not list or not 1 <= len(segments) <= 2000:
        raise ValueError("invalid segments")
    ids, previous_end, previous_page = set(), 0, 0
    for segment in segments:
        if type(segment) is not dict or set(segment) != {"id", "page", "text", "startMs", "endMs"}:
            raise ValueError("invalid segment fields")
        sid = _id(segment["id"])
        page, start, end, text = (segment[k] for k in ("page", "startMs", "endMs", "text"))
        if (sid in ids or type(page) is not int or page < max(1, previous_page) or type(start) is not int
                or type(end) is not int or not previous_end <= start < end or end * rate > frames * 1000
                or not isinstance(text, str) or not 1 <= len(text.strip()) <= 4000):
            raise ValueError("invalid segment range or text")
        ids.add(sid); previous_end, previous_page = end, page
    root = Path(output)
    root.mkdir(parents=True, exist_ok=False)
    (root / "audio").mkdir()
    (root / "audio" / "narration.wav").write_bytes(raw)
    normalized = dict(data, bookId=book, editionId=edition, status="private_draft", audio={"path": "audio/narration.wav", "sha256": digest})
    (root / "draft.json").write_text(json.dumps(normalized, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    return normalized


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source"); parser.add_argument("output"); parser.add_argument("--edition", required=True)
    args = parser.parse_args()
    try:
        import_draft(args.source, args.output, expected_edition=args.edition)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        parser.exit(1, f"导入失败：{exc}\n")


if __name__ == "__main__":
    main()
