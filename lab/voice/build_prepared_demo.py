"""Build a local-only StoryPack using the approved synthetic voice reference.

This demonstration reuses an exact continuous excerpt. It cannot synthesize
new text. The reference and resulting pack are for project testing only.
"""

import argparse
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import wave
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from content.storypack.compiler.build_sample import build_sample

VOICE_ID = "approved-storyteller-reference-v1"
BOOK_ID = "approved-voice-demo"
EDITION_ID = "approved-voice-demo-v1"
TEXT = "你好呀，今天我们一起读故事吧。你看，小船在河面上轻轻摇。"
ANSWER = "你看，小船在河面上轻轻摇。"
ANSWER_START_FRAME = 151200  # 3.15 s, in the pause between the sentences at 48 kHz.
REFERENCE = ROOT / "lab/voice/reference"


def _json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _answer_excerpt(raw):
    with wave.open(io.BytesIO(raw), "rb") as source:
        if (source.getframerate(), source.getnchannels(), source.getsampwidth(),
                source.getcomptype(), source.getnframes()) != (48000, 2, 2, "NONE", 347040):
            raise ValueError("unexpected reference audio format")
        source.setpos(ANSWER_START_FRAME)
        pcm = source.readframes(source.getnframes() - ANSWER_START_FRAME)
    output = io.BytesIO()
    with wave.open(output, "wb") as target:
        target.setparams((2, 2, 48000, 0, "NONE", "not compressed"))
        target.writeframes(pcm)
    return output.getvalue()


def build_demo(output_path):
    """Create a new ZIP. Refuse to overwrite an existing file."""
    metadata = json.loads((REFERENCE / "approved-storyteller.json").read_text(encoding="utf-8"))
    raw = (REFERENCE / "approved-storyteller.wav").read_bytes()
    if (metadata["id"] != VOICE_ID or metadata["text"] != TEXT
            or hashlib.sha256(raw).hexdigest() != metadata["sha256"]):
        raise ValueError("approved reference identity or digest mismatch")
    answer_audio = _answer_excerpt(raw)
    with tempfile.TemporaryDirectory(prefix="beside-voice-demo-") as directory:
        temp = Path(directory)
        resources = temp / "resources/audio"
        resources.mkdir(parents=True)
        (resources / "body.wav").write_bytes(raw)
        script = {
            "scriptVersion": 1, "title": "童声音色离线测试", "bookId": BOOK_ID,
            "editionId": EDITION_ID, "packRevision": 1, "language": "zh-CN",
            "narrationId": VOICE_ID,
            "usageNotice": "仅供项目离线音色和播放链路测试。",
            "rights": {"scope": "项目内部合成试听测试", "expiresAt": "2035-12-31T23:59:59Z",
                       "reviewReference": "lab-approved-reference-v1"},
            "sources": [{"id": "voice-reference", "provenance": "项目已确认的 Sound 合成试听参考。"}],
            "segments": [{"segmentId": "seg-001", "page": 1, "chapterId": "voice-demo",
                          "text": TEXT, "audio": "body.wav", "sourceId": "voice-reference"}],
        }
        script_path = temp / "script.json"
        script_path.write_bytes(_json_bytes(script))
        base = temp / "base.zip"
        build_sample(script_path=script_path, resources_dir=temp / "resources", output_path=base)
        with zipfile.ZipFile(base) as archive:
            files = {name: archive.read(name) for name in archive.namelist()}
        manifest = json.loads(files["manifest.json"])
        answer_path = "audio/answers/answer-001.wav"
        index = {"version": 1, "bookId": BOOK_ID, "editionId": EDITION_ID,
                 "packRevision": 1, "voiceId": VOICE_ID, "entries": [
                     {"segmentId": "seg-001", "text": ANSWER, "asset": answer_path,
                      "reviewReference": "lab-continuous-excerpt-of-approved-reference"}]}
        files[answer_path] = answer_audio
        files["prepared-answers.json"] = _json_bytes(index)
        for name in (answer_path, "prepared-answers.json"):
            data = files[name]
            asset = {"path": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
            if name.endswith(".wav"):
                asset["durationMs"] = (347040 - ANSWER_START_FRAME) * 1000 // 48000
            manifest["assets"].append(asset)
        files["manifest.json"] = _json_bytes(manifest)
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name, data in sorted(files.items()):
                archive.writestr(zipfile.ZipInfo(name, (2020, 1, 1, 0, 0, 0)), data,
                                 compress_type=zipfile.ZIP_DEFLATED)
        with Path(output_path).open("xb") as target:
            target.write(buffer.getvalue())
    return Path(output_path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new ZIP file path")
    build_demo(parser.parse_args().output)
