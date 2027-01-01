"""Reproduce the pinned 2.90-second conditioning clip in a new private directory."""

import argparse
import hashlib
import io
import json
from pathlib import Path
import wave

PROFILE = Path(__file__).with_name("zipvoice-reference-profile.json")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def provision(source, review_sample, output, profile):
    source_bytes = Path(source).read_bytes()
    sample_bytes = Path(review_sample).read_bytes()
    if digest(source_bytes) != profile["sourceSha256"] or digest(sample_bytes) != profile["reviewSampleSha256"]:
        raise ValueError("reference provenance mismatch")
    with wave.open(io.BytesIO(source_bytes), "rb") as wav:
        if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth(), wav.getcomptype()) != (
                profile["sampleRate"], profile["channels"], 2, "NONE"):
            raise ValueError("unsupported reference format")
        frames = wav.readframes(profile["frames"])
        if len(frames) != profile["frames"] * profile["channels"] * 2:
            raise ValueError("reference is too short")
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(profile["channels"])
        wav.setsampwidth(2)
        wav.setframerate(profile["sampleRate"])
        wav.writeframes(frames)
    audio = buffer.getvalue()
    if digest(audio) != profile["referenceSha256"]:
        raise ValueError("derived reference mismatch")
    manifest = {"id": profile["voiceId"], "audio": "reference.wav", "text": profile["referenceText"],
                "sha256": digest(audio), "sampleRate": profile["sampleRate"], "channels": profile["channels"],
                "sampleWidth": 2, "frames": profile["frames"], "profileRevision": profile["profileRevision"],
                "reviewSampleSha256": profile["reviewSampleSha256"]}
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    (output / "reference.wav").write_bytes(audio)
    (output / "reference.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True)
    parser.add_argument("--review-sample", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    try:
        profile = json.loads(PROFILE.read_text(encoding="utf8"))
        result = provision(args.source, args.review_sample, args.output, profile)
    except (OSError, ValueError, KeyError, wave.Error):
        raise SystemExit("参考校验或写入失败，未覆盖已有目录") from None
    print(result["profileRevision"], result["sha256"])


if __name__ == "__main__":
    main()
