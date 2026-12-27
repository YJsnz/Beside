"""Stoppable polling entry point for family-plan deliveries.

The worker binds one ``profile_id`` to an injected
:class:`device.reader.library.delivery_list.DeliveryListClient` and an injected
:class:`device.reader.library.delivery_prepare.DeliveryPreparer`.  One poll
enumerates *all* pages of the profile's delivery list, validates the complete
enumeration, and only then prepares each listed delivery sequentially.  The
preparer remains responsible for re-authorizing the manifest, downloading
verified assets, installing the pack, and acknowledging readiness; this module
adds no network, download, installation, acknowledgement, or retry logic of
its own.

Pagination safety
-----------------
* The page count is bounded by ``max_pages``.  A non-``None`` cursor after the
  last allowed page is a safe list error, never an unbounded request loop.
* Cursors are treated as opaque strings.  Repeating any previously used or
  returned cursor is rejected as a cursor loop.
* Empty pages with a non-``None`` ``next_cursor`` are permitted because
  server-side concurrent filtering can produce them.
* Delivery identifiers must be strictly ascending across the complete
  enumeration.  A cross-page duplicate or out-of-order identifier is rejected
  as a list error.
* A list failure aborts the poll before any item is prepared.  It does not
  remove installed content, remove in-memory success markers, or report a
  fabricated success.  A later poll retries the complete listing.

Preparation cache and verification
----------------------------------
Successful preparation results are remembered in memory by ``delivery_id``
(including the listed ``pack_id`` and the installed identity/digest).  Every
poll still fetches the full authorized delivery list, but a previously
confirmed item is not prepared again while its installed revision remains
available and intact.  Before reusing a marker the worker calls the bound
installer's ``get_installed(book_id, edition_id, revision, verify=True)`` and
compares the verified ``content_digest``.  A missing, corrupt, changed, or
unverifiable installation invalidates the marker and is prepared again.

Markers for deliveries that are no longer present are cleared only after a
complete successful enumeration.  Only in-memory markers are cleared; files on
disk (installed revisions, cache assets, and partial downloads) are never
deleted by this module.

Item failures
-------------
Each item is prepared in its own ``try`` block.  A failure is recorded as a
safe category string and the remaining items continue.  The failed item is not
marked successful, so the next poll retries it.  Original exception messages,
response bodies, and credentials are never stored in results or printed.

Stopping and the command line
-----------------------------
``DeliveryWorker.run(stop_event, interval)`` polls once immediately and then
waits for ``interval`` seconds on ``stop_event.wait(interval)``.  The wait is
therefore promptly wakeable, there is no busy loop, and this module starts no
background threads.

Stop checks happen at work-unit boundaries: the stop signal is checked before
every pagination request and before each listed item's reuse check/preparation
(and before the first request/item when a poll begins after a stop request).
A page request or item preparation that is already executing is a single
synchronous call and is allowed to finish safely; no following page request,
reuse check, or preparation is started once the stop signal is observed.  A
poll stopped during pagination is reported as incomplete
(``complete=False``, ``list_error="stopped"``), never as a complete listing.
A poll stopped between items keeps ``complete=True`` only when the list itself
finished, sets ``stopped=True`` (so ``ok`` remains false), and does not clear
any success markers.  Neither case reports fabricated success or deletes
installed content.  The local command line entry point is::

    python -m device.reader.library.delivery_worker \
        --base-url https://api.example.test \
        --profile-id profile-1 \
        --cache-dir /path/to/asset-cache \
        --library-root /path/to/library

The bearer token is read only from the ``BESIDE_DEVICE_TOKEN`` environment
variable.  It is never accepted as a command-line option and is never printed.
All configured network timeouts are finite positive numbers.  ``SIGINT`` and
``SIGTERM`` set the stop event so the current poll/wait exits gracefully.
Output consists only of fixed field names, counts, and safe error-category
strings.

Single-writer constraint
------------------------
Like :mod:`asset_download`, :mod:`download_install`, and
:mod:`delivery_prepare`, this module creates no lock file.  **At most one
worker that writes a given ``cache_dir`` or library root may run at a time.**
Do not start multiple worker processes, loops, or threads that share a cache
directory or library root.  The CLI is intentionally a single foreground
process with one sequential poll loop and no background threads.

Only the Python standard library is used.
"""

from __future__ import annotations

import argparse
import math
import os
import signal
import sys
import threading
from dataclasses import dataclass
from typing import Any, Callable, Dict, Mapping, Optional, Tuple

try:  # Imported as part of the device.reader.library package.
    from . import delivery_list as _delivery_list
    from . import pack_client as _pack_client
except ImportError:  # Imported directly with the library directory on sys.path.
    import delivery_list as _delivery_list  # type: ignore[no-redef]
    import pack_client as _pack_client  # type: ignore[no-redef]


__all__ = [
    "CursorLoopError",
    "DEFAULT_INTERVAL",
    "DEFAULT_MAX_PAGES",
    "DEFAULT_PAGE_LIMIT",
    "DEFAULT_TIMEOUT",
    "DeliveryFailure",
    "DeliveryPaginationError",
    "DeliveryPollResult",
    "DeliveryWorker",
    "DeliveryWorkerError",
    "DuplicateDeliveryError",
    "ENV_TOKEN_VAR",
    "FamilyDeliveryWorker",
    "InvalidPageError",
    "InvalidWorkerArgumentError",
    "OrderingError",
    "PageLimitError",
    "PollResult",
    "classify_error",
    "format_poll_result",
    "format_result",
    "main",
    "run_worker",
]


