"""Load the internally reviewed original text sample for offline tests only."""

import json
from pathlib import Path
import unicodedata

from contracts.reader_context import source_sentences

SAMPLE = Path(__file__).with_name("pond-full-story.json")


def load_internal_sample(path=SAMPLE):
    """Validate editorial citations and aliases; this does not authorize publication."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if (data.get("schemaVersion") != 1 or data.get("reviewStatus") != "internal-editorial"
            or not isinstance(data.get("reviewReference"), str) or not data["reviewReference"].strip()):
        raise ValueError("internal editorial review reference required")
    segments, entries = data["segments"], data["entries"]
    if not segments or [s["page"] for s in segments] != list(range(1, len(segments) + 1)):
        raise ValueError("pages must be consecutive")
    by_id = {s["segmentId"]: s["text"] for s in segments}
    if len(by_id) != len(segments):
        raise ValueError("duplicate segment")
    aliases = {}
    for entry in entries:
        text = by_id.get(entry["segmentId"])
        if (text is None or entry["quote"] not in source_sentences(text)
                or entry["answer"] != entry["quote"]):
            raise ValueError("answer must be a complete cited source sentence")
        for question in entry["questions"]:
            if not isinstance(question, str):
                raise ValueError("question must be text")
            key = " ".join(unicodedata.normalize("NFKC", question).replace("?", "").split())
            if not key or (key in aliases and aliases[key] != entry["answer"]):
                raise ValueError("ambiguous question alias")
            aliases[key] = entry["answer"]
    return data
