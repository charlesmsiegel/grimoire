"""Read qualified journal editions and independently verified V1 source bytes."""
from __future__ import annotations

from collections import Counter
from collections.abc import Mapping

from grimoire.core.identity import LegacyId, SourceRef
from grimoire.scene_material import SourceFile, read_file
from grimoire.store import StoredDefinition, StoredSource, StoreError
from grimoire.store.jsonfmt import thaw
from grimoire.store.layout import manifest_parts

from .journal_records import EDITION, FAMILY, INDEX, MARKER, PAGE, PROOF, _digest, address, census_digest, edition_proof, proof_of, version


class JournalUnavailable(ValueError):
    pass


_FAILURES = (KeyError, OSError, StoreError, TypeError, ValueError)


def identity(archive, scope, campaign):
    return {"archive": archive, "scope": str(scope), "campaign": campaign}


def held(store, source):
    from grimoire.peersync.pairing import pairing_ended
    from grimoire.sync.turns import open_conflicts

    path = "/".join(manifest_parts(source))
    conflicts, complete = open_conflicts(store, path, (path,), ended=lambda peer: pairing_ended(store, peer))
    return not complete or bool(conflicts)


def _scope(store, owner, scope):
    record = store.read(scope).record
    marker = record.payload.get("v1_import")
    if record.owner != owner or not isinstance(marker, Mapping):
        return None
    source = LegacyId.parse(marker["legacy_id"])
    parts = source.path.split("/")
    if source.archive_id != marker.get("archive_id") or len(parts) != 3 or (parts[0], parts[2]) != ("campaigns", "campaign.md"):
        raise JournalUnavailable("The campaign's origin could not be verified.")
    return identity(source.archive_id, scope, parts[1])


def _document(store, ref, schema, owner):
    result = store.check_definition(ref)
    if (not isinstance(result, StoredDefinition) or result.envelope.owner != owner
            or result.envelope.extra.get("schema") != schema):
        raise JournalUnavailable("An approved journal record is unavailable.")
    body = thaw(result.envelope.payload)
    if not isinstance(body, dict) or version(ref.unpinned(), schema, owner, body).address != ref:
        raise JournalUnavailable("The journal record differs from its approved revision.")
    return body


def _head(source, ref):
    selected = source.manifest.heads.get(f"{ref.kind}/{ref.entity_id}")
    if selected is None:
        raise JournalUnavailable("The journal approval has no active revision.")
    return ref.at(selected)


def read_index(store, owner, index, coordinate):
    source = store.check_source(index.source)
    if source == "missing_source":
        return None, None
    if (not isinstance(source, StoredSource) or source.manifest.owner != owner
            or source.manifest.extra.get(MARKER) != coordinate):
        raise JournalUnavailable("The active journal source belongs to another origin.")
    pin = _head(source, index)
    current = _document(store, pin, INDEX, owner)
    proof = _document(store, _head(source, proof_of(index)), PROOF, owner)
    if proof != {**coordinate, "index": str(pin)} or any(current.get(key) != value for key, value in coordinate.items()):
        raise JournalUnavailable("The journal index does not have its own reviewed approval.")
    return current, source


def _edition(store, owner, index, coordinate, approved):
    pin = SourceRef(index.source, "edition", approved["entity"], approved["revision"])
    proof_pin = edition_proof(pin).at(approved["approval"])
    body = _document(store, pin, EDITION, owner)
    proof = _document(store, proof_pin, PROOF, owner)
    source = {key: approved[key] for key in ("path", "sha256", "size")}
    folder, _, filename = source["path"].rpartition("/")
    if (folder != f"campaigns/{coordinate['campaign']}" or filename.casefold() != "journal.json" or body["source"] != source
            or any(body.get(key) != value for key, value in coordinate.items())
            or proof != {**coordinate, "source": source, "edition": str(pin), "object_count": body["object_count"],
                         "id_census_digest": body["id_census_digest"]}):
        raise JournalUnavailable("This journal edition belongs to another reviewed source.")
    return body


def _pages(store, owner, index, edition):
    rows, gaps = [], []
    previous_slot, previous_position = 0, 0
    for descriptor in edition["pages"]:
        first, last = (descriptor[key] for key in ("first", "last"))
        positions = descriptor["physical_first"], descriptor["physical_last"]
        if first != previous_slot + 1 or not first <= last <= edition["object_count"] or not (
            previous_position < positions[0] <= positions[1] <= edition["physical_count"]
        ):
            raise JournalUnavailable("The reviewed journal page locations are inconsistent.")
        previous_slot, previous_position = last, positions[1]
        try:
            pin = SourceRef.parse(descriptor["ref"])
            if pin.source != index.source or pin.kind != "page":
                raise JournalUnavailable("The journal page is owned by a different source.")
            body = _document(store, pin, PAGE, owner)
            values = body["rows"]
            physical = [row["position"] for row in values]
            if (body["journal"] != edition["source"] or len(values) != descriptor["count"] or len(values) != last - first + 1
                    or any(row["slot"] != slot for slot, row in enumerate(values, first))
                    or not physical or physical != sorted(set(physical)) or (physical[0], physical[-1]) != positions
                    or _digest(body) != descriptor["sha256"]):
                raise JournalUnavailable("The journal page does not match its approved coordinates.")
            rows.extend(values)
        except _FAILURES:
            gaps.append((first, last))
    if previous_slot != edition["object_count"]:
        gaps.append((previous_slot + 1, edition["object_count"]))
    return rows, gaps


