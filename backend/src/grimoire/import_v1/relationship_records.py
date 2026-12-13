"""Qualified native coordinates for V1 standings and historical change rows."""
from __future__ import annotations

import json
from base64 import b32encode
from collections import Counter
from hashlib import sha256

from grimoire.core.identity import SourceRef
from grimoire.migrate_v1._text import safe_id
from grimoire.store import InvalidEnvelope, RecordEnvelope, SourceManifest
from grimoire.store.jsonfmt import MAX_FILE_BYTES, render

STANDING = "relationship_standing"
HISTORY = "relationship_history"
FILES = {"relationships.json": STANDING, "relationship_history.json": HISTORY}
COORDINATE = "v1_relationships"
ADMISSION = "grimoire.v1-relationships/1"
PROOF = "grimoire.v1-relationships-receipt/1"
ROW = "grimoire.v1-relationship-standing/1"
PAGE = "grimoire.v1-relationship-history-page/1"
AXES = ("trust", "affection", "tension")
_HISTORY_TEXT = ("id", "ts", "scene", "source", "kind", "a", "b", "label", "before", "after")
_PAGE_BUDGET = 256 * 1024


def _token(content):
    return b32encode(sha256(content).digest()[:16]).decode("ascii").rstrip("=").lower()


def family_ref(archive, scope, family):
    key = _token(render({"archive": archive, "scope": str(scope), "family": family}))
    return SourceRef(f"import:rel-{key}", "admission", "current")


def standing_ref(archive, scope, name):
    key = _token(render({"archive": archive, "scope": str(scope), "standing": name}))
    return SourceRef(f"import:rel-{key}", "standing", "current")


def proof_ref(ref):
    return SourceRef(ref.source, "receipt", "proof")


def revision(ref, schema, owner, payload):
    token = _token(render(payload))
    return RecordEnvelope(ref.at("r-" + token), payload, owner=owner, extra={"schema": schema})


def manifest(record, identity, required=()):
    address = record.address
    return SourceManifest(address.source, record.owner, extra={COORDINATE: identity},
                          heads={f"{ref.kind}/{ref.entity_id}": ref.revision for ref in (address, *required)})


def source_coordinates(source):
    return {"path": source.path, "family": source.family, "sha256": source.sha256, "size": source.size}


def actor_token(value):
    if not isinstance(value, str):
        return False
    kind, sep, name = value.partition(":")
    return bool(sep and kind in ("characters", "pcs") and safe_id(name) and ":" not in name)


class _LegacyObject(dict):
    def __init__(self, pairs):
        super().__init__()
        self.repeated = set()
        for name, value in pairs:
            if name in self:
                self.repeated.add(name)
            self[name] = value


def _object(raw):
    try:
        parsed = json.loads(raw.decode("utf-8"), object_pairs_hook=_LegacyObject)
    except RecursionError as error:
        raise ValueError("Relationship records are nested too deeply.") from error
    if not isinstance(parsed, _LegacyObject) or parsed.repeated:
        raise ValueError("The relationship document has ambiguous fields.")
    return parsed


def read_standing(raw):
    source = _object(raw)
    ready, pending, seen = {}, {}, set()
    for kind, field, sep in (("feeling", "feelings", "->"), ("bond", "bonds", "|")):
        rows = source.get(field, {})
        if not isinstance(rows, dict):
            pending[field] = "relationship_rows_unreadable"
            continue
        for row_key, row in rows.items():
            a, _, b = row_key.partition(sep)
            problem_id = f"{field}/{row_key}".encode("utf-8", "backslashreplace").decode("utf-8")
            if not actor_token(a) or not actor_token(b) or a == b:
                pending[problem_id] = "relationship_pair_unverified"
                continue
            if kind == "bond":
                a, b = sorted((a, b))
            key = sep.join((a, b))
            duplicate = key in seen
            seen.add(key)
            if duplicate:
                ready.pop(key, None)
                pending[problem_id] = "relationship_pair_ambiguous"
            elif row_key in getattr(rows, "repeated", ()) or not isinstance(row, dict) or row.repeated:
                pending[problem_id] = "relationship_row_unreadable"
            else:
                saved = {"id": row_key, "kind": kind, "a": a, "b": b, "values": row}
                try:
                    render(saved)
                except InvalidEnvelope:
                    pending[problem_id] = "relationship_row_unrepresentable"
                else:
                    ready[key] = saved
    return ready, pending


def read_history(raw):
    source = _object(raw)
    entries = source.get("entries")
    if not isinstance(entries, list):
        raise ValueError("The V1 relationship history needs its physical entries.")
    counts = Counter(row.get("id") for row in entries
                     if isinstance(row, dict) and isinstance(row.get("id"), str))
    ready, pending = [], {}
    for ordinal, row in enumerate(entries, 1):
        if (not isinstance(row, _LegacyObject) or row.repeated or not isinstance(row.get("id"), str)
                or not row["id"] or row.get("kind") not in ("feeling", "bond")
                or not actor_token(row.get("a")) or not actor_token(row.get("b")) or row["a"] == row["b"]):
            pending[str(ordinal)] = "relationship_history_row_unverified"
            continue
        values = {field: text(row.get(field)) for field in _HISTORY_TEXT}
        values.update(position=ordinal, scene_gone=row.get("scene_gone") is True,
                      repeated_id=counts[row["id"]] > 1)
        try:
            render(values)
        except InvalidEnvelope:
            pending[str(ordinal)] = "relationship_history_row_unrepresentable"
        else:
            ready.append(values)
            if values["repeated_id"]:
                pending[str(ordinal)] = "relationship_history_id_repeated"
    return ready, pending, len(entries)


def text(value):
    return value if isinstance(value, str) else ""


def meter(value):
    return min(5, max(0, value)) if type(value) is int else 0


def pages(admission, source, owner, rows, pending):
    edition = _token(bytes.fromhex(source["sha256"]))
    records, descriptors = [], []
    window, size = [], 0

    def flush():
        ref = SourceRef(admission.source, "history-page", f"{edition}-{len(records) + 1}")
        content = {"source": source, "rows": window}
        record = revision(ref, PAGE, owner, content)
        records.append(record)
        descriptors.append({"ref": str(record.address), "first": window[0]["position"],
                            "last": window[-1]["position"], "count": len(window),
                            "sha256": sha256(render(content)).hexdigest()})

    for row in rows:
        try:
            used = len(render(row))
        except InvalidEnvelope:
            used = MAX_FILE_BYTES
        # Leave room for page coordinates, JSON indentation and the store envelope.
        if used > MAX_FILE_BYTES - 4096:
            pending[str(row["position"])] = "relationship_history_row_unrepresentable"
            continue
        if window and size + used > _PAGE_BUDGET:
            flush()
            window, size = [], 0
        window.append(row)
        size += used
    if window:
        flush()
    return records, descriptors
