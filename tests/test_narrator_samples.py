"""Private sample upload is gated by owner consent and removed on revocation."""

import io
import os
from pathlib import Path
import sys
import unittest
import wave
from unittest.mock import patch
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo

import test_narrator_consents as fixture_module

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "software/server"))
from app.narrator import consents, samples
from app.narrator.routes import router


def synthetic_wav(seconds=3, value=0):
    data = io.BytesIO()
    with wave.open(data, "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        wav.writeframes(value.to_bytes(2, "little", signed=True) * (16000 * seconds))
    return data.getvalue()


@unittest.skipUnless(os.environ.get("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class NarratorSampleTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixture_module.NarratorConsentTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.conn = self.fixture.conn
        self.child = self.fixture.child["child_id"]
        self.request = consents.request_consent(self.conn, self.fixture.parent, self.child,
            self.fixture.owner, [self.fixture.pack], consents.PURPOSE)

    def test_owner_only_sample_and_revocation(self):
        cid = self.request["id"]
        audio = synthetic_wav()
        with self.assertRaises(PermissionError):
            samples.save_sample(self.conn, self.fixture.owner_token, self.child, cid, audio)
        consents.confirm_consent(self.conn, self.fixture.owner_token, self.child, cid, self.request["scopeSha256"])
        app = FastAPI(); app.include_router(router)
        url = make_conninfo(self.fixture.fixture.url, options=f"-c search_path={self.fixture.fixture.schema}")
        with patch.dict(os.environ, {"DATABASE_URL": url}), TestClient(app) as client:
            path = f"/v1/children/{self.child}/narrator-consents/{cid}/sample"
            headers = {"Authorization": "Bearer " + self.fixture.parent, "Content-Type": "audio/wav"}
            self.assertEqual(client.put(path, headers=headers, content=audio).status_code, 403)
            headers["Authorization"] = "Bearer " + self.fixture.owner_token
            self.assertEqual(client.put(path, headers=headers, content=audio).status_code, 200)
            self.assertEqual(client.get(path, headers=headers).status_code, 405)
        with self.assertRaises(PermissionError):
            samples.save_sample(self.conn, self.fixture.parent, self.child, cid, audio)
        with self.assertRaises(ValueError):
            samples.save_sample(self.conn, self.fixture.owner_token, self.child, cid, synthetic_wav(1))
        self.assertEqual(samples.save_sample(self.conn, self.fixture.owner_token, self.child, cid, audio), {"stored": True})
        samples.save_sample(self.conn, self.fixture.owner_token, self.child, cid, audio)
        with self.assertRaises(RuntimeError):
            samples.save_sample(self.conn, self.fixture.owner_token, self.child, cid, synthetic_wav(value=1))
        self.assertTrue(consents.list_consents(self.conn, self.fixture.owner_token, self.child)["items"][0]["sampleReady"])
        consents.revoke_consent(self.conn, self.fixture.owner_token, self.child, cid)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM narrator_samples").fetchone()[0], 0)
        with self.assertRaises(PermissionError):
            samples.save_sample(self.conn, self.fixture.owner_token, self.child, cid, audio)
