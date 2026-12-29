"""Run the companion reader on Linux using an authenticated local replica."""

import argparse
from contextlib import ExitStack
from dataclasses import dataclass
import json
import os
from pathlib import Path
import queue
import signal
import sqlite3
import sys
import threading
import time

from .adapters.alsa_output import AlsaPcmOutput
from .adapters.alsa_stream import AlsaStreamingInput
from .adapters.pn532 import Reader as Pn532Reader
from .audio_pipeline import EchoAudioPipeline
from .dialogue.dynamic_client import DynamicAnswerClient
from .dialogue.evidence import EvidenceIndex
from .dialogue.pending_questions import PendingQuestionStore
from .dialogue.question_sync import QuestionSyncClient
from .dialogue.prepared_voice import DEFAULT_PREPARED_VOICE_ID, make_hybrid_answer_player
from .host import make_alsa_reader_factory, play_source_prompt, play_practice_clip
from .library.installer import PackInstaller
from .library.installer import PackInstallError
from .library.pack_client import PackManifestClient, PackClientError
from .library.asset_download import AssetDownloader
from .library.download_install import DownloadInstallError
from .library.free_prepare import FreePackPreparer
from .library.delivery_ack import DeliveryAckClient
from .library.assignment_ack import AssignmentAckClient
from .loop import ReaderLoop
from .pairing import load_credential
from .runtime import ReaderRuntime
from .planner.edition_access import EditionAccess, EditionScope
from .session.card_registry import CardRegistry
from .session.rest_advisory import RestAdvisory
from .speech.monitor import SpeechMonitor, validate_monitor_options
from .speech.sherpa_tts import SherpaTts
from .speech.zipformer_stream import ZipformerStream
from .sync.reader_access import ReplicaReaderAccess
from .sync.change_pull import ChangePullClient
from .sync.https_client import ReadingHttpsClient, ReadingSyncError
from .sync.authorized_journal import AuthorizedJournalView
from .sync.authorized_questions import sync_authorized_questions
from .sync.host_worker import HostSyncWorker
from .sync.journaled_reader import JournaledReader
from .sync.reading_journal import ReadingJournal
from .sync.replica import SyncReplica
from .sync.book_tags import SyncedBookTags
from .sync.reminders import ReminderInbox
from .sync.idle_reminders import IdleReminders
from .sync.history_encouragement import EncouragementClient, IdleEncouragements
from .sync.daily_limits import DailyLimitCache, refresh_daily_limits
from .sync.unread_observations import UnreadObservationClient, report_unread_observations
from .sync.practice_replies import PracticeReplyClient, IdlePracticeReplies
from .sync.practice_capture import (PracticeCaptureClient, PracticeOutbox,
                                    capture_authorized_clip, transcript_summary)
from .sync.family_voice import FamilyVoiceClient, FamilyVoiceSession, record_clip
from .speech.follow_capture import FollowCapture
from .speech.endpoint import EndpointConfig, SpeechEndpoint
from .speech.reading_alignment import normalize


def device_token():
    """Use a private pairing credential file when configured, or the existing environment token."""
    path = os.environ.get("BESIDE_DEVICE_CREDENTIAL_FILE")
    return load_credential(path)["device_token"] if path else os.environ.get("BESIDE_DEVICE_TOKEN", "")


