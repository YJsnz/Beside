"""Serialized device orchestration for registered NFC books and spoken turns."""

from dataclasses import dataclass

from .dialogue.question_flow import UploadBinding
from .dialogue.spoken_question import handle_spoken_question
from .session.reading_modes import ReadingModes


@dataclass(frozen=True)
class BookAccess:
    binding: UploadBinding
    knowledge_entries: tuple


class ReaderRuntime:
    """Run on the reading thread; authorization callbacks read current trusted state.

    resolve_access(child_id, book_id) returns BookAccess or None. reader_factory
    opens the verified installed revision for the supplied binding. Audio capture,
    output and network clients remain explicitly supplied by the device host.
    """

    def __init__(self, registry, *, authorize_child, resolve_access, reader_factory,
                 pending_store, cancel_capture=lambda: None):
        if not all(callable(f) for f in (authorize_child, resolve_access, reader_factory, cancel_capture)):
            raise TypeError("device callbacks required")
        self.registry = registry
        self.authorize_child = authorize_child
        self.resolve_access = resolve_access
        self.reader_factory = reader_factory
        self.pending_store = pending_store
        self.cancel_capture = cancel_capture
        self.child_id = None
        self.access = None
        self.modes = None

    def select_child(self, child_id):
        if not isinstance(child_id, str) or not child_id.strip() or self.authorize_child(child_id) is not True:
            raise PermissionError("child not authorized")
        if child_id == self.child_id:
            return False
        self.close_book()
        self.child_id = child_id
        return True

    def _access_for(self, book_id):
        if self.child_id is None or self.authorize_child(self.child_id) is not True:
            return None
        access = self.resolve_access(self.child_id, book_id)
        if (not isinstance(access, BookAccess) or not isinstance(access.binding, UploadBinding)
                or access.binding.child_id != self.child_id or access.binding.book_id != book_id):
            return None
        return access

    def scan(self, uid):
        card = self.registry.resolve(uid)
        if card is None or card.kind != "book":
            return "unregistered"
        access = self._access_for(card.object_id)
        if access is None:
            return "denied"
        if self.access and self.access.binding == access.binding:
            return "already_open"
        self.close_book()
        reader = self.reader_factory(access.binding)
        try:
            b = access.binding
            if (reader.child_id, reader.book_id, reader.edition_id, reader.pack_revision) != (
                    b.child_id, b.book_id, b.edition_id, b.pack_revision):
                raise ValueError("reader binding mismatch")
            self.modes = ReadingModes(reader, cancel_capture=self.cancel_capture)
            self.access = access
        except BaseException:
            reader.close()
            raise
        return "choice_required" if reader.awaiting_choice else "opened"

    def _current(self):
        if self.modes is None or self.access is None:
            raise RuntimeError("no active book")
        access = self._access_for(self.access.binding.book_id)
        if access is None or access.binding != self.access.binding:
            self.close_book()
            raise PermissionError("book access revoked")
        return self.modes

    def choose(self, choice):
        return self._current().choose(choice)

    def step(self):
        return self._current().step()

    def set_mode(self, mode):
        return self._current().set_mode(mode)

    def ask(self, recognizer, microphone, *, event_id, play_answer, dynamic_client=None, **capture_options):
        modes = self._current()

        def check_session():
            if self._current() is not modes:
                raise RuntimeError("reading session changed")

        class GuardedRecognizer:
            def start(self):
                check_session()
                return recognizer.start()

            def feed(self, pcm):
                check_session()
                return recognizer.feed(pcm)

            def finish(self):
                check_session()
                text = recognizer.finish()
                check_session()
                return text

            def cancel(self):
                return recognizer.cancel()

        def guarded_play(flow):
            check_session()
            return play_answer(flow)

        if not callable(play_answer):
            raise TypeError("synchronous answer player required")
        result = handle_spoken_question(modes, GuardedRecognizer(), microphone, event_id=event_id,
            pending_store=self.pending_store, upload_binding=self.access.binding,
            knowledge_entries=self.access.knowledge_entries, play_answer=guarded_play,
            dynamic_client=dynamic_client, **capture_options)
        self._current()
        return result

    def close_book(self):
        modes = self.modes
        if modes is None:
            return
        self.modes = self.access = None
        try:
            self.cancel_capture()
            if not modes.awaiting_choice and not modes.is_exited:
                modes.finish()
        finally:
            modes.close()

    def close(self):
        try:
            self.close_book()
        finally:
            self.child_id = None
