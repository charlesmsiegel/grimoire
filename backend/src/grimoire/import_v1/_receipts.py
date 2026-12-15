"""Lossless, pinned storage for a reviewed import whose cumulative receipt cannot fit one record."""

from __future__ import annotations

import base64
import json
import re
from collections.abc import Mapping
from dataclasses import replace

from grimoire.core.identity import ChatRef, LegacyId, SourceRef
from grimoire.recovered_history import HistorySource
from grimoire.store import InvalidEnvelope, LibraryStore, RecordEnvelope, SourceManifest, StoredDefinition
from grimoire.store.envelope import record_document, source_document
from grimoire.store.jsonfmt import DocumentTooLarge, MAX_FILE_BYTES, etag, is_etag, parse_segments, render, thaw
from grimoire.store.layout import address_parts, manifest_parts
from grimoire.store.replica import definition_payload_pins, parse_exact

from ._map import MARKER, ImportRefused

RECEIPT_SCHEMA = "grimoire.v1-import-receipt/0"
INDEX_SCHEMA = "grimoire.v1-import-receipt-index/1"
PAGE_SCHEMA = "grimoire.v1-import-receipt-page/1"
RECEIPT_KIND, RECEIPT_ENTITY = "receipt", "runs"
PAGE_KIND = "receipt-page"
PAGE_NAME = re.compile(r"run-([1-9][0-9]*)-page-([1-9][0-9]*)")
_RECEIPT_BYTES = MAX_FILE_BYTES


def unavailable() -> ImportRefused:
    return ImportRefused("the import receipt is missing or inconsistent", "receipt_unavailable")


def _identity(ref: SourceRef) -> tuple[str, int]:
    family, _, archive = ref.source.partition(":")
    if (family != "import" or not archive or ":" in archive or ref.kind != RECEIPT_KIND
            or ref.entity_id != RECEIPT_ENTITY or not re.fullmatch(r"r[1-9][0-9]*", ref.revision or "")):
        raise unavailable()
    return archive, int(ref.revision[1:])


def _page_ref(ref: SourceRef, run: int, ordinal: int) -> SourceRef:
    return SourceRef(ref.source, PAGE_KIND, f"run-{run}-page-{ordinal}", "r1")


def _bytes(record: RecordEnvelope) -> bytes:
    data = render(record_document(record, None))
    if len(data) > _RECEIPT_BYTES:
        raise DocumentTooLarge("the receipt exceeds its document budget")
    return data


