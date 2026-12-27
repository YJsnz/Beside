"""Tests for device.reader.library.delivery_worker.

All dependencies are synthetic fakes; no network or real installer validator
is used.  Temporary directories are created with ``tempfile`` and cleaned up.
Run with ``python -m unittest tests.test_delivery_worker`` from the repo root.
"""

from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
import unittest
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from device.reader.library import delivery_list as dl  # noqa: E402
from device.reader.library import delivery_worker as dw  # noqa: E402


PROFILE_ID = "profile-1"


def make_item(delivery_id: str, pack_id: str = "pack-1") -> SimpleNamespace:
    return SimpleNamespace(delivery_id=delivery_id, pack_id=pack_id)


def make_page(items, next_cursor=None) -> SimpleNamespace:
    return SimpleNamespace(items=tuple(items), next_cursor=next_cursor)


class FakeListClient:
    def __init__(self, responses=None):
        self.responses = list(responses or [])
        self.calls = []

    def list_deliveries(self, profile_id, cursor=None, limit=50):
        self.calls.append(
            {"profile_id": profile_id, "cursor": cursor, "limit": limit}
        )
        if not self.responses:
            return make_page((), None)
        response = self.responses.pop(0)
        if callable(response):
            response = response(profile_id, cursor, limit)
        if isinstance(response, BaseException):
            raise response
        return response


@dataclass
class FakeInstalled:
    book_id: str
    edition_id: str
    pack_revision: int
    content_digest: str


class FakeInstaller:
    def __init__(self):
        self.installed = {}
        self.get_calls = []
        self.raise_for = {}

    def put(self, installed):
        key = (
            installed.book_id,
            installed.edition_id,
            installed.pack_revision,
        )
        self.installed[key] = installed
        return key

    def get_installed(self, book_id, edition_id, pack_revision, *, verify=False):
        self.get_calls.append(
            {
                "book_id": book_id,
                "edition_id": edition_id,
                "pack_revision": pack_revision,
                "verify": verify,
            }
        )
        key = (book_id, edition_id, pack_revision)
        if key in self.raise_for:
            raise self.raise_for[key]
        return self.installed.get(key)


class FakePreparer:
    def __init__(self, installer=None, fail_counts=None, secret="SENSITIVE-BODY"):
        self.installer = installer
        self.calls = []
        self.fail_counts = dict(fail_counts or {})
        self.secret = secret
        self.installed_by_delivery = {}

    def prepare(self, delivery_id, profile_id, pack_id):
        self.calls.append((delivery_id, profile_id, pack_id))
        remaining = self.fail_counts.get(delivery_id, 0)
        if remaining > 0:
            self.fail_counts[delivery_id] = remaining - 1
            raise RuntimeError(self.secret + ":" + delivery_id)
        installed = self.installed_by_delivery.get(delivery_id)
        if installed is None:
            installed = FakeInstalled(
                book_id="book-" + delivery_id,
                edition_id="edition-" + delivery_id,
                pack_revision=1,
                content_digest="digest-" + delivery_id,
            )
            self.installed_by_delivery[delivery_id] = installed
        if self.installer is not None:
            self.installer.put(installed)
        return SimpleNamespace(
            delivery_id=delivery_id,
            profile_id=profile_id,
            pack_id=pack_id,
            installed=installed,
            acknowledgement={"delivery_id": delivery_id, "status": "ready"},
        )


class FakeStopEvent:
    def __init__(self, set_immediately=False, stop_on_wait=False):
        self._set = bool(set_immediately)
        self.stop_on_wait = stop_on_wait
        self.waits = []

    def is_set(self):
        return self._set

    def set(self):
        self._set = True

    def wait(self, timeout):
        self.waits.append(timeout)
        if self.stop_on_wait:
            self._set = True
            return True
        return self._set


