"""Apply explicitly confirmed location corrections to a reading session."""

from .reference_index import BookVersion


class LocationCorrection:
    def __init__(self, reader, locator, version):
        self.reader, self.locator, self.version = reader, locator, version
        self._check_version()

    def _check_version(self):
        actual = BookVersion(self.reader.book_id, self.reader.edition_id, self.reader.pack_revision)
        if actual != self.version:
            raise ValueError("reader and reference versions differ")

    def apply(self, reference, *, segment_id=None):
        """Apply an explicit user correction to a reference in this book."""
        self._check_version()
        if reference not in self.locator.references:
            raise ValueError("reference is outside this version")
        target = segment_id or reference.segment_ids[0]
        ids = [s["segmentId"] for s in self.reader.manifest["segments"]]
        if target not in reference.segment_ids or target not in ids or self.reader.current_segment_id not in ids:
            raise ValueError("unknown target segment")
        if self.reader.current_segment_id == target:
            self.locator.set_current(reference)
            return False
        was_playing = self.reader.is_playing
        if was_playing:
            self.reader.pause()
        try:
            while self.reader.current_segment_id != target:
                self._check_version()
                current = ids.index(self.reader.current_segment_id)
                move = self.reader.go_next if current < ids.index(target) else self.reader.go_previous
                if not move():
                    raise RuntimeError("reader could not reach target segment")
                if self.reader.is_playing:
                    self.reader.pause()
            self.locator.set_current(reference)
        except BaseException:
            # Leave the reader paused after a failed correction.
            if self.reader.is_playing:
                self.reader.pause()
            raise
        if was_playing:
            self.reader.resume()
        return True

    def apply_decision(self, decision):
        """Apply a stable observation; uncertain or superseded results do nothing."""
        if decision.status != "confirmed" or decision.reference != self.locator.current:
            return False
        return self.apply(decision.reference)
