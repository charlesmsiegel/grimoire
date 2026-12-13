"""Reviewed clock records and independent custody readers for the Director Chronicle."""
from __future__ import annotations

from base64 import b32encode
from collections.abc import Mapping
from hashlib import sha256

from grimoire.core.identity import LegacyId, SourceRef
from grimoire.scene_material import SourceFile, file_descriptors, read_file
from grimoire.store import InvalidEnvelope, RecordEnvelope, StoredDefinition, StoredSource, StoreError
from grimoire.store.jsonfmt import MAX_FILE_BYTES, is_etag, render, thaw
from grimoire.store.layout import definition_parts, manifest_parts

from .clock_input import CALENDAR, CLOCK


MARKER = "v1_clock"
INDEX, PROOF, EDITION, PAGE = (f"grimoire.v1-clock-{kind}/1" for kind in ("index", "approval", "edition", "page"))
FAILURES = (KeyError, OSError, StoreError, TypeError, ValueError)
_PAGE_BYTES = 256 * 1024


class ClockUnavailable(ValueError):
    pass


def compact(value):
    return b32encode(sha256(render(value)).digest()[:16]).decode("ascii").rstrip("=").lower()


def identity(archive, scope, campaign):
    return {"archive": archive, "scope": str(scope), "campaign": campaign}


def address(coordinates):
    return SourceRef("import:clk:" + compact(coordinates), "index", "current")


def approval(ref):
    return SourceRef(ref.source, "proof", "a-" + ref.entity_id.removeprefix("e-"))


def revision(ref, schema, owner, body):
    return RecordEnvelope(ref.at("r-" + compact(body)), body, owner=owner, extra={"schema": schema})


def _scope(store, owner, scope):
    record = store.read(scope).record
    imported = record.payload.get("v1_import")
    if record.owner != owner or not isinstance(imported, Mapping):
        return None
    legacy = LegacyId.parse(imported["legacy_id"])
    parts = legacy.path.split("/")
    if (legacy.archive_id != imported.get("archive_id") or len(parts) != 3
            or (parts[0], parts[2]) != ("campaigns", "campaign.md")):
        raise ClockUnavailable("The campaign's approved V1 origin is unavailable.")
    return identity(legacy.archive_id, scope, parts[1])


def held(store, *paths):
    from grimoire.peersync.pairing import pairing_ended
    from grimoire.sync.turns import open_conflicts

    first, *rest = paths
    conflicts, complete = open_conflicts(store, first, (first,), additional_paths=rest,
                                         ended=lambda peer: pairing_ended(store, peer))
    return bool(conflicts) or not complete


def _document(store, owner, ref, schema):
    found = store.check_definition(ref)
    if (not isinstance(found, StoredDefinition) or found.envelope.owner != owner
            or found.envelope.extra.get("schema") != schema):
        raise ClockUnavailable("An approved clock record is unavailable.")
    data = thaw(found.envelope.payload)
    if type(data) is not dict or revision(ref.unpinned(), schema, owner, data).address != ref:
        raise ClockUnavailable("The clock record does not match its approval.")
    return data


def read_index(store, owner, coordinates):
    ref = address(coordinates)
    opened = store.check_source(ref.source)
    if opened == "missing_source":
        return None, None
    if (not isinstance(opened, StoredSource) or opened.manifest.owner != owner
            or opened.manifest.extra.get(MARKER) != coordinates):
        raise ClockUnavailable("The clock selector belongs to a different campaign.")
    selected = ref.at(opened.manifest.heads["index/current"])
    proof = approval(ref)
    proof = proof.at(opened.manifest.heads[f"proof/{proof.entity_id}"])
    index = _document(store, owner, selected, INDEX)
    if (_document(store, owner, proof, PROOF) != {**coordinates, "approved": str(selected)}
            or any(index.get(key) != value for key, value in coordinates.items())
            or index.get("current") not in index.get("editions", ())):
        raise ClockUnavailable("The clock selector cannot be verified.")
    _observation(index)
    return index, opened


