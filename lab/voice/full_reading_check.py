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
from device.reader.adapters.alsa_output import AlsaPcmOutput
from lab.voice.barge_in import BargeInMonitor
from device.reader.adapters.alsa_stream import AlsaStreamingInput
from device.reader.adapters.pn532 import Reader as NfcReader
from device.reader.dialogue.pending_questions import PendingQuestionStore
from device.reader.dialogue.prepared_voice import make_prepared_answer_player
from device.reader.dialogue.question_flow import UploadBinding
from device.reader.library.installer import PackInstaller
from device.reader.session.card_registry import CardRegistry
from device.reader.session.offline_reader import OfflineReader
from device.reader.speech.zipformer_stream import ZipformerStream


def wait_for_book(reader, *, timeout=180, clock=time.monotonic, sleep=time.sleep, report=print):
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
            registry.register(uid, "book", BOOK_ID)
            binding = registry.resolve(uid)
            if binding is not None and binding.kind == "book" and binding.object_id == BOOK_ID:
                report("NFC 已临时绑定并打开测试书，开始朗读。")
                return binding.object_id
        sleep(0.05)
    raise TimeoutError("NFC book scan timed out")


def full_knowledge(segment_id="seg-001"):
    entries = [*approved_knowledge(), {"id": "reading-together", "segmentId": "seg-001",
        "questions": ["我们今天要做什么", "今天我们要做什么", "今天读什么", "今天我们读什么"],
        "answer": INTRO_ANSWER, "quote": "今天我们一起读故事吧"}]
    return [{**entry, "segmentId": segment_id} for entry in entries]


def run(model, device):
    nfc = NfcReader()
    try:
        book = wait_for_book(nfc, report=lambda message: print(message, flush=True))
    finally:
        nfc.close()
    with tempfile.TemporaryDirectory(prefix="beside-full-check-") as directory:
        temp = Path(directory)
        # Repeated reference passages give the tester time to speak without a cue.
        package = build_demo(temp / "demo.zip", include_intro_answer=True, repeat_count=3)
        PackInstaller(temp / "library").install(package)
        binding = UploadBinding("test-child", book, EDITION_ID, 1, "test-profile", "test-pack")
        with closing(PendingQuestionStore(str(temp / "pending.sqlite3"))) as pending:
            with ZipformerStream(model) as recognizer, AlsaPcmOutput(
                    sample_rate=48000, channels=2, device=device) as body:
                with OfflineReader(library_root=temp / "library", book_id=book, edition_id=EDITION_ID,
                        pack_revision=1, child_id="test-child", session_id="test-session",
                        sqlite_path=temp / "progress.sqlite3", sink=body) as reader:
                    turns = []
                    monitor = BargeInMonitor(AlsaStreamingInput(device)).start()
                    try:
                        while True:
                            if not reader.is_playing:
                                if reader.is_finished and reader.go_next():
                                    continue
                                break
                            start = time.monotonic()
                            emitted = 0
                            while reader.is_playing and not monitor.triggered.is_set():
                                count = reader.step()
                                if not count:
                                    break
                                emitted += count
                                delay = start + emitted / 48000 - time.monotonic()
                                if delay > 0:
                                    time.sleep(delay)
                            if monitor.error is not None:
                                raise monitor.error
                            if not monitor.triggered.is_set() or not reader.is_playing:
                                continue
                            before = (reader.current_segment_id, reader.position_frames)
                            player = make_prepared_answer_player(reader, device=device)
                            result = reader.handle_spoken_question(recognizer, monitor,
                                event_id=f"full-check-{len(turns) + 1}", pending_store=pending,
                                upload_binding=binding, knowledge_entries=full_knowledge(before[0]),
                                play_answer=player)
                            turns.append({"before": before, "resumed": (reader.current_segment_id, reader.position_frames),
                                "endpoint": result.capture.endpoint.value, "transcript": result.capture.question.text,
                                "flow": result.flow.status.value if result.flow else None,
                                "answer_played": bool(result.flow and result.flow.is_answered),
                                "threshold": round(monitor.threshold or 0)})
                            monitor.stop()
                            if reader.is_playing:
                                monitor = BargeInMonitor(AlsaStreamingInput(device)).start()
                    finally:
                        monitor.stop()
                    return {"nfc": "book-opened", "turns": turns, "after": reader.position_frames}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true", help="enable NFC and audio devices")
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--device", default="plughw:CARD=Device,DEV=0")
    args = parser.parse_args()
    if not args.run:
        parser.error("--run is required for hardware access")
    print(json.dumps(run(args.model, args.device), ensure_ascii=True), flush=True)


if __name__ == "__main__":
    main()
