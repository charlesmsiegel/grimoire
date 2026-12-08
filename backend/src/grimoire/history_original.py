"""Exact source Markdown as inert, pinned definition pages of the portable V1 archive."""
from __future__ import annotations

import base64
import hashlib
from collections.abc import Callable, Mapping
from dataclasses import asdict

from grimoire.chats import CHAT_SCHEMA
from grimoire.core.identity import ChatRef, SourceRef, TranscriptRef
from grimoire.recovered_history import (
    RECOVERED_CHAT_SCHEMA, HistorySource, history_page_from_payload, recovered_chat_from_payload,
)
from grimoire.store import LibraryStore, RecordEnvelope, StoredDefinition, StoredSource
from grimoire.store.envelope import parse_record, parse_scope_record, record_document
from grimoire.store.jsonfmt import etag, is_etag, parse_strict, render
from grimoire.store.layout import address_parts, classify

ORIGINAL_SCHEMA = "grimoire.v1-scene-original/1"
CHUNK_SCHEMA = "grimoire.v1-scene-original-chunk/1"
CHUNK_BYTES = 48 * 1024


def is_attachment_kind(source: str, kind: str) -> bool:
    return (source.startswith("import:") and
            (kind in {"scene-file", "scene-file-chunk"} or (source.endswith(":history") and kind == "v1-direction")))


class OriginalUnavailable(ValueError):
    """The native original, or one of its exact source/owner proofs, is unavailable."""

    reason = "original_unavailable"


def _chunk_ref(index: SourceRef, number: int) -> SourceRef:
    return SourceRef(index.source, "scene-file-chunk", f"{index.entity_id}-{number}", "r1")


def original_records(ref: ChatRef, source: HistorySource, data: bytes, owner: str) -> tuple[RecordEnvelope, ...]:
    """Create immutable chunk records followed by their index. The importer owns publication."""
    if type(data) is not bytes or len(data) != source.size or hashlib.sha256(data).hexdigest() != source.sha256:
        raise ValueError("original bytes differ from the reviewed V1 scene")
    index = source.original_ref(ref)
    pages: list[RecordEnvelope] = []
    descriptors = []
    for offset in range(0, max(1, len(data)), CHUNK_BYTES):
        seq = len(pages) + 1
        part = data[offset:offset + CHUNK_BYTES]
        chunk = RecordEnvelope(_chunk_ref(index, seq), {"ordinal": seq, "data": base64.b64encode(part).decode("ascii")},
                               owner=owner, extra={"schema": CHUNK_SCHEMA})
        descriptors.append({"ref": str(chunk.address), "etag": etag(render(record_document(chunk, None))),
                            "size": len(part), "sha256": hashlib.sha256(part).hexdigest()})
        pages.append(chunk)
    root = RecordEnvelope(index, {"chat": str(ref), "source": asdict(source), "chunks": descriptors}, owner=owner,
                          extra={"schema": ORIGINAL_SCHEMA})
    render(record_document(root, None))
    return (*pages, root)


def _load(store: LibraryStore, ref: SourceRef, owner: str, schema: str) -> StoredDefinition:
    stored = store.check_definition(ref)
    if (not isinstance(stored, StoredDefinition) or stored.ref != ref or stored.envelope.owner != owner
            or stored.envelope.extra.get("schema") != schema or not isinstance(stored.envelope.payload, Mapping)):
        raise OriginalUnavailable("the source attachment is missing, has a different owner or is unreadable")
    return stored


def _index(store: LibraryStore, ref: ChatRef, source: HistorySource, owner: str) -> tuple:
    index = source.original_ref(ref)
    admitted = store.check_source(index.source)
    if not isinstance(admitted, StoredSource) or admitted.manifest.owner != owner:
        raise OriginalUnavailable("the original-file archive has another owner or is unavailable")
    payload = _load(store, index, owner, ORIGINAL_SCHEMA).envelope.payload
    return _descriptors(index, payload, ref, source)


def _descriptors(index: SourceRef, payload: Mapping, ref: ChatRef, source: HistorySource) -> tuple:
    if (set(payload) != {"chat", "source", "chunks"} or payload["chat"] != str(ref)
            or not isinstance(payload["source"], Mapping)):
        raise OriginalUnavailable("the source attachment names a different chat")
    try:
        claimed = HistorySource(**payload["source"])
    except (TypeError, ValueError) as error:
        raise OriginalUnavailable("invalid original source metadata") from error
    if claimed != source:
        raise OriginalUnavailable("the source attachment differs from the historical record")
    descriptors = payload["chunks"]
    if not isinstance(descriptors, tuple) or not descriptors or len(descriptors) > max(1, source.size):
        raise OriginalUnavailable("the original has no valid list of chunks")
    length = 0
    for seq, item in enumerate(descriptors, 1):
        if (not isinstance(item, Mapping) or set(item) != {"ref", "size", "etag", "sha256"}
                or item["ref"] != str(_chunk_ref(index, seq)) or not is_etag(item["etag"])
                or type(item["sha256"]) is not str or not is_etag("sha256:" + item["sha256"])
                or type(item["size"]) is not int or not 0 <= item["size"] <= CHUNK_BYTES
                or (not item["size"] and (source.size or len(descriptors) != 1))):
            raise OriginalUnavailable("invalid or out-of-order source chunk")
        length += item["size"]
    if length != source.size:
        raise OriginalUnavailable("the source chunks have the wrong total size")
    return descriptors