def _observation(index):
    state, observation = index.get("initialization"), index.get("observation")
    if state == "eligible" and observation is None:
        return
    if type(observation) is dict:
        if state == "preexisting" and is_etag(observation.get("scope_etag")):
            return
        if state == "initialized":
            edition = next((entry for entry in index["editions"] if entry["ref"] == observation.get("edition")), None)
            if edition is not None and observation.get("operation") == "v1-clock-" + compact(edition):
                return
    raise ClockUnavailable("The prior clock initialization could not be verified.")


def _edition(store, owner, coordinates, descriptor):
    pin = SourceRef.parse(descriptor["ref"])
    proof = SourceRef.parse(descriptor["approval"])
    if (pin.source != address(coordinates).source or pin.kind != "edition" or proof.unpinned() != approval(pin)):
        raise ClockUnavailable("The clock edition has different provenance.")
    edition = _document(store, owner, pin, EDITION)
    if (any(edition.get(key) != value for key, value in coordinates.items())
            or _document(store, owner, proof, PROOF) != {**coordinates, "approved": str(pin)}):
        raise ClockUnavailable("The clock edition's approval is unavailable.")
    return edition


def records_for_pages(pin, owner, rows):
    pages, records = [], []
    batch, size = [], 0

    def finish():
        ref = SourceRef(pin.source, "page", f"{pin.entity_id}-{len(pages) + 1}")
        record = revision(ref, PAGE, owner, {"edition": str(pin), "rows": batch})
        records.append(record)
        pages.append({"ref": str(record.address), "first": batch[0]["position"], "last": batch[-1]["position"],
                      "count": len(batch)})

    for row in rows:
        try:
            measured = len(render(row))
        except InvalidEnvelope:
            measured = MAX_FILE_BYTES
        if measured > MAX_FILE_BYTES - 4096:
            row = {"position": row["position"], "from": "", "to": "", "reason": "", "at": "",
                   "problems": ["unrepresentable_movement"]}
            measured = len(render(row))
        if batch and size + measured > _PAGE_BYTES:
            finish()
            batch, size = [], 0
        batch.append(row)
        size += measured
    if batch:
        finish()
    return records, pages


def _movements(store, owner, edition, pin, offset, limit):
    rows, gaps = [], []
    start = 0
    for page in edition["pages"]:
        end = start + page["count"]
        if end > offset and start < offset + limit:
            try:
                ref = SourceRef.parse(page["ref"])
                document = _document(store, owner, ref, PAGE)
                if (ref.source != pin.source or ref.kind != "page" or document["edition"] != str(pin.unpinned())
                        or len(document["rows"]) != page["count"]
                        or (document["rows"][0]["position"], document["rows"][-1]["position"])
                        != (page["first"], page["last"])):
                    raise ClockUnavailable("One movement page is unavailable.")
                rows.extend(document["rows"][max(0, offset - start):offset + limit - start])
            except FAILURES:
                gaps.append([page["first"], page["last"]])
        start = end
    if start != edition["count"]:
        raise ClockUnavailable("The clock movement count does not match its approval.")
    return rows, gaps, offset + limit if offset + limit < start else None


def view(store, owner, scope, *, selected=None, expected=None, offset=0, limit=100):
    with store.read_pass():
        coordinates = _scope(store, owner, scope)
        if coordinates is None:
            return {"available": False}
        index, opened = read_index(store, owner, coordinates)
        if index is None:
            return {"available": False}
        if selected is None and expected is not None and opened.etag != expected:
            raise ClockUnavailable("The approved clock edition changed. Reopen clock history.")
        conflicted = held(store, "/".join(manifest_parts(address(coordinates).source)))
        choices = [row for row in index["editions"] if not conflicted or row != index["current"]]
        summary = {"available": True, "editions": choices, "conflicted": conflicted,
                   "initialization": index["initialization"], "expected": opened.etag}
        if selected is None and conflicted:
            return summary
        selection = next((row for row in choices if row["ref"] == selected), None) if selected else index["current"]
        if selection is None:
            raise ClockUnavailable("Choose an approved clock edition.")
        edition = _edition(store, owner, coordinates, selection)
        rows, gaps, next_offset = _movements(store, owner, edition, SourceRef.parse(selection["ref"]), offset, limit)
        shown = {key: edition[key] for key in ("stored_now", "has_time", "provider", "clock_reason", "problems", "count")}
        return {**summary, **shown, "selected": selection["ref"], "log": rows, "gaps": gaps, "next_offset": next_offset}


