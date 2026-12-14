"""Capture a physical commitments edition and propose reviewed lineage updates."""
from __future__ import annotations

from grimoire.core.identity import ScopeRef
from grimoire.store.jsonfmt import etag
from grimoire.store.layout import address_parts

from ._instruction_sources import COMMITMENTS, commitment_candidates, partial_campaign
from .chronicle_records import custody, revision
from .chronicle_view import held
from .commitment_archive import (
    FAILURES, LINEAGE, address, coordinates, document_members, head, index_witnesses, lifetime_id, lineage_address,
    lineage_witnesses, load_document, load_index, manifest_path, manifest_with, pack_document, pack_index,
)
from .commitment_input import decode


def publish_commitments(plan, mapper, campaign):
    scope = ScopeRef(campaign.campaign_id)
    coords = coordinates(plan.archive_id, scope, campaign.v1_id)
    ref = address(coords)
    location = manifest_path(ref)
    canonical = f"campaigns/{campaign.v1_id}/commitments.json"
    legacy = mapper.legacy(canonical)
    observed = commitment_candidates(mapper.entries, campaign.v1_id)
    excluded = (partial_campaign(mapper, campaign.v1_id) or mapper.skipped(legacy)
                or any(mapper.skipped(mapper.legacy(path)) for path in observed))
    if not observed and location not in plan.receipts.written:
        return
    with plan.store.read_pass():
        if held(plan.store, location):
            plan._unresolve(legacy, "commitments_conflict")
            return
        try:
            _, opened, previous = load_index(plan.store, coords, plan.owner)
            if opened is None and location in plan.receipts.written:
                raise ValueError("The previous commitment selector no longer verifies.")
            if opened:
                plan.commitment_watch.update(index_witnesses(plan.store, ref, opened, plan.owner))
            state = dict(previous or {"coordinates": coords, "documents": [], "lineages": [], "status": "unavailable"})
            if excluded:
                _unavailable(plan, ref, coords, state, opened, legacy, "commitments_excluded_by_selection")
                return
            selected = {row["ref"]: row for row in plan.instruction_mapping
                        if row["scope"] == str(scope) and row["family"] == COMMITMENTS}
            exact = [(source, data) for source, data, _ in plan.desired.instruction_files if str(source.pin) in selected]
            if len(exact) != 1:
                detail = "missing_commitment_source" if not observed else "commitment_source_unavailable"
                _unavailable(plan, ref, coords, state, opened, legacy, detail)
                return
            source, data = exact[0]
            try:
                ledger = decode(data)
            except FAILURES:
                _unavailable(plan, ref, coords, state, opened, legacy, "commitments_document_unreadable")
                return
            listed = list(state["documents"])
            raw = custody(source)
            edition = next((item for item in listed if item["source"] == raw), None)
            if edition is None:
                edition, documents, members, problems = pack_document(ref, coords, source, plan.owner, ledger)
                problem_count = len(problems)
            else:
                approved = load_document(plan.store, ref, coords, edition, plan.owner)
                members, missing = document_members(plan.store, ref, approved, plan.owner)
                if missing:
                    plan._unresolve(legacy, "commitment_member_proof_unavailable", str(missing))
                documents = ()
                problems = approved.get("problems", ())
                problem_count = approved.get("problem_count", len(problems))
            archived = edition in listed and state.get("current") != edition
            if archived:
                lineages = ()
                plan._unresolve(legacy, "commitment_earlier_edition_observed", source.path)
            else:
                lineages = _lineages(plan, ref, coords, opened, state, edition, ledger.keys, members)
                if edition not in listed:
                    listed.append(edition)
                state.update(status="available", current=edition, documents=listed,
                             lineages=sorted(set(state["lineages"]) | set(members)),
                             unverified=sorted(set(state["lineages"]) & ledger.problems.keys()))
            selector, index_pages = pack_index(ref, plan.owner, state)
            approval_heads = tuple(record for record in documents if record.address.kind in ("document", "approval"))
            if _stage(plan, ref, coords, opened, legacy, (*documents, *lineages, *index_pages, selector),
                      (*approval_heads, *lineages, selector)):
                selected[str(source.pin)]["typed_commitments"] = edition["edition"]
                for problem in problems[:20]:
                    detail = f'{problem["id"]} ({problem["id_digest"]})'
                    plan._unresolve(legacy, problem["reason"], detail)
                if problem_count > 20:
                    plan._unresolve(legacy, "commitment_member_findings_paged",
                                    f"{problem_count} commitment entries need review in the Time page.")
        except FAILURES as error:
            plan._unresolve(legacy, "commitment_admission_unavailable", type(error).__name__)


