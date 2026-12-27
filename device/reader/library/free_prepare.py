"""Prepare authorized reading packs using verified downloadable assets."""

from pathlib import Path

from . import download_install


class FreePackPreparer:
    """Single-writer preparation for free, family and class reading sources."""

    def __init__(self, manifest_client, asset_client, installer, cache_dir, *, voice_id, temp_dir=None):
        self.manifests, self.assets, self.installer = manifest_client, asset_client, installer
        self.cache_dir, self.voice_id, self.temp_dir = Path(cache_dir), voice_id, temp_dir

    def prepare(self, binding):
        args = (binding.pack_id, binding.profile_id, binding.assignment_id)
        source = ({"delivery_id": binding.family_delivery_id}
                  if binding.family_delivery_id is not None else {})
        raw = self.manifests.fetch_manifest_bytes(*args, **source)
        manifest = download_install._parse_and_validate_manifest(raw, binding.pack_id)
        download_install._validate_asset_layout(manifest)
        if ((manifest["bookId"], manifest["editionId"], manifest["packRevision"]) !=
                (binding.book_id, binding.edition_id, binding.pack_revision)
                or manifest.get("narrationId") != self.voice_id):
            raise ValueError("authorized pack identity or voice mismatch")
        installed = self.installer.get_installed(binding.book_id, binding.edition_id,
                                                  binding.pack_revision, verify=True)
        if installed is not None:
            if installed.manifest != manifest:
                raise ValueError("installed pack conflicts with authorized manifest")
            return installed
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        seen = set()
        for asset in manifest["assets"]:
            digest = asset["sha256"]
            if digest not in seen:
                self.assets.download_asset(*args, digest, asset["size"], self.cache_dir,
                                           free_reading=binding.assignment_id is None and not source,
                                           **source)
                seen.add(digest)
        # Reauthorize after a potentially long download and before publication.
        if self.manifests.fetch_manifest_bytes(*args, **source) != raw:
            raise ValueError("authorized manifest changed during download")
        return download_install.install_downloaded_pack(raw, binding.pack_id, self.cache_dir,
            self.installer, temp_dir=self.temp_dir)
