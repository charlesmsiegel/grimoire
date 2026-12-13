"""Publish a separately approved native journal as part of a reviewed import."""
from __future__ import annotations

from grimoire.core.identity import LegacyId, ScopeRef, SourceRef
from grimoire.migrate_v1._layout import REFUSED, UNREADABLE, effective_file_spelling
from grimoire.store import InvalidEnvelope, SourceManifest, StoreError
from grimoire.store.jsonfmt import etag
from grimoire.store.layout import address_parts, manifest_parts

from .journal_records import EDITION, FAMILY, INDEX, PROOF, _compact, address, edition_proof, manifest, proof_of, read, typed_pages, version
from .journal_view import JournalUnavailable, held, identity, read_index


def publish_journal(plan, mapper, campaign):
    scope = ScopeRef(campaign.campaign_id)
    ref = address(plan.archive_id, scope)
    root = f"campaigns/{campaign.v1_id}/"
    legacy = mapper.legacy(root + "journal.json")
    selected = {row["ref"]: row for row in plan.instruction_mapping if row["family"] == FAMILY and row["scope"] == str(scope)}
    sources = [(source, raw) for source, raw, _ in plan.desired.instruction_files if str(source.pin) in selected]
    path = "/".join(manifest_parts(ref.source))
    if not sources and path not in plan.receipts.written:
        return
    with plan.store.read_pass():
        if held(plan.store, ref.source):
            plan._unresolve(legacy, "journal_conflict")
            return
        try:
            previous, opening = read_index(plan.store, plan.owner, ref, identity(plan.archive_id, scope, campaign.v1_id))
            if opening is None and path in plan.receipts.written:
                raise JournalUnavailable("The previous admission is missing.")
        except (JournalUnavailable, KeyError, TypeError, OSError, StoreError, ValueError):
            plan._unresolve(legacy, "journal_previous_admission_unavailable")
            return
        expected = opening.etag if opening is not None else None
        if len(sources) == 1:
            source, raw = sources[0]
            data = _edition(plan, ref, scope, campaign.v1_id, source, raw, previous)
            if data is None:
                return
            index, proof, records, required = data
            if _stage(plan, mapper.legacy(source.path), index, proof, records, required, expected):
                selected[str(source.pin)]["native_projection"] = True
        elif previous and previous["current"] is not None and _absent(mapper, campaign, root):
            plan._unresolve(legacy, "journal_source_removed")
            coordinate = identity(plan.archive_id, scope, campaign.v1_id)
            index, proof = _selection(ref, plan.owner, coordinate, None, previous["editions"])
            _stage(plan, legacy, index, proof, (), (), expected)


def _absent(mapper, campaign, root):
    if any(cid == campaign.v1_id for cid, _ in mapper.declined_appearances) or any(
        skip.startswith(f"v1:{mapper.archive}:{root}scenes/") and skip.endswith(".md") for skip in mapper.sel.skip
    ):
        return False
    observed = any(
        path.startswith(root) and path[len(root):].casefold() == "journal.json"
        and (effective_file_spelling(path[len(root):], "journal.json", row.get("flat_lower_alias"))
             or row.get("disposition") in (REFUSED, UNREADABLE))
        for path, row in mapper.entries.items()
    )
    return not observed and not mapper.skipped(mapper.legacy(root + "journal.json"))


def _selection(ref, owner, coordinate, current, editions):
    index = version(ref, INDEX, owner, {**coordinate, "current": current, "editions": editions})
    proof = version(proof_of(ref), PROOF, owner, {**coordinate, "index": str(index.address)})
    return index, proof


def _edition(plan, ref, scope, campaign, source, raw, previous):
    coordinate = identity(plan.archive_id, scope, campaign)
    locator = {"path": source.path, "sha256": source.sha256, "size": source.size}
    try:
        rows, counts = read(raw)
        records, descriptions = typed_pages(ref, plan.owner, locator, rows)
        name = "e-" + _compact(source.sha256)
        edition = version(SourceRef(ref.source, "edition", name), EDITION, plan.owner,
                          {**coordinate, **counts, "source": locator, "pages": descriptions})
        approval = version(edition_proof(edition.address), PROOF, plan.owner,
                           {**coordinate, "source": locator, "edition": str(edition.address),
                            "object_count": counts["object_count"], "id_census_digest": counts["id_census_digest"]})
        admitted = {**locator, "entity": name, "revision": edition.address.revision, "approval": approval.address.revision}
        editions = previous["editions"] if previous else []
        editions = sorted([item for item in editions if item != admitted] + [admitted],
                          key=lambda item: (item["path"], item["sha256"], item["revision"]))
        index, proof = _selection(ref, plan.owner, coordinate, admitted, editions)
    except (InvalidEnvelope, TypeError, ValueError) as error:
        plan._unresolve(str(LegacyId(source.archive, source.path)), "journal_document_unavailable", str(error)[:200])
        return None
    all_records = [*records, edition, approval]
    return index, proof, all_records, tuple(record.address for record in all_records)


def _stage(plan, legacy, index, proof, records, required, expected):
    from ._plan import PRESENT, WRITE

    header = manifest(index, (*required, proof.address), identity(
        index.payload["archive"], index.payload["scope"], index.payload["campaign"]))
    header_path = "/".join(manifest_parts(header.source))
    batch = [*records, index, proof, header]
    if any(not plan.store.definition_fits(record.address) for record in batch if not isinstance(record, SourceManifest)):
        plan._unresolve(legacy, "journal_destination_unavailable")
        return False
    paths, targets = [], []
    for record in batch:
        is_head = isinstance(record, SourceManifest)
        path = header_path if is_head else "/".join(address_parts(record.address))
        paths.append(path)
        serialized = plan._rendered(path, "journal_head" if is_head else "journal_revision", legacy, record)
        if serialized is None:
            break
        options = {"changed": lambda _: (WRITE, "")} if is_head else {}
        wanted = etag(serialized)
        target = plan._decide(path, "journal_head" if is_head else "journal_revision", legacy, serialized, record,
                              wanted, **options)
        replacing_head = is_head and target.outcome == WRITE
        if target.outcome not in (PRESENT, WRITE) or (not replacing_head and target.etag != wanted):
            break
        targets.append(target)
    if len(batch) != len(targets):
        for path in paths:
            plan.targets.pop(path, None)
            plan.digests.pop(path, None)
        plan._unresolve(legacy, "journal_publication_unavailable")
        return False
    if targets[-1].outcome == WRITE:
        plan.source_expected[header_path] = expected
    plan.journal_heads[header_path] = (header.source, expected)
    for target in targets:
        plan._put(target)
    return True
