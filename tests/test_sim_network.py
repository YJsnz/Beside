"""Tests for SIM-04: shared in-memory outbox and deterministic network sim.

Run from the repository root with either::

    python -m unittest discover -s tests -v
    python tests/test_sim_network.py

No database, real network, hardware, wall clock, or randomness is involved.
"""
from __future__ import annotations

import sys
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from device.reader.sync.outbox import (  # noqa: E402
    Event,
    Outbox,
    OutboxConflictError,
    OutboxEvent,
)
from device.simulator.network import (  # noqa: E402
    FakeReceiver,
    NetworkOfflineError,
    SendFailedError,
    SimulatedNetwork,
    Simulator,
    SyncResult,
    sync_outbox,
)


class OutboxTests(unittest.TestCase):
    def test_event_is_immutable_and_requires_nonempty_fields(self) -> None:
        self.assertIs(OutboxEvent, Event)

        event = Event("e1", {"value": 1})
        with self.assertRaises(FrozenInstanceError):
            event.event_id = "e2"  # type: ignore[misc]
        with self.assertRaises(FrozenInstanceError):
            event.payload = {"value": 2}  # type: ignore[misc]
        self.assertEqual(event.event_id, "e1")
        self.assertEqual(event.payload, {"value": 1})

        for bad_id in ("", "   ", None, 7):
            with self.subTest(bad_id=bad_id):
                with self.assertRaises(ValueError):
                    Event(bad_id, {"value": 1})  # type: ignore[arg-type]

        for bad_payload in (None, "", b"", bytearray(), [], {}, (), set(), frozenset()):
            with self.subTest(bad_payload=bad_payload):
                with self.assertRaises(ValueError):
                    Event("e1", bad_payload)

        # Falsy scalar values are still real, non-empty payloads.
        self.assertEqual(Event("zero", 0).payload, 0)
        self.assertEqual(Event("false", False).payload, False)

    def test_enqueue_forms_and_pending_order(self) -> None:
        outbox = Outbox()
        e1 = Event("e1", {"value": 1})

        self.assertTrue(outbox.enqueue(e1))
        self.assertTrue(outbox.enqueue("e2", {"value": 2}))
        self.assertTrue(outbox.enqueue(event_id="e3", payload={"value": 3}))

        expected = (
            e1,
            Event("e2", {"value": 2}),
            Event("e3", {"value": 3}),
        )
        self.assertEqual(outbox.pending, expected)
        self.assertEqual(outbox.pending(), expected)
        self.assertEqual(outbox.pending, list(expected))
        self.assertEqual(outbox.pending_ids, ("e1", "e2", "e3"))
        self.assertEqual(len(outbox), 3)
        self.assertEqual(list(outbox), list(expected))

    def test_idempotent_duplicate_keeps_original_position(self) -> None:
        outbox = Outbox()
        outbox.enqueue(Event("e1", {"value": 1}))
        outbox.enqueue(Event("e2", {"value": 2}))
        outbox.enqueue(Event("e3", {"value": 3}))

        self.assertFalse(outbox.enqueue(Event("e1", {"value": 1})))
        self.assertFalse(outbox.enqueue("e2", {"value": 2}))
        self.assertEqual(outbox.pending_ids, ("e1", "e2", "e3"))
        self.assertEqual(len(outbox), 3)

    def test_conflicting_payload_for_same_id_is_rejected(self) -> None:
        outbox = Outbox()
        original = Event("e1", {"value": 1})
        outbox.enqueue(original)

        with self.assertRaises(OutboxConflictError) as caught:
            outbox.enqueue(Event("e1", {"value": 2}))
        self.assertIsInstance(caught.exception, ValueError)

        with self.assertRaises(OutboxConflictError):
            outbox.enqueue("e1", "different payload")

        # The rejected event changed nothing, including order and payload.
        self.assertEqual(outbox.pending, [original])
        self.assertEqual(outbox.pending_ids, ("e1",))
        self.assertEqual(outbox.pending[0].payload, {"value": 1})

        # IDs remain known after ack: conflicting reuse is still rejected and
        # an identical re-enqueue stays an idempotent no-op.
        self.assertTrue(outbox.ack("e1"))
        with self.assertRaises(OutboxConflictError):
            outbox.enqueue(Event("e1", {"value": 9}))
        self.assertFalse(outbox.enqueue(Event("e1", {"value": 1})))
        self.assertEqual(outbox.pending_ids, ())

    def test_ack_removes_only_the_matching_pending_event(self) -> None:
        outbox = Outbox()
        events = (Event("e1", "one"), Event("e2", "two"), Event("e3", "three"))
        for event in events:
            outbox.enqueue(event)

        # Unknown, already-removed, empty, and non-string acks are harmless.
        self.assertFalse(outbox.ack("unknown"))
        self.assertFalse(outbox.ack(""))
        self.assertFalse(outbox.ack(None))
        self.assertEqual(outbox.pending_ids, ("e1", "e2", "e3"))

        # Acking one event leaves every other event pending.
        self.assertTrue(outbox.ack("e2"))
        self.assertEqual(outbox.pending_ids, ("e1", "e3"))
        self.assertFalse(outbox.ack("e2"))
        self.assertEqual(outbox.pending_ids, ("e1", "e3"))

        # An event object is matched only by its ID.
        self.assertTrue(outbox.ack(Event("e1", "one")))
        self.assertEqual(outbox.pending_ids, ("e3",))
        self.assertFalse(outbox.ack(Event("e1", "one")))
        self.assertEqual(outbox.pending_ids, ("e3",))

        self.assertTrue(outbox.ack("e3"))
        self.assertEqual(outbox.pending_ids, ())
        self.assertEqual(outbox.pending, ())

    def test_invalid_enqueue_arguments_are_rejected(self) -> None:
        outbox = Outbox()
        with self.assertRaises(TypeError):
            outbox.enqueue()
        with self.assertRaises(TypeError):
            outbox.enqueue("e1")  # payload missing
        with self.assertRaises(ValueError):
            outbox.enqueue("", "payload")
        with self.assertRaises(ValueError):
            outbox.enqueue("e1", None)
        self.assertEqual(len(outbox), 0)

    def test_nested_payload_mutations_do_not_affect_stored_snapshots(self) -> None:
        outbox = Outbox()
        original = {"duration": 1, "nested": {"items": [1, {"flag": True}]}}
        payload = {"duration": 1, "nested": {"items": [1, {"flag": True}]}}
        outbox.enqueue("a", payload)

        # Mutating the caller's nested objects after enqueue has no effect.
        payload["duration"] = 2
        payload["nested"]["items"].append(3)
        payload["nested"]["items"][1]["flag"] = False

        self.assertEqual(outbox.pending[0].payload, original)
        self.assertFalse(outbox.enqueue("a", original))
        with self.assertRaises(OutboxConflictError):
            outbox.enqueue("a", payload)

        # Mutating an accessed payload has no effect on pending or seen state.
        accessed = outbox.pending[0].payload
        accessed["duration"] = 99
        accessed["nested"]["items"].append(4)
        accessed["nested"]["items"][1]["flag"] = False
        self.assertEqual(outbox.pending[0].payload, original)
        self.assertFalse(outbox.enqueue("a", original))

        # After ack, conflicts are still detected against the original snapshot.
        self.assertTrue(outbox.ack("a"))
        with self.assertRaises(OutboxConflictError):
            outbox.enqueue("a", payload)
        with self.assertRaises(OutboxConflictError):
            outbox.enqueue("a", {"duration": 2})
        self.assertFalse(outbox.enqueue("a", original))
        self.assertEqual(outbox.pending_ids, ())

        # An Event itself snapshots nested payload data at construction and
        # returns a fresh defensive copy on every payload access.
        event_source = {"nested": {"items": [1]}}
        event = Event("e1", event_source)
        event_source["nested"]["items"].append(2)
        self.assertEqual(event.payload, {"nested": {"items": [1]}})
        first_access = event.payload
        first_access["nested"]["items"].append(3)
        self.assertEqual(event.payload, {"nested": {"items": [1]}})
        self.assertIsNot(first_access, event.payload)

    def test_payload_rejects_unsupported_or_cyclic_json_data(self) -> None:
        cyclic: list[object] = []
        cyclic.append(cyclic)
        for bad_payload in (
            {"nested": {1, 2}},
            {"nested": object()},
            {"nested": b"bytes"},
            {1: "non-string key"},
            [float("nan")],
            [float("inf")],
            cyclic,
        ):
            with self.subTest(bad_payload=bad_payload):
                with self.assertRaises(ValueError):
                    Event("e1", bad_payload)