def receipt_records(receipt: RecordEnvelope) -> tuple[RecordEnvelope, ...]:
    """One unchanged legacy receipt, or bounded pages followed by their index."""
    try:
        _bytes(receipt)
        return (receipt,)
    except DocumentTooLarge:
        pass
    ref = receipt.address
    assert isinstance(ref, SourceRef)
    archive, run = _identity(ref)
    raw = json.dumps(thaw(receipt.payload), sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    pages: list[RecordEnvelope] = []
    descriptors: list[dict[str, str]] = []

    def page(**fields: object) -> RecordEnvelope:
        ordinal = len(pages) + 1
        return RecordEnvelope(_page_ref(ref, run, ordinal), {"archive_id": archive, "run": run, "ordinal": ordinal,
                                                            **fields}, owner=receipt.owner, extra={"schema": PAGE_SCHEMA})

    def add(record: RecordEnvelope) -> None:
        descriptors.append({"ref": str(record.address), "etag": etag(_bytes(record))})
        pages.append(record)

    try:
        offset = 0
        while offset < len(raw):
            capacity = 3 * ((_RECEIPT_BYTES - len(_bytes(page(data="")))) // 4)
            if capacity <= 0:
                raise DocumentTooLarge("a receipt page has no room for data")
            chunk = raw[offset:offset + capacity]
            add(page(data=base64.b64encode(chunk).decode("ascii")))
            offset += len(chunk)
        pins = sorted(map(str, definition_payload_pins(receipt)))
        start = 0
        while start < len(pins):
            # In the native two-space JSON layout a nonempty list adds a newline and
            # indentation around its rows. Reference texts are portable ASCII.
            remaining = _RECEIPT_BYTES - len(_bytes(page(pins=[]))) - 6
            stop = start
            while stop < len(pins) and (cost := len(pins[stop]) + 10) <= remaining:
                remaining -= cost
                stop += 1
            if stop == start:
                raise DocumentTooLarge("a receipt page has no room for a pin")
            add(page(pins=pins[start:stop]))
            start = stop
        index = replace(receipt, payload={"archive_id": archive, "run": run, "page_count": len(pages),
                                         "byte_length": len(raw), "pages": descriptors},
                        extra={"schema": INDEX_SCHEMA})
        _bytes(index)
    except DocumentTooLarge as error:
        raise ImportRefused(str(error), "receipt_too_large") from None
    return (*pages, index)


def _paged_payload(lookup, root: StoredDefinition, fields: Mapping, archive: str, run: int) -> Mapping:
    ref = root.ref
    pages = fields.get("pages")
    count, length = fields.get("page_count"), fields.get("byte_length")
    if (not isinstance(pages, (tuple, list)) or type(count) is not int or count != len(pages) or count < 1
            or type(length) is not int or length < 1 or set(fields) != {"archive_id", "run", "pages",
                                                                       "page_count", "byte_length"}):
        raise unavailable()
    chunks = []
    pins: list[str] = []
    for ordinal, descriptor in enumerate(pages, 1):
        address = _page_ref(ref, run, ordinal)
        if (not isinstance(descriptor, Mapping) or set(descriptor) != {"ref", "etag"}
                or descriptor["ref"] != str(address) or not is_etag(descriptor["etag"])):
            raise unavailable()
        stored = lookup(address)
        if (not isinstance(stored, StoredDefinition) or stored.etag != descriptor["etag"]
                or stored.envelope.owner != root.envelope.owner or stored.envelope.extra != {"schema": PAGE_SCHEMA}):
            raise unavailable()
        page = stored.envelope.payload
        if (not isinstance(page, Mapping) or page.get("archive_id") != archive or type(page.get("run")) is not int
                or page["run"] != run or type(page.get("ordinal")) is not int or page["ordinal"] != ordinal):
            raise unavailable()
        keys = set(page) - {"archive_id", "run", "ordinal"}
        if keys == {"data"} and isinstance(page["data"], str) and page["data"] and not pins:
            try:
                chunks.append(base64.b64decode(page["data"], validate=True))
            except ValueError:
                raise unavailable() from None
        elif (keys == {"pins"} and isinstance(page["pins"], (list, tuple)) and page["pins"]
              and all(isinstance(pin, str) for pin in page["pins"])):
            pins.extend(page["pins"])
        else:
            raise unavailable()
    if sum(map(len, chunks)) != length:
        raise unavailable()
    try:
        payload = parse_segments(chunks)
        expected = definition_payload_pins(RecordEnvelope(ref, payload, extra={"schema": RECEIPT_SCHEMA}))
    except (ValueError, InvalidEnvelope):
        raise unavailable() from None
    if pins != sorted(map(str, expected)):
        raise unavailable()
    return payload


class ReceiptHistory:
    """One archive's explicit head and physical revisions, captured by the store or its read-only view."""

    def __init__(self, archive, source, entities, lookup):
        self.owner = source.owner
        self.root = SourceRef(f"import:{archive}", RECEIPT_KIND, RECEIPT_ENTITY)
        self.lookup = lookup
        if source.extra.get(MARKER) != {"archive_id": archive, "receipts": True}:
            raise unavailable()
        self.head = source.heads.get(f"{RECEIPT_KIND}/{RECEIPT_ENTITY}", "")
        if not re.fullmatch(r"r[1-9][0-9]*", self.head):
            raise unavailable()
        self.run = int(self.head[1:])
        runs = entities.get((RECEIPT_KIND, RECEIPT_ENTITY), ())
        if len(runs) != self.run or self.head not in runs or any(not re.fullmatch(r"r[1-9][0-9]*", r) or int(r[1:]) > self.run for r in runs):
            raise unavailable()
        self.pages = {}
        for (kind, name), revisions in entities.items():
            if kind == PAGE_KIND:
                match = PAGE_NAME.fullmatch(name)
                if not match or int(match[1]) > self.run or set(revisions) != {"r1"}:
                    raise unavailable()
                self.pages.setdefault(int(match[1]), set()).add(int(match[2]))

    def read(self, revision):
        ref = self.root.at(revision)
        stored = self.lookup(ref)
        if not isinstance(stored, StoredDefinition) or stored.ref != ref or stored.envelope.owner != self.owner:
            raise unavailable()
        fields = resolved_payload(self.lookup, stored)
        count = stored.envelope.payload["page_count"] if stored.envelope.extra.get("schema") == INDEX_SCHEMA else 0
        physical = self.pages.get(fields["run"], ())
        if len(physical) != count or any(n > count for n in physical):
            raise unavailable()
        return stored, fields


def resolved_payload(lookup, stored: StoredDefinition) -> Mapping:
    """Decode the same immutable receipt from either the active store or a captured library view."""
    archive, run = _identity(stored.ref)
    fields = stored.envelope.payload
    schema = stored.envelope.extra.get("schema")
    if not _matches(fields, archive, run):
        raise unavailable()
    if schema == INDEX_SCHEMA:
        fields = _paged_payload(lookup, stored, fields, archive, run)
    elif schema != RECEIPT_SCHEMA:
        raise unavailable()
    if not _matches(fields, archive, run):
        raise unavailable()
    mapping = fields.get("mapping")
    if (not _text_map(fields.get("written")) or not _text_map(fields.get("desired", {}))
            or not isinstance(mapping, Mapping) or not all(isinstance(rows, (tuple, list))
            and all(isinstance(row, Mapping) for row in rows) for rows in mapping.values())):
        raise unavailable()
    proofs = fields.get("scene_identities", {})
    if not isinstance(proofs, Mapping):
        raise unavailable()
    for key, proof in proofs.items():
        if (not isinstance(proof, Mapping) or set(proof) - {"admitted_run"} != {"campaign", "identity", "legacy_id", "sha256", "unique", "base"}
                or "admitted_run" in proof and (type(proof["admitted_run"]) is not int or not 1 <= proof["admitted_run"] <= run)
                or type(proof["unique"]) is not bool or not (is_etag(proof["base"]) or
                proof["base"] is None and not proof["unique"])):
            raise unavailable()
        try:
            ChatRef.parse(key)
            legacy = LegacyId.parse(proof["legacy_id"])
            HistorySource(archive, proof["campaign"], legacy.path, proof["sha256"], 0, proof["identity"])
        except (ValueError, TypeError):
            raise unavailable() from None
        if legacy.archive_id != archive or proof["unique"] and not proof["identity"]:
            raise unavailable()
    return fields


def _matches(fields: object, archive: str, run: int) -> bool:
    return (isinstance(fields, Mapping) and fields.get("archive_id") == archive
            and type(fields.get("run")) is int and fields.get("run") == run)


def _text_map(value: object) -> bool:
    return isinstance(value, Mapping) and all(isinstance(v, str) for v in value.values())


def read_receipt_payload(store: LibraryStore, ref: SourceRef) -> dict:
    """Read the full, reviewed logical payload of a specific current or historical pinned receipt."""
    archive, _ = _identity(ref)
    with store.read_pass():
        source = store.check_source(ref.source)
        if isinstance(source, str):
            raise unavailable()
        receipts = ReceiptHistory(archive, source.manifest, store.source_entities(ref.source), store.check_definition)
        _, head = receipts.read(receipts.head)
        return thaw(head if ref.revision == receipts.head else receipts.read(ref.revision)[1])


def reviewed_head(store, archive, owner, *, owner_custody=False):
    """Return the cumulative approval and the exact files on which that read depends."""
    from grimoire.peersync.pairing import pairing_ended
    from grimoire.sync.turns import open_conflicts

    with store.read_pass():
        source_name = f"import:{archive}"
        source = store.read_source(source_name)
        if source.manifest.owner != owner:
            raise unavailable()
        receipt = ReceiptHistory(archive, source.manifest, store.source_entities(source_name), store.check_definition)
        head, fields = receipt.read(receipt.head)
        anchor = "/".join(manifest_parts(source_name))
        proof = {anchor: source.etag, "/".join(address_parts(head.ref)): head.etag}
        if head.envelope.extra.get("schema") == INDEX_SCHEMA:
            for page in head.envelope.payload["pages"]:
                proof["/".join(address_parts(SourceRef.parse(page["ref"])))] = page["etag"]

        def equivalent_title(path, raw):
            if path != anchor:
                return False
            try:
                kept = parse_exact(manifest_parts(source_name), raw)
            except InvalidEnvelope:
                return False
            if not isinstance(kept, SourceManifest):
                return False
            kept_without_title = source_document(replace(kept, title=None), None)
            live_without_title = source_document(replace(source.manifest, title=None), None)
            return render(kept_without_title) == render(live_without_title)

        conflicts, complete = open_conflicts(store, anchor, (anchor,), additional_paths=proof, require_kept=True,
                                             ended=lambda peer: pairing_ended(store, peer),
                                             accept_kept=equivalent_title if owner_custody else None)
        if conflicts or not complete:
            raise unavailable()
        return fields, tuple(proof.items())


def archived_receipts(store, archive, owner):
    """Yield independently readable approvals for historical custody, newest first."""
    from grimoire.peersync.pairing import pairing_ended
    from grimoire.store import StoreError
    from grimoire.sync.turns import open_conflicts

    source = f"import:{archive}"
    manifest = store.read_source(source).manifest
    if manifest.owner != owner or manifest.extra.get(MARKER) != {"archive_id": archive, "receipts": True}:
        raise unavailable()
    entity = RECEIPT_KIND, RECEIPT_ENTITY
    head = SourceRef(source, *entity, manifest.heads.get("/".join(entity), ""))
    _, limit = _identity(head)
    anchor = "/".join(manifest_parts(source))

    def held(path):
        conflicts, complete = open_conflicts(store, path, (path,), require_kept=True,
                                             ended=lambda peer: pairing_ended(store, peer))
        return bool(conflicts) or not complete

    def physical(ref):
        parts = address_parts(ref)
        path = "/".join(parts)
        data = store.read_exact(path)
        record = parse_exact(parts, data) if data is not None and not held(path) else None
        if not isinstance(record, RecordEnvelope) or record.address != ref or record.owner != owner:
            raise unavailable()
        return StoredDefinition(ref, record.name, record, etag(data))

    head_held = held(anchor)
    names = store.source_entities(source).get(entity, ())
    revisions = sorted((name for name in names if re.fullmatch(r"r[1-9][0-9]*", name)),
                       key=lambda name: int(name[1:]), reverse=True)
    for name in revisions:
        try:
            ref = head.at(name)
            _, run = _identity(ref)
            if run <= limit and (ref != head or not head_held):
                yield resolved_payload(physical, physical(ref)), ref == head
        except (KeyError, OSError, StoreError, TypeError, ValueError):
            continue