DEFAULT_INTERVAL = 60.0
DEFAULT_MAX_PAGES = 100
DEFAULT_PAGE_LIMIT = _delivery_list.DEFAULT_LIMIT
DEFAULT_TIMEOUT = _pack_client.DEFAULT_TIMEOUT
ENV_TOKEN_VAR = "BESIDE_DEVICE_TOKEN"

_LIST_METHOD_NAMES = (
    "list_deliveries",
    "fetch_deliveries",
    "list_page",
    "fetch_page",
    "list_family_plan_deliveries",
)
_PREPARE_METHOD_NAMES = ("prepare", "prepare_delivery")
_SAFE_CATEGORY_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyz0123456789_"
)


class DeliveryWorkerError(Exception):
    """Base class for safe orchestration failures raised by this module."""

    category = "worker_error"

    def __init__(self, message: str = "", *, category: Optional[str] = None) -> None:
        if category is not None:
            self.category = category
        super().__init__(message or self.category)


class InvalidWorkerArgumentError(DeliveryWorkerError, ValueError):
    """A worker dependency, identifier, or numeric argument is invalid."""

    category = "invalid_argument"


class DeliveryPaginationError(DeliveryWorkerError):
    """The complete delivery list violated pagination invariants."""

    category = "invalid_page"


class InvalidPageError(DeliveryPaginationError):
    """A page returned by an injected list client had an invalid shape."""

    category = "invalid_page"


class PageLimitError(DeliveryPaginationError):
    """The delivery list did not finish within the configured page limit."""

    category = "page_limit_exceeded"


class CursorLoopError(DeliveryPaginationError):
    """The delivery list repeated an opaque cursor."""

    category = "cursor_loop"


class DuplicateDeliveryError(DeliveryPaginationError):
    """A delivery identifier appeared more than once in the enumeration."""

    category = "duplicate_delivery"


class OrderingError(DeliveryPaginationError):
    """Delivery identifiers were not strictly ascending across pages."""

    category = "out_of_order_delivery"


@dataclass(frozen=True)
class DeliveryFailure:
    """Safe description of one failed item; never contains exception text."""

    delivery_id: str
    pack_id: str
    category: str


@dataclass(frozen=True)
class PollResult:
    """Safe counts and categories produced by one poll.

    ``complete`` is ``True`` only when the complete list was enumerated; in
    that case ``list_error`` is ``None``.  A list failure or a stop during
    pagination reports ``complete=False`` and a fixed ``list_error`` category
    without changing cached markers.  ``stopped`` is ``True`` when a stop
    signal ended the poll early, including between item preparations after a
    complete listing; such a poll is never reported as ``ok`` and does not
    clear cached markers.  Item failures are collected in ``failures`` while
    the other listed items continue.
    """

    complete: bool
    listed_count: int
    prepared_count: int
    reused_count: int
    failed_count: int
    list_error: Optional[str]
    failures: Tuple[DeliveryFailure, ...]
    cache_size: int
    stopped: bool = False

    @property
    def listed(self) -> int:
        return self.listed_count

    @property
    def prepared(self) -> int:
        return self.prepared_count

    @property
    def reused(self) -> int:
        return self.reused_count

    @property
    def failed(self) -> int:
        return self.failed_count

    @property
    def total(self) -> int:
        return self.listed_count

    @property
    def ok(self) -> bool:
        """True only for a complete, unstopped list with no item failures."""
        return (
            self.complete
            and not self.stopped
            and self.list_error is None
            and self.failed_count == 0
        )

    @property
    def success(self) -> bool:
        return self.ok

    @property
    def error_categories(self) -> Dict[str, int]:
        """Counts of safe error categories (list and item failures)."""
        counts: Dict[str, int] = {}
        if self.list_error is not None:
            counts[self.list_error] = counts.get(self.list_error, 0) + 1
        elif self.stopped:
            counts["stopped"] = counts.get("stopped", 0) + 1
        for failure in self.failures:
            counts[failure.category] = counts.get(failure.category, 0) + 1
        return counts

    @property
    def error_counts(self) -> Dict[str, int]:
        return self.error_categories

    @property
    def errors(self) -> Tuple[str, ...]:
        errors = []
        if self.list_error is not None:
            errors.append(self.list_error)
        elif self.stopped:
            errors.append("stopped")
        errors.extend(failure.category for failure in self.failures)
        return tuple(errors)

    @property
    def failed_items(self) -> Tuple[DeliveryFailure, ...]:
        return self.failures


DeliveryPollResult = PollResult


@dataclass(frozen=True)
class _CachedSuccess:
    pack_id: str
    book_id: str
    edition_id: str
    pack_revision: int
    content_digest: str


class _StopRequested(Exception):
    """Internal signal that the stop event was observed between work units."""


def _stop_is_set(stop_event: Any) -> bool:
    return stop_event is not None and bool(stop_event.is_set())