def _unavailable(plan, ref, coords, state, opened, legacy, reason):
    plan._unresolve(legacy, reason)
    if opened:
        state["status"] = reason
        selector, pages = pack_index(ref, plan.owner, state)
        _stage(plan, ref, coords, opened, legacy, (*pages, selector), (selector,))


def _lineages(plan, index, coords, opened, state, edition, keys, members):
    records = []
    for identity in sorted(set(state["lineages"]) | members.keys()):
        address = lineage_address(index, identity)
        old = head(plan.store, opened.manifest, address, LINEAGE, plan.owner) if opened else None
        if identity in state["lineages"] and (old is None or old["id"] != identity or old["coordinates"] != coords):
            raise ValueError("The commitment lineage does not match its reviewed identity.")
        if old:
            plan.commitment_watch.update(lineage_witnesses(plan.store, opened, index, coords, plan.owner, address, old))
        prior = old or {"coordinates": coords, "id": identity, "current": None, "lives": {}, "candidate": None}
        members_for_identity = dict(prior["lives"])
        current = prior["current"]
        candidate = prior["candidate"]
        if identity not in keys:
            if current is not None:
                members_for_identity[current] = {**members_for_identity[current], "ended_by": edition["edition"]}
            current, candidate = None, None
        elif identity in members:
            source = {"document": edition, "member": members[identity]["ref"], "digest": members[identity]["digest"]}
            known = members_for_identity.get(current)
            ended_replay = any(source in life["editions"] for life in members_for_identity.values()
                               if life["ended_by"] is not None)
            if not members_for_identity:
                current = lifetime_id(source)
                members_for_identity[current] = {"source": source, "editions": [source], "ended_by": None}
            elif ended_replay:
                candidate = None
            elif known and known["source"]["digest"] == source["digest"]:
                prior_editions = known["editions"]
                if source not in prior_editions:
                    members_for_identity[current] = {**known, "editions": [*prior_editions, source]}
                candidate = None
            else:
                candidate = source
        # Unreadable members retain their prior approved lifetime and invalidate stale pending identity decisions.
        else:
            candidate = None
        latest = {**prior, "current": current, "lives": members_for_identity, "candidate": candidate}
        if latest != old:
            records.append(revision(address, LINEAGE, plan.owner, latest))
    return tuple(records)


def _stage(plan, index, coords, opened, legacy, records, heads):
    from ._plan import PRESENT, WRITE, _Target

    manifest = manifest_with(index, coords, plan.owner, opened, heads)
    scope = manifest_path(index)
    targets = []
    for record in (*records, manifest):
        path = scope if record is manifest else "/".join(address_parts(record.address))
        data = plan._rendered(path, "commitment_record", legacy, record)
        if data is None:
            break
        if record is manifest and opened is not None:
            current = plan.store.read_exact(path)
            if current is None or etag(current) != opened.etag:
                break
            target = _Target(path, "commitment_record", legacy, PRESENT if current == data else WRITE,
                             opened.etag, record)
            plan.targets[path] = target
            if target.outcome == WRITE:
                plan.digests[path] = etag(data)
        else:
            target = plan._decide(path, "commitment_record", legacy, data, record, etag(data))
        if target.outcome not in (PRESENT, WRITE) or (record is not manifest and target.etag != etag(data)):
            break
        targets.append(target)
    else:
        for target in targets:
            plan._put(target)
        expected = opened.etag if opened else None
        if targets[-1].outcome == WRITE:
            plan.source_expected[scope] = expected
        plan.commitment_watch[scope] = expected
        return True
    for target in targets:
        if target.outcome == WRITE:
            plan.targets.pop(target.path, None)
            plan.digests.pop(target.path, None)
    plan._unresolve(legacy, "commitment_destination_unavailable", path)
    return False
