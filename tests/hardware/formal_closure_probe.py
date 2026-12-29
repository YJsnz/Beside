"""仅用于隔离测试库的板端正式协议探针。输入凭据从标准输入读取。"""
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

if sys.argv[1:] != ["--isolated-test"]:
    raise SystemExit("仅允许显式启用隔离测试")

sys.path.insert(0, str(Path.cwd()))
from device.reader.library.asset_download import AssetDownloader
from device.reader.library.free_prepare import FreePackPreparer
from device.reader.library.installer import PackInstaller
from device.reader.library.pack_client import PackManifestClient
from device.reader.dialogue.pending_questions import PendingQuestionStore
from device.reader.dialogue.question_sync import QuestionSyncClient
from device.reader.sync.authorized_questions import sync_authorized_questions
from device.reader.sync.authorized_journal import AuthorizedJournalView
from device.reader.sync.change_pull import ChangePullClient
from device.reader.sync.https_client import ReadingHttpsClient
from device.reader.sync.reader_access import ReplicaReaderAccess
from device.reader.sync.reading_journal import ReadingJournal
from device.reader.sync.replica import SyncReplica
from reading_scenario import read_assignment

data = json.load(sys.stdin)
token = lambda: data["token"]
base = "https://127.0.0.1:18767"
with TemporaryDirectory(prefix="beside-probe-") as directory:
    root = Path(directory)
    replica = SyncReplica(root / "replica.sqlite", scope=data["scope"])
    journal = ReadingJournal(root / "journal.sqlite")
    try:
        ChangePullClient(base, token).pull_once(replica)
        access = ReplicaReaderAccess(replica)
        grants = access.grants()
        assert len(grants) == 1
        binding = grants[0].binding
        pack = FreePackPreparer(
            PackManifestClient(base, token), AssetDownloader(base, token),
            PackInstaller(root / "library"), root / "cache",
            voice_id=data["voice"], temp_dir=root,
        ).prepare(binding)
        print("授权和书包校验通过", flush=True)
        read_assignment(root, binding, grants[0], access, journal, include_pending=data.get("share_question", False))
        if data.get("share_question", False):
            pending = PendingQuestionStore(root / "pending.sqlite")
            try:
                count, remaining = sync_authorized_questions(pending, access, QuestionSyncClient(base, token))
                assert count == 1 and remaining == 0
                print("获准待答问题上传通过", flush=True)
            finally:
                pending.close()
        view = AuthorizedJournalView(journal, access)
        uploader = ReadingHttpsClient(base, token)
        while view.pending():
            result = uploader.sync_once(view)
            assert result.acknowledged
        print("合成阅读事件上传通过", flush=True)
    finally:
        journal.close()
        replica.close()
