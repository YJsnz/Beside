"""FAM-09: in-memory PN532 identity-card and book-sticker registry.

The registry maps a raw PN532 UID (``bytes`` of length 4, 7, or 10) to
exactly one ``child`` or ``book`` object ID.  It is device-side, purely
in-memory, and uses only the Python standard library.
"""

from __future__ import annotations

from threading import RLock
from typing import NamedTuple

VALID_UID_LENGTHS = (4, 7, 10)
VALID_KINDS = ("child", "book")


class CardBinding(NamedTuple):
    """Immutable result returned when resolving a registered card."""

    kind: str
    object_id: str

    @property
    def card_type(self) -> str:
        """Alias for :attr:`kind`."""
        return self.kind

    @property
    def object_type(self) -> str:
        """Alias for :attr:`kind`."""
        return self.kind

    @property
    def entity_type(self) -> str:
        """Alias for :attr:`kind`."""
        return self.kind

    @property
    def type(self) -> str:
        """Alias for :attr:`kind`."""
        return self.kind

    @property
    def id(self) -> str:
        """Alias for :attr:`object_id`."""
        return self.object_id

    @property
    def entity_id(self) -> str:
        """Alias for :attr:`object_id`."""
        return self.object_id


# Common alternative names for the immutable resolution result.
CardRecord = CardBinding
ResolvedCard = CardBinding


def _validate_uid(uid: bytes, *, name: str = "uid") -> bytes:
    if not isinstance(uid, bytes):
        raise TypeError(
            f"{name} must be raw PN532 UID bytes, got {type(uid).__name__}"
        )
    if len(uid) not in VALID_UID_LENGTHS:
        raise ValueError(
            f"{name} must be 4, 7, or 10 bytes long, got {len(uid)}"
        )
    return uid


def _validate_kind(kind: str) -> str:
    if not isinstance(kind, str):
        raise TypeError(f"kind must be a string, got {type(kind).__name__}")
    if kind not in VALID_KINDS:
        raise ValueError(
            f"kind must be one of {VALID_KINDS!r}, got {kind!r}"
        )
    return kind


def _validate_object_id(object_id: str) -> str:
    if not isinstance(object_id, str):
        raise TypeError(
            f"object_id must be a string, got {type(object_id).__name__}"
        )
    if not object_id or not object_id.strip():
        raise ValueError("object_id must be a non-empty string")
    return object_id


class CardRegistry:
    """In-memory mapping from card UID to a single child or book object.

    A card can be registered only once: re-registering the same card with
    the same kind and object ID is idempotent, while registering it with a
    different kind or a different object ID raises ``ValueError`` without
    changing the registry.
    """

    def __init__(self) -> None:
        self._entries: dict[bytes, CardBinding] = {}
        self._lock = RLock()

    def register(self, uid: bytes, kind: str, object_id: str) -> None:
        """Register *uid* as *kind* (``"child"`` or ``"book"``) for *object_id*.

        All inputs are validated before the registry is inspected or
        changed.  Repeating an identical registration is a no-op.
        """
        validated_uid = _validate_uid(uid)
        validated_kind = _validate_kind(kind)
        validated_object_id = _validate_object_id(object_id)
        binding = CardBinding(validated_kind, validated_object_id)

        with self._lock:
            existing = self._entries.get(validated_uid)
            if existing is None:
                self._entries[validated_uid] = binding
                return
            if existing == binding:
                return
            if existing.kind != binding.kind:
                raise ValueError(
                    f"card {validated_uid.hex()} is already registered as "
                    f"{existing.kind!r}; refusing {validated_kind!r}"
                )
            raise ValueError(
                f"card {validated_uid.hex()} is already registered for "
                f"object {existing.object_id!r}; refusing "
                f"{validated_object_id!r}"
            )

    def resolve(self, uid: bytes) -> CardBinding | None:
        """Return the immutable binding for *uid*, or ``None`` if unknown.

        An invalid UID raises ``TypeError`` or ``ValueError``.  A valid but
        unregistered UID simply returns ``None``.
        """
        validated_uid = _validate_uid(uid)
        with self._lock:
            return self._entries.get(validated_uid)

    def replace(self, old_uid: bytes, new_uid: bytes) -> CardBinding:
        """Atomically move the binding from *old_uid* to *new_uid*.

        The operation succeeds only when *old_uid* is registered and
        *new_uid* is neither registered nor equal to *old_uid*.  On any
        failure a ``ValueError`` or ``TypeError`` is raised and the old
        mapping is left untouched.  On success *old_uid* becomes invalid
        immediately and *new_uid* resolves to the same immutable binding.
        """
        validated_old = _validate_uid(old_uid, name="old_uid")
        validated_new = _validate_uid(new_uid, name="new_uid")

        with self._lock:
            binding = self._entries.get(validated_old)
            if binding is None:
                raise ValueError(
                    f"old card {validated_old.hex()} is not registered"
                )
            if validated_new in self._entries:
                raise ValueError(
                    f"new card {validated_new.hex()} is already registered"
                )

            # Build the replacement off to the side and publish it with a
            # single reference assignment, so a failure cannot lose the old
            # mapping or leave a partially updated registry.
            updated_entries = dict(self._entries)
            updated_entries[validated_new] = updated_entries.pop(validated_old)
            self._entries = updated_entries
            return binding

    def replace_card(self, old_uid: bytes, new_uid: bytes) -> CardBinding:
        """Explicit alias for :meth:`replace`."""
        return self.replace(old_uid, new_uid)

    def change_card(self, old_uid: bytes, new_uid: bytes) -> CardBinding:
        """Explicit alias for :meth:`replace`."""
        return self.replace(old_uid, new_uid)

    def unregister(self, uid: bytes) -> None:
        """Remove *uid* from the registry.

        Raises ``ValueError`` if the valid UID is not registered and
        ``TypeError``/``ValueError`` for an invalid UID; state is unchanged
        on failure.
        """
        validated_uid = _validate_uid(uid)
        with self._lock:
            if validated_uid not in self._entries:
                raise ValueError(
                    f"card {validated_uid.hex()} is not registered"
                )
            del self._entries[validated_uid]

    def remove(self, uid: bytes) -> None:
        """Alias for :meth:`unregister`."""
        self.unregister(uid)

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)

    def __contains__(self, uid: object) -> bool:
        if not isinstance(uid, bytes) or len(uid) not in VALID_UID_LENGTHS:
            return False
        with self._lock:
            return uid in self._entries


__all__ = [
    "CardBinding",
    "CardRecord",
    "CardRegistry",
    "ResolvedCard",
    "VALID_KINDS",
    "VALID_UID_LENGTHS",
]