class FakeReceiverTests(unittest.TestCase):
    def test_receiver_deduplicates_by_event_id(self) -> None:
        receiver = FakeReceiver()
        first = Event("e1", {"value": 1})

        self.assertEqual(receiver.receive(first), "e1")
        # Same ID is a duplicate even when the payload is equal or different:
        # deduplication is strictly by event ID, and the first copy is kept.
        self.assertEqual(receiver.receive(Event("e1", {"value": 1})), "e1")
        self.assertEqual(receiver.receive(Event("e1", {"value": 99})), "e1")
        self.assertEqual(receiver.receive(Event("e2", {"value": 2})), "e2")

        self.assertEqual(receiver.event_ids, ("e1", "e2"))
        self.assertEqual(receiver.events, (first, Event("e2", {"value": 2})))
        self.assertEqual(receiver.get("e1"), first)
        self.assertIsNone(receiver.get("missing"))
        self.assertIn("e1", receiver)
        self.assertEqual(len(receiver), 2)
        self.assertEqual(receiver.receive_count, 4)
        self.assertEqual(receiver.duplicate_count, 2)
        self.assertEqual(receiver.duplicate_ids, ["e1", "e1"])

    def test_receiver_stores_nested_payload_snapshots(self) -> None:
        receiver = FakeReceiver()
        payload = {"nested": {"items": [1]}}
        source = Event("e1", payload)
        receiver.receive(source)
        payload["nested"]["items"].append(2)
        source_access = source.payload
        source_access["nested"]["items"].append(3)

        stored = receiver.get("e1")
        self.assertIsNotNone(stored)
        assert stored is not None
        self.assertEqual(stored.payload, {"nested": {"items": [1]}})
        stored_access = stored.payload
        stored_access["nested"]["items"].append(4)
        self.assertEqual(receiver.get("e1").payload, {"nested": {"items": [1]}})
        self.assertEqual(receiver.events[0].payload, {"nested": {"items": [1]}})

        # Event-like objects are snapshotted on receipt rather than retained.
        class Carrier:
            event_id = "e2"

            def __init__(self, value: object) -> None:
                self.payload = value

        carrier_payload = {"nested": {"items": [1]}}
        receiver.receive(Carrier(carrier_payload))
        carrier_payload["nested"]["items"].append(2)
        self.assertEqual(
            receiver.get("e2").payload, {"nested": {"items": [1]}}
        )


