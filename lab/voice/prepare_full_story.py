"""Prepare recording instructions for the six-page original story.

This does not synthesize audio or grant rights. Supply the actual recording
scope and expiry, then use build_prepared_pack with a real review reference.
"""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from content.knowledge.reader_sample import load_internal_sample
from device.reader.dialogue.prepared_voice import DEFAULT_PREPARED_VOICE_ID


def prepare(output, *, rights_scope, expires_at):
    if any(not isinstance(v, str) or not v.strip() for v in (rights_scope, expires_at)):
        raise ValueError("actual rights scope and expiry required")
    story = load_internal_sample()
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    edition = "pond-full-child-v1"
    voice = DEFAULT_PREPARED_VOICE_ID
    script = {"scriptVersion": 1, "title": "池塘纸船", "bookId": story["bookId"],
        "editionId": edition, "packRevision": 1, "language": "zh-CN", "narrationId": voice,
        "usageNotice": "原创故事内部录音联调稿，发布前需核实授权。",
        "rights": {"scope": rights_scope, "expiresAt": expires_at, "reviewReference": "pending-recording-review"},
        "sources": [{"id": "pond-original", "provenance": "项目原创故事，录音来源由导入方核对。"}],
        "segments": []}
    answers = {"version": 1, "bookId": story["bookId"], "editionId": edition, "packRevision": 1,
               "voiceId": voice, "entries": []}
    recordings = []
    for index, segment in enumerate(story["segments"], 1):
        audio = f"body-{index:03d}.wav"
        script["segments"].append({"segmentId": segment["segmentId"], "page": segment["page"],
            "chapterId": "pond-story", "text": segment["text"], "audio": audio, "sourceId": "pond-original"})
        recordings.append({"path": audio, "text": segment["text"]})
    for index, entry in enumerate(story["entries"], 1):
        audio = f"answers/answer-{index:03d}.wav"
        answers["entries"].append({"segmentId": entry["segmentId"], "text": entry["answer"],
            "audio": audio, "questions": entry["questions"], "quote": entry["quote"]})
        recordings.append({"path": audio, "text": entry["answer"]})
    for name, value in (("story.json", script), ("answers.json", answers), ("recording-list.json", recordings)):
        (output / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--rights-scope", required=True)
    parser.add_argument("--expires-at", required=True)
    args = parser.parse_args()
    prepare(args.output, rights_scope=args.rights_scope, expires_at=args.expires_at)
