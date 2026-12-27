"""Preflight an imported child-voice pack for the live lab check."""

import json
from pathlib import Path
import wave

from device.reader.dialogue.prepared_pack import load_prepared_answers
from device.reader.dialogue.prepared_voice import DEFAULT_PREPARED_VOICE_ID

PLAN = Path(__file__).resolve().parent / "plans/pond-child-answers.json"
BOOK_ID = "pond-paper-boat"
EDITION_ID = "pond-child-voice-v1"


def prepare_child_story(pack, plan_path=PLAN, voice_id=DEFAULT_PREPARED_VOICE_ID):
    """Check identity, playback format and answer coverage before opening audio devices."""
    plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
    if ((pack.book_id, pack.edition_id, pack.pack_revision, pack.manifest.get("narrationId"))
            != (BOOK_ID, EDITION_ID, 1, voice_id)
            or (plan.get("bookId"), plan.get("editionId"), plan.get("packRevision"), plan.get("voiceId"))
            != (BOOK_ID, EDITION_ID, 1, voice_id)):
        raise ValueError("child story identity mismatch")
    records = load_prepared_answers(pack, voice_id=voice_id)
    keys = {(record.segment_id, record.text) for record in records}
    segments = pack.manifest["segments"]
    order = [segment["segmentId"] for segment in segments]
    texts = {segment["segmentId"]: segment["text"] for segment in segments}
    formats = set()
    for segment in segments:
        with wave.open(str(pack.root / segment["audio"]["asset"]), "rb") as wav:
            formats.add((wav.getframerate(), wav.getnchannels(), wav.getsampwidth()))
    if len(formats) != 1:
        raise ValueError("story segments must share one PCM format")
    rate, channels, width = formats.pop()
    if width != 2 or channels not in (1, 2):
        raise ValueError("story requires PCM16 mono or stereo")
    entries = []
    for item in plan["entries"]:
        segment = item["segmentId"]
        if (segment not in texts or not item["quote"] or item["quote"] not in texts[segment]
                or any((current, item["text"]) not in keys for current in order[order.index(segment):])):
            raise ValueError("answer plan does not match installed pack")
        entries.append({"id": "child-" + segment, "segmentId": segment, "questions": item["questions"],
                        "answer": item["text"], "quote": item["quote"]})

    def knowledge(current):
        return [entry for entry in reversed(entries) if order.index(entry["segmentId"]) <= order.index(current)]

    return rate, channels, knowledge