@dataclass(frozen=True)
class Settings:
    library_root: Path
    state_dir: Path
    replica_path: Path
    model_root: Path
    scope: str
    registry: CardRegistry
    child_id: str | None
    audio_input: str
    audio_output: str
    i2c_device: str
    i2c_address: int
    voice_id: str
    api_url: str | None
    echo: dict | None
    tts: dict | None
    sync_interval_seconds: int | None = None
    speech_monitor: dict | None = None
    remote_voice: bool = False
    sync_book_tags: bool = False

    @classmethod
    def load(cls, path):
        path = Path(path).resolve()
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("configuration must be an object")

        def string(key, default=None):
            value = data.get(key, default)
            if not isinstance(value, str) or not value.strip() or "\0" in value:
                raise ValueError(f"invalid configuration field: {key}")
            return value

        def location(key):
            return (path.parent / string(key)).resolve()

        registry = CardRegistry()
        cards = data.get("cards")
        if not isinstance(cards, list):
            raise ValueError("cards must be a list")
        for card in cards:
            if not isinstance(card, dict) or set(card) != {"uid", "kind", "object_id"}:
                raise ValueError("invalid card configuration")
            registry.register(bytes.fromhex(card["uid"]), card["kind"], card["object_id"])
        child = string("child_id") if data.get("child_id") is not None else None
        url = string("api_url") if data.get("api_url") is not None else None
        echo = data.get("echo")
        if echo is not None:
            if not isinstance(echo, dict) or set(echo) != {"capture_offset", "output_offset"}:
                raise ValueError("echo requires measured capture and output offsets")
            for value in echo.values():
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not -2 <= value <= 2:
                    raise ValueError("invalid echo offset")
        address = data.get("i2c_address", 0x24)
        if type(address) is not int or not 0x03 <= address <= 0x77:
            raise ValueError("invalid I2C address")
        voice_id = string("voice_id", DEFAULT_PREPARED_VOICE_ID)
        remote_voice = data.get("remote_voice", False)
        if type(remote_voice) is not bool or (remote_voice and not url):
            raise ValueError("remote voice requires an API URL")
        tts = data.get("tts")
        interval = data.get("sync_interval_seconds")
        sync_book_tags = data.get("sync_book_tags", False)
        if (type(sync_book_tags) is not bool or (sync_book_tags and
                (not url or any(card["kind"] == "book" for card in cards)))):
            raise ValueError("synchronized book tags require an API and no local book mappings")
        if interval is not None and (type(interval) is not int or not 30 <= interval <= 300 or not url):
            raise ValueError("sync interval requires an API URL and must be 30–300 seconds")
        if tts is not None:
            if (not isinstance(tts, dict) or set(tts) != {"python", "model_dir", "speaker", "voice_id"}
                    or tts["voice_id"] != voice_id or type(tts["speaker"]) is not int
                    or not 0 <= tts["speaker"] < 174
                    or not all(isinstance(tts[k], str) and tts[k].strip() for k in ("python", "model_dir"))):
                raise ValueError("invalid or mismatched TTS configuration")
            tts = {**tts, "python": (path.parent / tts["python"]).resolve(),
                   "model_dir": (path.parent / tts["model_dir"]).resolve()}
        credential_path = os.environ.get("BESIDE_DEVICE_CREDENTIAL_FILE")
        scope = load_credential(credential_path)["binding_id"] if credential_path else string("scope")
        return cls(location("library_root"), location("state_dir"), location("replica_path"), location("model_root"),
                   scope, registry, child, string("audio_input", "plughw:CARD=Device,DEV=0"),
                   string("audio_output", "plughw:CARD=Device,DEV=0"), string("i2c_device", "/dev/i2c-3"),
                   address, voice_id, url, echo, tts, interval, validate_monitor_options(data.get("speech_monitor")),
                   remote_voice, sync_book_tags)


class RetryingNfc:
    """Keep reading during an I2C outage and retry the PN532 with backoff."""

    def __init__(self, reader, *, clock=time.monotonic, on_status=lambda *_: None):
        self.reader, self.clock, self.on_status = reader, clock, on_status
        self.next_try, self.backoff, self.offline = 0.0, .5, False

    def poll(self):
        now = self.clock()
        if now < self.next_try:
            return None
        try:
            uid = self.reader.poll()
        except OSError:
            self.reader.close()
            if not self.offline:
                self.on_status("nfc", "offline")
            self.offline = True
            self.next_try = now + self.backoff
            self.backoff = min(5, self.backoff * 2)
            return None
        if self.offline:
            self.on_status("nfc", "recovered")
        self.offline, self.backoff, self.next_try = False, .5, 0.0
        return uid

    def close(self):
        self.reader.close()


