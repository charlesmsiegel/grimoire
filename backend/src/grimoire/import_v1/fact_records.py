"""Native campaign-fact editions and the released standing and retirement view."""
from __future__ import annotations

import json
from base64 import b32encode
from hashlib import sha256

from grimoire.core.identity import SourceRef
from grimoire.migrate_v1._layout import CAMPAIGN_FACTS
from grimoire.store import InvalidEnvelope, RecordEnvelope, SourceManifest
from grimoire.store.jsonfmt import MAX_FILE_BYTES, render

FAMILY = CAMPAIGN_FACTS
MARKER = "v1_facts"
INDEX = "grimoire.v1-fact-index/1"
PROOF = "grimoire.v1-fact-approval/1"
LINEAGE = "grimoire.v1-fact-lineage/1"
EDITION = "grimoire.v1-fact-edition/1"
PAGE = "grimoire.v1-fact-page/1"
_PAGE_BYTES = 256 * 1024
_FIELDS = ("text", "date", "scene", "status", "superseded_by", "retired_scene")


def digest(document):
    return sha256(render(document)).hexdigest()


def compact(document):
    raw = bytes.fromhex(digest(document)[:32])
    return b32encode(raw).decode("ascii").rstrip("=").lower()


def index_for(archive, scope):
    key = compact({"archive": archive, "scope": str(scope)})
    return SourceRef(f"import:fact:{key}", "index", "current")


def index_proof(index):
    return SourceRef(index.source, "receipt", "index-proof")


def lineage_for(index):
    return SourceRef(index.source, "lineage", "lifetimes")


def edition_proof(edition):
    return SourceRef(edition.source, "approval", "a-" + edition.entity_id.removeprefix("e-"))


def correction_source(incarnation):
    return "v1-fact-edit:" + incarnation


def deletion_source(incarnation):
    return "v1-fact-del:" + incarnation


def revision(ref, schema, owner, data):
    return RecordEnvelope(ref.at("r-" + compact(data)), data, owner=owner, extra={"schema": schema})


def manifest(index, required, identity):
    return SourceManifest(index.address.source, index.owner, extra={MARKER: identity}, heads={
        f"{ref.kind}/{ref.entity_id}": ref.revision for ref in (index.address, *required)
    })


class _Object(dict):
    def __init__(self, pairs):
        super().__init__()
        self.positions = {}
        for index, (key, value) in enumerate(pairs, 1):
            self.positions.setdefault(key, []).append(index)
            self[key] = value


def _visible(value, fallback=""):
    if not isinstance(value, str):
        return fallback
    return value.strip().encode("utf-8", errors="replace").decode("utf-8")


def _identifier(value):
    if type(value) is not str or not value or len(value) > 1024:
        return None
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return value


def _row(raw_id, original, positions):
    raw = _identifier(raw_id)
    problems = []
    if raw is None:
        problems.append("unrepresentable_id")
    if len(positions) > 1:
        problems.append("repeated_id")
    if not isinstance(original, _Object):
        return {"id": raw or _visible(raw_id)[:1024], "positions": positions,
                "state": "pending", "problems": [*problems, "unreadable_fact"], "identity_ready": False}
    for field in _FIELDS:
        if (field in original and not isinstance(original[field], str)) or len(original.positions.get(field, ())) > 1:
            problems.append(field)
        elif field in original and original[field].strip() != _visible(original[field]):
            problems.append(field)
    state = "retired" if _visible(original.get("status"), "active").lower() == "retired" else "standing"
    row = {"id": raw or _visible(raw_id)[:1024], "positions": positions, "state": state,
           "identity_ready": raw is not None and len(positions) == 1 and not any(
               len(original.positions.get(field, ())) > 1 for field in _FIELDS),
           **{field: _visible(original.get(field)) for field in _FIELDS}, "problems": problems}
    return row


def read(data):
    try:
        root = json.loads(data.decode("utf-8"), object_pairs_hook=_Object)
    except RecursionError as error:
        raise ValueError("The facts file nests objects too deeply.") from error
    if not isinstance(root, _Object):
        raise ValueError("The facts file does not contain an object ledger.")
    rows = []
    for identifier, raw in root.items():
        row = _row(identifier, raw, root.positions[identifier])
        try:
            measured = len(render(row))
        except InvalidEnvelope:
            measured = MAX_FILE_BYTES
        if measured > MAX_FILE_BYTES - 4096:
            identity_problem = [problem for problem in row["problems"] if problem == "unrepresentable_id"]
            row = {key: row[key] for key in ("id", "positions", "state")}
            row.update(problems=[*identity_problem, "unrepresentable_fact"], identity_ready=False)
        rows.append(row)
    return rows, {identifier for identifier in root if _identifier(identifier) is not None}


def typed_pages(index, owner, source, rows):
    records, pages = [], []
    batch, size = [], 0
    key = compact(source)

    def finish():
        ref = SourceRef(index.source, "page", f"{key}-{len(records) + 1}")
        body = {"source": source, "rows": batch}
        record = revision(ref, PAGE, owner, body)
        records.append(record)
        pages.append({"ref": str(record.address), "first": batch[0]["positions"][0],
                      "last": batch[-1]["positions"][0], "count": len(batch), "sha256": digest(body)})

    for row in rows:
        used = len(render(row))
        if batch and size + used > _PAGE_BYTES:
            finish()
            batch, size = [], 0
        batch.append(row)
        size += used
    if batch:
        finish()
    return records, pages