def _reversal_links(rows, edition, gaps):
    if gaps or not edition["id_census_valid"]:
        return {}, {}
    identifiers = Counter(row["id"] for row in rows if row["id"])
    if census_digest(identifiers) != edition["id_census_digest"]:
        return {}, {}
    by_id = {row["id"]: row for row in rows if identifiers[row["id"]] == 1 and row["link_evidence"]}
    restored, reversed_by = {}, {}
    for original in by_id.values():
        stamp = original.get("undone")
        reversal = by_id.get(stamp["by"]) if stamp else None
        if (reversal and reversal["source"] == "undo" and reversal["reverted"] == original["id"]
                and reversal["slot"] > original["slot"]):
            restored[reversal["slot"]] = original["slot"]
            reversed_by[original["slot"]] = reversal["slot"]
    return restored, reversed_by


def _edition_key(view):
    return {key: view[key] for key in ("path", "sha256", "revision")}


def _unverified_reversal(row, restores, reversed_by):
    return ((bool(row.get("undone")) and row["slot"] not in reversed_by)
            or ((row.get("source") == "undo" or bool(row.get("reverted"))) and row["slot"] not in restores))


def coverage(store, owner, scope, path, digest):
    with store.read_pass():
        coordinate = _scope(store, owner, scope)
        if coordinate is None:
            raise JournalUnavailable("This campaign has no verified journal origin.")
        ref = address(coordinate["archive"], scope)
        index, _ = read_index(store, owner, ref, coordinate)
        selected = index["current"] if index else None
        if (not selected or (selected["path"], selected["sha256"]) != (path, digest) or held(store, ref.source)):
            raise JournalUnavailable("The approved current journal does not match this edition.")
        edition = _edition(store, owner, ref, coordinate, selected)
        rows, gaps = _pages(store, owner, ref, edition)
        if gaps:
            return {"status": "unavailable", "reason": "journal_pages_unavailable"}
        restores, reversed_by = _reversal_links(rows, edition, gaps)
        if edition["skipped_positions"] or any(row["problems"] or _unverified_reversal(row, restores, reversed_by)
                                               for row in rows):
            return {"status": "partial", "reason": "journal_rows_need_review"}
        return {"status": "verified"}


def view(store, owner, scope, *, offset=0, expected=None, archive_edition=None):
    with store.read_pass():
        coordinate = _scope(store, owner, scope)
        if coordinate is None:
            return {"available": False}
        index = address(coordinate["archive"], scope)
        current, header = read_index(store, owner, index, coordinate)
        if current is None:
            return {"available": False}
        conflict = held(store, index.source)
        archived = [record for record in current["editions"] if not conflict or record != current["current"]]
        choices = [_edition_key(record) for record in archived]
        result = {"available": True, "editions": choices, "removed": current["current"] is None, "conflicted": conflict}
        if archive_edition is not None:
            matches = [record for record in archived if _edition_key(record) == archive_edition]
            if len(matches) != 1:
                raise JournalUnavailable("Choose this campaign's approved archived journal edition.")
            selected, = matches
        else:
            if expected is not None and expected != header.etag:
                raise JournalUnavailable("The current journal changed. Open its new edition before paging.")
            selected = current["current"]
            if conflict or selected is None:
                return result
        edition = _edition(store, owner, index, coordinate, selected)
        rows, gaps = _pages(store, owner, index, edition)
        restore, reversed_by = _reversal_links(rows, edition, gaps)
        count = edition["object_count"]
        last = max(0, count - offset)
        first = max(1, last - 99)
        return {**result, "selected": _edition_key(selected), "expected": header.etag,
                "source": edition["source"], "object_count": count, "physical_count": edition["physical_count"],
                "skipped_positions": edition["skipped_positions"],
                "gaps": [[max(a, first), min(b, last)] for a, b in gaps if a <= last and b >= first],
                "next_offset": offset + 100 if first > 1 else None,
                "rows": [{**{key: value for key, value in row.items() if key != "link_evidence"},
                          "reversal_of": restore.get(row["slot"]), "reversed_by": reversed_by.get(row["slot"]),
                          "reversal_unverified": _unverified_reversal(row, restore, reversed_by)}
                         for row in reversed(rows) if first <= row["slot"] <= last]}


def _originals(store, scope, archive):
    from ._plan import read_receipts

    found = {}
    for row in read_receipts(store, archive).mapping.get("instruction_sources", ()):
        if (row["family"], row["scope"]) == (FAMILY, str(scope)):
            found[row["path"], row["sha256"]] = {key: row[key] for key in ("path", "sha256", "size")}
    return [found[key] for key in sorted(found)]


def originals(store, owner, scope):
    with store.read_pass():
        coordinate = _scope(store, owner, scope)
        return _originals(store, scope, coordinate["archive"]) if coordinate else []


def original(store, owner, scope, path, digest):
    with store.read_pass():
        coordinate = _scope(store, owner, scope)
        if coordinate is not None:
            archive = coordinate["archive"]
            for row in _originals(store, scope, archive):
                if (row["path"], row["sha256"]) == (path, digest):
                    source = SourceFile(archive, str(scope), path, FAMILY, digest, row["size"])
                    return read_file(store, source.pin, owner)
    raise JournalUnavailable("This original journal is not available from the reviewed campaign.")