def check_local(settings, access):
    """Validate installed authorized packs without opening audio or NFC devices."""
    grants = access.grants()
    if not grants:
        raise ValueError("no current reading grants")
    if settings.child_id and not access.authorize_child(settings.child_id):
        raise PermissionError("configured child is not authorized")
    installer = PackInstaller(settings.library_root)
    for grant in grants:
        b = grant.binding
        pack = installer.get_installed(b.book_id, b.edition_id, b.pack_revision, verify=True)
        if pack is None or pack.manifest.get("narrationId") != settings.voice_id:
            raise ValueError("authorized pack missing, invalid or using another voice")
        EvidenceIndex(pack.manifest["segments"], grant.knowledge_entries,
                      default_book_id=b.book_id, default_edition_id=b.edition_id)
    models = [settings.model_root / "model" / f"{name}-epoch-99-avg-1.rknn"
              for name in ("encoder", "decoder", "joiner")]
    if not all(p.is_file() for p in (*models, settings.model_root / "model/vocab.txt",
                                     settings.model_root / "rknn_zipformer_stream")):
        raise ValueError("Zipformer model files are missing")
    if settings.tts and (not settings.tts["python"].is_file() or not all(
            (settings.tts["model_dir"] / name).is_file() for name in
            ("model.onnx", "lexicon.txt", "tokens.txt", "phone.fst", "date.fst", "number.fst"))):
        raise ValueError("TTS model files are missing")
    return len(grants)


def sync_authorizations(settings, token_provider):
    """Pull one authenticated snapshot without opening hardware."""
    if not settings.api_url:
        raise ValueError("api_url is required for synchronization")
    client = (ChangePullClient(settings.api_url, token_provider, book_tags=True) if settings.sync_book_tags
              else ChangePullClient(settings.api_url, token_provider))
    settings.replica_path.parent.mkdir(parents=True, exist_ok=True)
    replica = SyncReplica(settings.replica_path, scope=settings.scope)
    try:
        cursor = client.pull_once(replica)
        client.acknowledge(cursor)
    finally:
        replica.close()


def upload_reading_batch(settings, token_provider):
    """Refresh rights before exposing any pending reading events."""
    sync_authorizations(settings, token_provider)
    journal_path = settings.state_dir / "reading-journal.sqlite3"
    pending_path = settings.state_dir / "pending.sqlite3"
    with ExitStack() as stack:
        replica = SyncReplica(settings.replica_path, scope=settings.scope)
        stack.callback(replica.close)
        access = ReplicaReaderAccess(replica)
        acknowledged = preserved = 0
        # Completion can close the assignment's upload grant. Send questions
        # before the reading events that can complete that assignment.
        if pending_path.exists():
            pending = PendingQuestionStore(pending_path)
            stack.callback(pending.close)
            count, remaining = sync_authorized_questions(pending, access, QuestionSyncClient(settings.api_url, token_provider))
            acknowledged += count
            preserved += remaining
        if journal_path.exists():
            journal = ReadingJournal(journal_path)
            stack.callback(journal.close)
            result = ReadingHttpsClient(settings.api_url, token_provider).sync_once(AuthorizedJournalView(journal, access))
            acknowledged += len(result.acknowledged)
            preserved += len(result.preserved)
        practice_path = settings.state_dir / "practice-outbox.sqlite3"
        if practice_path.exists():
            outbox = PracticeOutbox(practice_path, settings.scope)
            stack.callback(outbox.close)
            acknowledged += outbox.flush(access, PracticeCaptureClient(settings.api_url, token_provider))
            preserved += outbox.pending()
        try:
            refresh_daily_limits(settings.state_dir / "daily-limits.sqlite3", settings.scope,
                                 journal_path, access, settings.api_url, token_provider)
        except (OSError, ValueError, sqlite3.Error, ReadingSyncError):
            # Keep the last policy until expiry and retry on the next sync.
            preserved += 1
        try:
            report_unread_observations(journal_path, access, UnreadObservationClient(settings.api_url, token_provider))
        except (OSError, ValueError, sqlite3.Error, ReadingSyncError):
            preserved += 1
        return acknowledged, preserved


