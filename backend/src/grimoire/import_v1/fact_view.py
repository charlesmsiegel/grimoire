"""Read and qualify current and archived campaign facts without the V1 library."""
from __future__ import annotations

from collections.abc import Mapping

from grimoire.core.identity import LegacyId, SourceRef
from grimoire.scene_material import SourceFile, read_file
from grimoire.store import StoredDefinition, StoredSource, StoreError
from grimoire.store.jsonfmt import thaw
from grimoire.store.layout import manifest_parts

from .fact_records import (
    EDITION, FAMILY, INDEX, LINEAGE, MARKER, PAGE, PROOF, correction_source, deletion_source, digest, edition_proof,
    index_for, index_proof, lineage_for, revision,
)


class FactsUnavailable(ValueError):
    pass


FAILURES = (KeyError, OSError, StoreError, TypeError, ValueError)


def identity(archive, scope, campaign):
    return {"archive": archive, "scope": str(scope), "campaign": campaign}


def held(store, source):
    return bool(_held_sources(store, (source,)))


def _held_sources(store, sources):
    from grimoire.peersync.pairing import pairing_ended
    from grimoire.sync.turns import open_conflicts

    paths = {"/".join(manifest_parts(source)): source for source in sources}
    if not paths:
        return set()
    first, *others = paths
    conflicts, complete = open_conflicts(store, first, (first,), additional_paths=others,
                                         ended=lambda peer: pairing_ended(store, peer))
    return {paths[path] for path in conflicts if path in paths} if complete else set(paths.values())


def scope_identity(store, owner, scope):
    record = store.read(scope).record
    marker = record.payload.get("v1_import")
    if record.owner != owner or not isinstance(marker, Mapping):
        return None
    legacy = LegacyId.parse(marker["legacy_id"])
    parts = legacy.path.split("/")
    if (legacy.archive_id != marker.get("archive_id") or len(parts) != 3
            or (parts[0], parts[2]) != ("campaigns", "campaign.md")):
        raise FactsUnavailable("This campaign's approved V1 origin is unavailable.")
    return identity(legacy.archive_id, scope, parts[1])


def _document(store, ref, schema, owner):
    found = store.check_definition(ref)
    if (not isinstance(found, StoredDefinition) or found.envelope.owner != owner
            or found.envelope.extra.get("schema") != schema):
        raise FactsUnavailable("An approved fact record is unavailable.")
    body = thaw(found.envelope.payload)
    if not isinstance(body, dict) or revision(ref.unpinned(), schema, owner, body).address != ref:
        raise FactsUnavailable("The fact record does not match its approved revision.")
    return body


def _head(source, ref):
    pin = source.manifest.heads.get(f"{ref.kind}/{ref.entity_id}")
    if pin is None:
        raise FactsUnavailable("The fact index is missing an approved head.")
    return ref.at(pin)


def read_index(store, owner, ref, coordinates):
    manifest = store.check_source(ref.source)
    if manifest == "missing_source":
        return None, None, None
    if (not isinstance(manifest, StoredSource) or manifest.manifest.owner != owner
            or manifest.manifest.extra.get(MARKER) != coordinates):
        raise FactsUnavailable("The fact index belongs to a different campaign.")
    current = _head(manifest, ref)
    lineage_pin = _head(manifest, lineage_for(ref))
    index = _document(store, current, INDEX, owner)
    proof = _document(store, _head(manifest, index_proof(ref)), PROOF, owner)
    lineage = _document(store, lineage_pin, LINEAGE, owner)
    if (proof != {**coordinates, "index": str(current), "lineage": str(lineage_pin)}
            or any(index.get(key) != value or lineage.get(key) != value for key, value in coordinates.items())
            or index.get("lineage") != str(lineage_pin)):
        raise FactsUnavailable("The fact index or lifespan proof is unavailable.")
    return index, lineage, manifest