def coverage(store, owner, scope, path, sha, *, native=False):
    from grimoire.calendarstore import CalendarLibrary

    with store.read_pass():
        coordinates = _scope(store, owner, scope)
        if coordinates is None:
            raise ClockUnavailable("The campaign clock approval is unavailable.")
        index, _ = read_index(store, owner, coordinates)
        if index is None or held(store, "/".join(manifest_parts(address(coordinates).source))):
            raise ClockUnavailable("The campaign clock approval is unavailable.")
        choices = index["editions"]
        if native:
            if index["initialization"] != "initialized":
                raise ClockUnavailable("The V2 campaign clock was not initialized from this file.")
            choices = [entry for entry in choices if entry["ref"] == index["observation"]["edition"]]
        for selection in reversed(choices):
            edition = _edition(store, owner, coordinates, selection)
            if not any((file["path"], file["sha256"]) == (path, sha) for file in edition["sources"].values()):
                continue
            pin = SourceRef.parse(selection["ref"])
            if native:
                state = CalendarLibrary(store, None).read(scope).state
                operation = index["observation"]["operation"]
                receipt = state.receipt(operation) if state else None
                if (receipt is None or receipt.before is not None or state.calendar.provider != edition["provider"] or
                        edition["computed"] != {"fixed_day": receipt.after.fixed_day, "minute": receipt.after.minute}):
                    raise ClockUnavailable("The V2 campaign clock does not retain the approved initialization.")
            else:
                _, gaps, _ = _movements(store, owner, edition, pin, 0, edition["count"])
                if gaps:
                    raise ClockUnavailable("The approved clock movements are incomplete.")
            return
    raise ClockUnavailable("The file does not match an approved clock edition.")


def _reviewed_originals(store, owner, coordinates):
    from ._plan import read_receipts, receipt_source

    archive = coordinates["archive"]
    receipt = read_receipts(store, archive)
    if held(store, "/".join(manifest_parts(receipt_source(archive)))):
        raise ClockUnavailable("The owner's original clock approval is held.")
    sources = {}
    for row in receipt.mapping.get("instruction_sources", ()):
        path = row["path"]
        parent, _, basename = path.rpartition("/")
        family = row["family"]
        if (row["scope"] == coordinates["scope"] and (family, basename.casefold()) in (
                (CLOCK, "clock.json"), (CALENDAR, "calendar.json")) and parent == f"campaigns/{coordinates['campaign']}"):
            data = {key: row[key] for key in ("path", "sha256", "size", "scope", "family")}
            original = SourceFile(archive, **data)
            if str(original.pin) == row["ref"]:
                sources[(path, row["sha256"])] = original
    return sources


def originals(store, owner, scope, *, path=None, sha=None):
    with store.read_pass():
        coordinates = _scope(store, owner, scope)
        sources = _reviewed_originals(store, owner, coordinates) if coordinates else {}
        if path is None:
            return [{"path": found.path, "sha256": found.sha256, "size": found.size}
                    for _, found in sorted(sources.items())]
        found = sources.get((path, sha))
        if found is None:
            raise ClockUnavailable("Choose an original approved for this campaign.")
        doc = store.check_definition(found.pin)
        if not isinstance(doc, StoredDefinition) or doc.envelope.owner != owner:
            raise ClockUnavailable("The approved original is unavailable.")
        chunks = file_descriptors(found.pin, doc.envelope)
        paths = ["/".join(definition_parts(ref)) for ref in
                 (found.pin, *(SourceRef.parse(chunk["ref"]) for chunk in chunks))]
        if held(store, *paths):
            raise ClockUnavailable("The exact file has unresolved sync evidence.")
        return read_file(store, found.pin, owner)