class PaginationTests(unittest.TestCase):
    def test_multi_page_enumeration_processes_all_items_in_order(self):
        installer = FakeInstaller()
        preparer = FakePreparer(installer)
        list_client = FakeListClient(
            [
                make_page(
                    [make_item("d-001", "p-1"), make_item("d-002", "p-2")],
                    "c2",
                ),
                make_page([make_item("d-003", "p-3")], None),
            ]
        )
        worker = dw.DeliveryWorker(
            list_client,
            preparer,
            PROFILE_ID,
            page_limit=2,
        )

        result = worker.poll_once()

        self.assertTrue(result.complete)
        self.assertIsNone(result.list_error)
        self.assertTrue(result.ok)
        self.assertEqual(result.listed_count, 3)
        self.assertEqual(result.prepared_count, 3)
        self.assertEqual(result.reused_count, 0)
        self.assertEqual(result.failed_count, 0)
        self.assertEqual(
            [call["cursor"] for call in list_client.calls], [None, "c2"]
        )
        self.assertEqual(
            [call["limit"] for call in list_client.calls], [2, 2]
        )
        self.assertEqual(
            [call["profile_id"] for call in list_client.calls],
            [PROFILE_ID, PROFILE_ID],
        )
        self.assertEqual(
            preparer.calls,
            [
                ("d-001", PROFILE_ID, "p-1"),
                ("d-002", PROFILE_ID, "p-2"),
                ("d-003", PROFILE_ID, "p-3"),
            ],
        )

    def test_empty_page_with_next_cursor_is_allowed(self):
        installer = FakeInstaller()
        preparer = FakePreparer(installer)
        list_client = FakeListClient(
            [
                make_page((), "c1"),
                make_page([make_item("d-001")], "c2"),
                make_page((), "c3"),
                make_page([make_item("d-002")], None),
            ]
        )
        worker = dw.DeliveryWorker(list_client, preparer, PROFILE_ID)

        result = worker.poll_once()

        self.assertTrue(result.complete)
        self.assertEqual(result.listed_count, 2)
        self.assertEqual(result.prepared_count, 2)
        self.assertEqual(
            [call["cursor"] for call in list_client.calls],
            [None, "c1", "c2", "c3"],
        )
        self.assertEqual(
            [call[0] for call in preparer.calls], ["d-001", "d-002"]
        )

    def test_page_limit_is_enforced(self):
        preparer = FakePreparer()
        list_client = FakeListClient(
            [
                make_page([make_item("d-001")], "c1"),
                make_page([make_item("d-002")], "c2"),
                make_page([make_item("d-003")], None),
            ]
        )
        worker = dw.DeliveryWorker(
            list_client, preparer, PROFILE_ID, max_pages=2
        )

        result = worker.poll_once()

        self.assertFalse(result.complete)
        self.assertEqual(result.list_error, "page_limit_exceeded")
        self.assertEqual(result.listed_count, 0)
        self.assertEqual(result.prepared_count, 0)
        self.assertEqual(len(list_client.calls), 2)
        self.assertEqual(preparer.calls, [])

    def test_cursor_repetition_is_detected(self):
        cases = [
            (
                "loop_back",
                [
                    make_page([make_item("d-001")], "A"),
                    make_page([make_item("d-002")], "B"),
                    make_page([make_item("d-003")], "A"),
                ],
                3,
            ),
            (
                "same_cursor",
                [
                    make_page([make_item("d-001")], "A"),
                    make_page([make_item("d-002")], "A"),
                ],
                2,
            ),
        ]
        for label, responses, expected_calls in cases:
            with self.subTest(label=label):
                installer = FakeInstaller()
                preparer = FakePreparer(installer)
                list_client = FakeListClient(responses)
                worker = dw.DeliveryWorker(
                    list_client, preparer, PROFILE_ID, max_pages=10
                )

                result = worker.poll_once()

                self.assertFalse(result.complete)
                self.assertEqual(result.list_error, "cursor_loop")
                self.assertEqual(len(list_client.calls), expected_calls)
                self.assertEqual(preparer.calls, [])
                self.assertEqual(worker.cached_delivery_ids, ())

    def test_cross_page_duplicate_and_out_of_order_are_rejected(self):
        cases = [
            (
                "duplicate",
                [
                    make_page([make_item("d-001")], "c2"),
                    make_page([make_item("d-001")], None),
                ],
                "duplicate_delivery",
            ),
            (
                "out_of_order",
                [
                    make_page([make_item("d-002")], "c2"),
                    make_page([make_item("d-001")], None),
                ],
                "out_of_order_delivery",
            ),
            (
                "duplicate_same_page",
                [
                    make_page(
                        [make_item("d-001"), make_item("d-001")], None
                    )
                ],
                "duplicate_delivery",
            ),
        ]
        for label, responses, expected_category in cases:
            with self.subTest(label=label):
                preparer = FakePreparer()
                list_client = FakeListClient(responses)
                worker = dw.DeliveryWorker(list_client, preparer, PROFILE_ID)

                result = worker.poll_once()

                self.assertFalse(result.complete)
                self.assertEqual(result.list_error, expected_category)
                self.assertEqual(preparer.calls, [])
                self.assertEqual(worker.cached_delivery_ids, ())

    def test_invalid_page_shape_is_a_safe_list_error(self):
        preparer = FakePreparer()
        list_client = FakeListClient([SimpleNamespace(items=("bad",))])
        worker = dw.DeliveryWorker(list_client, preparer, PROFILE_ID)

        result = worker.poll_once()

        self.assertFalse(result.complete)
        self.assertEqual(result.list_error, "invalid_page")
        self.assertEqual(preparer.calls, [])

    def test_list_failure_does_not_fabricate_success_or_call_preparer(self):
        preparer = FakePreparer()
        list_client = FakeListClient(
            [dl.NetworkError("network failed with SENSITIVE-RESPONSE")]
        )
        worker = dw.DeliveryWorker(list_client, preparer, PROFILE_ID)

        result = worker.poll_once()

        self.assertFalse(result.complete)
        self.assertEqual(result.list_error, "network_error")
        self.assertEqual(result.listed_count, 0)
        self.assertEqual(result.prepared_count, 0)
        self.assertEqual(result.failed_count, 0)
        self.assertEqual(preparer.calls, [])
        self.assertEqual(result.cache_size, 0)
        self.assertNotIn("SENSITIVE-RESPONSE", repr(result))
        rendered = dw.format_result(result)
        self.assertNotIn("SENSITIVE-RESPONSE", rendered)
        self.assertIn("network_error", rendered)


