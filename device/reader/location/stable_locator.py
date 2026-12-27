"""Conservative temporal confirmation of versioned page observations."""

from dataclasses import dataclass
import math

from .reference_index import PageReference


@dataclass(frozen=True)
class LocationDecision:
    status: str
    reference: PageReference | None = None
    similarity: float = 0.0


class StableLocator:
    """Confirm distinct, close observations before changing the current spread.

    `visibility` is supplied by the camera adapter. It must account for
    occlusion and image quality. Uncertain frames reset the confirmation run.
    """

    def __init__(self, index, version, *, current=None, required_frames=3, max_distance=10,
                 min_margin=4, min_visibility=0.7, max_gap=1.0):
        self.references = index.for_version(version)
        if (type(required_frames) is not int or required_frames < 2 or type(max_distance) is not int
                or not 0 <= max_distance < 64 or type(min_margin) is not int or not 1 <= min_margin <= 64
                or not isinstance(min_visibility, (int, float)) or not 0 < min_visibility <= 1
                or not isinstance(max_gap, (int, float)) or not math.isfinite(max_gap) or max_gap <= 0):
            raise ValueError("invalid localization thresholds")
        if current is not None and current not in self.references:
            raise ValueError("current reference is outside this version")
        self.current = current
        self.required_frames, self.max_distance, self.min_margin = required_frames, max_distance, min_margin
        self.min_visibility, self.max_gap = min_visibility, max_gap
        self._candidate, self._count, self._last_time = None, 0, None

    def _reset(self):
        self._candidate, self._count = None, 0

    def set_current(self, reference):
        """Set an explicitly confirmed position after manual correction."""
        if reference not in self.references:
            raise ValueError("reference is outside this version")
        self.current = reference
        self._reset()
        self._last_time = None

    def observe(self, fingerprint, *, visibility, timestamp):
        if (type(fingerprint) is not int or not 0 <= fingerprint < 2**64
                or isinstance(visibility, bool) or not isinstance(visibility, (int, float))
                or not 0 <= visibility <= 1 or isinstance(timestamp, bool)
                or not isinstance(timestamp, (int, float)) or not math.isfinite(timestamp)):
            raise ValueError("invalid camera observation")
        if self._last_time is not None:
            if timestamp <= self._last_time:
                self._reset()
                return LocationDecision("stale")
            if timestamp - self._last_time > self.max_gap:
                self._reset()
        self._last_time = timestamp
        if visibility < self.min_visibility:
            self._reset()
            return LocationDecision("low_confidence")
        # Several reference images may represent the same spread.
        positions = {}
        for ref in self.references:
            key = (ref.page_start, ref.page_end, ref.segment_ids)
            distance = (ref.fingerprint ^ fingerprint).bit_count()
            if key not in positions or distance < positions[key][0]:
                positions[key] = (distance, ref)
        ranked = sorted(positions.values(), key=lambda item: item[0])
        distance, best = ranked[0]
        score = 1 - distance / 64
        if distance > self.max_distance:
            self._reset()
            return LocationDecision("low_confidence", similarity=score)
        if len(ranked) > 1 and ranked[1][0] - distance < self.min_margin:
            self._reset()
            return LocationDecision("ambiguous", similarity=score)
        if self.current is not None:
            if (best.page_start, best.page_end, best.segment_ids) == (
                    self.current.page_start, self.current.page_end, self.current.segment_ids):
                self._reset()
                return LocationDecision("unchanged", self.current, score)
            if best.page_start > self.current.page_end + 1 or best.page_end < self.current.page_start - 1:
                self._reset()
                return LocationDecision("jump_requires_confirmation", similarity=score)
        key = (best.page_start, best.page_end, best.segment_ids)
        if key == self._candidate:
            self._count += 1
        else:
            self._candidate, self._count = key, 1
        if self._count < self.required_frames:
            return LocationDecision("waiting", similarity=score)
        self.current = best
        self._reset()
        return LocationDecision("confirmed", best, score)
