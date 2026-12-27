"""Export a verified StoryPack with a reviewed, version-bound knowledge index."""

import argparse
import hashlib
import json
from pathlib import Path
import sys

from ..compiler.build_sample import (BuildError, _pack_audio_path, _parse_wav_bytes, _safe_audio_relative,
                                     _zip_bytes, load_script)
from ..compiler.build_prepared_pack import _check_pcm
from ..validator.manifest import validate_manifest

KNOWLEDGE_PATH = "reviewed-knowledge.json"


def _nonblank(value, label):
    if not isinstance(value, str) or not value.strip():
        raise BuildError(f"{label}: expected a non-blank string")
    return value


def export_reviewed_pack(pack_root, plan_path, output_path, *, review_reference, revision):
    """Validate a local pack and answer plan, then create a new deterministic ZIP.

    Review references are supplied by the caller and do not grant authorization.
    Only declared pack assets are exported.
    """
    _nonblank(review_reference, "review_reference")
    root = Path(pack_root).resolve(strict=True)
    manifest = load_script(root / "manifest.json")
    try:
        validate_manifest(manifest, root=root, verify_files=True)
    except ValueError as exc:
        raise BuildError(f"invalid pack: {exc}") from exc
    if type(revision) is not int or revision <= manifest["packRevision"]:
        raise BuildError("export revision must be newer than the source revision")
    plan = load_script(plan_path)
    if (type(plan.get("version")) is not int or plan["version"] != 1
            or type(plan.get("packRevision")) is not int
            or (plan.get("bookId"), plan.get("editionId"), plan["packRevision"], plan.get("voiceId"))
            != (manifest["bookId"], manifest["editionId"], manifest["packRevision"], manifest["narrationId"])):
        raise BuildError("answer plan does not match pack identity")
    assets = {item["path"]: item for item in manifest["assets"]}
    folded = {path.casefold() for path in assets}
    if len(folded) != len(assets) or "manifest.json" in folded:
        raise BuildError("asset paths collide with each other or the manifest")
    if any(path.casefold() == KNOWLEDGE_PATH.casefold() for path in assets):
        raise BuildError("knowledge index already exists")
    if "prepared-answers.json" not in assets:
        raise BuildError("prepared answer index is missing")
    index = load_script(root / "prepared-answers.json")
    if (type(index.get("version")) is not int or index["version"] != 1
            or type(index.get("packRevision")) is not int
            or (index.get("bookId"), index.get("editionId"), index["packRevision"], index.get("voiceId"))
            != (manifest["bookId"], manifest["editionId"], manifest["packRevision"], manifest["narrationId"])
            or not isinstance(index.get("entries"), list) or not 1 <= len(index["entries"]) <= 1000
            or set(index) != {"version", "bookId", "editionId", "packRevision", "voiceId", "entries"}):
        raise BuildError("prepared answer index does not match pack")
    segments = {item["segmentId"]: item["text"] for item in manifest["segments"]}
    playback = {}
    for entry in index["entries"]:
        if not isinstance(entry, dict) or set(entry) != {"segmentId", "text", "asset", "reviewReference"}:
            raise BuildError("invalid prepared answer entry")
        key = (entry.get("segmentId"), entry.get("text"))
        asset = _nonblank(entry.get("asset"), "answer asset")
        _nonblank(entry.get("reviewReference"), "answer review reference")
        if (not all(isinstance(value, str) and value.strip() for value in key)
                or key[0] not in segments or key in playback or asset not in assets
                or not asset.lower().endswith(".wav")):
            raise BuildError("invalid or duplicate prepared answer")
        playback[key] = asset
    entries = plan.get("entries")
    if not isinstance(entries, list) or not 1 <= len(entries) <= 1000:
        raise BuildError("answer plan must contain 1–1000 entries")
    reviewed, seen = [], set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise BuildError("invalid knowledge entry")
        segment = _nonblank(entry.get("segmentId"), "segmentId")
        answer = _nonblank(entry.get("text"), "answer text")
        quote = _nonblank(entry.get("quote"), "quote")
        audio = _pack_audio_path(_safe_audio_relative(entry.get("audio"), "answer audio"))
        questions = entry.get("questions")
        if (segment not in segments or quote not in segments[segment] or (segment, answer) in seen
                or playback.get((segment, answer)) != audio or not audio.lower().endswith(".wav")):
            raise BuildError("invalid evidence or answer audio binding")
        if (not isinstance(questions, list) or not questions
                or any(not isinstance(q, str) or not q.strip() for q in questions)
                or len(set(questions)) != len(questions)):
            raise BuildError("invalid questions")
        seen.add((segment, answer))
        reviewed.append({"segmentId": segment, "answer": answer, "quote": quote,
                         "questions": questions, "audio": audio, "reviewReference": review_reference})
    manifest["packRevision"] = index["packRevision"] = revision
    index_raw = (json.dumps(index, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if len(index_raw) > 256 * 1024:
        raise BuildError("prepared answer index exceeds 256 KiB")
    assets["prepared-answers.json"].update(size=len(index_raw), sha256=hashlib.sha256(index_raw).hexdigest())
    files = []
    audio_formats = {}
    for path, asset in assets.items():
        raw = index_raw if path == "prepared-answers.json" else (root / path).read_bytes()
        if len(raw) != asset["size"] or hashlib.sha256(raw).hexdigest() != asset["sha256"]:
            raise BuildError(f"asset changed during export: {path}")
        if path.lower().endswith(".wav"):
            audio_formats[path] = _check_pcm(raw, path)
            info = _parse_wav_bytes(raw, path)
            if "durationMs" in asset and asset["durationMs"] != info.duration_ms:
                raise BuildError(f"audio duration mismatch: {path}")
        files.append((path, raw))
    narration_formats = {audio_formats.get(segment["audio"]["asset"]) for segment in manifest["segments"]}
    if None in narration_formats or len(narration_formats) != 1:
        raise BuildError("narration requires consistent PCM WAV formats")
    knowledge = {"version": 1, "bookId": manifest["bookId"], "editionId": manifest["editionId"],
                 "packRevision": revision, "entries": reviewed}
    raw = (json.dumps(knowledge, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    files.append((KNOWLEDGE_PATH, raw))
    manifest["assets"].append({"path": KNOWLEDGE_PATH, "size": len(raw),
                               "sha256": hashlib.sha256(raw).hexdigest()})
    validate_manifest(manifest)
    data = _zip_bytes(manifest, files)
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("xb") as handle:
        handle.write(data)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("pack-root", "plan", "output", "review-reference"):
        parser.add_argument("--" + option, required=True)
    parser.add_argument("--revision", type=int, required=True)
    args = parser.parse_args(argv)
    try:
        export_reviewed_pack(args.pack_root, args.plan, args.output, review_reference=args.review_reference,
                             revision=args.revision)
    except (BuildError, OSError, ValueError) as exc:
        print(f"Export failed: {exc}", file=sys.stderr)
        return 1
    print(f"Created {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