class PreparationAndCacheTests(unittest.TestCase):
    def test_single_item_failure_continues_and_retries_next_poll(self):
        installer = FakeInstaller()
        preparer = FakePreparer(
            installer,
            fail_counts={"d-002": 1},
            secret="SENSITIVE-EXCEPTION-TEXT",
        )
        list_client = FakeListClient(
            [
                make_page(
                    [make_item("d-001"), make_item("d-002"), make_item("d-003")],
                    None,
                ),
                make_page(
                    [make_item("d-001"), make_item("d-002"), make_item("d-003")],
                    None,
                ),
            ]
        )
        worker = dw.DeliveryWorker(list_client, preparer, PROFILE_ID)

        first = worker.poll_once()

        self.assertTrue(first.complete)
        self.assertEqual(first.listed_count, 3)
        self.assertEqual(first.prepared_count, 2)
        self.assertEqual(first.reused_count, 0)
        self.assertEqual(first.failed_count, 1)
        self.assertEqual(len(first.failures), 1)
        self.assertEqual(first.failures[0].delivery_id, "d-002")
        self.assertEqual(first.failures[0].category, "unexpected_error")
        self.assertEqual(worker.cached_delivery_ids, ("d-001", "d-003"))
        self.assertNotIn("SENSITIVE-EXCEPTION-TEXT", repr(first))
        self.assertNotIn("SENSITIVE-EXCEPTION-TEXT", dw.format_result(first))

        second = worker.poll_once()

        self.assertTrue(second.complete)
        self.assertEqual(second.prepared_count, 1)
        self.assertEqual(second.reused_count, 2)
        self.assertEqual(second.failed_count, 0)
        self.assertEqual(worker.cached_delivery_ids, ("d-001", "d-002", "d-003"))
        self.assertEqual(
            [delivery_id for delivery_id, _, _ in preparer.calls],
            ["d-001", "d-002", "d-003", "d-002"],
        )

    def test_cache_reuse_verifies_installed_pack_with_verify_true(self):
        installer = FakeInstaller()
        preparer = FakePreparer(installer)
        list_client = FakeListClient(
            [
                make_page([make_item("d-001")], None),
                make_page([make_item("d-001")], None),
            ]
        )
        # The installer is derived from preparer.installer.
        worker = dw.DeliveryWorker(list_client, preparer, PROFILE_ID)

        first = worker.poll_once()
        second = worker.poll_once()

        self.assertEqual(first.prepared_count, 1)
        self.assertEqual(first.reused_count, 0)
        self.assertEqual(second.prepared_count, 0)
        self.assertEqual(second.reused_count, 1)
        self.assertEqual(second.failed_count, 0)
        self.assertEqual(len(preparer.calls), 1)
        self.assertEqual(len(installer.get_calls), 1)
        call = installer.get_calls[0]
        self.assertEqual(call["book_id"], "book-d-001")
        self.assertEqual(call["edition_id"], "edition-d-001")
        self.assertEqual(call["pack_revision"], 1)
        self.assertIs(call["verify"], True)
        self.assertEqual(worker.cached_delivery_ids, ("d-001",))

    def test_lost_or_corrupt_install_invalidates_cache_and_reprepares(self):
        installer = FakeInstaller()
        preparer = FakePreparer(installer)
        list_client = FakeListClient(
            [
                make_page([make_item("d-001")], None),
                make_page([make_item("d-001")], None),
                make_page([make_item("d-001")], None),
                make_page([make_item("d-001")], None),
            ]
        )
        worker = dw.DeliveryWorker(list_client, preparer, PROFILE_ID)

        worker.poll_once()

        # Lost installation: get_installed returns None.
        key = ("book-d-001", "edition-d-001", 1)
        del installer.installed[key]
        second = worker.poll_once()

        self.assertEqual(second.prepared_count, 1)
        self.assertEqual(second.reused_count, 0)
        self.assertEqual(second.failed_count, 0)
        self.assertEqual(len(preparer.calls), 2)

        # Corrupted installation: verifier returns a different digest.
        installer.installed[key] = FakeInstalled(
            book_id="book-d-001",
            edition_id="edition-d-001",
            pack_revision=1,
            content_digest="corrupted-digest",
        )
        third = worker.poll_once()

        self.assertEqual(third.prepared_count, 1)
        self.assertEqual(third.reused_count, 0)
        self.assertEqual(len(preparer.calls), 3)

        # The re-prepared good installation is reused again.
        fourth = worker.poll_once()

        self.assertEqual(fourth.prepared_count, 0)
        self.assertEqual(fourth.reused_count, 1)
        self.assertEqual(len(preparer.calls), 3)
        self.assertTrue(all(call["verify"] for call in installer.get_calls))

    def test_verifier_error_invalidates_cache_and_reprepares(self):
        installer = FakeInstaller()
        preparer = FakePreparer(installer)
        list_client = FakeListClient(
            [
                make_page([make_item("d-001")], None),
                make_page([make_item("d-001")], None),
            ]
        )
        worker = dw.DeliveryWorker(list_client, preparer, PROFILE_ID)
        worker.poll_once()
        key = ("book-d-001", "edition-d-001", 1)
        installer.raise_for[key] = OSError("SENSITIVE-OS-TEXT")

        result = worker.poll_once()

        self.assertEqual(result.prepared_count, 1)
        self.assertEqual(result.reused_count, 0)
        self.assertEqual(result.failed_count, 0)
        self.assertEqual(len(preparer.calls), 2)

    def test_cache_cleanup_only_after_complete_listing_and_never_disk(self):
        installer = FakeInstaller()
        preparer = FakePreparer(installer)
        list_client = FakeListClient(
            [
                make_page([make_item("d-001"), make_item("d-002")], None),
                dl.NetworkError("network failed"),
                make_page([make_item("d-002")], None),
                make_page([make_item("d-001")], None),
            ]
        )
        worker = dw.DeliveryWorker(list_client, preparer, PROFILE_ID)

        first = worker.poll_once()
        self.assertEqual(first.prepared_count, 2)
        self.assertEqual(worker.cached_delivery_ids, ("d-001", "d-002"))

        failed = worker.poll_once()
        self.assertFalse(failed.complete)
        self.assertEqual(failed.list_error, "network_error")
        self.assertEqual(failed.cache_size, 2)
        self.assertEqual(worker.cached_delivery_ids, ("d-001", "d-002"))
        self.assertEqual(len(preparer.calls), 2)

        narrowed = worker.poll_once()
        self.assertTrue(narrowed.complete)
        self.assertEqual(narrowed.reused_count, 1)
        self.assertEqual(narrowed.prepared_count, 0)
        self.assertEqual(worker.cached_delivery_ids, ("d-002",))
        # Installed revisions on disk remain present; only the memory marker
        # for d-001 was cleared.
        self.assertIn(("book-d-001", "edition-d-001", 1), installer.installed)
        self.assertIn(("book-d-002", "edition-d-002", 1), installer.installed)
        self.assertEqual(preparer.installed_by_delivery["d-001"].content_digest, "digest-d-001")

        reappeared = worker.poll_once()
        self.assertTrue(reappeared.complete)
        self.assertEqual(reappeared.prepared_count, 1)
        self.assertEqual(reappeared.reused_count, 0)
        self.assertEqual(
            [call[0] for call in preparer.calls],
            ["d-001", "d-002", "d-001"],
        )

    def test_pack_change_for_same_delivery_is_not_reused(self):
        installer = FakeInstaller()
        preparer = FakePreparer(installer)
        list_client = FakeListClient(
            [
                make_page([make_item("d-001", "pack-a")], None),
                make_page([make_item("d-001", "pack-b")], None),
            ]
        )
        worker = dw.DeliveryWorker(list_client, preparer, PROFILE_ID)

        worker.poll_once()
        result = worker.poll_once()

        self.assertEqual(result.prepared_count, 1)
        self.assertEqual(result.reused_count, 0)
        self.assertEqual(
            preparer.calls,
            [
                ("d-001", PROFILE_ID, "pack-a"),
                ("d-001", PROFILE_ID, "pack-b"),
            ],
        )


