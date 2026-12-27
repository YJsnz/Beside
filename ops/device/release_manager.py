"""Isolated device release pointer and crash recovery.

Run a single management writer. Reader data lives outside release directories.
The service launcher must resolve current.json before starting a release.
"""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import tempfile


class ReleaseError(RuntimeError):
    pass


def _release_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", value):
        raise ReleaseError("invalid release ID")
    return value


class ReleaseManager:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.current_file = self.root / "current.json"
        self.pending_file = self.root / "activation.json"

    def _write(self, path, data):
        fd, name = tempfile.mkstemp(dir=self.root, prefix=".release-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(data, stream, sort_keys=True)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, path)
            if os.name == "posix":
                directory = os.open(self.root, os.O_RDONLY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
        finally:
            if os.path.exists(name):
                os.unlink(name)

    @property
    def current(self):
        if not self.current_file.exists():
            return None
        return _release_id(json.loads(self.current_file.read_text(encoding="utf-8"))["release"])

    def verify(self, release):
        release = _release_id(release)
        root = self.root / "releases" / release
        if not root.is_dir() or root.is_symlink() or root.resolve() != root:
            raise ReleaseError("invalid release directory")
        manifest_path = root / "release.json"
        if manifest_path.is_symlink():
            raise ReleaseError("invalid release manifest")
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if set(manifest) != {"release", "files"} or manifest["release"] != release or not manifest["files"]:
                raise ReleaseError("invalid release manifest")
            files = manifest["files"]
            if not isinstance(files, dict):
                raise ReleaseError("invalid release files")
            for name, digest in files.items():
                if (not isinstance(name, str) or not name or "\\" in name or ":" in name
                        or PurePosixPath(name).is_absolute() or any(p in ("", ".", "..") for p in name.split("/"))
                        or name == "release.json" or not isinstance(digest, str)
                        or not re.fullmatch(r"[0-9a-f]{64}", digest)):
                    raise ReleaseError("invalid release file entry")
                path = root / name
                if path.resolve() != path or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                    raise ReleaseError("release file verification failed")
            actual = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file() or p.is_symlink()}
            if actual != set(files) | {"release.json"}:
                raise ReleaseError("unexpected release files")
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise ReleaseError("could not verify release") from error
        return root

    def _point_to(self, release):
        if release is None:
            self.current_file.unlink(missing_ok=True)
        else:
            self._write(self.current_file, {"release": _release_id(release)})

    def recover(self):
        if not self.pending_file.exists():
            return False
        pending = json.loads(self.pending_file.read_text(encoding="utf-8"))
        previous = pending["previous"]
        if previous is not None:
            self.verify(previous)
        self._point_to(previous)
        self.pending_file.unlink()
        return True

    def activate(self, release, health_check):
        if self.pending_file.exists():
            raise ReleaseError("recover interrupted activation first")
        target = self.verify(release)
        previous = self.current
        if previous == release:
            return False
        if previous is not None:
            self.verify(previous)
        self._write(self.pending_file, {"previous": previous, "target": release})
        try:
            self._point_to(release)
            if health_check(target) is not True:
                raise ReleaseError("release health check failed")
        except Exception:
            self.recover()
            raise
        self.pending_file.unlink()
        return True
