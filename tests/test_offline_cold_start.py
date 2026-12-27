"""Fresh reader processes with network access denied and an installed pack."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def worker(root, action):
    attempts = []

    def deny_network(event, args):
        if event.startswith("socket."):
            attempts.append(event)
            raise PermissionError("network disabled for cold-start test")

    sys.addaudithook(deny_network)
    from device.reader.session.offline_reader import OfflineReader

    chunks = []
    reader = OfflineReader(library_root=root / "library", book_id="book", edition_id="ed",
        pack_revision=1, child_id="child", session_id=action,
        sqlite_path=root / "progress.sqlite3", sink=chunks.append, chunk_frames=100)
    try:
        if action == "first":
            assert not reader.awaiting_choice
            assert reader.step() > 0
            assert reader.go_next()
            assert reader.step() > 0
            assert reader.finish()
        elif action == "resume":
            assert reader.awaiting_choice and reader.can_continue
            reader.continue_reading()
            assert reader.current_segment_id == "seg-b" and reader.position_frames > 0
            while reader.step():
                pass
            assert reader.finish()
        elif action == "restart":
            assert reader.awaiting_choice
            reader.start_over()
            assert reader.current_segment_id == "seg-a" and reader.position_frames == 0
            assert reader.step() > 0
            assert reader.finish()
        assert not attempts, attempts
        print(json.dumps({"segment": reader.current_segment_id, "bytes": sum(map(len, chunks)),
                          "network_attempts": len(attempts)}))
    finally:
        reader.close()


class OfflineColdStartTests(unittest.TestCase):
    def test_installed_pack_in_three_network_denied_processes(self):
        from test_reading_question_flow import PackInstaller, build_pack_zip, make_pcm_and_wav, segment
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, wav = make_pcm_and_wav(frames=2000, rate=1000)
            pack = build_pack_zip(root, book_id="book", edition_id="ed", revision=1,
                assets=[("audio/book.wav", wav, 2000)], segments=[
                    segment("seg-a", asset="audio/book.wav", start_ms=0, end_ms=1000, text="第一段。"),
                    segment("seg-b", asset="audio/book.wav", start_ms=1000, end_ms=2000, text="第二段。")])
            PackInstaller(root / "library").install(pack)
            env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHONDONTWRITEBYTECODE="1")
            for action, expected in (("first", "seg-b"), ("resume", "seg-b"), ("restart", "seg-a")):
                result = subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()), "--worker",
                    str(root), action], cwd=ROOT, env=env, capture_output=True, text=True, timeout=20)
                self.assertEqual(result.returncode, 0, result.stderr)
                report = json.loads(result.stdout)
                self.assertEqual(report["segment"], expected)
                self.assertGreater(report["bytes"], 0)
                self.assertEqual(report["network_attempts"], 0)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--worker":
        worker(Path(sys.argv[2]), sys.argv[3])
    else:
        unittest.main()