def _get_field(value: Any, name: str, default: Any = None) -> Any:
    if isinstance(value, Mapping):
        return value.get(name, default)
    return getattr(value, name, default)


def _first_field(value: Any, names: Tuple[str, ...]) -> Any:
    for name in names:
        sentinel = object()
        found = _get_field(value, name, sentinel)
        if found is not sentinel and found is not None:
            return found
    return None


def _validate_positive_float(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidWorkerArgumentError(
            f"{label} must be a positive finite number of seconds"
        )
    converted = float(value)
    if not math.isfinite(converted) or converted <= 0:
        raise InvalidWorkerArgumentError(
            f"{label} must be a positive finite number of seconds"
        )
    return converted


def _validate_positive_int(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise InvalidWorkerArgumentError(f"{label} must be a positive integer")
    return value


def _validate_page_limit(value: Any) -> int:
    maximum = getattr(_delivery_list, "MAX_LIMIT", 100)
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 1 <= value <= maximum
    ):
        raise InvalidWorkerArgumentError(
            f"page_limit must be an integer between 1 and {maximum}"
        )
    return value


def _resolve_method(
    obj: Any, label: str, names: Tuple[str, ...]
) -> Callable[..., Any]:
    for name in names:
        method = getattr(obj, name, None)
        if callable(method):
            return method
    joined = " or ".join(f"{name}()" for name in names)
    raise InvalidWorkerArgumentError(f"{label} must provide a callable {joined}")


def _validate_identifier(value: Any, label: str) -> str:
    try:
        return _pack_client._validate_identifier(value, label)
    except Exception:
        raise InvalidWorkerArgumentError(
            f"{label} must be a printable non-whitespace ASCII identifier"
        ) from None


def _is_valid_delivery_id(value: Any) -> bool:
    if type(value) is not str or not value:
        return False
    if value in (".", "..") or "/" in value or "\\" in value:
        return False
    try:
        _pack_client._validate_identifier(value, "delivery_id")
    except Exception:
        return False
    return True


def _is_valid_pack_id(value: Any) -> bool:
    if type(value) is not str or not value or value in (".", ".."):
        return False
    try:
        _pack_client._validate_identifier(value, "pack_id")
    except Exception:
        return False
    return True


def _extract_installed_digest(installed: Any) -> Optional[str]:
    digest = _first_field(installed, ("content_digest", "digest"))
    return digest if isinstance(digest, str) and digest else None


def _extract_installed_identity(installed: Any) -> Optional[Tuple[str, str, int, str]]:
    if installed is None:
        return None
    book_id = _first_field(installed, ("book_id", "bookId"))
    edition_id = _first_field(installed, ("edition_id", "editionId"))
    revision = _first_field(installed, ("pack_revision", "packRevision", "revision"))
    digest = _extract_installed_digest(installed)
    if not isinstance(book_id, str) or not book_id:
        return None
    if not isinstance(edition_id, str) or not edition_id:
        return None
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
        return None
    if not isinstance(digest, str) or not digest:
        return None
    return book_id, edition_id, revision, digest


def _classify_mro(exc: BaseException) -> str:
    """Map known safe exception types by class name without heavy imports."""
    names = {cls.__name__ for cls in type(exc).__mro__}
    checks = (
        ({"TokenProviderError", "InvalidTokenError", "TokenError"}, "token_error"),
        ({"AuthenticationError", "AssetAuthenticationError"}, "authentication_error"),
        ({"RedirectError", "AssetRedirectError"}, "redirect_error"),
        ({"ResponseTooLarge", "AssetResponseTooLarge"}, "response_too_large"),
        (
            {"ResponseValidationError", "ManifestValidationError"},
            "response_invalid",
        ),
        ({"NetworkError"}, "network_error"),
        ({"HttpStatusError", "AssetHttpStatusError"}, "http_status_error"),
        ({"ClientConfigurationError"}, "invalid_configuration"),
        (
            {
                "InvalidIdentifierError",
                "InvalidDeliveryIdentifierError",
                "AssetIdentifierError",
            },
            "invalid_identifier",
        ),
        (
            {
                "RequestValidationError",
                "InvalidCursorError",
                "InvalidLimitError",
                "AssetRequestError",
                "InstallInputError",
                "DeliveryInputError",
            },
            "invalid_request",
        ),
        ({"PackDiskFullError", "TempStorageFullError"}, "storage_full"),
        (
            {
                "PackInsufficientStorageError",
                "TempStorageError",
                "InsufficientTempSpaceError",
            },
            "insufficient_storage",
        ),
        ({"PackConflictError"}, "install_conflict"),
        ({"ManifestError", "ConflictingDigestSizeError"}, "manifest_invalid"),
        ({"PackValidationError", "ManifestStructureError"}, "install_invalid"),
        ({"TempFileError"}, "temp_storage_error"),
        (
            {
                "CacheIntegrityError",
                "CacheAssetMissingError",
                "CacheAssetError",
                "CachePathError",
            },
            "cache_error",
        ),
        (
            {"AssetIntegrityError", "AssetLengthError", "AssetDownloadError"},
            "asset_error",
        ),
        ({"PackInstallError"}, "install_error"),
        ({"DeliveryPreparationError"}, "preparation_error"),
        ({"ResponseError", "AssetResponseError"}, "response_error"),
        ({"PackClientError"}, "client_error"),
    )
    for class_names, category in checks:
        if names & class_names:
            return category
    return "unexpected_error"


def classify_error(exc: BaseException) -> str:
    """Return a fixed safe category for ``exc`` without using its message."""
    if isinstance(exc, DeliveryWorkerError):
        category = getattr(exc, "category", None)
        if (
            isinstance(category, str)
            and category
            and len(category) <= 64
            and all(ch in _SAFE_CATEGORY_CHARS for ch in category)
        ):
            return category
        return "worker_error"
    try:
        return _classify_mro(exc)
    except Exception:
        return "unexpected_error"


def _extract_page(page: Any) -> Tuple[Any, Optional[str]]:
    if isinstance(page, Mapping):
        if "items" not in page or "next_cursor" not in page:
            raise InvalidPageError("page is missing items or next_cursor")
        items = page["items"]
        next_cursor = page["next_cursor"]
    else:
        sentinel = object()
        items = getattr(page, "items", sentinel)
        next_cursor = getattr(page, "next_cursor", sentinel)
        if items is sentinel or next_cursor is sentinel:
            raise InvalidPageError("page is missing items or next_cursor")
    if isinstance(items, (str, bytes, bytearray)):
        raise InvalidPageError("page items must be a sequence")
    try:
        normalized_items = tuple(items)
    except TypeError:
        raise InvalidPageError("page items must be a sequence") from None
    if next_cursor is not None:
        if type(next_cursor) is not str or not next_cursor:
            raise InvalidPageError("page next_cursor must be a non-empty string or None")
    return normalized_items, next_cursor


def _extract_item(item: Any) -> Tuple[str, str]:
    delivery_id = _get_field(item, "delivery_id")
    pack_id = _get_field(item, "pack_id")
    if not _is_valid_delivery_id(delivery_id):
        raise InvalidPageError("page item has an invalid delivery_id")
    if not _is_valid_pack_id(pack_id):
        raise InvalidPageError("page item has an invalid pack_id")
    return delivery_id, pack_id


class DeliveryWorker:
    """Polling worker for one profile using injected list/preparer objects.

    Args:
        list_client: Injected delivery list client providing
            ``list_deliveries(profile_id, cursor=..., limit=...)`` (or one of
            its documented aliases).
        preparer: Injected
            :class:`device.reader.library.delivery_prepare.DeliveryPreparer`
            (or compatible object) providing
            ``prepare(delivery_id, profile_id, pack_id)``.
        profile_id: Single bound profile identifier.
        installer: Optional bound ``PackInstaller`` (or compatible object)
            providing ``get_installed(book_id, edition_id, revision,
            verify=True)``.  When omitted, ``preparer.installer`` is used if it
            provides ``get_installed``.
        max_pages: Maximum number of list pages per poll.
        page_limit: Requested page size, ``1..100``.
        reporter: Optional callable receiving each safe :class:`PollResult`.
    """

    def __init__(
        self,
        list_client: Any = None,
        preparer: Any = None,
        profile_id: Any = None,
        installer: Any = None,
        *,
        max_pages: Any = DEFAULT_MAX_PAGES,
        page_limit: Any = DEFAULT_PAGE_LIMIT,
        reporter: Optional[Callable[[PollResult], Any]] = None,
        on_result: Optional[Callable[[PollResult], Any]] = None,
        delivery_list_client: Any = None,
        client: Any = None,
        delivery_preparer: Any = None,
    ) -> None:
        if list_client is None:
            list_client = (
                delivery_list_client
                if delivery_list_client is not None
                else client
            )
        if preparer is None:
            preparer = delivery_preparer
        self._list_method = _resolve_method(
            list_client, "list_client", _LIST_METHOD_NAMES
        )
        self._prepare_method = _resolve_method(
            preparer, "preparer", _PREPARE_METHOD_NAMES
        )
        self._profile_id = _validate_identifier(profile_id, "profile_id")
        self._max_pages = _validate_positive_int(max_pages, "max_pages")
        self._page_limit = _validate_page_limit(page_limit)

        if installer is not None:
            if not callable(getattr(installer, "get_installed", None)):
                raise InvalidWorkerArgumentError(
                    "installer must provide a callable get_installed()"
                )
        else:
            candidate = getattr(preparer, "installer", None)
            if callable(getattr(candidate, "get_installed", None)):
                installer = candidate
            else:
                installer = None

        if reporter is None:
            reporter = on_result
        if reporter is not None and not callable(reporter):
            raise InvalidWorkerArgumentError("reporter must be callable or None")

        self.list_client = list_client
        self.preparer = preparer
        self.profile_id = self._profile_id
        self.installer = installer
        self.max_pages = self._max_pages
        self.page_limit = self._page_limit
        self.reporter = reporter
        self._success_cache: Dict[str, _CachedSuccess] = {}
        self.last_result: Optional[PollResult] = None

    @property
    def profile(self) -> str:
        return self._profile_id

    @property
    def cached_delivery_ids(self) -> Tuple[str, ...]:
        """Sorted in-memory success markers (not disk contents)."""
        return tuple(sorted(self._success_cache))

    @property
    def success_cache(self) -> Dict[str, Any]:
        """Read-only snapshot of the in-memory success markers."""
        return dict(self._success_cache)

    def _enumerate_deliveries(
        self, stop_event: Any = None
    ) -> Tuple[Tuple[str, str], ...]:
        items: list[Tuple[str, str]] = []
        seen_deliveries = set()
        seen_cursors = set()
        previous_delivery_id: Optional[str] = None
        cursor: Optional[str] = None
        pages = 0

        while True:
            if _stop_is_set(stop_event):
                raise _StopRequested()
            if pages >= self._max_pages:
                raise PageLimitError(
                    "delivery list exceeded the configured maximum page count"
                )
            if cursor is not None:
                if cursor in seen_cursors:
                    raise CursorLoopError("delivery list cursor repeated")
                seen_cursors.add(cursor)
            pages += 1

            page = self._list_method(
                self._profile_id,
                cursor=cursor,
                limit=self._page_limit,
            )
            page_items, next_cursor = _extract_page(page)

            for raw_item in page_items:
                delivery_id, pack_id = _extract_item(raw_item)
                if delivery_id in seen_deliveries:
                    raise DuplicateDeliveryError(
                        "delivery list contains a duplicate delivery_id"
                    )
                if (
                    previous_delivery_id is not None
                    and delivery_id < previous_delivery_id
                ):
                    raise OrderingError(
                        "delivery list is not strictly ascending by delivery_id"
                    )
                seen_deliveries.add(delivery_id)
                previous_delivery_id = delivery_id
                items.append((delivery_id, pack_id))

            if next_cursor is None:
                return tuple(items)
            if next_cursor == cursor or next_cursor in seen_cursors:
                raise CursorLoopError("delivery list cursor loop detected")
            cursor = next_cursor

    def _entry_from_result(
        self, pack_id: str, result: Any
    ) -> Optional[_CachedSuccess]:
        installed = _get_field(result, "installed")
        if installed is None:
            installed = _get_field(result, "installed_pack")
        if installed is None and _get_field(result, "content_digest") is not None:
            installed = result
        identity = _extract_installed_identity(installed)
        if identity is None:
            return None
        book_id, edition_id, revision, digest = identity
        return _CachedSuccess(
            pack_id=pack_id,
            book_id=book_id,
            edition_id=edition_id,
            pack_revision=revision,
            content_digest=digest,
        )

    def _try_reuse(self, delivery_id: str, pack_id: str) -> bool:
        entry = self._success_cache.get(delivery_id)
        if entry is None:
            return False
        if entry.pack_id != pack_id:
            # The same delivery now names a different pack; never reuse the
            # old confirmation.
            self._success_cache.pop(delivery_id, None)
            return False
        if self.installer is None:
            # Without a bound verifier a cached confirmation cannot be safely
            # reused; re-prepare and let the preparer re-authorize.
            return False
        try:
            installed = self.installer.get_installed(
                entry.book_id,
                entry.edition_id,
                entry.pack_revision,
                verify=True,
            )
        except Exception:
            self._success_cache.pop(delivery_id, None)
            return False
        if installed is None:
            self._success_cache.pop(delivery_id, None)
            return False
        digest = _extract_installed_digest(installed)
        if digest != entry.content_digest:
            self._success_cache.pop(delivery_id, None)
            return False
        returned_book = _first_field(installed, ("book_id", "bookId"))
        returned_edition = _first_field(installed, ("edition_id", "editionId"))
        returned_revision = _first_field(
            installed, ("pack_revision", "packRevision", "revision")
        )
        if returned_book is not None and returned_book != entry.book_id:
            self._success_cache.pop(delivery_id, None)
            return False
        if returned_edition is not None and returned_edition != entry.edition_id:
            self._success_cache.pop(delivery_id, None)
            return False
        if (
            returned_revision is not None
            and returned_revision != entry.pack_revision
        ):
            self._success_cache.pop(delivery_id, None)
            return False
        return True

    def _report(self, result: PollResult) -> None:
        if self.reporter is None:
            return
        try:
            self.reporter(result)
        except Exception:
            # Reporting must never break polling or leak exception text.
            pass

    def poll_once(self, stop_event: Any = None) -> PollResult:
        """Perform one complete list-and-prepare poll.

        ``stop_event`` is optional for compatibility with the existing
        no-argument call.  When supplied, its ``is_set()`` is checked before
        each pagination request and before each item's reuse/preparation.  A
        single synchronous request or preparation already in progress is
        allowed to finish.  List failures, stop requests, and item failures
        are converted into safe category strings; this method does not
        propagate dependency/network errors.  No in-memory marker is cleared
        on a list failure or a stopped poll.
        """
        if stop_event is not None and not callable(
            getattr(stop_event, "is_set", None)
        ):
            raise InvalidWorkerArgumentError(
                "stop_event must provide a callable is_set()"
            )
        try:
            listed = self._enumerate_deliveries(stop_event)
        except _StopRequested:
            result = PollResult(
                complete=False,
                listed_count=0,
                prepared_count=0,
                reused_count=0,
                failed_count=0,
                list_error="stopped",
                failures=(),
                cache_size=len(self._success_cache),
                stopped=True,
            )
            self.last_result = result
            return result
        except Exception as exc:
            category = classify_error(exc)
            result = PollResult(
                complete=False,
                listed_count=0,
                prepared_count=0,
                reused_count=0,
                failed_count=0,
                list_error=category,
                failures=(),
                cache_size=len(self._success_cache),
            )
            self.last_result = result
            return result

        prepared = 0
        reused = 0
        failures: list[DeliveryFailure] = []
        stopped = False
        for delivery_id, pack_id in listed:
            if _stop_is_set(stop_event):
                stopped = True
                break
            try:
                if self._try_reuse(delivery_id, pack_id):
                    reused += 1
                    continue
                result = self._prepare_method(
                    delivery_id, self._profile_id, pack_id
                )
            except Exception as exc:
                failures.append(
                    DeliveryFailure(
                        delivery_id=delivery_id,
                        pack_id=pack_id,
                        category=classify_error(exc),
                    )
                )
                continue

            entry = self._entry_from_result(pack_id, result)
            if entry is not None:
                self._success_cache[delivery_id] = entry
            else:
                self._success_cache.pop(delivery_id, None)
            prepared += 1

        if not stopped and _stop_is_set(stop_event):
            stopped = True

        # Only a complete, unstoppable poll may clear markers for deliveries
        # absent from the list.  Disk content is never touched.
        if not stopped:
            listed_ids = {delivery_id for delivery_id, _ in listed}
            for delivery_id in list(self._success_cache):
                if delivery_id not in listed_ids:
                    del self._success_cache[delivery_id]

        poll_result = PollResult(
            complete=True,
            listed_count=len(listed),
            prepared_count=prepared,
            reused_count=reused,
            failed_count=len(failures),
            list_error=None,
            failures=tuple(failures),
            cache_size=len(self._success_cache),
            stopped=stopped,
        )
        self.last_result = poll_result
        return poll_result

    poll = poll_once
    run_once = poll_once

    def run(self, stop_event: Any, interval: Any = DEFAULT_INTERVAL) -> Optional[PollResult]:
        """Poll periodically until ``stop_event`` is set.

        The first poll runs immediately unless ``stop_event`` is already set.
        The stop event is also checked inside the poll before every pagination
        request and before each item's reuse check/preparation, so a stop
        request does not wait for all pages or all items to finish; a single
        synchronous request or preparation already running is allowed to
        finish safely.  After each poll, the worker sleeps on
        ``stop_event.wait(interval)`` so a stop request wakes the wait
        promptly.  No background threads are created.
        """
        if not callable(getattr(stop_event, "is_set", None)) or not callable(
            getattr(stop_event, "wait", None)
        ):
            raise InvalidWorkerArgumentError(
                "stop_event must provide callable is_set() and wait()"
            )
        validated_interval = _validate_positive_float(interval, "interval")

        last_result: Optional[PollResult] = None
        while not stop_event.is_set():
            last_result = self.poll_once(stop_event=stop_event)
            self._report(last_result)
            if stop_event.is_set():
                break
            if stop_event.wait(validated_interval):
                break
        return last_result


FamilyDeliveryWorker = DeliveryWorker
DeliveryPollingWorker = DeliveryWorker
DeliveryPoller = DeliveryWorker


def run_worker(
    worker: DeliveryWorker,
    stop_event: Any,
    interval: Any = DEFAULT_INTERVAL,
) -> Optional[PollResult]:
    """Module-level convenience wrapper for ``worker.run``."""
    return worker.run(stop_event, interval)


def format_result(result: PollResult) -> str:
    """Format safe counts and error categories (no IDs, bodies, or text)."""
    parts = [
        f"complete={1 if result.complete else 0}",
        f"listed={result.listed_count}",
        f"prepared={result.prepared_count}",
        f"reused={result.reused_count}",
        f"failed={result.failed_count}",
        f"cached={result.cache_size}",
    ]
    if result.list_error is not None:
        parts.append(f"list_error={result.list_error}")
    categories = result.error_categories
    if categories:
        rendered = ",".join(
            f"{name}:{categories[name]}" for name in sorted(categories)
        )
        parts.append(f"errors={rendered}")
    return "poll " + " ".join(parts)


format_poll_result = format_result


# ----------------------------------------------------------------------
# Local command line entry point
# ----------------------------------------------------------------------

# These names are also a testability seam: they may be replaced with synthetic
# factories without importing the heavier installer/prepare modules.  The real
# classes are loaded lazily so importing this module never requires the
# repository manifest validator.
DeliveryListClient = _delivery_list.DeliveryListClient
PackInstaller = None
PackManifestClient = None
AssetDownloader = None
DeliveryAckClient = None
DeliveryPreparer = None


class _CliArgumentError(Exception):
    pass


class _SafeArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # noqa: D401 - argparse hook
        # Never echo raw argument values or exception details.
        raise _CliArgumentError()


def _build_parser() -> argparse.ArgumentParser:
    parser = _SafeArgumentParser(
        prog="python -m device.reader.library.delivery_worker",
        description=(
            "Poll family-plan deliveries for one profile. The bearer token is "
            "read only from the BESIDE_DEVICE_TOKEN environment variable."
        ),
    )
    parser.add_argument("--base-url", required=True, help="HTTPS service base URL")
    parser.add_argument(
        "--profile-id",
        "--profile",
        dest="profile_id",
        required=True,
        help="family profile identifier",
    )
    parser.add_argument(
        "--cache-dir",
        "--cache-path",
        "--cache",
        dest="cache_dir",
        required=True,
        help="trusted local asset cache directory",
    )
    parser.add_argument(
        "--library-root",
        "--library-dir",
        "--library-path",
        "--library",
        dest="library_root",
        required=True,
        help="local installed-pack library root",
    )
    parser.add_argument(
        "--interval",
        default=str(DEFAULT_INTERVAL),
        help="seconds between polls (positive finite number)",
    )
    parser.add_argument(
        "--timeout",
        default=str(DEFAULT_TIMEOUT),
        help="finite network timeout in seconds (positive finite number)",
    )
    parser.add_argument(
        "--page-limit",
        "--limit",
        dest="page_limit",
        default=str(DEFAULT_PAGE_LIMIT),
        help="requested delivery-list page size (1..100)",
    )
    parser.add_argument(
        "--max-pages",
        default=str(DEFAULT_MAX_PAGES),
        help="maximum delivery-list pages per poll",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="perform one poll and exit instead of running periodically",
    )
    return parser


def _parse_number(text: Any, label: str) -> float:
    if isinstance(text, bool):
        raise InvalidWorkerArgumentError(f"{label} must be a number")
    if isinstance(text, (int, float)):
        return _validate_positive_float(text, label)
    if not isinstance(text, str):
        raise InvalidWorkerArgumentError(f"{label} must be a number")
    try:
        value = float(text)
    except (TypeError, ValueError):
        raise InvalidWorkerArgumentError(f"{label} must be a number") from None
    return _validate_positive_float(value, label)


def _parse_integer(text: Any, label: str) -> int:
    if isinstance(text, bool):
        raise InvalidWorkerArgumentError(f"{label} must be a positive integer")
    if isinstance(text, int):
        return text
    if not isinstance(text, str):
        raise InvalidWorkerArgumentError(f"{label} must be a positive integer")
    stripped = text.strip()
    if not stripped or not stripped.isascii() or not stripped.isdigit():
        raise InvalidWorkerArgumentError(f"{label} must be a positive integer")
    try:
        return int(stripped, 10)
    except (TypeError, ValueError):
        raise InvalidWorkerArgumentError(f"{label} must be a positive integer") from None


def _validate_local_path(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value or not value.strip() or "\x00" in value:
        raise InvalidWorkerArgumentError(f"{label} must be a non-empty local path")
    return value


def _validate_token_value(token: Any) -> str:
    if not isinstance(token, str) or not token or len(token) > _pack_client.MAX_TOKEN_LENGTH:
        raise InvalidWorkerArgumentError(
            "BESIDE_DEVICE_TOKEN is missing or invalid",
            category="invalid_token",
        )
    for character in token:
        codepoint = ord(character)
        if codepoint < 0x21 or codepoint > 0x7E:
            raise InvalidWorkerArgumentError(
                "BESIDE_DEVICE_TOKEN is missing or invalid",
                category="invalid_token",
            )
    return token


def _read_env_token(env: Mapping[str, str]) -> str:
    token = env.get(ENV_TOKEN_VAR)
    if token is None or token == "":
        raise InvalidWorkerArgumentError(
            "BESIDE_DEVICE_TOKEN is not set",
            category="missing_token",
        )
    return _validate_token_value(token)


def _make_token_provider(env: Mapping[str, str]) -> Callable[[], str]:
    def provider() -> str:
        token = env.get(ENV_TOKEN_VAR)
        if token is None or token == "":
            raise RuntimeError("token unavailable")
        return _validate_token_value(token)

    return provider


def _load_cli_components() -> Dict[str, Any]:
    names = (
        "DeliveryListClient",
        "PackInstaller",
        "PackManifestClient",
        "AssetDownloader",
        "DeliveryAckClient",
        "DeliveryPreparer",
    )
    defaults: Dict[str, Any] = {
        "DeliveryListClient": globals().get("DeliveryListClient")
        or _delivery_list.DeliveryListClient,
        "PackManifestClient": globals().get("PackManifestClient")
        or _pack_client.PackManifestClient,
    }
    if globals().get("AssetDownloader") is None:
        try:  # Imported as part of the device.reader.library package.
            from . import asset_download as _asset_download
        except ImportError:  # Imported directly with library dir on sys.path.
            import asset_download as _asset_download  # type: ignore[no-redef]
        defaults["AssetDownloader"] = _asset_download.AssetDownloader
    if globals().get("DeliveryAckClient") is None:
        try:
            from . import delivery_ack as _delivery_ack
        except ImportError:
            import delivery_ack as _delivery_ack  # type: ignore[no-redef]
        defaults["DeliveryAckClient"] = _delivery_ack.DeliveryAckClient
    if globals().get("PackInstaller") is None:
        try:
            from . import installer as _installer
        except ImportError:
            import installer as _installer  # type: ignore[no-redef]
        defaults["PackInstaller"] = _installer.PackInstaller
    if globals().get("DeliveryPreparer") is None:
        try:
            from . import delivery_prepare as _delivery_prepare
        except ImportError:
            import delivery_prepare as _delivery_prepare  # type: ignore[no-redef]
        defaults["DeliveryPreparer"] = _delivery_prepare.DeliveryPreparer

    components: Dict[str, Any] = {}
    for name in names:
        override = globals().get(name)
        components[name] = override if override is not None else defaults[name]
    return components


def _install_signal_handlers(stop_event: Any) -> Dict[Any, Any]:
    previous: Dict[Any, Any] = {}

    def _handle(signum: Any, frame: Any) -> None:
        stop_event.set()

    for signal_name in ("SIGINT", "SIGTERM"):
        signum = getattr(signal, signal_name, None)
        if signum is None:
            continue
        try:
            previous[signum] = signal.getsignal(signum)
            signal.signal(signum, _handle)
        except (ValueError, OSError, RuntimeError):
            previous.pop(signum, None)
    return previous


def _restore_signal_handlers(previous: Dict[Any, Any]) -> None:
    for signum, handler in previous.items():
        try:
            signal.signal(signum, handler)
        except (ValueError, OSError, RuntimeError):
            pass


def _emit_stdout(message: str) -> None:
    try:
        print(message, flush=True)
    except Exception:
        pass


def _emit_stderr(message: str) -> None:
    try:
        print(message, file=sys.stderr, flush=True)
    except Exception:
        pass


def main(
    argv: Any = None,
    *,
    env: Optional[Mapping[str, str]] = None,
    stop_event: Any = None,
) -> int:
    """Local CLI entry point; returns a process exit code.

    All failures are rendered as safe category strings.  The bearer token is
    read only from ``BESIDE_DEVICE_TOKEN`` (or the injected test mapping).
    """
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except _CliArgumentError:
        _emit_stderr("error: invalid_arguments")
        return 2
    except SystemExit as exc:
        code = exc.code
        if isinstance(code, int):
            return code
        return 2 if code else 0

    try:
        profile_id = _validate_identifier(args.profile_id, "profile_id")
        cache_dir = _validate_local_path(args.cache_dir, "cache_dir")
        library_root = _validate_local_path(args.library_root, "library_root")
        interval = _parse_number(args.interval, "interval")
        timeout = _parse_number(args.timeout, "timeout")
        page_limit = _validate_page_limit(
            _parse_integer(args.page_limit, "page_limit")
        )
        max_pages = _validate_positive_int(
            _parse_integer(args.max_pages, "max_pages"), "max_pages"
        )
        base_url = args.base_url
        if not isinstance(base_url, str) or not base_url:
            raise InvalidWorkerArgumentError(
                "base_url must be a non-empty HTTPS URL",
                category="invalid_configuration",
            )
        # Validate the HTTPS base URL before importing or constructing any
        # heavier dependency, so credential/configuration mistakes fail fast.
        try:
            _pack_client._validate_base_url(base_url)
        except Exception as exc:
            raise InvalidWorkerArgumentError(
                "base_url is not a valid HTTPS base URL",
                category=classify_error(exc),
            ) from None
        token_source: Mapping[str, str] = os.environ if env is None else env
        _read_env_token(token_source)
    except DeliveryWorkerError as exc:
        _emit_stderr("error: " + classify_error(exc))
        return 2
    except Exception as exc:
        _emit_stderr("error: " + classify_error(exc))
        return 2

    token_provider = _make_token_provider(token_source)

    def reporter(result: PollResult) -> None:
        _emit_stdout(format_result(result))

    try:
        components = _load_cli_components()
        installer = components["PackInstaller"](library_root)
        list_client = components["DeliveryListClient"](
            base_url,
            token_provider,
            timeout=timeout,
        )
        manifest_client = components["PackManifestClient"](
            base_url,
            token_provider,
            timeout=timeout,
        )
        asset_downloader = components["AssetDownloader"](
            base_url,
            token_provider,
            timeout=timeout,
        )
        ack_client = components["DeliveryAckClient"](
            base_url,
            token_provider,
            timeout=timeout,
        )
        preparer = components["DeliveryPreparer"](
            manifest_client,
            asset_downloader,
            installer,
            ack_client,
            cache_dir,
        )
        worker = DeliveryWorker(
            list_client,
            preparer,
            profile_id,
            installer=installer,
            max_pages=max_pages,
            page_limit=page_limit,
            reporter=reporter,
        )
    except Exception as exc:
        _emit_stderr("error: " + classify_error(exc))
        return 2

    active_stop = stop_event
    restore_handlers: Optional[Dict[Any, Any]] = None
    if active_stop is None:
        active_stop = threading.Event()
        restore_handlers = _install_signal_handlers(active_stop)

    try:
        if args.once:
            result = worker.poll_once()
            reporter(result)
            return 0 if result.ok else 1
        worker.run(active_stop, interval)
        return 0
    except KeyboardInterrupt:
        return 0
    except Exception as exc:
        _emit_stderr("error: " + classify_error(exc))
        return 1
    finally:
        if restore_handlers:
            _restore_signal_handlers(restore_handlers)


if __name__ == "__main__":
    raise SystemExit(main())
