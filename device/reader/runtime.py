"""Serialized device orchestration for registered NFC books and spoken turns."""

from dataclasses import dataclass

from .dialogue.question_flow import UploadBinding
from .dialogue.pending_questions import GrantBoundPendingStore
from .dialogue.prepared_voice import make_hybrid_answer_player
from .dialogue.spoken_question import handle_spoken_question
from .planner.source import ReadingSourceKind
from .session.reading_modes import ReadingModes
from .session.reading_game import GameContext


@dataclass(frozen=True)
class BookAccess:
    binding: UploadBinding
    knowledge_entries: tuple
    grant_id: str | None = None
    segment_ids: tuple = ()
    narration_mode: str | None = None
    narration_bases: tuple = ()
    teacher_grant_id: str | None = None


class ReaderRuntime:
    """Run on the reading thread; authorization callbacks read current trusted state.

    resolve_access(child_id, book_id) returns BookAccess or None. reader_factory
    opens the verified installed revision for the supplied binding. Audio capture,
    output and network clients remain explicitly supplied by the device host.
    """

    def __init__(self, registry, *, authorize_child, resolve_access, reader_factory,
                 pending_store, cancel_capture=lambda: None, game=None,
                 answer_player_factory=make_hybrid_answer_player, knowledge_cache=None,
                 knowledge_delivery_id=None, source_access=None):
        if not all(callable(f) for f in (authorize_child, resolve_access, reader_factory,
                                        cancel_capture, answer_player_factory)):
            raise TypeError("device callbacks required")
        self.registry = registry
        self.authorize_child = authorize_child
        self.resolve_access = resolve_access
        self.reader_factory = reader_factory
        self.pending_store = pending_store
        self.cancel_capture = cancel_capture
        self.game = game
        self.answer_player_factory = answer_player_factory
        self.knowledge_cache = knowledge_cache
        self.knowledge_delivery_id = knowledge_delivery_id
        self.source_access = source_access
        self._source_menu = ()
        self._source_index = 0
        self._source_book = self._selected_grant = None
        self._tag_scan = None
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
        if self.source_access is not None and self._selected_grant is not None:
            access = self.source_access.access_for_grant(self.child_id, book_id, self._selected_grant)
        else:
            access = self.resolve_access(self.child_id, book_id)
        if (not isinstance(access, BookAccess) or not isinstance(access.binding, UploadBinding)
                or access.binding.child_id != self.child_id or access.binding.book_id != book_id):
            return None
        return access

    def scan(self, uid):
        if self.game is not None and self.game.recognizes(uid):
            context = self.game_context() if self.modes is not None else None
            return self.game.scan(uid, context)
        card = self.registry.resolve(uid)
        if card is None:
            return "unregistered"
        if card.kind == "child":
            try:
                changed = self.select_child(card.object_id)
            except PermissionError:
                return "denied"
            return "child_selected" if changed else "already_child"
        if card.kind != "book":
            return "unregistered"
        pack_id = getattr(card, "pack_id", None)
        edition_id = getattr(card, "edition_id", None)
        if self.source_access is not None:
            result = self._scan_sources(card.object_id, pack_id, edition_id)
            if pack_id and result in ("opened", "already_open", "choice_required", "source_choice_required"):
                self._tag_scan = (uid, card)
            return result
        access = self._access_for(card.object_id)
        if (access is None or (pack_id and access.binding.pack_id != pack_id)
                or (edition_id and access.binding.edition_id != edition_id)):
            return "denied"
        result = self._open_access(access)
        if pack_id:
            self._tag_scan = (uid, card)
        return result

    def _scan_sources(self, book_id, pack_id=None, edition_id=None):
        if self.child_id is None or self.authorize_child(self.child_id) is not True:
            return "denied"
        if (self._source_book == book_id and self._source_menu
                and all(not pack_id or binding.pack_id == pack_id for _, binding in self._source_menu)):
            return "source_choice_required"
        grants = self.source_access.source_grants(self.child_id, book_id)
        offered = []
        for grant in grants:
            access = self.source_access.access_for_grant(self.child_id, book_id, grant.grant_id)
            if access is None or access.binding.child_id != self.child_id or access.binding.book_id != book_id:
                return "denied"
            direct = (not pack_id or access.binding.pack_id == pack_id) and (not edition_id or access.binding.edition_id == edition_id)
            related = (access.narration_mode is not None and any(pack_id == base_pack and
                       (not edition_id or edition_id == base_edition) for base_pack, base_edition in access.narration_bases))
            if not direct and not related:
                continue
            offered.append((grant, access.binding))
        if not offered:
            return "denied"
        order = {ReadingSourceKind.FREE: 0, ReadingSourceKind.FAMILY_DELIVERY: 1,
                 ReadingSourceKind.CLASS_ASSIGNMENT: 2}
        offered.sort(key=lambda item: (order[item[0].candidate.kind], item[0].grant_id))
        if len(offered) == 1:
            grant, binding = offered[0]
            access = self.source_access.access_for_grant(self.child_id, book_id, grant.grant_id)
            if access is None or access.binding != binding:
                return "denied"
            return self._open_access(access, grant.grant_id)
        self.close_book()
        self._source_menu, self._source_book, self._source_index = tuple(offered), book_id, 0
        return "source_choice_required"

    @property
    def source_label(self):
        if not self._source_menu:
            return None
        kind = self._source_menu[self._source_index][0].candidate.kind
        name = {ReadingSourceKind.FREE: "自由阅读", ReadingSourceKind.FAMILY_DELIVERY: "家庭计划",
                ReadingSourceKind.CLASS_ASSIGNMENT: "班级任务"}[kind]
        grant = self._source_menu[self._source_index][0]
        access = self.source_access.access_for_grant(self.child_id, self._source_book, grant.grant_id)
        if access and getattr(access, "narration_mode", None):
            name = {"basic": "基础听法", "detail": "细节拓展", "thinking": "思考提问"}[access.narration_mode]
        return f"{name}，第 {self._source_index + 1} 项，共 {len(self._source_menu)} 项"

    def source_move(self, direction):
        if not self._source_menu or direction not in (-1, 1):
            raise ValueError("no source selection or invalid direction")
        self._source_index = (self._source_index + direction) % len(self._source_menu)
        return self.source_label

    def source_confirm(self):
        if not self._source_menu or self.child_id is None:
            raise ValueError("no source selection")
        grant, binding = self._source_menu[self._source_index]
        tag_scan = self._tag_scan
        if tag_scan and self.registry.resolve(tag_scan[0]) != tag_scan[1]:
            self.close_book()
            return "denied"
        access = self.source_access.access_for_grant(self.child_id, self._source_book, grant.grant_id)
        if (self.authorize_child(self.child_id) is not True or access is None
                or access.binding != binding or access.grant_id != grant.grant_id):
            self.close_book()
            return "denied"
        result = self._open_access(access, grant.grant_id)
        self._tag_scan = tag_scan
        return result

    def source_cancel(self):
        self._source_menu, self._source_book, self._source_index = (), None, 0

    def _open_access(self, access, grant_id=None):
        if self.access and self.access.binding == access.binding and self.access.grant_id == access.grant_id:
            return "already_open"
        self.close_book()
        reader = self.reader_factory(access.binding)
        try:
            b = access.binding
            if grant_id is not None:
                current = self.source_access.access_for_grant(b.child_id, b.book_id, grant_id)
                if (self.authorize_child(b.child_id) is not True or current is None
                        or current.binding != b):
                    reader.close()
                    return "denied"
            if (reader.child_id, reader.book_id, reader.edition_id, reader.pack_revision) != (
                    b.child_id, b.book_id, b.edition_id, b.pack_revision):
                raise ValueError("reader binding mismatch")
            self.modes = ReadingModes(reader, cancel_capture=self.cancel_capture)
            self.access = access
            self._selected_grant = grant_id
        except BaseException:
            reader.close()
            raise
        return "choice_required" if reader.awaiting_choice else "opened"

    def game_context(self):
        modes = self._current()
        return GameContext(modes.child_id, modes.session_id, modes.book_id,
                           modes.edition_id, modes.current_segment_id)

    def begin_game(self, question, *, book_id, edition_id):
        if self.game is None:
            raise RuntimeError("game not configured")
        self.game.begin(question, self.game_context(), book_id=book_id, edition_id=edition_id)

    def _current(self):
        if self.modes is None or self.access is None:
            raise RuntimeError("no active book")
        if self._tag_scan and self.registry.resolve(self._tag_scan[0]) != self._tag_scan[1]:
            self.close_book()
            raise PermissionError("book tag changed")
        access = self._access_for(self.access.binding.book_id)
        if access is None or access.binding != self.access.binding or access.grant_id != self.access.grant_id:
            if self.knowledge_cache is not None:
                self.knowledge_cache.invalidate(self.access.binding, delivery_id=self.knowledge_delivery_id)
            self.close_book()
            raise PermissionError("book access revoked")
        self.access = access
        return self.modes

    def choose(self, choice):
        return self._current().choose(choice)

    def step(self):
        modes = self._current()
        previous = modes.current_segment_id
        count = modes.step()
        if self.game is not None and previous != modes.current_segment_id:
            self.game.cancel()
        return count

    def set_mode(self, mode):
        return self._current().set_mode(mode)

    def pause(self):
        return self._current().pause()

    def resume(self):
        return self._current().resume()

    def refresh_knowledge(self):
        modes = self._current()
        if self.knowledge_cache is None:
            raise RuntimeError("knowledge cache not configured")
        return self.knowledge_cache.refresh(self.access.binding, modes.installed_pack.manifest,
                                            delivery_id=self.knowledge_delivery_id)

    def ask(self, recognizer, microphone, *, event_id, play_answer=None, dynamic_client=None, **capture_options):
        modes = self._current()
        access = self.access
        if play_answer is None:
            play_answer = self.answer_player_factory(modes)

        def check_session():
            if self._current() is not modes or self.access != access:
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
        pending = (GrantBoundPendingStore(self.pending_store, access.grant_id, access.teacher_grant_id)
                   if access.grant_id is not None else self.pending_store)
        result = handle_spoken_question(modes, GuardedRecognizer(), microphone, event_id=event_id,
            pending_store=pending, upload_binding=self.access.binding,
            knowledge_entries=(self.knowledge_cache.get(self.access.binding, authorized=True,
                delivery_id=self.knowledge_delivery_id) if self.knowledge_cache is not None
                else self.access.knowledge_entries), play_answer=guarded_play,
            dynamic_client=dynamic_client, **capture_options)
        self._current()
        return result

    def close_book(self):
        self.source_cancel()
        self._tag_scan = None
        self._selected_grant = None
        if self.game is not None:
            self.game.cancel()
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
