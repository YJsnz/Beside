"""Private StoryPack imports use authenticated family scope and isolated IDs."""

import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import test_published_manifest_access as fixtures
from content.storypack.compiler.build_sample import build_sample


@unittest.skipUnless(fixtures.SERVER_AVAILABLE and os.getenv("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class PrivatePackTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.PublishedManifestIntegrationTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        for migration in sorted(fixtures.DB_DIR.glob("*.sql")):
            if migration.name not in fixtures.MIGRATIONS:
                self.f.conn.execute(migration.read_text(encoding="utf8"))
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        env = patch.dict(os.environ, {"BESIDE_ASSET_STORE": str(self.root / "store")})
        env.start()
        self.addCleanup(env.stop)

    def parent(self, name):
        from app.auth.passwords import hash_password
        f = self.f
        ctx = f._setup_context()
        password = hash_password("test-password")
        f.conn.execute("INSERT INTO accounts(id,auth_subject) VALUES (%s,%s)", (name, name))
        f.conn.execute("""INSERT INTO account_password_credentials
            (id,account_id,algorithm,iterations,salt,password_digest)
            VALUES (%s,%s,'pbkdf2_sha256',600000,%s,%s)""", (name, name, password.salt, password.password_digest))
        f.conn.execute("INSERT INTO family_members(id,family_id,account_id) VALUES (%s,%s,%s)",
                       (name, ctx["family_id"], name))
        f.conn.execute("INSERT INTO child_access VALUES (%s,%s,%s,'guardian')", (name, ctx["child_id"], ctx["family_id"]))
        login = f.client.post("/v1/auth/parent/login", json={"auth_subject": name, "password": "test-password"})
        self.assertEqual(login.status_code, 200, login.text)
        return ctx, {"Authorization": "Bearer " + login.json()["token"], "Content-Type": "application/zip",
                     "X-Private-Use-Confirmed": "true"}

    def bundle(self, scope="family_private", extra=None):
        archive = self.root / "sample.zip"
        build_sample(output_path=archive)
        output = io.BytesIO()
        with zipfile.ZipFile(archive) as source, zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as target:
            for name in source.namelist():
                data = source.read(name)
                if name == "manifest.json":
                    manifest = json.loads(data)
                    manifest["rights"]["scope"] = scope
                    data = json.dumps(manifest, ensure_ascii=False).encode("utf8")
                target.writestr(name, data)
            if extra:
                target.writestr(extra, b"unsafe")
        return output.getvalue()

    def test_family_scoped_import_idempotency_and_access(self):
        a, ah = self.parent("parent-a")
        b, bh = self.parent("parent-b")
        payload = self.bundle()
        def upload(family, headers, data=payload):
            return self.f.client.post(f"/v1/families/{family}/private-packs", headers=headers, content=data)
        first = upload(a["family_id"], ah)
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(upload(a["family_id"], ah).json(), first.json())
        self.assertEqual(upload(b["family_id"], ah).status_code, 403)
        second = upload(b["family_id"], bh)
        self.assertEqual(second.status_code, 200, second.text)
        self.assertNotEqual(first.json()["packId"], second.json()["packId"])
        self.assertNotEqual(first.json()["bookId"], second.json()["bookId"])
        rows = self.f.conn.execute("SELECT visibility,family_id FROM story_pack_publications").fetchall()
        self.assertEqual(set(rows), {("family", a["family_id"]), ("family", b["family_id"])})
        def dashboard(role, headers):
            response = self.f.client.get(f"/v1/app/{role}/dashboard", headers=headers)
            self.assertEqual(response.status_code, 200, response.text)
            return {p["id"] for p in response.json()["packs"]}
        self.assertEqual(dashboard("parent", ah), {first.json()["packId"]})
        self.assertEqual(dashboard("parent", bh), {second.json()["packId"]})
        from app.auth.passwords import hash_password
        password = hash_password("test-password")
        self.f.conn.execute("INSERT INTO accounts(id,auth_subject) VALUES ('teacher','teacher')")
        self.f.conn.execute("""INSERT INTO account_password_credentials
            (id,account_id,algorithm,iterations,salt,password_digest)
            VALUES ('teacher-cred','teacher','pbkdf2_sha256',600000,%s,%s)""", (password.salt, password.password_digest))
        login = self.f.client.post("/v1/auth/teacher/login", json={"auth_subject": "teacher", "password": "test-password"})
        self.assertEqual(login.status_code, 200, login.text)
        self.assertEqual(dashboard("teacher", {"Authorization": "Bearer " + login.json()["token"]}), set())
        body = {"pack_id": first.json()["packId"], "segment_ids": ["seg-001"],
                "start_date": "2028-01-01", "end_date": "2028-01-02"}
        own = self.f.client.post(f"/v1/children/{a['child_id']}/family-plans",
            headers=dict(ah, **{"Content-Type": "application/json", "Idempotency-Key": "own-family"}), json=body)
        self.assertIn(own.status_code, (200, 201), own.text)
        denied = self.f.client.post(f"/v1/children/{b['child_id']}/family-plans",
            headers=dict(bh, **{"Content-Type": "application/json", "Idempotency-Key": "cross-family"}), json=body)
        self.assertIn(denied.status_code, (403, 404))

    def test_rejects_unconfirmed_public_and_unsafe_archives(self):
        a, headers = self.parent("parent-a")
        url = f"/v1/families/{a['family_id']}/private-packs"
        self.assertEqual(self.f.client.post(url, headers=dict(headers, **{"X-Private-Use-Confirmed": "false"}),
                                            content=self.bundle()).status_code, 400)
        self.assertEqual(self.f.client.post(url, headers=headers, content=self.bundle("public")).status_code, 400)
        self.assertEqual(self.f.client.post(url, headers=headers, content=self.bundle(extra="../outside")).status_code, 400)
        self.assertEqual(self.f.conn.execute("SELECT count(*) FROM story_pack_publications").fetchone()[0], 0)
