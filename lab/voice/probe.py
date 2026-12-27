"""Local-only ASR and reading-question probe using a synthetic book."""

import argparse
import array
import json
import math
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from device.reader.dialogue.pending_questions import PendingQuestionStore
from device.reader.dialogue.question_flow import UploadBinding, handle_reading_question


def ask_sample_question(text):
    """Run the real question flow with a synthetic reader and an in-memory queue."""
    if not text.strip():
        return {"status": "no_speech", "answer": None, "enqueued": False}
    reader = SimpleNamespace(
        child_id="test-child", book_id="test-book", edition_id="test-edition",
        pack_revision=1, session_id="test-session", current_segment_id="s1",
        manifest={"segments": [{"segmentId": "s1", "text": "小船停在河边，因为没有风了。"}]},
    )
    binding = UploadBinding("test-child", "test-book", "test-edition", 1, "test-profile", "test-pack")
    knowledge = [{
        "id": "k1", "segmentId": "s1",
        "questions": ["小船为什么停下来", "小船为什么停下来了", "小船为什么停了", "小船为什么停下"],
        "answer": "因为没有风了。", "quote": "因为没有风了。",
    }]
    store = PendingQuestionStore(":memory:")
    try:
        result = handle_reading_question(reader, event_id="test-event", question=text,
                                         pending_store=store, upload_binding=binding,
                                         knowledge_entries=knowledge)
        return {"status": result.status.value, "answer": result.answer, "enqueued": result.enqueued}
    finally:
        store.close()


def record_question(model_path, device):
    from vosk import KaldiRecognizer, Model, SetLogLevel
    from device.reader.adapters.alsa_input import AlsaPcmInput

    SetLogLevel(-1)
    model = Model(str(model_path))
    rate = 16000
    tone = array.array("h", (int(3500 * math.sin(2 * math.pi * 660 * i / rate))
                             for i in range(int(rate * .18)))).tobytes()
    subprocess.run(["aplay", "-q", "-D", device, "-t", "raw", "-f", "S16_LE",
                    "-r", str(rate), "-c", "1"], input=tone, check=True)
    start = time.monotonic()
    pcm = AlsaPcmInput(device=device).capture(5)
    captured = time.monotonic()
    recognizer = KaldiRecognizer(model, rate)
    parts = []
    for pos in range(0, len(pcm), 4000):
        if recognizer.AcceptWaveform(pcm[pos:pos + 4000]):
            parts.append(json.loads(recognizer.Result()).get("text", ""))
    parts.append(json.loads(recognizer.FinalResult()).get("text", ""))
    del pcm
    transcript = "".join(parts).strip()
    # Vosk separates Chinese characters with spaces.
    query = "".join(transcript.split())
    return query, {"transcript": transcript, "capture_seconds": round(captured - start, 2),
                   "recognition_seconds": round(time.monotonic() - captured, 2)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--text", help="Test the question flow without recording")
    mode.add_argument("--record", action="store_true", help="Play a cue, then record five seconds locally")
    parser.add_argument("--model", type=Path, help="Local Vosk model directory, required with --record")
    parser.add_argument("--device", default="plughw:CARD=Device,DEV=0")
    args = parser.parse_args()
    if args.record and (args.model is None or not args.model.is_dir()):
        parser.error("--record requires an existing --model directory")
    if args.record:
        query, details = record_question(args.model, args.device)
    else:
        query, details = args.text, {}
    print(json.dumps({**details, "query": query, **ask_sample_question(query)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
