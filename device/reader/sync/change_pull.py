"""Pull one authenticated device change page and commit it atomically."""

import json

from . import https_client as https


class ChangePullClient:
    def __init__(self, base_url, token_provider, *, timeout=15, opener=None, transport=None):
        self.http = https.ReadingHttpsClient(base_url, token_provider, timeout=timeout,
                                              opener=opener, transport=transport)
        self.http.endpoint_url = self.http.endpoint_url[:-len(https.ENDPOINT_PATH)] + "/v1/changes"

    def pull_once(self, replica):
        cursor = replica.cursor
        query = {"cursor": cursor} if cursor is not None else {}
        headers = {"Authorization": "Bearer " + self.http._obtain_token(), "Accept": "application/json"}
        snapshot = False
        try:
            body = self.http._send(headers, b"", method="GET", query=query)
        except https.HttpStatusError as error:
            if error.status_code != 410 or cursor is None:
                raise
            snapshot = True
            body = self.http._send(headers, b"", method="GET", query={**query, "snapshot": "1"})
        try:
            page = json.loads(body.decode("utf-8"), object_pairs_hook=https._unique_object,
                              parse_constant=https._reject_constant)
            if snapshot and (not isinstance(page, dict) or page.get("mode") != "snapshot"):
                raise ValueError("snapshot required")
            replica.apply(page)
        except (ValueError, TypeError, UnicodeError, RecursionError) as error:
            raise https.ResponseValidationError("invalid or stale change page") from error
        return replica.cursor

    def acknowledge(self, cursor):
        """Confirm a snapshot only after the replica transaction committed."""
        if not isinstance(cursor, str) or len(cursor) != 32 or any(c not in "0123456789abcdef" for c in cursor):
            raise ValueError("invalid snapshot cursor")
        headers = {"Authorization": "Bearer " + self.http._obtain_token(),
                   "Accept": "application/json", "Content-Type": "application/json"}
        endpoint = self.http.endpoint_url
        try:
            self.http.endpoint_url = endpoint + "/ack"
            body = self.http._send(headers, json.dumps({"cursor": cursor}).encode("utf-8"))
        finally:
            self.http.endpoint_url = endpoint
        try:
            result = json.loads(body.decode("utf-8"), object_pairs_hook=https._unique_object)
        except (ValueError, UnicodeError, RecursionError) as error:
            raise https.ResponseValidationError("invalid snapshot acknowledgement") from error
        if result != {"cursor": cursor}:
            raise https.ResponseValidationError("invalid snapshot acknowledgement")
