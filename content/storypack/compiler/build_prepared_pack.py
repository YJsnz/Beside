"""Build a StoryPack from supplied narration and reviewed answer recordings.

Voice IDs are declarations. The recording owner must verify voice, wording and rights.
"""

import argparse
import hashlib
import io
import json
from pathlib import Path
import sys
import wave

from .build_sample import (BuildError, _load_audio_resource, _pack_audio_path,
                           _prepare_pack, _safe_audio_relative, _zip_bytes, load_script)
from ..validator.manifest import validate_manifest


def _text(value, label):
    if not isinstance(value, str) or not value.strip():
        raise BuildError(f"{label}: expected a non-blank string")
    return value


def _check_pcm(raw, label):
    if len(raw) > 40_000_000:
        raise BuildError(f"{label}: WAV exceeds 40,000,000 bytes")
    try:
        with wave.open(io.BytesIO(raw), "rb") as audio:
            if (audio.getcomptype() != "NONE" or audio.getsampwidth() != 2
                    or audio.getnchannels() not in (1, 2)
                    or not 8000 <= audio.getframerate() <= 96000
                    or not 0 < audio.getnframes() <= audio.getframerate() * 90):
                raise BuildError(f"{label}: expected PCM16, 1–2 channels, 8–96 kHz, up to 90 s")
            return audio.getframerate(), audio.getnchannels()
    except (wave.Error, EOFError, OSError) as exc:
        raise BuildError(f"{label}: invalid WAV") from exc


def build_prepared_pack(script_path, answers_path, resources_dir, output_path, *,
                        voice_id, review_reference):
    """Create a new ZIP. Never replace an existing output or modify input files."""
    _text(voice_id, "voice_id")
    _text(review_reference, "review_reference")
    script = load_script(script_path)
    plan = load_script(answers_path)
    if (type(plan.get("version")) is not int or plan["version"] != 1
            or type(plan.get("packRevision")) is not int
            or type(script.get("packRevision")) is not int
            or (plan.get("bookId"), plan.get("editionId"), plan["packRevision"], plan.get("voiceId"))
            != (script.get("bookId"), script.get("editionId"), script["packRevision"], voice_id)
            or script.get("narrationId") != voice_id):
        raise BuildError("story, answer plan and selected voice identity must match")
    if not isinstance(script.get("rights"), dict):
        raise BuildError("script rights are required")
    script["rights"]["reviewReference"] = review_reference
    manifest, files = _prepare_pack(script, resources_dir)
    root = Path(resources_dir).resolve()
    segments = {item["segmentId"]: item["text"] for item in manifest["segments"]}
    paths = {name.casefold() for name, _ in files} | {"prepared-answers.json", "manifest.json"}
    formats = {_check_pcm(raw, name) for name, raw in files}
    if len(formats) != 1:
        raise BuildError("narration WAV files must share sample rate and channel count")
    entries = plan.get("entries")
    if not isinstance(entries, list) or not 1 <= len(entries) <= 1000:
        raise BuildError("answer plan must contain 1–1000 entries")
    index_entries, keys, playback_keys = [], set(), set()
    segment_order = list(segments)
    for entry in entries:
        if not isinstance(entry, dict):
            raise BuildError("invalid answer entry")
        segment = _text(entry.get("segmentId"), "segmentId")
        answer = _text(entry.get("text"), "answer text")
        quote = _text(entry.get("quote"), "quote")
        questions = entry.get("questions")
        if segment not in segments or quote not in segments[segment]:
            raise BuildError("answer quote must occur in its story segment")
        if (not isinstance(questions, list) or not questions
                or any(not isinstance(q, str) or not q.strip() for q in questions)
                or len(set(questions)) != len(questions)):
            raise BuildError("questions must be non-blank and unique")
        if (segment, answer) in keys:
            raise BuildError("duplicate answer")
        keys.add((segment, answer))
        relative = _safe_audio_relative(entry.get("audio"), "answer audio")
        asset = _pack_audio_path(relative)
        if not asset.lower().endswith(".wav") or asset.casefold() in paths:
            raise BuildError("answer audio must be a unique WAV path")
        paths.add(asset.casefold())
        info, raw = _load_audio_resource(root, relative)
        _check_pcm(raw, asset)
        files.append((asset, raw))
        manifest["assets"].append({"path": asset, "size": info.size, "sha256": info.sha256,
                                   "durationMs": info.duration_ms})
        # Playback is bound to the current segment, including questions about earlier pages.
        for current in segment_order[segment_order.index(segment):]:
            key = (current, answer)
            if key in playback_keys:
                raise BuildError("ambiguous answer in reading context")
            playback_keys.add(key)
            index_entries.append({"segmentId": current, "text": answer, "asset": asset,
                                  "reviewReference": review_reference})
    if len(index_entries) > 1000:
        raise BuildError("prepared answer index exceeds 1000 entries")
    index = {"version": 1, "bookId": manifest["bookId"], "editionId": manifest["editionId"],
             "packRevision": manifest["packRevision"], "voiceId": voice_id, "entries": index_entries}
    raw_index = (json.dumps(index, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if len(raw_index) > 256 * 1024:
        raise BuildError("prepared answer index exceeds 256 KiB")
    files.append(("prepared-answers.json", raw_index))
    manifest["assets"].append({"path": "prepared-answers.json", "size": len(raw_index),
                               "sha256": hashlib.sha256(raw_index).hexdigest()})
    try:
        validate_manifest(manifest)
    except ValueError as exc:
        raise BuildError(f"invalid generated manifest: {exc}") from exc
    data = _zip_bytes(manifest, files)
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("xb") as handle:
        handle.write(data)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("script", "answers", "resources", "output", "voice-id", "review-reference"):
        parser.add_argument("--" + option, required=True)
    args = parser.parse_args(argv)
    try:
        build_prepared_pack(args.script, args.answers, args.resources, args.output,
                            voice_id=args.voice_id, review_reference=args.review_reference)
    except (BuildError, OSError) as exc:
        print(f"Build failed: {exc}", file=sys.stderr)
        return 1
    print(f"Created {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