class RunAndArgumentTests(unittest.TestCase):
    def test_run_does_not_poll_when_stop_event_is_preset(self):
        installer = FakeInstaller()
        preparer = FakePreparer(installer)
        list_client = FakeListClient([make_page([make_item("d-001")], None)])
        worker = dw.DeliveryWorker(list_client, preparer, PROFILE_ID)
        stop_event = FakeStopEvent(set_immediately=True)

        result = worker.run(stop_event, 5.0)

        self.assertIsNone(result)
        self.assertEqual(list_client.calls, [])
        self.assertEqual(preparer.calls, [])
        self.assertEqual(stop_event.waits, [])

    def test_run_sleeps_with_stop_event_wait_and_wakes(self):
        installer = FakeInstaller()
        preparer = FakePreparer(installer)
        list_client = FakeListClient([make_page([make_item("d-001")], None)])
        worker = dw.DeliveryWorker(list_client, preparer, PROFILE_ID)
        stop_event = FakeStopEvent(stop_on_wait=True)

        result = worker.run(stop_event, 2.5)

        self.assertIsNotNone(result)
        self.assertTrue(result.complete)
        self.assertEqual(result.prepared_count, 1)
        self.assertEqual(stop_event.waits, [2.5])
        self.assertEqual(len(list_client.calls), 1)

    def test_run_exits_without_waiting_when_stop_set_during_poll(self):
        installer = FakeInstaller()
        preparer = FakePreparer(installer)
        stop_event = FakeStopEvent()

        def stopping_response(profile_id, cursor, limit):
            stop_event.set()
            return make_page([make_item("d-001")], None)

        list_client = FakeListClient([stopping_response])
        worker = dw.DeliveryWorker(list_client, preparer, PROFILE_ID)

        result = worker.run(stop_event, 30.0)

        self.assertIsNotNone(result)
        # The final page request itself was allowed to finish, so the list is
        # complete, but no preparation starts after the stop is observed.
        self.assertTrue(result.complete)
        self.assertTrue(result.stopped)
        self.assertFalse(result.ok)
        self.assertEqual(result.prepared_count, 0)
        self.assertEqual(result.error_categories, {"stopped": 1})
        self.assertEqual(preparer.calls, [])
        self.assertEqual(stop_event.waits, [])
        self.assertEqual(len(list_client.calls), 1)

    def test_run_stops_between_pagination_requests_without_next_call(self):
        installer = FakeInstaller()
        preparer = FakePreparer(installer)
        list_client = FakeListClient(
            [make_page([make_item("d-009")], None)]
        )
        worker = dw.DeliveryWorker(list_client, preparer, PROFILE_ID)
        self.assertTrue(worker.poll_once().ok)
        self.assertEqual(worker.cached_delivery_ids, ("d-009",))
        preparer.calls.clear()

        stop_event = FakeStopEvent()

        def stopping_first_page(profile_id, cursor, limit):
            stop_event.set()
            return make_page([make_item("d-001")], "c2")

        list_client.responses.extend(
            [
                stopping_first_page,
                make_page([make_item("d-002")], None),
            ]
        )

        result = worker.run(stop_event, 30.0)

        self.assertIsNotNone(result)
        self.assertFalse(result.complete)
        self.assertEqual(result.list_error, "stopped")
        self.assertTrue(result.stopped)
        self.assertFalse(result.ok)
        self.assertEqual(result.listed_count, 0)
        self.assertEqual(result.prepared_count, 0)
        self.assertFalse(any(f.delivery_id for f in result.failures))
        # Only the seeded poll and the first page of the stopped poll ran.
        self.assertEqual(len(list_client.calls), 2)
        self.assertEqual(preparer.calls, [])
        self.assertEqual(worker.cached_delivery_ids, ("d-009",))
        self.assertEqual(stop_event.waits, [])

    def test_run_stops_between_two_preparations_without_second_prepare(self):
        installer = FakeInstaller()
        stop_event = FakeStopEvent()

        class StoppingPreparer(FakePreparer):
            def prepare(self, delivery_id, profile_id, pack_id):
                result = super().prepare(delivery_id, profile_id, pack_id)
                if delivery_id == "d-001":
                    stop_event.set()
                return result

        preparer = StoppingPreparer(installer)
        list_client = FakeListClient(
            [make_page([make_item("d-009")], None)]
        )
        worker = dw.DeliveryWorker(list_client, preparer, PROFILE_ID)
        self.assertTrue(worker.poll_once().ok)
        self.assertEqual(worker.cached_delivery_ids, ("d-009",))

        list_client.responses.append(
            make_page([make_item("d-001"), make_item("d-002")], None)
        )

        result = worker.run(stop_event, 30.0)

        self.assertIsNotNone(result)
        # The list itself finished; preparation stopped after the first item.
        self.assertTrue(result.complete)
        self.assertTrue(result.stopped)
        self.assertFalse(result.ok)
        self.assertEqual(result.listed_count, 2)
        self.assertEqual(result.prepared_count, 1)
        self.assertEqual(result.reused_count, 0)
        self.assertEqual(result.failed_count, 0)
        self.assertEqual(result.error_categories, {"stopped": 1})
        self.assertEqual(
            preparer.calls,
            [
                ("d-009", PROFILE_ID, "pack-1"),
                ("d-001", PROFILE_ID, "pack-1"),
            ],
        )
        # The new success is recorded, and the existing marker is not cleared
        # because the poll stopped before its final cleanup step.
        self.assertEqual(
            worker.cached_delivery_ids, ("d-001", "d-009")
        )
        self.assertEqual(stop_event.waits, [])

    def test_run_rejects_invalid_interval_and_stop_event(self):
        preparer = FakePreparer()
        list_client = FakeListClient()
        worker = dw.DeliveryWorker(list_client, preparer, PROFILE_ID)
        for interval in (0, -1, float("nan"), float("inf"), True, "5", None):
            with self.subTest(interval=interval):
                with self.assertRaises(dw.InvalidWorkerArgumentError):
                    worker.run(FakeStopEvent(), interval)
        self.assertEqual(list_client.calls, [])
        for bad_event in (None, object(), SimpleNamespace(is_set=lambda: False)):
            with self.subTest(stop_event=type(bad_event).__name__):
                with self.assertRaises(dw.InvalidWorkerArgumentError):
                    worker.run(bad_event, 5.0)
        self.assertEqual(list_client.calls, [])

    def test_constructor_rejects_invalid_dependencies_and_arguments(self):
        list_client = FakeListClient()
        preparer = FakePreparer()
        bad_dependency_cases = [
            (object(), preparer, PROFILE_ID),
            (list_client, object(), PROFILE_ID),
            (list_client, preparer, ""),
            (list_client, preparer, "has space"),
            (list_client, preparer, None),
            (list_client, preparer, 123),
        ]
        for client_arg, preparer_arg, profile_arg in bad_dependency_cases:
            with self.subTest(
                client=type(client_arg).__name__,
                preparer=type(preparer_arg).__name__,
                profile=profile_arg,
            ):
                with self.assertRaises(dw.InvalidWorkerArgumentError):
                    dw.DeliveryWorker(
                        client_arg, preparer_arg, profile_arg
                    )
        self.assertEqual(list_client.calls, [])
        self.assertEqual(preparer.calls, [])

        invalid_keywords = [
            {"max_pages": 0},
            {"max_pages": True},
            {"max_pages": "3"},
            {"page_limit": 0},
            {"page_limit": 101},
            {"page_limit": True},
            {"installer": object()},
            {"reporter": object()},
        ]
        for keywords in invalid_keywords:
            with self.subTest(keywords=keywords):
                with self.assertRaises(dw.InvalidWorkerArgumentError):
                    dw.DeliveryWorker(
                        list_client, preparer, PROFILE_ID, **keywords
                    )
        self.assertEqual(list_client.calls, [])
        self.assertEqual(preparer.calls, [])

    def test_keyword_dependency_aliases_are_supported(self):
        installer = FakeInstaller()
        preparer = FakePreparer(installer)
        list_client = FakeListClient([make_page([make_item("d-001")], None)])
        worker = dw.DeliveryWorker(
            client=list_client,
            delivery_preparer=preparer,
            profile_id=PROFILE_ID,
        )
        result = worker.poll_once()
        self.assertTrue(result.ok)
        self.assertEqual(preparer.calls, [("d-001", PROFILE_ID, "pack-1")])