def edition_record(store, owner, index, approved, coordinates):
    pin = SourceRef(index.source, "edition", approved["entity"], approved["revision"])
    edition = _document(store, pin, EDITION, owner)
    proof = _document(store, edition_proof(pin).at(approved["approval"]), PROOF, owner)
    source = {key: approved[key] for key in ("path", "sha256", "size")}
    parent, _, name = source["path"].rpartition("/")
    if (parent != f"campaigns/{coordinates['campaign']}" or name.casefold() != "facts.json"
            or edition["source"] != source or any(edition.get(key) != value for key, value in coordinates.items())
            or proof != {**coordinates, "edition": str(pin), "source": source, "count": edition["count"]}):
        raise FactsUnavailable("The fact edition has no qualified approval.")
    return edition


def _page(store, owner, index, descriptor, source, previous):
    pin = SourceRef.parse(descriptor["ref"])
    if pin.source != index.source or pin.kind != "page" or descriptor["first"] <= previous:
        raise FactsUnavailable("A fact page has different coordinates.")
    page = _document(store, pin, PAGE, owner)
    rows = page["rows"]
    positions = [row["positions"][0] for row in rows]
    if (page["source"] != source or not positions or len(positions) != descriptor["count"]
            or positions != sorted(set(positions)) or (positions[0], positions[-1]) != (descriptor["first"], descriptor["last"])
            or digest(page) != descriptor["sha256"]):
        raise FactsUnavailable("A fact page differs from the approved edition.")
    return rows


def read_pages(store, owner, index, edition):
    rows, gaps = [], []
    previous = 0
    for descriptor in edition["pages"]:
        try:
            rows.extend(_page(store, owner, index, descriptor, edition["source"], previous))
        except FAILURES:
            gaps.append(descriptor.get("first"))
        previous = max(previous, descriptor["last"])
    if not gaps and len(rows) != edition["count"]:
        raise FactsUnavailable("The fact edition does not contain its approved rows.")
    return rows, gaps


def _source_meta(store, source, owner, coordinates):
    item = store.check_source(source)
    if item == "missing_source":
        return None, None
    if (not isinstance(item, StoredSource) or item.manifest.owner != owner
            or item.manifest.extra.get(MARKER) != coordinates or item.manifest.heads):
        raise FactsUnavailable("The local fact record belongs to a different incarnation.")
    return item, thaw(item.manifest.extra)


def local_state(store, owner, coordinates, row, conflicts=None):
    key = row.get("incarnation")
    if not key:
        return None, {}, "unverified"
    exact = {**coordinates, "id": row["id"], "incarnation": key}
    source, deletion = correction_source(key), deletion_source(key)
    if conflicts is None:
        conflicts = _held_sources(store, (source, deletion))
    if source in conflicts or deletion in conflicts:
        return None, {}, "conflicted"
    opened, values = _source_meta(store, source, owner, exact)
    _, association = _source_meta(store, deletion, owner, exact)
    if association is not None:
        path = "/".join(manifest_parts(source))
        from grimoire.store.jsonfmt import is_etag

        stamp = association.get("deleted")
        if (type(stamp) is not dict or set(stamp) != {"path", "etag"}
                or stamp["path"] != path or not is_etag(stamp["etag"])):
            raise FactsUnavailable("The fact deletion witness could not be verified.")
        return opened, {}, "deleted" if opened is None else "conflicted"
    fields = values.get("correction", {}) if values else {}
    if not isinstance(fields, dict) or set(fields) - {"text", "date"} or not all(type(v) is str for v in fields.values()):
        raise FactsUnavailable("The local fact correction could not be verified.")
    return opened, fields, "available"


def _native_view(store, owner, coordinates, rows, archived):
    current, removed = set(), set()
    conflicts = _held_sources(store, (source(key) for row in rows if (key := row.get("incarnation"))
                                      for source in (correction_source, deletion_source)))
    for row in rows:
        try:
            source, fields, local = local_state(store, owner, coordinates, row, conflicts)
        except FAILURES:
            source, fields, local = None, {}, "unavailable"
        row.update(fields, local=local, expected=source.etag if source is not None else None,
                   editable=not archived and local == "available")
        if row.get("incarnation") is not None:
            current.add(row["incarnation"])
        if local == "deleted":
            removed.add(row["incarnation"])
    for row in rows:
        target = row.get("replacement")
        if target is None:
            row["replacement"] = None
        elif target["incarnation"] not in current or target["incarnation"] in removed:
            row["replacement"] = None
            row["problems"].append("replacement_unavailable")
    return rows