def prepare_authorized_packs(settings, token_provider):
    """Refresh grants, install verified packs and acknowledge family deliveries."""
    sync_authorizations(settings, token_provider)
    settings.state_dir.mkdir(parents=True, exist_ok=True)
    with ExitStack() as stack:
        replica = SyncReplica(settings.replica_path, scope=settings.scope)
        stack.callback(replica.close)
        grants = ReplicaReaderAccess(replica).grants()
        preparer = FreePackPreparer(PackManifestClient(settings.api_url, token_provider),
            AssetDownloader(settings.api_url, token_provider), PackInstaller(settings.library_root),
            settings.state_dir / "asset-cache", voice_id=settings.voice_id, temp_dir=settings.state_dir)
        ack = DeliveryAckClient(settings.api_url, token_provider)
        assignment_ack = AssignmentAckClient(settings.api_url, token_provider)
        for grant in grants:
            preparer.prepare(grant.binding)
            binding = grant.binding
            if binding.family_delivery_id is not None:
                ack.acknowledge_delivery(binding.family_delivery_id, binding.profile_id, binding.pack_id)
            elif binding.assignment_id is not None:
                assignment_ack.acknowledge_delivery(binding.assignment_id, binding.profile_id, binding.pack_id)
        return len(grants)


def run_session(runtime, nfc, recognizer, monitor_factory, stop, *, child_id=None,
                dynamic_client=None, follow_microphone=None, commands=None, speak_source=None,
                idle_reminders=None, idle_encouragements=None, idle_practice_replies=None,
                practice_outbox=None, practice_clip=None,
                family_voice=None, voice_confirm=None, voice_capture=None,
                daily_check=None,
                on_status=lambda *_: None):
    """Own the reader loop. Only status codes, never questions or UIDs, leave it."""
    def announce_source(label, *, initial=False):
        on_status("source", label)
        if speak_source is not None:
            speak_source(("请选择阅读来源。" if initial else "") + label)

    def event(item):
        kind, value = item
        if kind == "scan":
            if value == "choice_required":
                runtime.choose("continue")
            if value == "source_choice_required":
                announce_source(runtime.source_label, initial=True)
            on_status("scan", value if isinstance(value, str) else "handled")
        elif kind == "question":
            flow = value.flow
            status = ("answer_audio_unavailable" if value.playback_status == "unavailable" else
                      "answer_audio_interrupted" if value.playback_status == "interrupted" else
                      flow.status.value if flow is not None else "no_speech")
            on_status("question", status)
        elif kind == "follow":
            on_status("follow", value)
        elif kind == "practice" and practice_outbox is not None and runtime.access and runtime.modes:
            prompt, transcript, audio_ms = value
            if runtime.access.binding.assignment_id:
                try:
                    metrics = transcript_summary(prompt.text, transcript, audio_ms)
                    practice_outbox.add(runtime.access, runtime.modes.session_id, prompt.segment_id, metrics)
                except (ValueError, OSError, sqlite3.Error):
                    on_status("practice", "summary_unavailable")

    loop = ReaderLoop(runtime, nfc, recognizer, monitor_factory, dynamic_client=dynamic_client,
                      ask_options={"cancel": stop}, follow_microphone=follow_microphone, on_event=event)
    offered_modes = None
    try:
        if child_id is not None:
            runtime.select_child(child_id)
        while not stop.is_set():
            if commands is not None:
                while True:
                    try:
                        command = commands.get_nowait()
                    except queue.Empty:
                        break
                    if command == "stop":
                        stop.set()
                        break
                    if isinstance(command, str) and command.startswith("practice_clip:"):
                        if runtime.modes is not None or runtime.source_label is not None or practice_clip is None:
                            on_status("practice", "capture_unavailable")
                        else:
                            try:
                                ok = practice_clip(command.split(":", 1)[1], runtime.child_id, stop)
                            except Exception:
                                ok = False
                            on_status("practice", "clip_uploaded" if ok else "capture_unavailable")
                        continue
                    if command in ("source_next", "source_previous", "source_confirm", "source_cancel"):
                        if runtime.source_label is None:
                            on_status("source", "no_selection")
                        elif command in ("source_next", "source_previous"):
                            announce_source(runtime.source_move(1 if command == "source_next" else -1))
                        elif command == "source_cancel":
                            runtime.source_cancel()
                            on_status("source", "cancelled")
                        else:
                            try:
                                result = runtime.source_confirm()
                            except PermissionError:
                                runtime.close_book()
                                result = "denied"
                            if result == "choice_required":
                                runtime.choose("continue")
                            on_status("source", result)
                    elif runtime.modes is None:
                        on_status("control", "no_book")
                    elif command in ("listen", "follow"):
                        try:
                            runtime.set_mode(command)
                        except ValueError:
                            on_status("control", "mode_unavailable")
                        else:
                            on_status("control", command)
                    elif command in ("pause", "resume"):
                        getattr(runtime, command)()
                        on_status("control", command)
                    else:
                        on_status("control", "unknown")
            if stop.is_set():
                break
            try:
                count = loop.tick()
            except PermissionError:
                if runtime.modes is not None:
                    raise
                on_status("access", "revoked")
                continue
            modes = runtime.modes
            if daily_check is not None:
                daily_check(loop)
            if family_voice is not None:
                if modes is not None and modes.finished and modes is not offered_modes and runtime.access:
                    offered_modes = modes
                    loop._stop_monitor()
                    loop._stop_follow()
                    modes.reader.finish()
                    try:
                        family_voice.offer(runtime.child_id, modes.session_id, runtime.access.binding.profile_id,
                                           voice_confirm, voice_capture)
                    except Exception:
                        on_status("family_voice", "invitation_unavailable")
                try:
                    if family_voice.tick():
                        on_status("family_voice", "delivered")
                except Exception:
                    on_status("family_voice", "delivery_pending")
            if idle_reminders is not None and runtime.modes is None and runtime.source_label is None:
                if idle_reminders.tick(runtime.child_id, idle=True):
                    on_status("reminder", "processed")
            if idle_encouragements is not None and runtime.modes is None and runtime.source_label is None:
                if idle_encouragements.tick(runtime.child_id, idle=True):
                    on_status("encouragement", "processed")
            if idle_practice_replies is not None and runtime.modes is None and runtime.source_label is None:
                if idle_practice_replies.tick(runtime.child_id, idle=True):
                    on_status("practice_reply", "processed")
            if not count:
                stop.wait(.01)
    finally:
        if family_voice is not None:
            family_voice.clear()
        loop.close()


