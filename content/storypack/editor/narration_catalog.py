"""Validate and preview three independently authored narration resources."""
import argparse
import json
from pathlib import Path
import os
import subprocess
import tempfile
import wave

from ..compiler.build_sample import load_script
from ..validator.manifest import validate_manifest

MODES = ("basic", "detail", "thinking")


def _identifier(value):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 128


def load_catalog(path):
    path = Path(path).resolve(strict=True)
    data = load_script(path)
    if (set(data) != {"version", "bookId", "sourceEditionId", "revision", "modes"}
            or type(data["version"]) is not int or data["version"] != 1
            or not _identifier(data["bookId"]) or not _identifier(data["sourceEditionId"])
            or type(data["revision"]) is not int or data["revision"] < 1
            or type(data["modes"]) is not dict or set(data["modes"]) != set(MODES)):
        raise ValueError("invalid narration catalog")
    resources, edition_ids, anchors = {}, set(), None
    for mode in MODES:
        relative = data["modes"][mode]
        if not isinstance(relative, str) or Path(relative).is_absolute():
            raise ValueError("invalid manifest path")
        manifest_path = (path.parent / relative).resolve(strict=True)
        if not manifest_path.is_relative_to(path.parent) or manifest_path.name != "manifest.json":
            raise ValueError("manifest outside catalog")
        manifest = load_script(manifest_path)
        validate_manifest(manifest, root=manifest_path.parent, verify_files=True)
        if manifest["bookId"] != data["bookId"] or manifest["editionId"] in edition_ids:
            raise ValueError("book mismatch or duplicate narration edition")
        edition_ids.add(manifest["editionId"])
        positions = [(s["segmentId"], s["page"]) for s in manifest["segments"]]
        if anchors is not None and positions != anchors:
            raise ValueError("narration page anchors differ")
        anchors = positions
        resources[mode] = (manifest_path.parent, manifest)
    return data, resources


def preview(path, mode):
    if mode not in MODES:
        raise ValueError("invalid narration mode")
    catalog, resources = load_catalog(path)
    root, manifest = resources[mode]
    return {"bookId": catalog["bookId"], "sourceEditionId": catalog["sourceEditionId"],
            "mode": mode, "editionId": manifest["editionId"], "packRevision": manifest["packRevision"],
            "narrationId": manifest["narrationId"], "title": manifest["title"],
            "segments": [{"segmentId": s["segmentId"], "page": s["page"], "text": s["text"],
                          "audioPath": str(root / s["audio"]["asset"]),
                          "startMs": s["audio"]["startMs"], "endMs": s["audio"]["endMs"]}
                         for s in manifest["segments"]]}


def segment_wav(path, mode, segment_id):
    item = next((s for s in preview(path, mode)["segments"] if s["segmentId"] == segment_id), None)
    if item is None:
        raise ValueError("unknown segment")
    with wave.open(item["audioPath"], "rb") as audio:
        rate = audio.getframerate()
        start = item["startMs"] * rate // 1000
        end = min(audio.getnframes(), (item["endMs"] * rate + 999) // 1000)
        if start >= end:
            raise ValueError("empty audio range")
        audio.setpos(start)
        frames, params = audio.readframes(end-start), audio.getparams()
    import io
    output = io.BytesIO()
    with wave.open(output, "wb") as out:
        out.setparams(params)
        out.writeframes(frames)
    return output.getvalue()


def play_segment(path, mode, segment_id):
    data = segment_wav(path, mode, segment_id)
    if os.name == "nt":
        import winsound
        winsound.PlaySound(data, winsound.SND_MEMORY)
    else:
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as file:
            filename = file.name
            file.write(data)
        try:
            subprocess.run(["aplay", "-q", filename], check=True)
        finally:
            os.unlink(filename)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("catalog", type=Path)
    parser.add_argument("--mode", choices=MODES, required=True)
    parser.add_argument("--play-segment", help="播放指定片段的本地 WAV")
    args = parser.parse_args(argv)
    print(json.dumps(preview(args.catalog, args.mode), ensure_ascii=False, indent=2))
    if args.play_segment:
        play_segment(args.catalog, args.mode, args.play_segment)


if __name__ == "__main__":
    main()
