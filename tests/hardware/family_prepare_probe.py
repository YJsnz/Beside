"""隔离 K1 家庭计划准备验证，凭据只从标准输入读取。"""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace

if sys.argv[1:] != ["--isolated-test"]:
    raise SystemExit("仅允许显式启用隔离测试")
sys.path.insert(0, str(Path.cwd()))
from device.reader.serve import prepare_authorized_packs
from device.reader.sync.authorized_journal import AuthorizedJournalView
from device.reader.sync.https_client import ReadingHttpsClient
from device.reader.sync.reader_access import ReplicaReaderAccess
from device.reader.sync.reading_journal import ReadingJournal
from device.reader.sync.replica import SyncReplica

data = json.load(sys.stdin)
token = lambda: data["token"]
with TemporaryDirectory(prefix="beside-family-probe-") as directory:
    root = Path(directory)
    settings = SimpleNamespace(api_url="https://127.0.0.1:18767", state_dir=root,
        replica_path=root / "replica.sqlite", library_root=root / "library",
        scope=data["scope"], voice_id=data["voice"], sync_book_tags=False)
    assert prepare_authorized_packs(settings, token) == 1
    assert prepare_authorized_packs(settings, token) == 1
    replica = SyncReplica(settings.replica_path, scope=settings.scope)
    journal = ReadingJournal(root / "journal.sqlite")
    try:
        access = ReplicaReaderAccess(replica)
        grant, = access.grants()
        binding = grant.binding
        assert binding.family_delivery_id
        journal.started(binding.profile_id, "family-board-session", binding.pack_id,
            family_delivery_id=binding.family_delivery_id, local_grant_id=grant.grant_id)
        result = ReadingHttpsClient(settings.api_url, token).sync_once(AuthorizedJournalView(journal, access))
        assert result.acknowledged
        print("家庭书包就绪确认、重试及开读上传通过", flush=True)
    finally:
        journal.close()
        replica.close()
