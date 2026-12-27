"""Package the existing three-page original story for a hardware check."""

import hashlib
import io
import json
from pathlib import Path
import tempfile
import wave
import zipfile

from content.storypack.compiler.build_sample import build_sample

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "content/storypack/compiler/sample.json"
BOOK_ID = "pond-paper-boat"
EDITION_ID = "p03-02-original-synthetic-zh-v1"
VOICE_ID = "zh-cn-local-synthetic-narrator"

QUESTIONS = {
    "seg-001": ["纸船落在哪里", "纸船落到哪里了", "纸船在哪里"],
    "seg-002": ["纸船漂向哪里", "纸船飘向哪里", "纸船漂到哪里了", "漂向哪里", "飘向哪里",
                "纸船票在哪里", "纸船漂在哪里", "纸船飘在哪里", "船飘向哪里", "船漂向哪里",
                "船漂到哪里了", "船飘到哪里了", "传飘下哪里", "传飘向哪里", "传漂向哪里",
                "船飘下哪里", "船漂下哪里"],
    "seg-003": ["夕阳西下纸船怎么样了", "纸船后来怎么样了", "纸船什么时候远航"],
}
QUOTES = {"seg-001": "纸船轻轻落在水面上", "seg-002": "纸船摇摇晃晃地漂向荷叶旁边",
          "seg-003": "纸船带着小小的愿望慢慢远航"}


def pond_knowledge(segment_id):
    script = json.loads(SCRIPT.read_text(encoding="utf-8"))
    segments = script["segments"]
    current = next(i for i, s in enumerate(segments) if s["segmentId"] == segment_id)
    return [{"id": "pond-" + s["segmentId"], "segmentId": s["segmentId"],
             "questions": QUESTIONS[s["segmentId"]], "answer": s["text"], "quote": QUOTES[s["segmentId"]]}
            for s in reversed(segments[:current + 1])]


def build_pond_story(output_path):
    """Add exact, existing narration clips as the three reviewed test answers."""
    with tempfile.TemporaryDirectory(prefix="beside-pond-pack-") as directory:
        base = Path(directory) / "base.zip"
        build_sample(output_path=base)
        with zipfile.ZipFile(base) as archive:
            files = {name: archive.read(name) for name in archive.namelist()}
        manifest = json.loads(files["manifest.json"])
        if (manifest["bookId"], manifest["editionId"], manifest["narrationId"]) != (BOOK_ID, EDITION_ID, VOICE_ID):
            raise ValueError("unexpected story identity")
        entries = []
        for i, context in enumerate(manifest["segments"]):
            for segment in manifest["segments"][:i + 1]:
                asset = segment["audio"]["asset"]
                entries.append({"segmentId": context["segmentId"], "text": segment["text"],
                                "asset": asset, "reviewReference": "P03-02 original synthetic test narration"})
        for segment in manifest["segments"]:
            asset = segment["audio"]["asset"]
            with wave.open(io.BytesIO(files[asset]), "rb") as wav:
                if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) != (22050, 1, 2):
                    raise ValueError("unexpected story audio format")
        index = {"version": 1, "bookId": BOOK_ID, "editionId": EDITION_ID,
                 "packRevision": 1, "voiceId": VOICE_ID, "entries": entries}
        raw = (json.dumps(index, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        files["prepared-answers.json"] = raw
        manifest["assets"].append({"path": "prepared-answers.json", "size": len(raw),
                                   "sha256": hashlib.sha256(raw).hexdigest()})
        files["manifest.json"] = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name, data in sorted(files.items()):
                archive.writestr(zipfile.ZipInfo(name, (2020, 1, 1, 0, 0, 0)), data,
                                 compress_type=zipfile.ZIP_DEFLATED)
        with Path(output_path).open("xb") as target:
            target.write(buffer.getvalue())
    return Path(output_path)
