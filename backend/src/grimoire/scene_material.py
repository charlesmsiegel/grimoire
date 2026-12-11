"""Source-qualified, pinned V1 instruction and response files belonging to one native scope."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass

from grimoire.core.identity import LegacyId, SourceRef
from grimoire.history_original import OriginalUnavailable, _load, _part, chunk_descriptors, file_records
from grimoire.store import StoredSource
from grimoire.store.jsonfmt import is_etag

FILE_SCHEMA = "grimoire.v1-instruction-file/1"


@dataclass(frozen=True, slots=True)
class SourceFile:
    archive: str
    scope: str
    path: str
    family: str
    sha256: str
    size: int
    parent_sha256: str | None = None
    members: tuple = ()

    def __post_init__(self) -> None:
        LegacyId(self.archive, self.path)
        if self.parent_sha256 is not None and not is_etag("sha256:" + self.parent_sha256):
            raise ValueError("invalid parent document digest")
        if not isinstance(self.members, (tuple, list)) or any(not isinstance(k, (tuple, list)) or not k or
                not all(isinstance(s, str) for s in k) for k in self.members):
            raise ValueError("invalid member selectors")
        object.__setattr__(self, "members", tuple(tuple(k) for k in self.members))
        if (not isinstance(self.scope, str) or not self.scope or not isinstance(self.family, str)
                or not self.family or not isinstance(self.sha256, str) or not is_etag("sha256:" + self.sha256)
                or type(self.size) is not int or self.size < 0):
            raise ValueError("invalid instruction-file identity")

    @property
    def pin(self) -> SourceRef:
        parts = [self.scope, self.path, self.family, self.sha256]
        if self.parent_sha256 is not None:
            parts.extend((self.parent_sha256, self.members))
        coordinate = json.dumps(parts, separators=(",", ":")).encode()
        return SourceRef(f"import:{self.archive}", "instruction-file",
                         "m-" + hashlib.sha256(coordinate).hexdigest()[:32], "r1")

    def records(self, data: bytes, owner: str):
        if len(data) != self.size or hashlib.sha256(data).hexdigest() != self.sha256:
            raise ValueError("instruction file differs from its reviewed digest")
        origin = asdict(self)
        if self.parent_sha256 is None:
            del origin["members"], origin["parent_sha256"]
        return file_records(self.pin, {"source": origin}, FILE_SCHEMA, data, owner)


def file_descriptors(ref: SourceRef, envelope):
    payload = envelope.payload
    if (envelope.extra.get("schema") != FILE_SCHEMA or not isinstance(payload, Mapping)
            or set(payload) != {"source", "chunks"} or not isinstance(payload["source"], Mapping)):
        raise OriginalUnavailable("instruction-file index is malformed")
    source = SourceFile(**payload["source"])
    if source.pin != ref:
        raise OriginalUnavailable("instruction-file identity differs from its pin")
    return chunk_descriptors(ref, payload["chunks"], source.size)


def file_page(store, ref: SourceRef, owner: str, seq: int):
    with store.read_pass():
        index = _load(store, ref, owner, FILE_SCHEMA).envelope
        parts = file_descriptors(ref, index)
        if type(seq) is not int or not 1 <= seq <= len(parts):
            raise OriginalUnavailable("the page is outside the verified file")
        return _part(store, parts[seq - 1], owner, seq), len(parts)


def read_file(store, ref: SourceRef, owner: str) -> bytes:
    """Verify all chunks and the whole file. The caller first authorizes the library owner."""
    with store.read_pass():
        admitted = store.check_source(ref.source)
        if not isinstance(admitted, StoredSource) or admitted.manifest.owner != owner:
            raise OriginalUnavailable("the owning archive is unavailable")
        index = _load(store, ref, owner, FILE_SCHEMA).envelope
        try:
            descriptors = file_descriptors(ref, index)
        except (KeyError, ValueError, TypeError) as error:
            raise OriginalUnavailable("invalid instruction-file index") from error
        data = b"".join(_part(store, item, owner, seq) for seq, item in enumerate(descriptors, 1))
        if hashlib.sha256(data).hexdigest() != index.payload["source"]["sha256"]:
            raise OriginalUnavailable("the complete instruction file differs from its digest")
        return data