def invoke_main(argv, env):
    stdout = io.StringIO()
    stderr = io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        code = dw.main(argv, env=env)
    return code, stdout.getvalue(), stderr.getvalue()


class CliTests(unittest.TestCase):
    def _base_args(self, base_url="https://api.example.test"):
        return [
            "--base-url",
            base_url,
            "--profile-id",
            PROFILE_ID,
            "--cache-dir",
            str(Path(tempfile.gettempdir()) / "delivery-worker-test" / "cache"),
            "--library-root",
            str(Path(tempfile.gettempdir()) / "delivery-worker-test" / "library"),
        ]

    def test_cli_configuration_error_does_not_echo_token(self):
        secret = "SECRET-TOKEN-CONFIG-12345"
        code, out, err = invoke_main(
            self._base_args("http://insecure.example.test"),
            {dw.ENV_TOKEN_VAR: secret},
        )
        self.assertNotEqual(code, 0)
        combined = out + err
        self.assertNotIn(secret, combined)
        self.assertIn("invalid_configuration", combined)

    def test_cli_missing_token_is_safe(self):
        code, out, err = invoke_main(
            self._base_args() + ["--once"], {}
        )
        self.assertEqual(code, 2)
        combined = out + err
        self.assertIn("missing_token", combined)
        self.assertNotIn("Traceback", combined)

    def test_cli_invalid_token_value_is_not_echoed(self):
        secret = "SECRET-TOKEN-BAD with-space"
        code, out, err = invoke_main(
            self._base_args() + ["--once"],
            {dw.ENV_TOKEN_VAR: secret},
        )
        self.assertEqual(code, 2)
        combined = out + err
        self.assertIn("invalid_token", combined)
        self.assertNotIn(secret, combined)
        self.assertNotIn("SECRET-TOKEN-BAD", combined)

    def test_cli_rejects_unknown_token_option_without_echoing_secret(self):
        secret = "SECRET-TOKEN-ARGUMENT-999"
        code, out, err = invoke_main(
            self._base_args() + ["--token", secret],
            {dw.ENV_TOKEN_VAR: "REAL-TOKEN-VALUE"},
        )
        self.assertEqual(code, 2)
        combined = out + err
        self.assertIn("invalid_arguments", combined)
        self.assertNotIn(secret, combined)

    def test_cli_invalid_numeric_arguments_are_safe(self):
        token = "VALID-TOKEN-SECRET-XYZ"
        cases = [
            ["--interval", "0"],
            ["--interval", "-1"],
            ["--interval", "nan"],
            ["--interval", "inf"],
            ["--timeout", "0"],
            ["--timeout", "nan"],
            ["--max-pages", "0"],
            ["--max-pages", "-2"],
            ["--page-limit", "0"],
            ["--page-limit", "101"],
        ]
        for extra in cases:
            with self.subTest(extra=extra):
                code, out, err = invoke_main(
                    self._base_args() + ["--once"] + extra,
                    {dw.ENV_TOKEN_VAR: token},
                )
                self.assertEqual(code, 2)
                combined = out + err
                self.assertIn("error:", combined)
                self.assertNotIn(token, combined)
                self.assertNotIn("Traceback", combined)

    def test_cli_list_failure_prints_only_counts_and_categories(self):
        secret = "SECRET-TOKEN-RUNTIME-777"
        body_secret = "SENSITIVE-RESPONSE-BODY-888"

        class ExplodingListClient:
            def __init__(self, base_url, token_provider, timeout=None):
                self.token_provider = token_provider
                self.timeout = timeout

            def list_deliveries(self, profile_id, cursor=None, limit=50):
                token = self.token_provider()
                raise dl.NetworkError(
                    "failure token=" + token + " body=" + body_secret
                )

        class FakePackInstaller:
            def __init__(self, root):
                self.root = root

            def get_installed(self, *args, **kwargs):
                return None

        class FakeClient:
            def __init__(self, *args, **kwargs):
                pass

        class FakeDeliveryPreparer:
            def __init__(self, *args, **kwargs):
                self.installer = args[2]

            def prepare(self, delivery_id, profile_id, pack_id):
                raise AssertionError("prepare must not run after list failure")

        with contextlib.ExitStack() as stack:
            stack.enter_context(
                mock.patch.object(
                    dw, "DeliveryListClient", ExplodingListClient
                )
            )
            for name, value in (
                ("PackInstaller", FakePackInstaller),
                ("PackManifestClient", FakeClient),
                ("AssetDownloader", FakeClient),
                ("DeliveryAckClient", FakeClient),
                ("DeliveryPreparer", FakeDeliveryPreparer),
            ):
                stack.enter_context(mock.patch.object(dw, name, value))
            code, out, err = invoke_main(
                self._base_args() + ["--once", "--timeout", "2.5"],
                {dw.ENV_TOKEN_VAR: secret},
            )

        self.assertEqual(code, 1)
        combined = out + err
        self.assertNotIn(secret, combined)
        self.assertNotIn(body_secret, combined)
        self.assertNotIn("Traceback", combined)
        self.assertIn("complete=0", out)
        self.assertIn("list_error=network_error", out)
        self.assertIn("listed=0", out)
        self.assertIn("failed=0", out)

    def test_cli_item_failure_redacts_message_and_keeps_counts(self):
        token = "SECRET-TOKEN-ITEM-555"
        body_secret = "SENSITIVE-PREP-MESSAGE-444"

        class OneItemListClient:
            def __init__(self, base_url, token_provider, timeout=None):
                self.timeout = timeout

            def list_deliveries(self, profile_id, cursor=None, limit=50):
                return make_page([make_item("d-001")], None)

        class FakePackInstaller:
            def __init__(self, root):
                pass

            def get_installed(self, *args, **kwargs):
                return None

        class FakeClient:
            def __init__(self, *args, **kwargs):
                pass

        class FailingPreparer:
            def __init__(self, *args, **kwargs):
                self.installer = args[2]

            def prepare(self, delivery_id, profile_id, pack_id):
                raise RuntimeError(
                    "token=" + token + " body=" + body_secret
                )

        with contextlib.ExitStack() as stack:
            stack.enter_context(
                mock.patch.object(dw, "DeliveryListClient", OneItemListClient)
            )
            for name, value in (
                ("PackInstaller", FakePackInstaller),
                ("PackManifestClient", FakeClient),
                ("AssetDownloader", FakeClient),
                ("DeliveryAckClient", FakeClient),
                ("DeliveryPreparer", FailingPreparer),
            ):
                stack.enter_context(mock.patch.object(dw, name, value))
            code, out, err = invoke_main(
                self._base_args() + ["--once"],
                {dw.ENV_TOKEN_VAR: token},
            )

        self.assertEqual(code, 1)
        combined = out + err
        self.assertNotIn(token, combined)
        self.assertNotIn(body_secret, combined)
        self.assertIn("complete=1", out)
        self.assertIn("listed=1", out)
        self.assertIn("failed=1", out)
        self.assertIn("unexpected_error", out)


if __name__ == "__main__":
    unittest.main()
