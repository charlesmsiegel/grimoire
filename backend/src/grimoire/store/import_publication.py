"""A reviewed V1 publication and its unapproved, device-local preparation files."""
from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from grimoire.core.identity import SourceRef, validate_segment

from .errors import StaleWrite, StoreError
from .jsonfmt import etag, is_etag
from .layout import TXN

if TYPE_CHECKING:
    from .engine import Access
    from .library import LibraryStore

DIGEST_FORMAT = "grimoire.review-preview/1"
_PREPARED = re.compile(r"v1prep-[0-9a-f]{32}-(?:[a-z0-9_]+|~tmp[1-9][0-9]*)\.data")


def valid_operation_id(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"(?:p-[a-z0-9]{1,64}|h-[0-9a-f]{64})", value) is not None


@dataclass(frozen=True)
class ImportOperation:
    operation_id: str
    digest: str
    archive_id: str
    receipt: str

    def __post_init__(self) -> None:
        if not valid_operation_id(self.operation_id):
            raise ValueError("invalid import operation id")
        if not is_etag(self.digest):
            raise ValueError("invalid import review digest")
        validate_segment(self.archive_id, "archive_id")
        ref = SourceRef.parse(self.receipt)
        if (ref.source != "import:" + self.archive_id or ref.kind != "receipt" or ref.entity_id != "runs"
                or not re.fullmatch(r"r[1-9][0-9]*", ref.revision or "")):
            raise ValueError("invalid pinned import receipt")

    def document(self) -> dict[str, str]:
        return asdict(self)

    @classmethod
    def parse(cls, raw: object) -> ImportOperation:
        if not isinstance(raw, dict) or set(raw) != {"operation_id", "digest", "archive_id", "receipt"}:
            raise ValueError("invalid import operation fields")
        return cls(**raw)


def review_digest(etags: Mapping[str, str], *, kind: str = "v1") -> str:
    """Hash review-preview/1 in path order, with bounded serialized working memory."""
    digest = hashlib.sha256()
    prefix = json.dumps([DIGEST_FORMAT, kind], separators=(",", ":"))
    digest.update((prefix[:-1] + ",[").encode("ascii"))
    for index, path in enumerate(sorted(etags)):
        tag = etags[path]
        if not is_etag(tag):
            raise ValueError("invalid reviewed file digest")
        if index:
            digest.update(b",")
        digest.update(json.dumps([path, tag[7:]], ensure_ascii=True, separators=(",", ":")).encode("ascii"))
    digest.update(b"]]")
    return "sha256:" + digest.hexdigest()


def is_prepared_name(name: object) -> bool:
    return isinstance(name, str) and _PREPARED.fullmatch(name) is not None


def _guard_preparation(access: Access) -> Path:
    access.guard.check_session()
    access.check_staging()
    if access.presence((TXN,)) != "present":
        raise StoreError("missing exact staging directory")
    access.guard.check_write((TXN, "v1prep-probe.data"), staging_device=access.guard.identity.device)
    return access.path((TXN,))


def _remove_prepared(access: Access, names: set[str]) -> None:
    directory = _guard_preparation(access)
    for name in names.intersection(access.ops.list_dir(directory)):
        if not is_prepared_name(name):
            raise StoreError("invalid import preparation name")
        access.guard.check_read((TXN, name))
        access.check_staged_file(name)
        access.ops.remove(directory / name)


def cleanup_abandoned_previews(access: Access) -> None:
    """Only at writable open, after native recovery, with this library's writer lock held."""
    names = {name for name in access.list_dir((TXN,)) if is_prepared_name(name)}
    if names:
        _remove_prepared(access, names)


class PreparedPreview(Mapping[str, bytes]):
    """Verified path, size, hash and private staged filename for one in-process review."""
    def __init__(self, store: LibraryStore) -> None:
        self.store = store
        self.names: dict[str, str] = {}
        self.etags: dict[str, str] = {}
        self.sizes: dict[str, int] = {}
        self._listed: set[str] | None = None

    @classmethod
    def prepare(cls, store: LibraryStore, preview: Mapping[str, bytes],
                progress: Callable[[int], None]) -> PreparedPreview:
        if not store.writable:
            raise StoreError("a read-only library cannot prepare an import")
        result = cls(store)
        prefix = "v1prep-" + uuid.uuid4().hex + "-"
        access = store._access
        with store.lock:
            store._require_consistent()
            directory = _guard_preparation(access)
            try:
                for path, data in preview.items():
                    access.guard.check_root()
                    access.check_staging()
                    created = Path(access.ops.make_temp(directory, prefix=prefix, suffix=".data"))
                    if created.parent != directory or not is_prepared_name(created.name):
                        raise StoreError("invalid staging file returned during import preparation")
                    result.names[path] = created.name
                    access.guard.check_read((TXN, created.name))
                    access.check_staged_file(created.name)
                    access.ops.write_bytes(created, data)
                    access.guard.check_read((TXN, created.name))
                    access.check_staged_file(created.name)
                    if os.lstat(created).st_size != len(data) or access.ops.read_bytes(created) != data:
                        raise StaleWrite([(path, "prepared file differs from the review")])
                    result.etags[path] = etag(data)
                    result.sizes[path] = len(data)
                    progress(len(result.names))
            except Exception:
                result.close()
                raise
        return result

    def __iter__(self) -> Iterator[str]:
        return iter(self.names)

    def __len__(self) -> int:
        return len(self.names)

    def __contains__(self, path: object) -> bool:
        return path in self.names

    def __getitem__(self, path: str) -> bytes:
        return self.reader(path, self.etags[path])()

    @contextmanager
    def reading(self) -> Iterator[None]:
        """Reuse one exact directory listing under the writer lock for a review or authorization pass."""
        access = self.store._access
        with self.store.lock:
            if self._listed is not None:
                yield
                return
            self.store._require_consistent()
            directory = _guard_preparation(access)
            self._listed = set(access.ops.list_dir(directory))
            try:
                yield
            finally:
                self._listed = None

    def reader(self, path: str, tag: str) -> Callable[[], bytes]:
        name, size = self.names[path], self.sizes[path]

        def read() -> bytes:
            access = self.store._access
            with self.reading():
                parts = (TXN, name)
                access.guard.check_read(parts)
                access.check_staged_file(name)
                location = access.path(parts)
                if name not in self._listed or os.lstat(location).st_size != size:
                    raise StaleWrite([(path, "prepared file changed since review")])
                data = access.ops.read_bytes(location)
                if etag(data) != tag:
                    raise StaleWrite([(path, "prepared file changed since review")])
                return data
        return read

    def page(self, paths: list[str]) -> Iterator[tuple[str, bytes]]:
        """Read and verify one review file at a time using one exact staging-directory listing."""
        with self.reading():
            for path in paths:
                yield path, self[path]

    def close(self) -> None:
        with self.store.lock:
            _remove_prepared(self.store._access, set(self.names.values()))
            self.names.clear()
