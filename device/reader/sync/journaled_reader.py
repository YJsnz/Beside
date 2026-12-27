"""Attach durable reading events to the host's ordinary reader lifecycle."""

from .reader_bridge import ReaderBridge


class JournaledReader:
    """Delegate reader capabilities while journaling actual reading activity.

    Resume choices are resolved before playback. Demonstration replays bypass
    the bridge's reading step so they never inflate effective time or coverage.
    The caller owns the journal and the reader's close lifecycle.
    """

    def __init__(self, reader, journal, binding, grant_id=None):
        self._reader = reader
        self._bridge = ReaderBridge(reader, journal, profile_id=binding.profile_id,
            pack_id=binding.pack_id, assignment_id=binding.assignment_id,
            family_delivery_id=binding.family_delivery_id, local_grant_id=grant_id)
        if not reader.awaiting_choice:
            self._bridge.start()

    def __getattr__(self, name):
        return getattr(self._reader, name)

    def choose(self, choice):
        if not self._bridge.is_started:
            return self._bridge.start(choice)
        return self._reader.choose(choice)

    def step(self, *, fact_mode="reading"):
        if fact_mode == "demo":
            return self._reader.step(fact_mode="demo")
        if fact_mode != "reading":
            raise ValueError("fact_mode must be reading or demo")
        return self._bridge.step()

    def pause(self):
        return self._bridge.pause()

    def resume(self):
        return self._bridge.resume()

    def record_child_question(self, event_id):
        return self._bridge.record_child_question(event_id)

    def finish(self):
        return self._bridge.finish()

    def close(self):
        self._reader.close()
