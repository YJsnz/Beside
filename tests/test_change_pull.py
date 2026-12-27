from contextlib import closing
import json
import unittest
from urllib.parse import parse_qs, urlsplit

from device.reader.sync.change_pull import ChangePullClient
from device.reader.sync import https_client as https
from device.reader.sync.replica import SyncReplica
from test_question_sync import FakeResponse
from test_sync_replica import page, change


class ChangePullTests(unittest.TestCase):
    def test_expired_cursor_fetches_snapshot_and_commits(self):
        requests = []
        def transport(method, url, headers, body, timeout):
            requests.append((method, parse_qs(urlsplit(url).query), headers))
            if len(requests) == 1:
                return FakeResponse(status=410)
            return FakeResponse(body=json.dumps(page("old", "new", [change("plan", "p", {})], "snapshot")))
        with closing(SyncReplica(":memory:", scope="binding-1")) as replica:
            replica.apply(page(None, "old", [change("grant", "g", {})]))
            client = ChangePullClient("https://example.invalid", lambda: "token", transport=transport)
            self.assertEqual(client.pull_once(replica), "new")
            self.assertIsNone(replica.get("grant", "g"))
            self.assertEqual(requests[0][:2], ("GET", {"cursor": ["old"]}))
            self.assertEqual(requests[1][1], {"cursor": ["old"], "snapshot": ["1"]})
            self.assertEqual(requests[0][2]["Authorization"], "Bearer token")

    def test_auth_failure_and_invalid_response_preserve_cursor(self):
        for response, error in ((FakeResponse(status=401), https.AuthenticationError),
                                (FakeResponse(body=b'{"bad":1}'), https.ResponseValidationError),
                                (FakeResponse(status=302), https.RedirectError)):
            with closing(SyncReplica(":memory:", scope="binding-1")) as replica:
                client = ChangePullClient("https://example.invalid", lambda: "token",
                                          transport=lambda *args: response)
                with self.assertRaises(error):
                    client.pull_once(replica)
                self.assertIsNone(replica.cursor)
