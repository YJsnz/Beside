"""Explicit K1 Mini live check with the original synthetic pond story.

Run with --run and a local Zipformer model. The microphone is opened only
after the body audio is drained and a cue is played. No PCM is saved.
"""

import argparse
from contextlib import closing, nullcontext
import json
import math
from pathlib import Path
import struct
import sys
import tempfile
import wave

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from content.storypack.compiler.build_sample import build_sample
from device.reader.adapters.alsa_output import AlsaPcmOutput
from device.reader.adapters.alsa_stream import AlsaStreamingInput
from device.reader.dialogue.pending_questions import PendingQuestionStore
from device.reader.dialogue.prepared_answer_player import PreparedAnswerPlayer
from device.reader.dialogue.prepared_pack import load_prepared_answers
from device.reader.dialogue.question_flow import UploadBinding
from device.reader.dialogue.tts_answer_player import TtsAnswerPlayer, current_answer_guard
from device.reader.library.installer import PackInstaller
from device.reader.session.offline_reader import OfflineReader
from device.reader.speech.zipformer_stream import ZipformerStream
from device.reader.speech.sherpa_tts import SherpaTts


def approved_knowledge():
    from lab.voice.build_prepared_demo import ANSWER
    return [{"id": "boat-location", "segmentId": "seg-001",
             "questions": ["小船在哪里", "小船在什么地方", "小船在哪儿",
                           "小船在那儿", "小船在哪里摇",
                           "老师说这种东西你知道吧小船在哪里"],
             "answer": ANSWER, "quote": "小船在河面上轻轻摇"}]


def run(model, device, tts_root=None, speaker=10, approved_voice=False):
    if approved_voice and tts_root:
        raise ValueError("approved voice and dynamic TTS are mutually exclusive")
    script = json.loads((ROOT / "content/storypack/compiler/sample.json").read_text(encoding="utf-8"))
    answer = script["segments"][1]["text"]
    answer_wav = ROOT / "content/storypack/compiler/resources/audio/seg-002.wav"
    # These alternatives are reviewed only for this synthetic, single-question test.
    knowledge = [{"id": "pond-where", "segmentId": "seg-002",
                  "questions": ["纸船漂向哪里", "纸船飘向哪里", "纸船漂到哪里了",
                                "只船飘向哪里", "只穿漂向哪里"],
                  "answer": answer, "quote": answer}]
    if approved_voice:
        from lab.voice.build_prepared_demo import BOOK_ID, EDITION_ID, VOICE_ID
        script = {"bookId": BOOK_ID, "editionId": EDITION_ID, "packRevision": 1}
        knowledge = approved_knowledge()
    binding = UploadBinding("test-child", script["bookId"], script["editionId"],
                            script["packRevision"], "test-profile", "test-pack")

    class PromptedMicrophone:
        def chunks(self, *, cancel=None):
            tone = b"".join(struct.pack("<h", int(1500 * math.sin(2 * math.pi * 650 * i / 16000)))
                            for i in range(3200))
            with AlsaPcmOutput(sample_rate=16000, device=device) as cue:
                cue.write(tone)
            with closing(AlsaStreamingInput(device).chunks(cancel=cancel)) as chunks:
                yield from chunks

    played = []
    def play_answer(flow):
        if flow.answer != answer:
            raise ValueError("answer does not match the reviewed audio")
        with wave.open(str(answer_wav), "rb") as wav:
            with AlsaPcmOutput(sample_rate=wav.getframerate(), device=device) as output:
                output.write(wav.readframes(wav.getnframes()))
        played.append(True)

    with tempfile.TemporaryDirectory(prefix="beside-voice-loop-") as directory:
        temp = Path(directory)
        pack = temp / "story.zip"
        if approved_voice:
            from lab.voice.build_prepared_demo import build_demo
            build_demo(pack)
        else:
            build_sample(output_path=pack)
        installed = PackInstaller(temp / "library").install(pack)
        with closing(PendingQuestionStore(str(temp / "pending.sqlite3"))) as pending:
            tts_context = (SherpaTts(tts_root / "venv/bin/python", tts_root / "vits-icefall-zh-aishell3",
                                     speaker=speaker) if tts_root else nullcontext())
            rate, channels = (48000, 2) if approved_voice else (22050, 1)
            with tts_context as tts, ZipformerStream(model) as recognizer, AlsaPcmOutput(sample_rate=rate, channels=channels, device=device) as body:
                with OfflineReader(library_root=temp / "library", book_id=script["bookId"],
                        edition_id=script["editionId"], pack_revision=script["packRevision"],
                        child_id="test-child", session_id="test-session", sqlite_path=temp / "progress.sqlite3",
                        sink=body) as reader:
                    start_question_at = 151200 if approved_voice else 17640
                    while reader.position_frames < start_question_at and reader.step():
                        pass
                    before = (reader.current_segment_id, reader.position_frames)
                    if approved_voice:
                        player = PreparedAnswerPlayer(installed.root, load_prepared_answers(installed, voice_id=VOICE_ID),
                            voice_id=VOICE_ID, is_current=current_answer_guard(reader), device=device)
                    else:
                        player = (TtsAnswerPlayer(tts, is_current=current_answer_guard(reader), device=device)
                                  if tts else play_answer)
                    result = reader.handle_spoken_question(recognizer, PromptedMicrophone(),
                        event_id="live-loop", pending_store=pending, upload_binding=binding,
                        knowledge_entries=knowledge, play_answer=player)
                    resumed = (reader.current_segment_id, reader.position_frames)
                    if reader.is_playing:
                        target = float("inf") if approved_voice else resumed[1] + 11025
                        while reader.position_frames < target and reader.step():
                            pass
                    after = (reader.current_segment_id, reader.position_frames)
                    return {"endpoint": result.capture.endpoint.value,
                            "transcript": result.capture.question.text,
                            "flow": result.flow.status.value if result.flow else None,
                            "answer_played": (bool(result.flow and result.flow.is_answered) if tts or approved_voice else bool(played)), "before": before,
                            "resumed": resumed, "after": after}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true", help="explicitly enable speaker and microphone")
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--device", default="plughw:CARD=Device,DEV=0")
    voices = parser.add_mutually_exclusive_group()
    voices.add_argument("--tts-root", type=Path, help="use local dynamic TTS instead of the recorded answer")
    voices.add_argument("--approved-voice", action="store_true", help="use the approved synthetic voice demo pack")
    parser.add_argument("--speaker", type=int, default=10)
    args = parser.parse_args()
    if not args.run:
        parser.error("--run is required to open audio devices")
    print(json.dumps(run(args.model, args.device, args.tts_root, args.speaker, args.approved_voice), ensure_ascii=True), flush=True)


if __name__ == "__main__":
    main()
