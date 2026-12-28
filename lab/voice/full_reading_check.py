"""K1 Mini live NFC-to-reading-to-question check. No card writes or saved audio."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from lab.voice.build_prepared_demo import ANSWER, BOOK_ID, EDITION_ID, INTRO_ANSWER, build_demo
from lab.voice.loop_check import approved_knowledge
from lab.voice import pond_story
from lab.voice import child_story
from device.reader.adapters.alsa_output import AlsaPcmOutput
from lab.voice.barge_in import BargeInMonitor
from device.reader.adapters.alsa_stream import AlsaStreamingInput
from device.reader.adapters.pn532 import Reader as NfcReader
from device.reader.dialogue.pending_questions import PendingQuestionStore
from device.reader.dialogue.prepared_voice import make_hybrid_answer_player
from device.reader.dialogue.question_flow import UploadBinding
from device.reader.library.installer import PackInstaller
from device.reader.session.card_registry import CardRegistry
from device.reader.session.offline_reader import OfflineReader
from device.reader.speech.zipformer_stream import ZipformerStream


def wait_for_book(reader, *, book_id=BOOK_ID, timeout=180, clock=time.monotonic, sleep=time.sleep, report=print):
    """Bind the first physical sticker to the test book for this process."""
    registry = CardRegistry()
    deadline = clock() + timeout
    offline = False
    report("等待 NFC 圆贴。")
    while clock() < deadline:
        try:
            uid = reader.poll()
        except OSError:
            if not offline:
                report("PN532 暂无应答，正在重试。")
            offline = True
            reader.close()
            sleep(0.5)
            continue
        if offline:
            report("PN532 已恢复。")
            offline = False
        if uid is not None:
            registry.register(uid, "book", book_id)
            binding = registry.resolve(uid)
            if binding is not None and binding.kind == "book" and binding.object_id == book_id:
                report("NFC 已临时绑定并打开测试书，开始朗读。")
                return binding.object_id
        sleep(0.05)
    raise TimeoutError("NFC book scan timed out")


def full_knowledge(segment_id="seg-001"):
    entries = [*approved_knowledge(), {"id": "reading-together", "segmentId": "seg-001",
        "questions": ["我们今天要做什么", "今天我们要做什么", "今天读什么", "今天我们读什么"],
        "answer": INTRO_ANSWER, "quote": "今天我们一起读故事吧"}]
    return [{**entry, "segmentId": segment_id} for entry in entries]


def run(model, device, story="pond", prepared_pack=None, monitor_options=None, event_callback=None):
    monitor_options = dict(monitor_options or {})
    if story == "pond":
        book_id, edition_id, voice_id = pond_story.BOOK_ID, pond_story.EDITION_ID, pond_story.VOICE_ID
        rate, channels = 22050, 1
    elif story == "reference":
        book_id, edition_id, voice_id = BOOK_ID, EDITION_ID, "approved-storyteller-reference-v1"
        rate, channels = 48000, 2
    elif story == "child":
        if prepared_pack is None:
            raise ValueError("child story requires a prepared pack")
        book_id, edition_id, voice_id = child_story.BOOK_ID, child_story.EDITION_ID, "approved-storyteller-reference-v1"
        rate, channels = None, None
    else:
        raise ValueError("unknown story")
    with tempfile.TemporaryDirectory(prefix="beside-full-check-") as directory:
        temp = Path(directory)
        if story == "pond":
            package = pond_story.build_pond_story(temp / "demo.zip")
        elif story == "reference":
            package = build_demo(temp / "demo.zip", include_intro_answer=True, repeat_count=3)
        else:
            package = prepared_pack
        installed = PackInstaller(temp / "library").install(package)
        if story == "child":
            rate, channels, child_knowledge = child_story.prepare_child_story(installed)
        nfc = NfcReader()
        try:
            book = wait_for_book(nfc, book_id=book_id, report=lambda message: print(message, flush=True))
        finally:
            nfc.close()
        binding = UploadBinding("test-child", book, edition_id, 1, "test-profile", "test-pack")
        with closing(PendingQuestionStore(str(temp / "pending.sqlite3"))) as pending:
            with ZipformerStream(model) as recognizer, AlsaPcmOutput(
                    sample_rate=rate, channels=channels, device=device) as body:
                with OfflineReader(library_root=temp / "library", book_id=book, edition_id=edition_id,
                        pack_revision=1, child_id="test-child", session_id="test-session",
                        sqlite_path=temp / "progress.sqlite3", sink=body) as reader:
                    turns = []
                    frames_read = 0
                    last_reported = 0

                    def report_event(kind, seconds):
                        if event_callback is not None:
                            event_callback(kind, seconds)

                    report_event("open", 0)
                    monitor = BargeInMonitor(AlsaStreamingInput(device), **monitor_options).start()
                    try:
                        while True:
                            if not reader.is_playing:
                                if reader.is_finished and reader.go_next():
                                    continue
                                if reader.is_finished:
                                    report_event("end", int(frames_read / rate))
                                break
                            start = time.monotonic()
                            emitted = 0
                            while reader.is_playing and not monitor.triggered.is_set():
                                count = reader.step()
                                if not count:
                                    break
                                emitted += count
                                frames_read += count
                                seconds = int(frames_read / rate)
                                if seconds >= last_reported + 5:
                                    report_event("progress", seconds)
                                    last_reported = seconds
                                delay = start + emitted / rate - time.monotonic()
                                if delay > 0:
                                    time.sleep(delay)
                            if monitor.error is not None:
                                raise monitor.error
                            if not monitor.triggered.is_set() or not reader.is_playing:
                                continue
                            before = (reader.current_segment_id, reader.position_frames)
                            player = make_hybrid_answer_player(reader, voice_id=voice_id, device=device)
                            if story == "pond":
                                knowledge = pond_story.pond_knowledge(before[0])
                            elif story == "child":
                                knowledge = child_knowledge(before[0])
                            else:
                                knowledge = full_knowledge(before[0])
                            result = reader.handle_spoken_question(recognizer, monitor,
                                event_id=f"full-check-{len(turns) + 1}", pending_store=pending,
                                upload_binding=binding, knowledge_entries=knowledge,
                                play_answer=player)
                            if result.playback_status == "played":
                                report_event("question", int(frames_read / rate))
                            turns.append({"before": before, "resumed": (reader.current_segment_id, reader.position_frames),
                                "endpoint": result.capture.endpoint.value, "transcript": result.capture.question.text,
                                "flow": result.flow.status.value if result.flow else None,
                                "answer_played": result.playback_status == "played",
                                "threshold": round(monitor.threshold or 0)})
                            monitor.stop()
                            if reader.is_playing:
                                monitor = BargeInMonitor(AlsaStreamingInput(device), **monitor_options).start()
                    finally:
                        monitor.stop()
                    return {"nfc": "book-opened", "story": story, "turns": turns,
                            "final_segment": reader.current_segment_id, "after": reader.position_frames}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true", help="enable NFC and audio devices")
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--device", default="plughw:CARD=Device,DEV=0")
    parser.add_argument("--story", choices=("pond", "reference", "child"), default="pond",
                        help="pond plays the complete existing three-page story")
    parser.add_argument("--prepared-pack", type=Path, help="reviewed child-voice StoryPack ZIP")
    parser.add_argument("--monitor-floor", type=float, default=650, help="minimum microphone RMS threshold")
    parser.add_argument("--monitor-multiplier", type=float, default=2.5, help="playback leakage baseline multiplier")
    args = parser.parse_args()
    if not args.run:
        parser.error("--run is required for hardware access")
    if (args.story == "child") != (args.prepared_pack is not None):
        parser.error("--prepared-pack is required only for --story child")
    options = {"floor": args.monitor_floor, "multiplier": args.monitor_multiplier}
    print(json.dumps(run(args.model, args.device, args.story, args.prepared_pack, options), ensure_ascii=True), flush=True)


if __name__ == "__main__":
    main()
