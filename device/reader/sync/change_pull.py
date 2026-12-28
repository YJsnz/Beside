"""Pull one authenticated device change page and commit it atomically."""

import json
import re

from . import https_client as https


class ChangePullClient:
    def __init__(self, base_url, token_provider, *, timeout=15, opener=None, transport=None, book_tags=False):
        self.http = https.ReadingHttpsClient(base_url, token_provider, timeout=timeout,
                                              opener=opener, transport=transport)
        self.http.endpoint_url = self.http.endpoint_url[:-len(https.ENDPOINT_PATH)] + "/v1/changes"
        self.book_tags = book_tags is True

    def pull_once(self, replica):
        cursor = replica.cursor
        query = {"cursor": cursor} if cursor is not None else {}
        if self.book_tags:
            query["bookTags"] = "1"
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

    def acknowledge_reminder(self, reminder_id, outcome):
        if (not isinstance(reminder_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", reminder_id)
                or outcome not in ("played", "interrupted")):
            raise ValueError("invalid reminder receipt")
        headers = {"Authorization": "Bearer " + self.http._obtain_token(),
                   "Accept": "application/json", "Content-Type": "application/json"}
        endpoint = self.http.endpoint_url
        try:
            self.http.endpoint_url = endpoint.rsplit("/", 1)[0] + "/reminders/" + reminder_id + "/ack"
            body = self.http._send(headers, json.dumps({"outcome": outcome}).encode("utf-8"))
        finally:
            self.http.endpoint_url = endpoint
        try:
            result = json.loads(body.decode("utf-8"), object_pairs_hook=https._unique_object)
        except (ValueError, UnicodeError, RecursionError) as error:
            raise https.ResponseValidationError("invalid reminder acknowledgement") from error
        if result != {"id": reminder_id, "outcome": outcome}:
            raise https.ResponseValidationError("invalid reminder acknowledgement")
        return True
