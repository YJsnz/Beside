"""Validate internal screen-free reading game content and render test audio."""
import hashlib
import json
from pathlib import Path
import wave

from contracts.reader_context import source_sentences
from .reader_sample import load_internal_sample

GAME = Path(__file__).with_name("pond-reading-game.json")


def load_game(path=GAME):
    game = json.loads(Path(path).read_text(encoding="utf-8"))
    story = load_internal_sample()
    if (game.get("schemaVersion") != 1 or game.get("reviewStatus") != "internal-editorial"
            or not isinstance(game.get("reviewReference"), str) or not game["reviewReference"].strip()
            or (game.get("bookId"), game.get("editionId")) != (story["bookId"], story["editionId"])):
        raise ValueError("invalid internal game identity")
    segments = {s["segmentId"]: s for s in story["segments"]}
    questions = game.get("questions")
    if not isinstance(questions, list) or not questions:
        raise ValueError("questions required")
    seen = set()
    for q in questions:
        if not isinstance(q, dict) or set(q) != {"id", "segmentId", "page", "prompt", "options", "accepted",
                                                  "evidence", "correctFeedback", "retryFeedback"}:
            raise ValueError("invalid question fields")
        if any(not isinstance(q[k], str) or not q[k].strip() for k in
               ("id", "segmentId", "prompt", "evidence", "correctFeedback", "retryFeedback")):
            raise ValueError("empty question field")
        segment = segments.get(q["segmentId"])
        if (q["id"] in seen or segment is None or type(q["page"]) is not int or q["page"] != segment["page"]
                or q["evidence"] not in source_sentences(segment["text"])):
            raise ValueError("invalid question source")
        seen.add(q["id"])
        options = q["options"]
        if (not isinstance(options, list) or not 2 <= len(options) <= 4
                or any(not isinstance(o, dict) or set(o) != {"card", "text"}
                    or any(not isinstance(v, str) or not v.strip() for v in o.values()) for o in options)):
            raise ValueError("invalid options")
        cards = {o["card"] for o in options}
        if (len(cards) != len(options) or not isinstance(q["accepted"], list) or not q["accepted"]
                or any(not isinstance(c, str) or c not in cards for c in q["accepted"])
                or len(set(q["accepted"])) != len(q["accepted"])):
            raise ValueError("invalid accepted cards")
    return game


def render_game(game, output, synthesize):
    """Render internal test audio using an explicitly supplied speech engine.

    synthesize(text) returns sample_rate and mono PCM16 bytes. Output must be
    a new directory. The generated manifest does not confer publication rights.
    """
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    assets = []
    for index, q in enumerate(game["questions"]):
        for field in ("prompt", "correctFeedback", "retryFeedback"):
            rate, pcm = synthesize(q[field])
            if type(rate) is not int or not 8000 <= rate <= 96000 or not isinstance(pcm, bytes) or not pcm or len(pcm) % 2:
                raise ValueError("invalid synthesized PCM")
            name = f"{index}-{field}.wav"
            path = output / name
            with wave.open(str(path), "wb") as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(rate)
                wav.writeframes(pcm)
            assets.append({"questionId": q["id"], "field": field, "path": name,
                           "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
    (output / "manifest.json").write_text(json.dumps({"status": "internal-test", "assets": assets},
        ensure_ascii=False, indent=2), encoding="utf-8")
    return assets