def _part(store: LibraryStore, item: Mapping, owner: str, seq: int) -> bytes:
    stored = _load(store, SourceRef.parse(item["ref"]), owner, CHUNK_SCHEMA)
    payload = stored.envelope.payload
    if (stored.etag != item["etag"] or set(payload) != {"ordinal", "data"} or type(payload["ordinal"]) is not int
            or payload["ordinal"] != seq or type(payload["data"]) is not str
            or len(payload["data"]) != 4 * ((item["size"] + 2) // 3)):
        raise OriginalUnavailable("the original chunk differs from its pinned version")
    try:
        part = base64.b64decode(payload["data"], validate=True)
    except ValueError as error:
        raise OriginalUnavailable("the original chunk cannot be decoded") from error
    if len(part) != item["size"] or hashlib.sha256(part).hexdigest() != item["sha256"]:
        raise OriginalUnavailable("the original chunk differs from its reviewed bytes")
    return part


def original_page(store: LibraryStore, ref: ChatRef, source: HistorySource, owner: str, seq: int) -> tuple[bytes, int]:
    """One verified part for an already-authorized owner, numbered from 1."""
    with store.read_pass():
        descriptors = _index(store, ref, source, owner)
        if type(seq) is not int or not 1 <= seq <= len(descriptors):
            raise ValueError("original page number is outside the attachment")
        return _part(store, descriptors[seq - 1], owner, seq), len(descriptors)


def read_original(store: LibraryStore, ref: ChatRef, source: HistorySource, owner: str) -> bytes:
    """Read exact bytes for an already-authorized owner, including preamble, comments and line endings."""
    with store.read_pass():
        descriptors = _index(store, ref, source, owner)
        data = b"".join(_part(store, item, owner, seq) for seq, item in enumerate(descriptors, 1))
        if hashlib.sha256(data).hexdigest() != source.sha256:
            raise OriginalUnavailable("the complete file differs from the reviewed source digest")
        return data



def missing_original_dependency(path: str, data: bytes | None, final: Callable[[str], bytes | None]) -> str | None:
    """Require exact archive pages on the receiver, including when missing on both sides."""
    parts = tuple(path.split("/"))
    # Only these two record families can own an original or its chunks.
    if data is None or ("scene-file" not in parts and "chats" not in parts):
        return None
    found = classify(parts)
    if found is None:
        return None
    kind, ref = found
    try:
        if kind == "definition" and isinstance(ref, SourceRef) and is_attachment_kind(ref.source, ref.kind):
            envelope, _ = parse_record(parse_strict(data))
            if ref.kind != "scene-file":
                return None
            if envelope.extra.get("schema") != ORIGINAL_SCHEMA:
                raise OriginalUnavailable("invalid original-file index")
            payload = envelope.payload
            scene = ChatRef.parse(payload["chat"])
            source = HistorySource(**payload["source"])
            if source.original_ref(scene) != ref:
                raise OriginalUnavailable("invalid original-file pin")
            for item in _descriptors(ref, payload, scene, source):
                target = "/".join(address_parts(SourceRef.parse(item["ref"])))
                raw = final(target)
                if raw is None or etag(raw) != item["etag"]:
                    return f"original chunk missing or changed: {target}"
        elif kind == "chat" and isinstance(ref, ChatRef):
            envelope, _ = parse_scope_record(parse_strict(data))
            if envelope.schema == RECOVERED_CHAT_SCHEMA:
                historical = envelope.payload
            elif (envelope.schema == CHAT_SCHEMA and isinstance(envelope.payload, Mapping)
                  and "v1_history" in envelope.payload):
                historical = envelope.payload["v1_history"]
            else:
                return None
            chat = recovered_chat_from_payload(ref, RECOVERED_CHAT_SCHEMA, historical)
            target = "/".join(address_parts(chat.source.original_ref(ref)))
            if final(target) is None:
                return f"original-file index missing: {target}"
            for seq in range(chat.first_page, chat.first_page + chat.page_count):
                page_ref = TranscriptRef(ref.campaign_id, ref.chat_id, seq)
                target = "/".join(address_parts(page_ref))
                raw = final(target)
                if raw is None:
                    return f"historical transcript page missing: {target}"
                page, _ = parse_scope_record(parse_strict(raw))
                if page.owner != envelope.owner or page.address != page_ref:
                    return f"historical transcript page belongs to another chat: {target}"
                if history_page_from_payload(page_ref, page.schema, page.payload).source_sha256 != chat.source.sha256:
                    return f"historical transcript page belongs to another source: {target}"
    except (ValueError, TypeError, KeyError, AttributeError):
        return "historical file or transcript dependency is malformed"
    return None