class SyncSimulatorTests(unittest.TestCase):
    def test_offline_enqueue_retains_all_then_reconnect_syncs_in_order(self) -> None:
        sim = Simulator(online=False)
        events = (
            Event("e1", {"value": 1}),
            Event("e2", {"value": 2}),
            Event("e3", {"value": 3}),
        )
        for event in events:
            self.assertTrue(sim.enqueue(event))

        self.assertEqual(sim.pending, events)
        self.assertEqual(sim.receiver.event_ids, ())
        self.assertFalse(sim.online)

        # Direct send while offline fails and does not reach the receiver.
        with self.assertRaises(NetworkOfflineError):
            sim.send(events[0])
        self.assertEqual(sim.receiver.event_ids, ())

        offline = sim.sync()
        self.assertTrue(offline.offline)
        self.assertEqual(offline.acknowledged, ())
        self.assertEqual(offline.failed, ())
        self.assertEqual(offline.remaining, ("e1", "e2", "e3"))
        self.assertEqual(sim.outbox.pending_ids, ("e1", "e2", "e3"))
        self.assertEqual(sim.receiver.event_ids, ())
        self.assertEqual(sim.send_attempts, 0)

        sim.reconnect()
        self.assertTrue(sim.online)
        online = sim.sync()

        self.assertFalse(online.offline)
        self.assertEqual(online.acknowledged, ("e1", "e2", "e3"))
        self.assertEqual(online.failed, ())
        self.assertEqual(online.lost_acks, ())
        self.assertEqual(online.remaining, ())
        self.assertTrue(online.complete)
        self.assertEqual(sim.outbox.pending_ids, ())
        self.assertEqual(len(sim.outbox), 0)
        self.assertEqual(sim.receiver.events, events)
        self.assertEqual(sim.receiver.event_ids, ("e1", "e2", "e3"))
        self.assertEqual(sim.send_attempts, 3)

    def test_lost_ack_then_retry_deduplicates_at_receiver(self) -> None:
        receiver = FakeReceiver()
        network = SimulatedNetwork(receiver, drop_ack_ids=("e1",))
        outbox = Outbox()
        e1 = Event("e1", {"value": 1})
        e2 = Event("e2", {"value": 2})
        outbox.enqueue(e1)
        outbox.enqueue(e2)

        first = sync_outbox(outbox, network)
        self.assertEqual(first.acknowledged, ("e2",))
        self.assertEqual(first.lost_acks, ("e1",))
        self.assertEqual(first.ignored_acks, ())
        self.assertEqual(first.failed, ())
        self.assertFalse(first.offline)
        self.assertEqual(first.remaining, ("e1",))
        # e1 was delivered even though its ack was lost; e2 was acked.
        self.assertEqual(outbox.pending_ids, ("e1",))
        self.assertEqual(receiver.event_ids, ("e1", "e2"))
        self.assertEqual(network.lost_acks, 1)
        self.assertEqual(receiver.duplicate_count, 0)

        retry = sync_outbox(outbox, network)
        self.assertEqual(retry.acknowledged, ("e1",))
        self.assertEqual(retry.lost_acks, ())
        self.assertEqual(retry.failed, ())
        self.assertEqual(retry.remaining, ())
        self.assertEqual(outbox.pending_ids, ())
        self.assertEqual(receiver.event_ids, ("e1", "e2"))
        self.assertEqual(len(receiver), 2)
        self.assertEqual(receiver.duplicate_count, 1)
        self.assertEqual(receiver.duplicate_ids, ["e1"])
        self.assertEqual(receiver.events, (e1, e2))
        self.assertEqual(network.delivered, 3)
        self.assertEqual(network.lost_acks, 1)

    def test_sync_preserves_insertion_order(self) -> None:
        outbox = Outbox()
        events = (
            Event("e3", {"value": 3}),
            Event("e1", {"value": 1}),
            Event("e2", {"value": 2}),
        )
        for event in events:
            outbox.enqueue(event)

        # Duplicate of an earlier event is idempotent and does not move it.
        self.assertFalse(outbox.enqueue(Event("e1", {"value": 1})))
        self.assertEqual(outbox.pending_ids, ("e3", "e1", "e2"))

        sim = Simulator(outbox)
        result = sim.sync()

        self.assertEqual(result.acknowledged, ("e3", "e1", "e2"))
        self.assertEqual(result.remaining, ())
        self.assertEqual(sim.receiver.event_ids, ("e3", "e1", "e2"))
        self.assertEqual(sim.receiver.events, events)

    def test_unknown_or_mismatched_ack_removes_nothing(self) -> None:
        outbox = Outbox()
        outbox.enqueue(Event("e1", "one"))
        outbox.enqueue(Event("e2", "two"))

        # Unknown ack against the outbox directly.
        self.assertFalse(outbox.ack("ghost"))
        self.assertEqual(outbox.pending_ids, ("e1", "e2"))

        class WrongAckNetwork:
            """Returns an ack for another pending event, then an unknown ID."""

            online = True

            def send(self, event: Event) -> str:
                if event.event_id == "e1":
                    return "e2"  # would remove e2 without a matching-ID check
                return "ghost"

        result = sync_outbox(outbox, WrongAckNetwork())
        self.assertEqual(result.acknowledged, ())
        self.assertEqual(result.ignored_acks, ("e2", "ghost"))
        self.assertEqual(result.failed, ())
        self.assertEqual(result.remaining, ("e1", "e2"))
        self.assertEqual(outbox.pending_ids, ("e1", "e2"))

    def test_failed_send_retains_unacked_and_partial_failure_continues(self) -> None:
        sim = Simulator()
        sim.enqueue(Event("e1", {"value": 1}))
        sim.enqueue(Event("e2", {"value": 2}))
        sim.enqueue(Event("e3", {"value": 3}))

        sim.fail_next_send("e2")
        first = sim.sync()

        # e1 and e3 are acknowledged; only failed e2 stays pending.
        self.assertEqual(first.acknowledged, ("e1", "e3"))
        self.assertEqual(first.failed, ("e2",))
        self.assertEqual(first.lost_acks, ())
        self.assertEqual(first.offline, False)
        self.assertEqual(first.remaining, ("e2",))
        self.assertEqual(sim.outbox.pending_ids, ("e2",))
        self.assertEqual(sim.receiver.event_ids, ("e1", "e3"))
        self.assertEqual(sim.send_attempts, 3)
        self.assertEqual(sim.failed_sends, 1)

        # Retry delivers only the previously failed event.
        second = sim.sync()
        self.assertEqual(second.acknowledged, ("e2",))
        self.assertEqual(second.failed, ())
        self.assertEqual(second.remaining, ())
        self.assertEqual(sim.outbox.pending_ids, ())
        self.assertEqual(sim.receiver.event_ids, ("e1", "e3", "e2"))

    def test_persistent_send_failure_until_allowed(self) -> None:
        sim = Simulator(fail_send_ids=("e1",))
        sim.enqueue(Event("e1", {"value": 1}))
        sim.enqueue(Event("e2", {"value": 2}))

        first = sim.sync()
        self.assertEqual(first.acknowledged, ("e2",))
        self.assertEqual(first.failed, ("e1",))
        self.assertEqual(first.remaining, ("e1",))
        self.assertEqual(sim.outbox.pending_ids, ("e1",))
        self.assertEqual(sim.receiver.event_ids, ("e2",))

        retry = sim.sync()
        self.assertEqual(retry.acknowledged, ())
        self.assertEqual(retry.failed, ("e1",))
        self.assertEqual(retry.remaining, ("e1",))
        self.assertEqual(sim.outbox.pending_ids, ("e1",))

        sim.allow_send("e1")
        final = sim.sync()
        self.assertEqual(final.acknowledged, ("e1",))
        self.assertEqual(final.remaining, ())
        self.assertEqual(sim.receiver.event_ids, ("e2", "e1"))
        self.assertEqual(sim.outbox.pending_ids, ())

    def test_offline_mid_sync_stops_and_keeps_unacked_events(self) -> None:
        class DisconnectAfterFirstSend(SimulatedNetwork):
            def __init__(self) -> None:
                super().__init__()
                self._tripped = False

            def send(self, event: Event) -> str | None:
                ack = super().send(event)
                if not self._tripped:
                    self._tripped = True
                    self.go_offline()
                return ack

        network = DisconnectAfterFirstSend()
        outbox = Outbox()
        for event_id in ("e1", "e2", "e3"):
            outbox.enqueue(Event(event_id, {"value": event_id}))

        first = sync_outbox(outbox, network)
        self.assertTrue(first.offline)
        self.assertEqual(first.acknowledged, ("e1",))
        self.assertEqual(first.failed, ())
        self.assertEqual(first.remaining, ("e2", "e3"))
        self.assertEqual(outbox.pending_ids, ("e2", "e3"))
        self.assertEqual(network.receiver.event_ids, ("e1",))

        network.go_online()
        second = sync_outbox(outbox, network)
        self.assertFalse(second.offline)
        self.assertEqual(second.acknowledged, ("e2", "e3"))
        self.assertEqual(second.remaining, ())
        self.assertEqual(outbox.pending_ids, ())
        self.assertEqual(network.receiver.event_ids, ("e1", "e2", "e3"))

    def test_empty_sync_is_a_noop_and_failed_direct_send_does_not_deliver(self) -> None:
        sim = Simulator()
        empty = sim.sync()
        self.assertEqual(empty, SyncResult(remaining=()))
        self.assertEqual(sim.send_attempts, 0)

        event = Event("e1", {"value": 1})
        sim.enqueue(event)
        sim.fail_next_send()
        with self.assertRaises(SendFailedError):
            sim.send(event)
        self.assertEqual(sim.receiver.event_ids, ())
        self.assertEqual(sim.outbox.pending_ids, ("e1",))

        result = sim.sync()
        self.assertEqual(result.acknowledged, ("e1",))
        self.assertEqual(result.remaining, ())
        self.assertEqual(sim.receiver.event_ids, ("e1",))

    def test_scenario_is_deterministic(self) -> None:
        def run_scenario() -> tuple[object, ...]:
            sim = Simulator(online=False, drop_ack_ids=("e2",))
            for index in range(1, 4):
                sim.enqueue(Event(f"e{index}", {"value": index}))

            offline = sim.sync()
            sim.go_online()
            sim.fail_next_send("e3")

            first = sim.sync()
            second = sim.sync()
            third = sim.sync()
            return (
                offline.offline,
                offline.remaining,
                first.acknowledged,
                first.lost_acks,
                first.failed,
                first.remaining,
                second.acknowledged,
                second.remaining,
                third,
                sim.receiver.event_ids,
                tuple(sim.outbox.pending_ids),
                sim.receiver.duplicate_count,
                sim.send_attempts,
                sim.delivered,
                sim.failed_sends,
                sim.lost_acks,
            )

        self.assertEqual(run_scenario(), run_scenario())

        offline, remaining, acked1, lost1, failed1, remain1, acked2, remain2, third, ids, pending, dups, attempts, delivered, failed_sends, lost_acks = run_scenario()
        self.assertTrue(offline)
        self.assertEqual(remaining, ("e1", "e2", "e3"))
        self.assertEqual(acked1, ("e1",))
        self.assertEqual(lost1, ("e2",))
        self.assertEqual(failed1, ("e3",))
        self.assertEqual(remain1, ("e2", "e3"))
        self.assertEqual(acked2, ("e2", "e3"))
        self.assertEqual(remain2, ())
        self.assertEqual(third, SyncResult(remaining=()))
        self.assertEqual(ids, ("e1", "e2", "e3"))
        self.assertEqual(pending, ())
        self.assertEqual(dups, 1)
        self.assertEqual(attempts, 5)
        self.assertEqual(delivered, 4)
        self.assertEqual(failed_sends, 1)
        self.assertEqual(lost_acks, 1)


if __name__ == "__main__":
    unittest.main()
