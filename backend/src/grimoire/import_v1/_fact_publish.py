"""Capture and atomically approve a campaign-fact edition and its lifetimes."""
from __future__ import annotations

from grimoire.core.identity import ScopeRef, SourceRef
from grimoire.store import SourceManifest
from grimoire.store.jsonfmt import etag
from grimoire.store.layout import address_parts, manifest_parts

from .fact_lineage import advance
from .fact_records import (
    EDITION, FAMILY, INDEX, LINEAGE, PROOF, compact, edition_proof, index_for, index_proof, lineage_for,
    manifest, read, revision, typed_pages,
)
from .fact_view import FAILURES, FactsUnavailable, edition_record, held, identity, read_index, read_pages


def publish_facts(plan, mapper, campaign):
    scope = ScopeRef(campaign.campaign_id)
    ref = index_for(plan.archive_id, scope)
    coordinate = identity(plan.archive_id, scope, campaign.v1_id)
    root = f"campaigns/{campaign.v1_id}/"
    legacy = mapper.legacy(root + "facts.json")
    selected = {row["ref"]: row for row in plan.instruction_mapping
                if row["family"] == FAMILY and row["scope"] == str(scope)}
    files = [(source, data) for source, data, _ in plan.desired.instruction_files if str(source.pin) in selected]
    path = "/".join(manifest_parts(ref.source))
    if not files and path not in plan.receipts.written:
        return
    with plan.store.read_pass():
        if held(plan.store, ref.source):
            plan._unresolve(legacy, "fact_admission_conflict")
            return
        try:
            current, lineage, old = read_index(plan.store, plan.owner, ref, coordinate)
            if old is None and path in plan.receipts.written:
                raise FactsUnavailable("The prior fact index has disappeared.")
            expected = old.etag if old else None
            if len(files) == 1:
                file, raw = files[0]
                selection = {"path": file.path, "sha256": file.sha256, "size": file.size}
                if _approve_file(plan, ref, coordinate, selection, raw, current, lineage, expected, mapper.legacy(file.path)):
                    selected[str(file.pin)]["native_projection"] = True
            elif current and current["current"] is not None and _verified_absence(mapper, campaign.v1_id):
                plan._unresolve(legacy, "fact_source_removed")
                ended = {key: {**value, "ended": True} for key, value in lineage["facts"].items()}
                _approve_selector(plan, ref, coordinate, None, current["editions"], ended, (), (), expected, legacy)
        except FAILURES as error:
            plan._unresolve(legacy, "fact_admission_unavailable", type(error).__name__)


def _verified_absence(mapper, campaign):
    from grimoire.migrate_v1._layout import REFUSED, UNREADABLE, effective_file_spelling
    from ._instruction_sources import partial_campaign

    root = f"campaigns/{campaign}/"
    if partial_campaign(mapper, campaign) or mapper.skipped(mapper.legacy(root + "facts.json")):
        return False
    return not any(path.startswith(root) and path[len(root):].casefold() == "facts.json"
                   and (effective_file_spelling(path[len(root):], "facts.json", row.get("flat_lower_alias"))
                        or row.get("disposition") in (REFUSED, UNREADABLE))
                   for path, row in mapper.entries.items())


def _approved_pages(plan, ref, coordinates, locator):
    edition = edition_record(plan.store, plan.owner, ref, locator, coordinates)
    rows, gaps = read_pages(plan.store, plan.owner, ref, edition)
    if gaps:
        raise FactsUnavailable("The approved facts edition has missing pages.")
    return rows, edition["pages"]


def _approve_file(plan, ref, coordinates, file, raw, current, lineage, expected, legacy):
    editions = list(current["editions"]) if current else []
    lifetimes = lineage["facts"] if lineage else {}
    matched = [entry for entry in editions if all(entry[field] == value for field, value in file.items())]
    if matched:
        selected, = matched
        _, pages = _approved_pages(plan, ref, coordinates, selected)
        edition = SourceRef(ref.source, "edition", selected["entity"], selected["revision"])
        required = (edition, edition_proof(edition).at(selected["approval"]),
                    *(SourceRef.parse(page["ref"]) for page in pages))
        return _approve_selector(plan, ref, coordinates, selected, editions, lifetimes, required, (), expected, legacy)
    previous = current["current"] if current else None
    previous_rows = _approved_pages(plan, ref, coordinates, previous)[0] if previous else []
    rows, observed = read(raw)
    rows, lifetimes = advance(rows, observed, previous_rows, lifetimes, file, coordinates)
    for row in rows:
        for problem in row["problems"]:
            plan._unresolve(legacy, "fact_" + problem, str(row["positions"][0]))
    records, pages = typed_pages(ref, plan.owner, file, rows)
    key = "e-" + compact(file)
    edition = revision(SourceRef(ref.source, "edition", key), EDITION, plan.owner,
                       {**coordinates, "source": file, "pages": pages, "count": len(rows)})
    proof = revision(edition_proof(edition.address), PROOF, plan.owner,
                     {**coordinates, "edition": str(edition.address), "source": file, "count": len(rows)})
    approved = {**file, "entity": key, "revision": edition.address.revision, "approval": proof.address.revision}
    copies = (*records, edition, proof)
    editions.append(approved)
    return _approve_selector(plan, ref, coordinates, approved, editions, lifetimes,
                             tuple(record.address for record in copies), copies, expected, legacy)


def _approve_selector(plan, ref, coordinates, selected, editions, lifetimes, required, copies, expected, legacy):
    lineage = revision(lineage_for(ref), LINEAGE, plan.owner, {**coordinates, "facts": lifetimes})
    index = revision(ref, INDEX, plan.owner, {**coordinates, "current": selected, "editions": editions,
                                             "lineage": str(lineage.address)})
    proof = revision(index_proof(ref), PROOF, plan.owner,
                     {**coordinates, "index": str(index.address), "lineage": str(lineage.address)})
    head = manifest(index, (*required, proof.address, lineage.address), coordinates)
    return _stage(plan, legacy, (*copies, lineage, index, proof, head), expected)


def _stage(plan, legacy, records, expected):
    from ._plan import PRESENT, WRITE

    if any(not plan.store.definition_fits(record.address) for record in records if not isinstance(record, SourceManifest)):
        plan._unresolve(legacy, "fact_destination_unavailable")
        return False
    targets, paths = [], []
    for record in records:
        head = isinstance(record, SourceManifest)
        path = "/".join(manifest_parts(record.source) if head else address_parts(record.address))
        paths.append(path)
        kind = "fact_head" if head else "fact_revision"
        data = plan._rendered(path, kind, legacy, record)
        if data is None:
            break
        wanted = etag(data)
        change = {"changed": lambda _: (WRITE, "")} if head else {}
        target = plan._decide(path, kind, legacy, data, record, wanted, **change)
        matched = target.etag == (expected if head else wanted)
        if target.outcome not in (PRESENT, WRITE) or not matched and not (head and target.outcome == WRITE):
            break
        targets.append(target)
    if len(targets) != len(records):
        for path in paths:
            plan.targets.pop(path, None)
            plan.digests.pop(path, None)
        plan._unresolve(legacy, "fact_publication_unavailable")
        return False
    header = records[-1]
    plan.fact_heads[paths[-1]] = (header.source, expected)
    if targets[-1].outcome == WRITE:
        plan.source_expected[paths[-1]] = expected
    for target in targets:
        plan._put(target)
    return True