def edition_key(record):
    return {key: record[key] for key in ("path", "sha256", "revision")}


def coverage(store, owner, scope, path, sha, *, current_only=False):
    with store.read_pass():
        coordinates = scope_identity(store, owner, scope)
        if coordinates is None:
            raise FactsUnavailable("The approved fact edition is unavailable.")
        ref = index_for(coordinates["archive"], scope)
        index, _, _ = read_index(store, owner, ref, coordinates)
        if index is None:
            raise FactsUnavailable("The approved fact edition is unavailable.")
        choices = [entry for entry in index["editions"] if (entry["path"], entry["sha256"]) == (path, sha)]
        if (len(choices) != 1 or (current_only and choices[0] != index["current"])
                or (choices[0] == index["current"] and held(store, ref.source))):
            raise FactsUnavailable("The approved fact edition is unavailable.")
        edition = edition_record(store, owner, ref, choices[0], coordinates)
        _, gaps = read_pages(store, owner, ref, edition)
        if gaps:
            raise FactsUnavailable("The approved fact edition is incomplete.")


def view(store, owner, scope, *, query="", archived=None, focus=None, offset=0, limit=100):
    with store.read_pass():
        coordinates = scope_identity(store, owner, scope)
        if coordinates is None:
            return {"available": False}
        ref = index_for(coordinates["archive"], scope)
        index, _, source = read_index(store, owner, ref, coordinates)
        if index is None:
            return {"available": False}
        conflicted = held(store, ref.source)
        choices = [value for value in index["editions"] if not conflicted or value != index["current"]]
        result = {"available": True, "editions": [edition_key(value) for value in choices],
                  "conflicted": conflicted, "removed": index["current"] is None}
        if archived is None:
            if conflicted or index["current"] is None:
                return result
            selection = index["current"]
        else:
            choices = [value for value in choices if edition_key(value) == archived]
            if len(choices) != 1:
                raise FactsUnavailable("Choose an approved edition of this campaign's facts.")
            selection, = choices
        edition = edition_record(store, owner, ref, selection, coordinates)
        rows, gaps = read_pages(store, owner, ref, edition)
        visible = _native_view(store, owner, coordinates, rows, archived is not None or bool(gaps))
        needle = query.strip().casefold()
        matched = [row for row in visible if (focus is None or row.get("incarnation") == focus)
                   and (not needle or any(needle in row.get(key, "").casefold() for key in ("id", "text", "date", "scene")))]
        order = sorted(matched, key=lambda row: (row.get("scene", ""), len(row["id"]), row["id"]))
        window = order[offset:offset + limit]
        return {**result, "selected": edition_key(selection), "expected": source.etag, "gaps": gaps, "total": len(matched),
                "next_offset": offset + limit if offset + limit < len(matched) else None,
                "tombstones": [row for row in window if row["local"] == "deleted"],
                **{state: [row for row in window if row["state"] == state and row["local"] != "deleted"]
                   for state in ("standing", "retired", "pending")}}


def originals(store, owner, scope):
    from ._plan import read_receipts

    with store.read_pass():
        coordinates = scope_identity(store, owner, scope)
        if coordinates is None:
            return []
        receipt = read_receipts(store, coordinates["archive"])
        found = {(row["path"], row["sha256"]): {key: row[key] for key in ("path", "sha256", "size")}
                 for row in receipt.mapping.get("instruction_sources", ())
                 if (row["scope"], row["family"]) == (str(scope), FAMILY)}
        return [found[key] for key in sorted(found)]


def original(store, owner, scope, path, sha):
    with store.read_pass():
        coordinates = scope_identity(store, owner, scope)
        if coordinates is not None:
            for file in originals(store, owner, scope):
                if (file["path"], file["sha256"]) == (path, sha):
                    source = SourceFile(coordinates["archive"], str(scope), family=FAMILY, **file)
                    return read_file(store, source.pin, owner)
    raise FactsUnavailable("The exact fact source is unavailable for this campaign.")
