"""Single-shot preparation orchestration for one family-plan delivery.

This module composes the existing device-side building blocks for a family
delivery without adding any new network, installer, cache, or retry logic:

1. Re-authorize the delivery by fetching the raw manifest with the injected
   manifest client using ``pack_id``, ``profile_id`` and ``delivery_id``.  This
   authorization step runs on every call and is never skipped merely because a
   matching revision is already installed locally.
2. Validate the raw manifest with the complete manifest and asset-layout
   validation from :mod:`download_install` *before* issuing any asset request.
   Illegal manifests are therefore rejected without touching the asset
   downloader.
3. Download each unique asset digest once, in manifest order, sequentially.
   The injected asset downloader is called with ``assignment_id=None`` and
   ``delivery_id=...`` so its existing resumable ``.part`` handling and
   verified ``.asset`` cache reuse are used unchanged.
4. Build the temporary ZIP and atomically install it through
   :func:`download_install.install_downloaded_pack` using the injected
   ``PackInstaller`` and optional ``temp_dir``.
5. Acknowledge that this exact ``delivery_id`` is ready with the injected
   acknowledgement client.  Acknowledgement happens only after installation
   has succeeded.

Every call performs at most one attempt of each step.  There are no automatic
retries, no hardware access, and no background threads.  Failures propagate
unchanged as the clear, safe exceptions defined by the existing modules; no
acknowledgement is sent after an earlier failure, and this module never
deletes installed revisions, completed cache assets, or partial ``.part``
files.  After a lost acknowledgement the caller may simply call
:func:`prepare_delivery` again: the manifest is re-authorized, verified cache
assets and an identical installed revision are reused, and the delivery is
acknowledged again.

Concurrency
-----------

**Single-writer constraint:** like :mod:`asset_download` and
:mod:`download_install`, this module uses no cache or library lock file.
Callers must serialize concurrent preparation runs that share a
``cache_dir`` or a ``PackInstaller`` library root (for example by running one
delivery preparation at a time in the synchronization entry point).  The
installed pack itself is published atomically by ``PackInstaller``, but two
simultaneous writers for the same ``(cache_dir, sha256)`` pair could still
damage each other's ``.part``/``.asset`` files.

Only the Python standard library is used.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

try:  # Imported as part of the device.reader.library package.
    from . import download_install as _di
    from . import pack_client as _pc
except ImportError:  # Imported directly with the library directory on sys.path.
    import download_install as _di  # type: ignore[no-redef]
    import pack_client as _pc  # type: ignore[no-redef]

__all__ = [
    "DeliveryInputError",
    "DeliveryPreparation",
    "DeliveryPreparationError",
    "DeliveryPreparationResult",
    "DeliveryPreparer",
    "FamilyDeliveryPreparer",
    "InvalidDeliveryIdentifierError",
    "prepare_delivery",
    "prepare_family_delivery",
    "prepare_pack_delivery",
]


class DeliveryPreparationError(Exception):
    """Base class for orchestration failures raised by this module."""


class DeliveryInputError(DeliveryPreparationError, _pc.RequestValidationError):
    """An injected dependency, identifier, or orchestration argument is invalid."""


class InvalidDeliveryIdentifierError(
    DeliveryInputError, _pc.InvalidIdentifierError
):
    """A delivery, profile, or pack identifier is invalid for preparation."""


@dataclass(frozen=True)
class DeliveryPreparationResult:
    """Result of one successful :func:`prepare_delivery` call.

    Attributes:
        delivery_id: The family delivery that was prepared and acknowledged.
        profile_id: The profile used for authorization and acknowledgement.
        pack_id: The requested pack identifier.
        installed: The :class:`installer.InstalledPack` returned by the
            installer.  Its ``reused_existing`` flag is ``True`` when an
            already installed identical revision was reused for this
            delivery.
        acknowledgement: The validated acknowledgement response returned by
            the acknowledgement client (``{"delivery_id": ..., "status":
            "ready"}`` for :class:`delivery_ack.DeliveryAckClient`).
    """

    delivery_id: str
    profile_id: str
    pack_id: str
    installed: Any
    acknowledgement: Any

    @property
    def install_result(self) -> Any:
        """Alias for :attr:`installed`."""
        return self.installed

    @property
    def installed_pack(self) -> Any:
        """Alias for :attr:`installed`."""
        return self.installed

    @property
    def ack_result(self) -> Any:
        """Alias for :attr:`acknowledgement`."""
        return self.acknowledgement

    @property
    def ack(self) -> Any:
        """Alias for :attr:`acknowledgement`."""
        return self.acknowledgement


def _validate_identifier(value: Any, label: str) -> str:
    try:
        validated = _pc._validate_identifier(value, label)
    except _pc.InvalidIdentifierError as exc:
        raise InvalidDeliveryIdentifierError(str(exc)) from None
    return validated


def _validate_delivery_inputs(
    delivery_id: Any,
    profile_id: Any,
    pack_id: Any,
) -> Tuple[str, str, str]:
    validated_delivery_id = _validate_identifier(delivery_id, "delivery_id")
    if (
        validated_delivery_id in (".", "..")
        or "/" in validated_delivery_id
        or "\\" in validated_delivery_id
    ):
        raise InvalidDeliveryIdentifierError(
            "delivery_id must not be '.' or '..' and must not contain path separators"
        )
    validated_profile_id = _validate_identifier(profile_id, "profile_id")
    validated_pack_id = _validate_identifier(pack_id, "pack_id")
    if validated_pack_id in (".", ".."):
        raise InvalidDeliveryIdentifierError("pack_id must not be '.' or '..'")
    return validated_delivery_id, validated_profile_id, validated_pack_id


def _resolve_method(obj: Any, label: str, names: Tuple[str, ...]) -> Callable[..., Any]:
    for name in names:
        method = getattr(obj, name, None)
        if callable(method):
            return method
    joined = " or ".join(f"{name}()" for name in names)
    raise DeliveryInputError(f"{label} must provide a callable {joined}")


def _resolve_dependencies(
    manifest_client: Any,
    asset_downloader: Any,
    installer: Any,
    ack_client: Any,
) -> Tuple[Callable[..., Any], Callable[..., Any], Callable[..., Any], Callable[..., Any]]:
    fetch_manifest = _resolve_method(
        manifest_client, "manifest_client", ("fetch_manifest_bytes",)
    )
    download_asset = _resolve_method(
        asset_downloader,
        "asset_downloader",
        ("download_asset", "download", "fetch_asset", "download_pack_asset"),
    )
    install = _resolve_method(installer, "installer", ("install",))
    acknowledge = _resolve_method(
        ack_client,
        "ack_client",
        ("acknowledge_delivery", "ack_delivery", "acknowledge", "ack"),
    )
    return fetch_manifest, download_asset, install, acknowledge


def _validate_temp_dir(temp_dir: Any) -> None:
    # Reuse the bridge's validation so an unusable temp_dir is rejected before
    # any authorization or resource request.  The original value is passed to
    # the bridge unchanged.
    if temp_dir is not None:
        _di._resolve_temp_dir(temp_dir)


def prepare_delivery(
    delivery_id: str,
    profile_id: str,
    pack_id: str,
    manifest_client: Any,
    asset_downloader: Any,
    installer: Any,
    ack_client: Any,
    cache_dir: Any,
    temp_dir: Any = None,
) -> DeliveryPreparationResult:
    """Prepare one family delivery once: authorize, download, install, ack.

    Args:
        delivery_id: Family delivery identifier to authorize and acknowledge.
        profile_id: Family profile identifier.
        pack_id: Requested pack identifier.
        manifest_client: Existing :class:`pack_client.PackManifestClient` (or
            compatible object) providing ``fetch_manifest_bytes``.
        asset_downloader: Existing :class:`asset_download.AssetDownloader`
            (or compatible object) providing ``download_asset``.
        installer: Existing :class:`installer.PackInstaller` (or compatible
            object) providing ``install``.
        ack_client: Existing :class:`delivery_ack.DeliveryAckClient` (or
            compatible object) providing ``acknowledge_delivery``.
        cache_dir: Trusted local asset cache directory.
        temp_dir: Optional existing temporary directory for the bridge ZIP.

    Returns:
        :class:`DeliveryPreparationResult` containing the installed pack and
        the acknowledgement response.

    Raises:
        DeliveryInputError: Invalid identifiers, dependencies, or temp_dir.
        PackClientError: Manifest authorization/validation failures.
        download_install.DownloadInstallError: Invalid manifest, cache, or
            temporary ZIP failures.
        installer.PackInstallError: Installation failures.
        DeliveryAckError (``pack_client.PackClientError``): Acknowledgement
            failures.  The installed version remains available for retry.

    The call is single-shot: no automatic retry is performed.  A failed or
    lost acknowledgement can be retried by calling this function again, which
    always re-authorizes the manifest and reuses verified cache data and any
    identical installed revision.
    """
    (
        validated_delivery_id,
        validated_profile_id,
        validated_pack_id,
    ) = _validate_delivery_inputs(delivery_id, profile_id, pack_id)
    fetch_manifest, download_asset, _install_method, acknowledge = (
        _resolve_dependencies(
            manifest_client,
            asset_downloader,
            installer,
            ack_client,
        )
    )
    _validate_temp_dir(temp_dir)

    # 1. Always re-authorize with delivery_id to obtain the original manifest
    #    bytes, even if the same revision is already present locally.
    raw_manifest = fetch_manifest(
        validated_pack_id,
        validated_profile_id,
        delivery_id=validated_delivery_id,
    )

    # 2. Reuse the bridge's complete manifest and asset-layout validation
    #    before any asset request is made.
    raw_manifest = _di._validate_manifest_bytes(raw_manifest)
    manifest = _di._parse_and_validate_manifest(
        raw_manifest, validated_pack_id
    )
    _di._validate_asset_layout(manifest)

    # 3. Deduplicate by digest while preserving manifest order, then download
    #    each unique asset sequentially using the delivery-scoped downloader.
    sizes_by_digest: Dict[str, int] = {}
    ordered_assets: List[Tuple[str, int]] = []
    for asset in manifest["assets"]:
        digest = asset["sha256"]
        size = asset["size"]
        previous_size = sizes_by_digest.get(digest)
        if previous_size is not None and previous_size != size:
            raise _di.ConflictingDigestSizeError(
                "manifest declares the same asset sha256 with different sizes"
            )
        if previous_size is None:
            sizes_by_digest[digest] = size
            ordered_assets.append((digest, size))
    for digest, size in ordered_assets:
        download_asset(
            validated_pack_id,
            validated_profile_id,
            None,
            digest,
            size,
            cache_dir,
            delivery_id=validated_delivery_id,
        )

    # 4. Build the temporary ZIP from the verified cache and atomically install
    #    it using the existing bridge and injected PackInstaller.
    installed = _di.install_downloaded_pack(
        raw_manifest,
        validated_pack_id,
        cache_dir,
        installer,
        temp_dir=temp_dir,
    )

    # 5. Acknowledge this exact delivery only after installation succeeded.
    acknowledgement = acknowledge(
        validated_delivery_id,
        validated_profile_id,
        validated_pack_id,
    )
    return DeliveryPreparationResult(
        delivery_id=validated_delivery_id,
        profile_id=validated_profile_id,
        pack_id=validated_pack_id,
        installed=installed,
        acknowledgement=acknowledgement,
    )


class DeliveryPreparer:
    """Reusable bound wrapper around :func:`prepare_delivery`.

    The injected dependencies, trusted cache directory, and optional
    ``temp_dir`` are bound once; each :meth:`prepare` call still performs one
    complete re-authorized preparation attempt.  The same single-writer
    constraint as :func:`prepare_delivery` applies.
    """

    def __init__(
        self,
        manifest_client: Any,
        asset_downloader: Any,
        installer: Any,
        ack_client: Any,
        cache_dir: Any,
        temp_dir: Any = None,
    ) -> None:
        _resolve_dependencies(
            manifest_client, asset_downloader, installer, ack_client
        )
        _validate_temp_dir(temp_dir)
        self.manifest_client = manifest_client
        self.asset_downloader = asset_downloader
        self.installer = installer
        self.ack_client = ack_client
        self.cache_dir = cache_dir
        self.temp_dir = temp_dir

    def prepare(
        self, delivery_id: str, profile_id: str, pack_id: str
    ) -> DeliveryPreparationResult:
        """Prepare one delivery using the bound dependencies."""
        return prepare_delivery(
            delivery_id,
            profile_id,
            pack_id,
            self.manifest_client,
            self.asset_downloader,
            self.installer,
            self.ack_client,
            self.cache_dir,
            temp_dir=self.temp_dir,
        )

    prepare_delivery = prepare
    prepare_pack_delivery = prepare


# Descriptive aliases matching the naming conventions of the sibling modules.
prepare_family_delivery = prepare_delivery
prepare_pack_delivery = prepare_delivery
DeliveryPreparation = DeliveryPreparer
FamilyDeliveryPreparer = DeliveryPreparer
