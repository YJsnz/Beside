"""隔离测试用阅读场景。使用正式阅读器，模拟卡片、音频输出和语音输入。"""
import struct
import uuid

from device.reader.dialogue.pending_questions import PendingQuestionStore
from device.reader.runtime import ReaderRuntime
from device.reader.session.card_registry import CardRegistry
from device.reader.session.offline_reader import OfflineReader
from device.reader.speech.endpoint import EndpointConfig, SpeechEndpoint
from device.reader.sync.journaled_reader import JournaledReader


class TestRecognizer:
    def __init__(self, question="纸船落在哪里"):
        self.question = question

    def start(self): pass
    def feed(self, pcm): return "candidate"
    def finish(self): return self.question
    def cancel(self): pass


class TestMicrophone:
    def chunks(self, *, cancel=None):
        yield struct.pack("<h", 1000) * 320 * 3 + struct.pack("<h", 0) * 320 * 4


def endpoint():
    return SpeechEndpoint(EndpointConfig(rms_threshold=300, preroll_ms=40,
        min_voice_ms=60, silence_ms=80, wait_ms=400, max_speech_ms=400))


def read_assignment(root, binding, grant, access, journal, *, include_pending=False):
    registry = CardRegistry()
    uid = b"test"
    registry.register(uid, "book", binding.book_id)
    pending = PendingQuestionStore(root / "pending.sqlite")
    output_bytes = 0
    answers = []

    def sink(pcm):
        nonlocal output_bytes
        output_bytes += len(pcm)

    def open_reader(b):
        reader = OfflineReader(library_root=root / "library", book_id=b.book_id,
            edition_id=b.edition_id, pack_revision=b.pack_revision, child_id=b.child_id,
            session_id=uuid.uuid4().hex, sqlite_path=root / "progress.sqlite", sink=sink)
        return JournaledReader(reader, journal, b, grant.grant_id)

    runtime = ReaderRuntime(registry, authorize_child=access.authorize_child,
        resolve_access=access.resolve_access, reader_factory=open_reader,
        pending_store=pending, source_access=access)
    try:
        runtime.select_child(binding.child_id)
        assert runtime.scan(uid) == "opened"
        assert runtime.step() > 0
        result = runtime.ask(TestRecognizer(), TestMicrophone(), event_id="p0-question",
            endpoint_factory=endpoint, play_answer=lambda flow: answers.append(flow.answer))
        assert result.flow.is_answered and result.playback_status == "played"
        assert answers == ["纸船落在水面上。"]
        if include_pending:
            result = runtime.ask(TestRecognizer("纸船是谁做的"), TestMicrophone(),
                event_id="p0-pending-question", endpoint_factory=endpoint, play_answer=lambda flow: None)
            assert result.flow.is_pending
        for _ in range(100000):
            if runtime.modes.finished:
                break
            runtime.step()
        else:
            raise AssertionError("阅读未结束")
        assert output_bytes > 0
        runtime.close_book()
    finally:
        runtime.close()
        pending.close()
