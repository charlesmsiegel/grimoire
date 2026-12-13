"""Canonical journal editions, physical coordinates and inert change evidence."""
from __future__ import annotations

import json
from base64 import b32encode
from collections import Counter
from hashlib import sha256

from grimoire.core.identity import SourceRef
from grimoire.migrate_v1._layout import CHANGE_JOURNAL
from grimoire.store import InvalidEnvelope, RecordEnvelope, SourceManifest
from grimoire.store.jsonfmt import MAX_FILE_BYTES, render

FAMILY = CHANGE_JOURNAL
INDEX, PROOF, EDITION, PAGE = (f"grimoire.v1-journal-{kind}/1" for kind in ("index", "approval", "edition", "page"))
MARKER = "v1_journal"
_FIELDS = ("id", "ts", "scene", "source", "kind", "field", "label", "before", "after", "why", "reverted")
_PAGE_BYTES = 256 * 1024


def _digest(value):
    return sha256(render(value)).hexdigest()


def _compact(digest):
    return b32encode(bytes.fromhex(digest[:32])).decode("ascii").rstrip("=").lower()


def census_digest(ids):
    digest = sha256()
    for key, count in sorted(ids.items()):
        digest.update(render({"id": key, "count": count}))
    return digest.hexdigest()


def address(archive, scope):
    identity = {"archive": archive, "scope": str(scope)}
    return SourceRef("import:jrn:" + _compact(_digest(identity)), "index", "current")


def proof_of(index):
    return SourceRef(index.source, "proof", "review")


def edition_proof(edition):
    return SourceRef(edition.source, "edition-approval", "a-" + edition.entity_id.removeprefix("e-"))


def version(ref, schema, owner, body):
    return RecordEnvelope(ref.at("r-" + _compact(_digest(body))), body, owner=owner, extra={"schema": schema})


def manifest(index, all_current, identity):
    ref = index.address
    return SourceManifest(ref.source, index.owner, extra={MARKER: identity}, heads={
        f"{pin.kind}/{pin.entity_id}": pin.revision for pin in (ref, *all_current)
    })


class _Object(dict):
    def __init__(self, pairs):
        super().__init__()
        self.repeated = set()
        for field, value in pairs:
            if field in self:
                self.repeated.add(field)
            self[field] = value


def _text(value):
    if not isinstance(value, str):
        return ""
    return value.encode("utf-8", errors="replace").decode("utf-8")


def _offer(row, target):
    if not isinstance(target, dict):
        return "audit_only" if row.get("undo") is None else "unverified"
    if target.get("w") in ("group_members", "membership"):
        if target.get("retired"):
            return "retired"
        if "relocating" in target:
            return "relocating"
        if target.get("kind") != "groups":
            return "unverified"
    return "archived"


def _row(value, position, slot):
    shown = {key: _text(value.get(key)) for key in _FIELDS}
    ref, undone, plan = (value.get(key) for key in ("ref", "undone", "undo"))
    if isinstance(ref, dict):
        record = {key: _text(ref.get(key)) for key in ("kind", "id")}
    else:
        record = None
    reversal = None
    if isinstance(undone, dict) and not undone.repeated:
        reversal = {"by": _text(undone.get("by")), "ts": _text(undone.get("ts"))}
    target = plan.get("target") if isinstance(plan, dict) else None
    problems = value.repeated.intersection((*_FIELDS, "ref", "undone"))
    problems.update(key for key in _FIELDS if key in value and shown[key] != value[key])
    if not shown["id"]:
        problems.add("id")
    if "ref" in value and (not isinstance(ref, dict) or ref.repeated
                           or any(key in ref and record[key] != ref[key] for key in ("kind", "id"))):
        problems.add("ref")
    if "undone" in value and (reversal is None or not reversal["by"] or reversal["by"] != undone.get("by")):
        problems.add("undone")
    if reversal is not None and "ts" in undone and reversal["ts"] != undone["ts"]:
        problems.add("undone_timestamp")
    return {**shown, "slot": slot, "position": position, "ref": record, "undone": reversal,
            "offer": _offer(value, target), "problems": sorted(problems),
            "link_evidence": not problems.intersection(("id", "undone", "reverted", "source"))}


def read(raw):
    """Retain every released object slot, including an individually unrepresentable object."""
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_Object)
    except RecursionError as error:
        raise ValueError("The journal nests objects too deeply.") from error
    if not isinstance(data, _Object) or data.repeated or not isinstance(data.get("entries"), list):
        raise ValueError("The journal's entries could not be verified.")
    entries = data["entries"]
    recorded = data.get("seq")
    high_water = recorded if type(recorded) is int and recorded >= 0 else 0
    rows, skipped, ids = [], [], Counter()
    census = True
    for position, entry in enumerate(entries, 1):
        if not isinstance(entry, _Object):
            skipped.append(position)
            continue
        raw_id = entry.get("id")
        identifier = _text(raw_id)
        if "id" in entry.repeated or (isinstance(raw_id, str) and identifier != raw_id):
            census = False
        if identifier:
            ids[identifier] += 1
            digits = identifier.removeprefix("j")
            if identifier.startswith("j") and digits.isdecimal() and len(digits) <= 256:
                high_water = max(high_water, int(digits))
        row = _row(entry, position, len(rows) + 1)
        try:
            size = len(render(row))
        except InvalidEnvelope:
            size = MAX_FILE_BYTES
        if size > MAX_FILE_BYTES - 4096:
            if len(identifier) > 2048:
                census = False
            row = {"id": identifier[:2048], "position": position, "slot": len(rows) + 1,
                   "problems": ["unrepresentable"], "link_evidence": False}
        rows.append(row)
    for row in rows:
        if row["id"] and ids[row["id"]] > 1:
            row["problems"].append("repeated_id")
    return rows, {
        "object_count": len(rows), "physical_count": len(entries), "skipped_positions": skipped,
        "sequence": recorded if type(recorded) is int else None, "high_water": high_water,
        "id_census_valid": census, "id_census_digest": census_digest(ids) if census else None,
    }


def typed_pages(index, owner, source, rows):
    descriptors, records = [], []
    current, size = [], 0
    edition = _compact(source["sha256"])

    def flush():
        ref = SourceRef(index.source, "page", f"{edition}-{len(records) + 1}")
        body = {"journal": source, "rows": current}
        record = version(ref, PAGE, owner, body)
        records.append(record)
        descriptors.append({"ref": str(record.address), "sha256": _digest(body),
                            "first": current[0]["slot"], "last": current[-1]["slot"],
                            "physical_first": current[0]["position"], "physical_last": current[-1]["position"],
                            "count": len(current)})

    for row in rows:
        used = len(render(row))
        if current and size + used > _PAGE_BYTES:
            flush()
            current, size = [], 0
        current.append(row)
        size += used
    if current:
        flush()
    return records, descriptors