def run(settings, replica, stop, *, commands=None, on_status=lambda *_: None):
    access = ReplicaReaderAccess(replica)
    check_local(settings, access)
    settings.state_dir.mkdir(parents=True, exist_ok=True)
    pipeline = (EchoAudioPipeline(capture_device=settings.audio_input,
                                  monitor_options=settings.speech_monitor, **settings.echo)
                if settings.echo is not None else None)
    output_factory = pipeline.output_factory if pipeline else AlsaPcmOutput
    monitor_factory = (pipeline.monitor_factory if pipeline else
                       lambda: SpeechMonitor(AlsaStreamingInput(settings.audio_input),
                                             **(settings.speech_monitor or {})))
    reader_factory = make_alsa_reader_factory(library_root=settings.library_root,
        sqlite_path=settings.state_dir / "progress.sqlite3", device=settings.audio_output,
        output_factory=output_factory)

    def open_reader(binding):
        matches = [access.access_for_grant(binding.child_id, binding.book_id, source.grant_id)
                   for source in access.source_grants(binding.child_id, binding.book_id)]
        matches = [grant for grant in matches if grant is not None and grant.binding == binding]
        if len(matches) != 1:
            raise PermissionError("reading grant changed")
        grant = matches[0]
        reader = (reader_factory(binding, selected_segment_ids=grant.segment_ids)
                  if grant.segment_ids else reader_factory(binding))
        if reader.manifest.get("narrationId") != settings.voice_id:
            reader.close()
            raise ValueError("narration voice mismatch")
        try:
            journaled = JournaledReader(reader, journal, binding, grant.grant_id)
            if grant.narration_mode:
                scope = EditionScope(binding.child_id, binding.book_id, binding.edition_id,
                                     binding.pack_revision, grant.narration_mode)
                return EditionAccess(replica).open_reader(scope, lambda **_: journaled)
            return journaled
        except BaseException:
            reader.close()
            raise

    tts = None

    def answer_player(reader):
        player = make_hybrid_answer_player(reader, voice_id=settings.voice_id,
            tts=tts, tts_voice_id=settings.voice_id if tts is not None else None,
            remote_voice=dynamic.voice_synthesizer if dynamic is not None else None,
            device=settings.audio_output, output_factory=output_factory)
        return player

    dynamic = None
    if settings.api_url:
        if device_token():
            dynamic = DynamicAnswerClient(settings.api_url, device_token, voice_id=settings.voice_id if settings.remote_voice else None)

    with ExitStack() as stack:
        journal = ReadingJournal(settings.state_dir / "reading-journal.sqlite3")
        stack.callback(journal.close)
        pending = PendingQuestionStore(settings.state_dir / "pending.sqlite3")
        stack.callback(pending.close)
        if settings.tts:
            tts = stack.enter_context(SherpaTts(settings.tts["python"], settings.tts["model_dir"],
                                               speaker=settings.tts["speaker"]))
        recognizer = stack.enter_context(ZipformerStream(settings.model_root))
        registry = SyncedBookTags(settings.registry, replica) if settings.sync_book_tags else settings.registry
        runtime = ReaderRuntime(registry, authorize_child=access.authorize_child,
            resolve_access=access.resolve_access, reader_factory=open_reader, pending_store=pending,
            answer_player_factory=answer_player, source_access=access)
        nfc = RetryingNfc(Pn532Reader(device=settings.i2c_device, addr=settings.i2c_address), on_status=on_status)
        reminders = None
        encouragements = None
        practice_replies = None
        practice_outbox = None
        practice_clip = None
        family_voice = voice_confirm = voice_capture = None
        daily_check = None
        receipt_path = settings.state_dir / "reminder-receipts.sqlite3"
        if settings.sync_interval_seconds is not None and tts is not None:
            daily_cache = DailyLimitCache(settings.state_dir / "daily-limits.sqlite3", settings.scope,
                                          settings.state_dir / "reading-journal.sqlite3")
            stack.callback(daily_cache.close)
            rest = RestAdvisory(settings.state_dir / "rest-advisories.sqlite3")
            stack.callback(rest.close)
            next_daily_check = 0.0

            def daily_check(loop):
                nonlocal next_daily_check
                modes, grant = runtime.modes, runtime.access
                now = time.monotonic()
                if (now < next_daily_check or not modes or not grant or not modes.is_playing
                        or modes.is_paused or modes.finished or modes.awaiting_choice or modes.prompt is not None):
                    return
                next_daily_check = now + 5
                try:
                    if not any(g.grant_id == grant.grant_id and g.binding == grant.binding for g in access.grants()):
                        return
                    estimate = daily_cache.estimate(grant.binding.profile_id, modes.session_id, modes.facts["effective_ms"])
                    if estimate is None:
                        return

                    def play(_):
                        loop._stop_monitor()
                        loop._stop_follow()
                        if not modes.pause():
                            return False
                        try:
                            play_source_prompt(tts, "已经达到今天设定的阅读时间了，休息一下眼睛吧。",
                                               device=settings.audio_output, output_factory=output_factory)
                        finally:
                            modes.resume()
                        return True

                    day, used, limit = estimate
                    outcome = rest.check(runtime.child_id, day, used, limit,
                                         resolve_authorized_audio=lambda _: "daily-rest-v1", play=play)
                    if outcome in ("played", "interrupted"):
                        on_status("rest", outcome)
                except (OSError, ValueError, sqlite3.Error):
                    on_status("rest", "unavailable")

            inbox = ReminderInbox(receipt_path, replica)
            stack.callback(inbox.close)

            def play_reminder(audio_id):
                if audio_id != "task-unread":
                    return False
                play_source_prompt(tts, "有一项阅读任务还没有开始。", device=settings.audio_output,
                                   output_factory=output_factory)
                return True

            reminders = IdleReminders(inbox, access,
                lambda: bool(AuthorizedJournalView(journal, access).pending(1)), play_reminder)
            encouragements = IdleEncouragements(settings.state_dir / "encouragement-receipts.sqlite3",
                settings.scope, access, EncouragementClient(settings.api_url, device_token),
                lambda text: play_source_prompt(tts, text, device=settings.audio_output, output_factory=output_factory))
            stack.callback(encouragements.close)

        if settings.sync_interval_seconds is not None:
            practice_outbox = PracticeOutbox(settings.state_dir / "practice-outbox.sqlite3", settings.scope)
            stack.callback(practice_outbox.close)
            if tts is not None:
                def practice_clip(cid, child, cancel):
                    return capture_authorized_clip(PracticeCaptureClient(settings.api_url, device_token),
                        access.grants(), child, cid, AlsaStreamingInput(settings.audio_input),
                        lambda text: play_source_prompt(tts, text, device=settings.audio_output,
                                                        output_factory=output_factory), cancel)
                microphone = AlsaStreamingInput(settings.audio_input)

                def voice_identity():
                    modes, current = runtime.modes, runtime.access
                    if modes is None or not modes.finished or current is None:
                        return None
                    if not any(g.grant_id == current.grant_id and g.binding == current.binding for g in access.grants()):
                        return None
                    return runtime.child_id, modes.session_id

                family_voice = FamilyVoiceSession(FamilyVoiceClient(settings.api_url, device_token), voice_identity)

                def voice_confirm(purpose):
                    label = "阅读感受" if purpose == "family_voice" else "一个问题"
                    play_source_prompt(tts, "愿意把" + label + "录给获准的家人听吗？请说愿意或跳过。",
                                       device=settings.audio_output, output_factory=output_factory)
                    capture = FollowCapture(recognizer, microphone, endpoint_factory=lambda:
                        SpeechEndpoint(EndpointConfig(max_speech_ms=3000))).start()
                    try:
                        while not capture.done.is_set() and not stop.wait(.05):
                            pass
                        if stop.is_set() or capture.error or not capture.text:
                            return False
                        return normalize(capture.text) in ("愿意", "我愿意", "可以", "好")
                    finally:
                        capture.close()

                def voice_capture():
                    play_source_prompt(tts, "开始录音。", device=settings.audio_output, output_factory=output_factory)
                    return record_clip(microphone, stop)
            practice_replies = IdlePracticeReplies(settings.state_dir / "practice-reply-receipts.sqlite3",
                settings.scope, access, PracticeReplyClient(settings.api_url, device_token),
                lambda pcm: play_practice_clip(pcm, device=settings.audio_output, output_factory=output_factory))
            stack.callback(practice_replies.close)
            sync_stop = threading.Event()

            def sync_once():
                if reminders is not None:
                    reminders.begin_sync()
                result = upload_reading_batch(settings, device_token)
                if receipt_path.exists():
                    receipt_inbox = ReminderInbox(receipt_path, replica)
                    try:
                        client = ChangePullClient(settings.api_url, device_token)

                        def acknowledge(id_, outcome):
                            try:
                                return client.acknowledge_reminder(id_, outcome)
                            except Exception:
                                return False

                        receipt_inbox.flush(acknowledge)
                    finally:
                        receipt_inbox.close()
                if reminders is not None and result[1] == 0:
                    reminders.sync_completed()
                return result

            worker = HostSyncWorker(sync_once, interval=settings.sync_interval_seconds, on_status=on_status)
            thread = threading.Thread(target=worker.run, args=(sync_stop,), name="reader-sync", daemon=True)
            thread.start()
            def stop_sync():
                sync_stop.set()
                thread.join()
            stack.callback(stop_sync)
        run_session(runtime, nfc, recognizer, monitor_factory, stop, child_id=settings.child_id,
            dynamic_client=dynamic, follow_microphone=AlsaStreamingInput(settings.audio_input),
            idle_reminders=reminders,
            idle_encouragements=encouragements,
            idle_practice_replies=practice_replies,
            practice_outbox=practice_outbox, practice_clip=practice_clip,
            family_voice=family_voice, voice_confirm=voice_confirm, voice_capture=voice_capture,
            daily_check=daily_check,
            speak_source=(lambda text: play_source_prompt(tts, text, device=settings.audio_output,
                           output_factory=output_factory)) if tts is not None else None,
            commands=commands, on_status=on_status)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path, help="local device configuration")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="validate local files without opening devices")
    mode.add_argument("--run", action="store_true", help="open NFC and audio devices")
    mode.add_argument("--sync", action="store_true", help="refresh authorized reading grants without opening devices")
    mode.add_argument("--upload", action="store_true", help="refresh rights and upload one reading batch")
    mode.add_argument("--prepare", action="store_true", help="download and install authorized reading packs")
    parser.add_argument("--control-stdin", action="store_true", help="enable local reading controls on stdin")
    args = parser.parse_args(argv)
    try:
        settings = Settings.load(args.config)
        if args.prepare:
            count = prepare_authorized_packs(settings, device_token)
            print(f"authorized packs prepared: {count}", flush=True)
            return 0
        if args.upload:
            acknowledged, preserved = upload_reading_batch(settings, device_token)
            print(f"reading upload: {acknowledged} acknowledged, {preserved} pending", flush=True)
            return 1 if preserved else 0
        if args.sync:
            sync_authorizations(settings, device_token)
            print("authorization sync completed", flush=True)
            return 0
        if not settings.replica_path.is_file():
            raise ValueError("synchronized replica is missing")
        with ExitStack() as stack:
            replica = SyncReplica(settings.replica_path, scope=settings.scope)
            stack.callback(replica.close)
            if args.check:
                print(f"local check passed: {check_local(settings, ReplicaReaderAccess(replica))} grants")
                return 0
            stop = threading.Event()
            commands = None
            if args.control_stdin:
                commands = queue.Queue(maxsize=32)

                def read_commands():
                    for line in sys.stdin:
                        command = line.strip()
                        if command in ("listen", "follow", "pause", "resume", "stop", "source_next",
                                       "source_previous", "source_confirm", "source_cancel") or command.startswith("practice_clip:"):
                            try:
                                commands.put_nowait(command)
                            except queue.Full:
                                pass

                threading.Thread(target=read_commands, daemon=True).start()
            for sig in (signal.SIGINT, signal.SIGTERM):
                previous = signal.signal(sig, lambda *_: stop.set())
                stack.callback(signal.signal, sig, previous)
            run(settings, replica, stop, commands=commands,
                on_status=lambda kind, status: print(f"{kind}: {status}", flush=True))
            return 0
    except (OSError, ValueError, RuntimeError, ReadingSyncError, PackClientError,
            DownloadInstallError, PackInstallError) as error:
        # Avoid printing configuration, credentials, transcripts or card IDs.
        print(f"reader stopped: {type(error).__name__}", flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
