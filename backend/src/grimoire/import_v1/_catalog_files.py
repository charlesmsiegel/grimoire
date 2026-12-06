"""Private immutable V1 catalog data and its independently published device-local binding."""
from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
from pathlib import Path

from grimoire.library import check_write_destination
from grimoire.store.diskops import DiskOps, is_link

from ._map import ImportRefused


def encoded(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def identity(path: Path) -> tuple[int, int]:
    info = path.lstat()
    if is_link(path) or not stat.S_ISDIR(info.st_mode) or not info.st_ino:
        raise ImportRefused("A stable, local directory is required for this catalog.", "catalog_path")
    return info.st_dev, info.st_ino


def _regular(path: Path):
    info = path.lstat()
    if is_link(path) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ImportRefused("The inventory path is unsafe. Choose safe private storage and refresh.", "catalog_path")
    return info


class CatalogFiles:
    def __init__(self, home: Path, destination: Path, environ):
        self.home, self.destination, self.environ = home, destination, environ
        self.key = digest(os.fsencode(os.path.normcase(str(destination))))[:32]

    def folder(self, *, trusted: bool, source: Path | None = None, create: bool = False) -> Path:
        root = self.home / (".grimoire-v2-catalog-state" if trusted else ".grimoire-v2-catalog-cache")
        protected = (self.destination, source) if source is not None else (self.destination,)
        for path in (p for p in protected if p is not None):
            if root == path or root.is_relative_to(path) or path.is_relative_to(root):
                raise ImportRefused("The catalog and library folders overlap.", "catalog_path")
        if create:
            check_write_destination(root, home=self.home, environ=self.environ)
        for parent in (*reversed(root.parents), root, root / self.key):
            if is_link(parent):
                raise ImportRefused("The private inventory path contains a link.", "catalog_path")
            if create and (parent / ".git").exists():
                raise ImportRefused("Choose inventory storage outside this Git worktree.", "catalog_path")
        folder = root / self.key
        for path in (root, folder):
            if create:
                path.mkdir(mode=0o700, exist_ok=True)
            if is_link(path):
                raise ImportRefused("The private inventory path contains a link.", "catalog_path")
            if path.exists():
                identity(path)
                if os.name == "posix" and (path.stat().st_uid != os.getuid() or stat.S_IMODE(path.stat().st_mode) & 0o077):
                    raise ImportRefused("The inventory directory needs private owner permissions.", "catalog_path")
        return folder

    @staticmethod
    def read(path: Path) -> bytes:
        prior = _regular(path)
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
        with os.fdopen(fd, "rb") as stream:
            if not os.path.samestat(prior, os.fstat(stream.fileno())):
                raise ImportRefused("The inventory changed; refresh it.", "catalog_changed")
            return stream.read()

    def publish(self, path: Path, payload: bytes, *, trusted: bool, source: Path) -> None:
        folder = self.folder(trusted=trusted, source=source, create=True)
        key = identity(folder)
        fd, temporary = tempfile.mkstemp(dir=folder, prefix=".catalog-")
        temp = Path(temporary)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            if self.folder(trusted=trusted, source=source) != path.parent or identity(folder) != key:
                raise ImportRefused("The catalog directory changed before publication.", "catalog_changed")
            if path.exists() or is_link(path):
                _regular(path)
            DiskOps().replace(temp, path)
        finally:
            if identity(folder) == key:
                temp.unlink(missing_ok=True)

    def discard(self, path: Path, *, source: Path) -> None:
        """Best-effort removal of one inactive private cache file."""
        try:
            if self.folder(trusted=False, source=source) == path.parent:
                _regular(path)
                path.unlink()
        except (OSError, ImportRefused):
            pass
