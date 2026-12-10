"""In-process, private custody of exact artwork until the native import is sealed."""
from __future__ import annotations

from _thread import LockType
from dataclasses import dataclass
import hashlib
import tempfile
from threading import Lock
from weakref import finalize

from grimoire.store import StaleWrite


class _PrivateFile:
    def __init__(self):
        self.stream = tempfile.TemporaryFile()
        self.lock: LockType = Lock()
        finalize(self, self.stream.close)


@dataclass(frozen=True)
class CapturedBytes:
    backing: _PrivateFile
    offset: int
    size: int
    sha256: str

    def read(self) -> bytes:
        with self.backing.lock:
            self.backing.stream.seek(self.offset)
            data = self.backing.stream.read(self.size)
        if len(data) != self.size or hashlib.sha256(data).hexdigest() != self.sha256:
            raise StaleWrite([("artwork", "private capture differs from the selected bytes")])
        return data


class ArtCapture:
    """One delete-on-close file, shared by path aliases, scopes and captured native pages."""
    def __init__(self):
        self.backing: _PrivateFile | None = None
        self.files = {}
        self.paths = {}
        self.formats = {}

    def save(self, data: bytes) -> CapturedBytes:
        digest = hashlib.sha256(data).hexdigest()
        if digest not in self.files:
            if self.backing is None:
                self.backing = _PrivateFile()
            with self.backing.lock:
                offset = self.backing.stream.seek(0, 2)
                self.backing.stream.write(data)
            self.files[digest] = CapturedBytes(self.backing, offset, len(data), digest)
        return self.files[digest]

    def file(self, path, read):
        if path not in self.paths:
            self.paths[path] = self.save(read(path))
        return self.paths[path]

    def release(self):
        # Outstanding per-file preview readers can still own the private file.
        self.files.clear()
        self.paths.clear()
        self.formats.clear()
        self.backing = None
