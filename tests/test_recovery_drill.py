"""Real pg_dump/pg_restore drill on disposable databases and content assets."""
import os
from pathlib import Path
import tempfile
import unittest
import uuid

try:
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import make_conninfo
except ImportError:
    psycopg = None

if psycopg:
    from ops.runbooks import recovery


@unittest.skipUnless(psycopg and os.getenv("BESIDE_TEST_RECOVERY_DATABASE_URL") and
                     os.getenv("BESIDE_PG_DUMP") and os.getenv("BESIDE_PG_RESTORE"), "需要隔离数据库与 PostgreSQL 客户端")
class RecoveryDrillTests(unittest.TestCase):
    def test_backup_restore_quarantines_old_access_and_checks_assets(self):
        import sys
        sys.path.insert(0, str(recovery.ROOT / "software/server"))
        import migrate
        from app.catalog import private_packs, publications
        from app.auth import passwords, sessions
        from app.devices import credentials
        from app.pairing import credentials as factory
        from datetime import datetime, timedelta, timezone
        from content.storypack.compiler.build_sample import build_sample
        base = os.environ["BESIDE_TEST_RECOVERY_DATABASE_URL"]
        suffix = uuid.uuid4().hex
        source_name, target_name = "beside_backup_test_" + suffix, "beside_restore_" + suffix
        source_url, target_url = (make_conninfo(base, dbname=n) for n in (source_name, target_name))
        with psycopg.connect(base, autocommit=True) as admin, tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            created = []
            try:
                for name in (source_name, target_name):
                    admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(name)))
                    created.append(name)
                migrate.migrate(source_url)
                with psycopg.connect(source_url, autocommit=True) as db:
                    db.execute("INSERT INTO accounts(id,auth_subject) VALUES ('guardian','guardian')")
                    password = passwords.hash_password("test-password")
                    db.execute("""INSERT INTO account_password_credentials
                        (id,account_id,algorithm,iterations,salt,password_digest)
                        VALUES ('password','guardian','pbkdf2_sha256',600000,%s,%s)""",
                        (password.salt, password.password_digest))
                    session = sessions.login(db, "parent", "guardian", "test-password").token
                    db.execute("INSERT INTO families(id,label) VALUES ('family','Family')")
                    db.execute("INSERT INTO children(id,family_id,nickname) VALUES ('child','family','Child')")
                    db.execute("INSERT INTO devices(id,bootstrap_ref) VALUES ('device','bootstrap')")
                    db.execute("INSERT INTO device_bindings(id,device_id,family_id) VALUES ('binding','device','family')")
                    device = credentials.issue_device_credential(db, "device", "binding", expires_at=datetime.now(timezone.utc) + timedelta(hours=1))
                    factory_token = factory.issue_factory_credential(db, "device")
                    self.assertIsNotNone(sessions.authenticate_session(db, "parent", session))
                    self.assertIsNotNone(credentials.authenticate_device(db, device))
                    self.assertIsNotNone(factory.authenticate_factory_credential(db, factory_token))
                    db.execute("INSERT INTO classrooms(id,name) VALUES ('class','Class')")
                    db.execute("INSERT INTO enrollments VALUES ('enrollment','child','class','active')")
                    db.execute("""INSERT INTO class_grants(id,enrollment_id,child_id,class_id,purpose,given_by)
                        VALUES ('grant','enrollment','child','class','task_feedback','guardian')""")
                    archive = root / "sample.zip"
                    build_sample(output_path=archive)
                    unpack = root / "pack"
                    unpack.mkdir()
                    private_packs._extract(archive.read_bytes(), unpack)
                    store = root / "store"
                    publications.publish_story_pack(db, unpack / "manifest.json", unpack, store, "public", None, "review-test")
                backup = root / "backup"
                recovery.backup(source_url, store, backup, os.environ["BESIDE_PG_DUMP"])
                manifest = recovery.verify_backup(backup)
                self.assertEqual(len(manifest["inventory"]["versions"]), 1)
                self.assertTrue(manifest["inventory"]["assets"])
                with psycopg.connect(source_url, autocommit=True) as db:
                    db.execute("UPDATE class_grants SET revoked_at=now() WHERE id='grant'")
                digest = next(iter(manifest["inventory"]["assets"]))
                asset = backup / "assets" / digest
                saved = asset.read_bytes()
                asset.write_bytes(b"corrupt")
                with self.assertRaises(ValueError):
                    recovery.restore_drill(source_url, target_url, backup, root / "restored", os.environ["BESIDE_PG_RESTORE"])
                asset.write_bytes(saved)
                result = recovery.restore_drill(source_url, target_url, backup, root / "restored", os.environ["BESIDE_PG_RESTORE"])
                self.assertTrue(result["quarantined"])
                self.assertEqual(result["staleAuthorizations"]["class_grants.revoked_at"], 1)
                self.assertEqual(recovery.file_hash(root / "restored" / digest), digest)
                with psycopg.connect(target_url, autocommit=True) as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM accounts WHERE disabled_at IS NULL").fetchone()[0], 0)
                    self.assertIsNone(sessions.authenticate_session(db, "parent", session))
                    self.assertIsNone(credentials.authenticate_device(db, device))
                    self.assertIsNone(factory.authenticate_factory_credential(db, factory_token))
                    self.assertEqual(db.execute("SELECT count(*) FROM account_password_credentials WHERE retired_at IS NULL").fetchone()[0], 0)
                with psycopg.connect(source_url, autocommit=True) as db:
                    self.assertIsNotNone(sessions.authenticate_session(db, "parent", session))
                    self.assertIsNotNone(credentials.authenticate_device(db, device))
                with self.assertRaises(ValueError):
                    recovery.restore_drill(source_url, target_url, backup, root / "second", os.environ["BESIDE_PG_RESTORE"])
            finally:
                for name in reversed(created):
                    admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))
