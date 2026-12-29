from contextlib import nullcontext, redirect_stdout
from dataclasses import replace
import io
import json
import os
from pathlib import Path
import queue
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from device.reader.serve import RetryingNfc, Settings, main, run, upload_reading_batch
from device.reader.dialogue.pending_questions import PendingQuestionStore
from device.reader.dialogue.prepared_answer_player import MissingPreparedAnswer
from device.reader.sync.replica import SyncReplica
from device.reader.sync.reading_journal import ReadingJournal
from device.reader.sync.authorized_journal import AuthorizedJournalView
from device.reader.sync.reader_access import ReplicaReaderAccess
import test_reader_runtime
from test_reader_loop import Source, block
from test_spoken_question import Recognizer


class ServeTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_reader_runtime.RuntimeTests("test_full_story_and_spoken_answer")
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.root = self.fixture.root
        self.model = self.root / "model-root"
        (self.model / "model").mkdir(parents=True)
        for name in ("encoder-epoch-99-avg-1.rknn", "decoder-epoch-99-avg-1.rknn",
                     "joiner-epoch-99-avg-1.rknn", "vocab.txt"):
            (self.model / "model" / name).touch()
        (self.model / "rknn_zipformer_stream").touch()
        self.replica_path = self.root / "replica.sqlite"
        self.replica = SyncReplica(self.replica_path, scope="device")
        self.addCleanup(self.replica.close)
        sample = self.fixture.sample
        binding = dict(child_id="child", book_id=sample["bookId"], edition_id=sample["editionId"],
                       pack_revision=1, profile_id="profile", pack_id="pack")
        self.replica.apply({"version": 1, "scope": "device", "mode": "snapshot", "fromCursor": None,
            "nextCursor": "1", "changes": [{"kind": "grant", "id": "grant", "value": {
                "binding": binding, "expiresAtMs": int((time.time() + 3600) * 1000),
                "knowledge": sample["entries"]}}]})
        self.config = self.root / "device.local.json"
        self.data = {"library_root": str(self.fixture.library), "state_dir": str(self.root / "state"),
            "replica_path": str(self.replica_path), "model_root": str(self.model), "scope": "device",
            "child_id": "child", "voice_id": "narration-q05", "cards": [
                {"uid": self.fixture.uids[0].hex(), "kind": "book", "object_id": sample["bookId"]}]}
        self.config.write_text(json.dumps(self.data), encoding="utf-8")

    def test_check_and_invalid_voice_configuration(self):
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["--config", str(self.config), "--check"]), 0)
        self.assertIn("1 grants", output.getvalue())
        self.assertFalse((self.root / "state").exists())
        self.data["tts"] = {"python": "python", "model_dir": "model", "speaker": 0, "voice_id": "other"}
        self.config.write_text(json.dumps(self.data), encoding="utf-8")
        with self.assertRaises(ValueError):
            Settings.load(self.config)

    def test_sync_interval_requires_api_and_valid_range(self):
        self.data["sync_interval_seconds"] = 30
        self.config.write_text(json.dumps(self.data), encoding="utf-8")
        with self.assertRaises(ValueError):
            Settings.load(self.config)
        self.data["api_url"] = "https://example.invalid"
        self.config.write_text(json.dumps(self.data), encoding="utf-8")
        self.assertEqual(Settings.load(self.config).sync_interval_seconds, 30)

    def test_synchronized_tags_require_api_and_no_local_book_tags(self):
        self.data["sync_book_tags"] = True
        self.config.write_text(json.dumps(self.data), encoding="utf-8")
        with self.assertRaises(ValueError):
            Settings.load(self.config)
        self.data["api_url"] = "https://example.invalid"
        self.config.write_text(json.dumps(self.data), encoding="utf-8")
        with self.assertRaises(ValueError):
            Settings.load(self.config)
        self.data["cards"] = []
        self.config.write_text(json.dumps(self.data), encoding="utf-8")
        self.assertTrue(Settings.load(self.config).sync_book_tags)

    def test_speech_monitor_configuration(self):
        for options in ({"floor": 800, "multiplier": 1.8, "consecutive_blocks": 4},
                        {"floor": True}, {"multiplier": 1}, {"consecutive_blocks": 1},
                        {"floor": float("nan")}, {"unknown": 1}):
            self.data["speech_monitor"] = options
            self.config.write_text(json.dumps(self.data), encoding="utf-8")
            if options.get("floor") == 800:
                self.assertEqual(Settings.load(self.config).speech_monitor, options)
            else:
                with self.assertRaises(ValueError):
                    Settings.load(self.config)

    def test_assembled_host_scans_asks_and_resumes_with_simulated_devices(self):
        self.check_assembled_question(audio_missing=False)

    def test_assembled_host_continues_when_answer_audio_is_missing(self):
        self.check_assembled_question(audio_missing=True)

    def check_assembled_question(self, *, audio_missing):
        settings = Settings.load(self.config)
        stop = threading.Event()
        source = Source()
        for level in [0] * 12 + [1000] * 4 + [0] * 10:
            source.blocks.put(block(level))
        question = self.fixture.sample["entries"][0]["questions"][0]
        answers, status = [], []

        class Nfc:
            scanned = False
            closed = False

            def poll(inner):
                if not inner.scanned:
                    inner.scanned = True
                    return self.fixture.uids[0]

            def close(inner):
                inner.closed = True

        class Asr(Recognizer):
            def __init__(inner, *_):
                super().__init__(question)

            def __enter__(inner):
                return inner

            def __exit__(inner, *_):
                pass

        nfc = Nfc()
        def observe(kind, value):
            status.append((kind, value))
            if kind == "question":
                stop.set()

        timer = threading.Timer(5, stop.set)
        timer.start()
        def play(flow):
            if audio_missing:
                raise MissingPreparedAnswer("no matching audio")
            answers.append(flow.answer)
        try:
            with patch("device.reader.serve.ZipformerStream", Asr), \
                 patch("device.reader.serve.Pn532Reader", return_value=nfc), \
                 patch("device.reader.serve.AlsaStreamingInput", return_value=source), \
                 patch("device.reader.serve.make_alsa_reader_factory", return_value=self.fixture.runtime.reader_factory), \
                 patch("device.reader.serve.make_hybrid_answer_player", return_value=play):
                run(settings, self.replica, stop, on_status=observe)
        finally:
            timer.cancel()
        self.assertEqual(len(answers), 0 if audio_missing else 1)
        self.assertIn(("scan", "opened"), status)
        self.assertIn(("question", "answer_audio_unavailable" if audio_missing else "answered"), status)
        self.assertTrue(nfc.closed)
        self.assertTrue(source.closed)
        journal = ReadingJournal(settings.state_dir / "reading-journal.sqlite3")
        try:
            events = journal.pending()
            self.assertEqual(AuthorizedJournalView(journal, ReplicaReaderAccess(self.replica)).pending(), events)
        finally:
            journal.close()
        kinds = [event["kind"] for event in events]
        self.assertEqual(kinds[0], "started")
        self.assertIn("question", kinds)
        self.assertIn("coverage", kinds)
        self.assertEqual(kinds[-1], "ended")

    def test_assembled_host_selects_family_source_and_journals_it(self):
        for name in ("model.onnx", "lexicon.txt", "tokens.txt", "phone.fst", "date.fst", "number.fst"):
            (self.model / name).touch()
        settings = replace(Settings.load(self.config),
            tts={"python": Path(sys.executable), "model_dir": self.model, "speaker": 0})
        binding = {"child_id": "child", "book_id": self.fixture.sample["bookId"],
                   "edition_id": self.fixture.sample["editionId"], "pack_revision": 1,
                   "profile_id": "profile", "pack_id": "pack", "family_delivery_id": "delivery"}
        self.replica.apply({"version": 1, "scope": "device", "mode": "delta", "fromCursor": "1",
            "nextCursor": "2", "changes": [{"kind": "grant", "id": "family", "value": {
                "binding": binding, "expiresAtMs": int((time.time() + 3600) * 1000), "knowledge": []}}]})
        commands, stop, statuses, prompts = queue.Queue(), threading.Event(), [], []
        class Nfc:
            scanned = False
            def poll(inner):
                if not inner.scanned:
                    inner.scanned = True
                    return self.fixture.uids[0]
            def close(inner):
                pass
        def observe(kind, value):
            statuses.append((kind, value))
            if kind == "source" and value and "自由阅读" in value:
                commands.put("source_next")
                commands.put("source_confirm")
            if (kind, value) == ("source", "opened"):
                stop.set()
        timer = threading.Timer(5, stop.set)
        timer.start()
        try:
            with patch("device.reader.serve.ZipformerStream", return_value=nullcontext(object())), \
                 patch("device.reader.serve.SherpaTts", return_value=nullcontext(object())), \
                 patch("device.reader.serve.play_source_prompt", side_effect=lambda tts, text, **kw: prompts.append(text)), \
                 patch("device.reader.serve.Pn532Reader", return_value=Nfc()), \
                 patch("device.reader.serve.make_alsa_reader_factory", return_value=self.fixture.runtime.reader_factory):
                run(settings, self.replica, stop, commands=commands, on_status=observe)
        finally:
            timer.cancel()
        self.assertIn(("source", "家庭计划，第 2 项，共 2 项"), statuses)
        self.assertIn(("source", "opened"), statuses)
        self.assertEqual(prompts, ["请选择阅读来源。自由阅读，第 1 项，共 2 项", "家庭计划，第 2 项，共 2 项"])
        journal = ReadingJournal(settings.state_dir / "reading-journal.sqlite3")
        try:
            started = journal.pending()[0]
            self.assertEqual(started["payload"]["family_delivery_id"], "delivery")
        finally:
            journal.close()

    def test_nfc_retries_without_interrupting_the_host(self):
        now, events = [0.0], []

        class Reader:
            calls = 0
            closes = 0

            def poll(inner):
                inner.calls += 1
                if inner.calls <= 2:
                    raise OSError("disconnected")
                return b"1234"

            def close(inner):
                inner.closes += 1

        reader = Reader()
        nfc = RetryingNfc(reader, clock=lambda: now[0], on_status=lambda *e: events.append(e))
        self.assertIsNone(nfc.poll())
        self.assertIsNone(nfc.poll())
        self.assertEqual(reader.calls, 1)
        now[0] = .5
        self.assertIsNone(nfc.poll())
        now[0] = 1.5
        self.assertEqual(nfc.poll(), b"1234")
        self.assertEqual(events, [("nfc", "offline"), ("nfc", "recovered")])
        nfc.close()
        self.assertEqual(reader.closes, 3)

    def test_sync_entrypoint_refreshes_without_opening_devices(self):
        self.data["api_url"] = "https://example.invalid"
        self.config.write_text(json.dumps(self.data), encoding="utf-8")
        from device.reader.sync.https_client import NetworkError
        def pull(replica):
            replica.apply({"version": 1, "scope": "device", "mode": "snapshot", "fromCursor": "1",
                "nextCursor": "2", "changes": []})
        with patch.dict(os.environ, {"BESIDE_DEVICE_TOKEN": "test-token"}), \
             patch("device.reader.serve.ChangePullClient") as client, \
             patch("device.reader.serve.Pn532Reader", side_effect=AssertionError("hardware opened")), \
             redirect_stdout(io.StringIO()):
            client.return_value.pull_once.side_effect = pull
            self.assertEqual(main(["--config", str(self.config), "--sync"]), 0)
            self.assertEqual(self.replica.cursor, "2")
            client.return_value.pull_once.side_effect = NetworkError("offline")
            self.assertEqual(main(["--config", str(self.config), "--sync"]), 1)
            self.assertEqual(self.replica.cursor, "2")

    def test_upload_never_sends_after_failed_refresh(self):
        from device.reader.sync.https_client import NetworkError
        self.data["api_url"] = "https://example.invalid"
        self.config.write_text(json.dumps(self.data), encoding="utf-8")
        with patch("device.reader.serve.sync_authorizations", side_effect=NetworkError("offline")), \
             patch("device.reader.serve.ReadingHttpsClient") as upload, redirect_stdout(io.StringIO()):
            self.assertEqual(main(["--config", str(self.config), "--upload"]), 1)
            upload.assert_not_called()

    def test_upload_pending_questions_without_a_reading_journal(self):
        from device.reader.dialogue.question_sync import QuestionSyncClient
        from test_question_sync import FakeResponse
        settings = replace(Settings.load(self.config), api_url="https://example.invalid")
        settings.state_dir.mkdir()
        pending = PendingQuestionStore(settings.state_dir / "pending.sqlite3")
        pending.enqueue("question", "child", self.fixture.sample["bookId"], self.fixture.sample["editionId"],
            "seg", "问题", upload_context={"profile_id": "profile", "pack_id": "pack", "local_grant_id": "grant"})
        pending.close()
        events = []
        def transport(method, url, headers, body, timeout):
            events.append("send")
            return FakeResponse(body=json.dumps({"question_id": "q", "created": True}))
        client = QuestionSyncClient("https://example.invalid", lambda: "token", transport=transport)
        with patch("device.reader.serve.sync_authorizations", side_effect=lambda *_: events.append("refresh")), \
             patch("device.reader.serve.QuestionSyncClient", return_value=client), \
             patch("device.reader.serve.refresh_daily_limits"), patch("device.reader.serve.report_unread_observations"):
            self.assertEqual(upload_reading_batch(settings, lambda: "token"), (1, 0))
        self.assertEqual(events, ["refresh", "send"])

    def test_questions_upload_before_completion_events(self):
        from types import SimpleNamespace
        settings = replace(Settings.load(self.config), api_url="https://example.invalid")
        settings.state_dir.mkdir()
        (settings.state_dir / "pending.sqlite3").touch()
        (settings.state_dir / "reading-journal.sqlite3").touch()
        calls = []
        def questions(*args):
            calls.append("questions")
            return 1, 0
        def reading(*args):
            calls.append("reading")
            return SimpleNamespace(acknowledged=["event"], preserved=[])
        with patch("device.reader.serve.sync_authorizations", side_effect=lambda *_: calls.append("refresh")), \
             patch("device.reader.serve.SyncReplica"), patch("device.reader.serve.ReplicaReaderAccess"), \
             patch("device.reader.serve.PendingQuestionStore"), patch("device.reader.serve.ReadingJournal"), \
             patch("device.reader.serve.sync_authorized_questions", side_effect=questions), \
             patch("device.reader.serve.ReadingHttpsClient") as client, \
             patch("device.reader.serve.refresh_daily_limits"), patch("device.reader.serve.report_unread_observations"):
            client.return_value.sync_once.side_effect = reading
            self.assertEqual(upload_reading_batch(settings, lambda: "token"), (2, 0))
        self.assertEqual(calls, ["refresh", "questions", "reading"])

    def test_background_sync_runs_off_reading_thread_and_stops(self):
        self.data.update(api_url="https://example.invalid", sync_interval_seconds=30)
        self.config.write_text(json.dumps(self.data), encoding="utf-8")
        settings = Settings.load(self.config)
        called = threading.Event()
        threads = []
        def sync(*_):
            threads.append(threading.current_thread())
            called.set()
            return 0, 0
        def session(*args, **kwargs):
            self.assertTrue(called.wait(2))
            self.assertIsNot(threads[0], threading.current_thread())
        with patch.dict(os.environ, {"BESIDE_DEVICE_TOKEN": "test-token"}), \
             patch("device.reader.serve.upload_reading_batch", side_effect=sync), \
             patch("device.reader.serve.ZipformerStream", return_value=nullcontext(object())), \
             patch("device.reader.serve.Pn532Reader"), patch("device.reader.serve.run_session", side_effect=session):
            run(settings, self.replica, threading.Event())
        self.assertFalse(threads[0].is_alive())


if __name__ == "__main__":
    unittest.main()
