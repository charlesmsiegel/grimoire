"""Publish a reviewed V1 clock edition and a one-time native initialization."""
from __future__ import annotations

from hashlib import sha256

from grimoire.calendars import CALENDAR_KEY, Initialize, apply, state_to_payload
from grimoire.calendarstore import scheduled
from grimoire.core.identity import ScopeRef, SourceRef
from grimoire.migrate_v1._fs import calendar_plugin_lookup
from grimoire.migrate_v1._layout import REFUSED, UNREADABLE, effective_file_spelling
from grimoire.store import ScopeRecord, SourceManifest
from grimoire.store.jsonfmt import etag, render, thaw
from grimoire.store.layout import address_parts, manifest_parts

from .clock_archive import (
    EDITION, FAILURES, INDEX, MARKER, PROOF, address, approval, compact, held, identity, read_index,
    records_for_pages, revision,
)
from .clock_input import CALENDAR, CLOCK, clock_data, moment, plugin_reason, selected_provider


def _source_absent(entries, campaign, basename):
    directory = f"campaigns/{campaign}"
    for path, row in entries.items():
        parent, _, leaf = path.rpartition("/")
        if parent == directory and leaf.casefold() == basename:
            if (effective_file_spelling(leaf, basename, row.get("flat_lower_alias"))
                    or row["disposition"] in (REFUSED, UNREADABLE)):
                return False
    return True


def _original_inputs(plan, scope):
    approved = {row["ref"] for row in plan.instruction_mapping if row["scope"] == str(scope)}
    return {source.family: (source, data) for source, data, _ in plan.desired.instruction_files
            if source.family in (CLOCK, CALENDAR) and str(source.pin) in approved}


def _native_started(record):
    saved = record.payload.get(CALENDAR_KEY)
    return saved is not None and (not scheduled.is_protected(saved) or saved["native"] is not None)


def _source_data(inputs, entries, campaign):
    files = {family: {"path": source.path, "sha256": source.sha256, "size": source.size}
             for family, (source, _) in inputs.items()}
    if CLOCK not in inputs and _source_absent(entries, campaign, "clock.json"):
        clock, stamp = {"stored_now": "", "has_time": False, "log": [], "problems": []}, ""
    else:
        clock, stamp = clock_data(inputs.get(CLOCK, (None, b""))[1])
    selected, problem = selected_provider(inputs.get(CALENDAR, (None, None))[1],
                                          verified_absence=_source_absent(entries, campaign, "calendar.json"))
    lookup = sha256()
    for path, row in sorted(entries.items()):
        if calendar_plugin_lookup(tuple(path.split("/"))):
            lookup.update(render({"path": path, "kind": row["kind"], "disposition": row["disposition"],
                                  "sha256": row["sha256"], "alias": row.get("flat_lower_alias", False)}))
    problem = problem or plugin_reason(entries)
    value = None
    if stamp and problem is None:
        try:
            value = moment(selected, stamp)
        except FAILURES:
            problem = "stored_moment_unverified"
    elif stamp is None:
        problem = problem or "clock_source_unverified"
    else:
        problem = problem or "chronicle_fallback_pending"
    computed = {"fixed_day": value[1].fixed_day, "minute": value[1].minute} if value is not None else None
    return {**clock, "provider": selected, "clock_reason": problem, "sources": files, "computed": computed,
            "plugin_lookup": lookup.hexdigest()}, value


def publish_clock(plan, mapper, campaign):
    from ._instruction_sources import clock_selection_incomplete

    scope = ScopeRef(campaign.campaign_id)
    inputs = _original_inputs(plan, scope)
    if not inputs and clock_selection_incomplete(mapper, campaign.v1_id):
        return
    coords = identity(plan.archive_id, scope, campaign.v1_id)
    ref = address(coords)
    scope_path = "/".join(address_parts(scope))
    manifest_path = "/".join(manifest_parts(ref.source))
    legacy = mapper.legacy(f"campaigns/{campaign.v1_id}/clock.json")
    unavailable = not inputs and any(not _source_absent(mapper.entries, campaign.v1_id, name)
                                     for name in ("clock.json", "calendar.json"))
    if unavailable:
        plan._unresolve(legacy, "clock_inputs_unavailable")
    with plan.store.read_pass():
        try:
            target = plan.targets[scope_path]
            stored = plan.store.read(scope) if target.outcome != "write" else None
            scope_record = stored.record if stored else target.envelope
            if not inputs and CALENDAR_KEY not in scope_record.payload and manifest_path not in plan.receipts.written:
                return
            if held(plan.store, manifest_path, scope_path):
                plan._unresolve(legacy, "clock_approval_conflict")
                return
            current, opened = read_index(plan.store, plan.owner, coords)
            if opened is None and manifest_path in plan.receipts.written:
                raise ValueError("The prior clock selector is missing.")
            prior = stored.etag if stored else None
            if unavailable and current is not None:
                if current["initialization"] == "eligible" and _native_started(scope_record):
                    observed = {**current, "initialization": "preexisting", "observation": {"scope_etag": prior}}
                    if _stage_selector(plan, ref, coords, observed, (), opened, legacy, retain_heads=True):
                        plan.clock_watch[scope_path] = prior
                return
            value, native = _source_data(inputs, mapper.entries, campaign.v1_id)
            if value["clock_reason"]:
                plan._unresolve(legacy, value["clock_reason"])
            projection = _stage_clock(plan, ref, coords, value, native, current, opened, target, scope_record, prior, legacy)
            if projection:
                for source, _ in inputs.values():
                    for row in plan.instruction_mapping:
                        if row["ref"] == str(source.pin):
                            row.update(projection)
        except FAILURES as error:
            plan._unresolve(legacy, "clock_admission_unavailable", type(error).__name__)


def _stage_clock(plan, ref, coords, value, native, current, opened, target, scope_record, prior, legacy):
    from ._plan import _render

    state = current["initialization"] if current else "eligible"
    observation = current.get("observation") if current else None
    if state == "eligible" and _native_started(scope_record):
        state = "preexisting"
        observation = {"scope_etag": prior}
    body = {**coords, **value}
    log = body.pop("log")
    edition = SourceRef(ref.source, "edition", "e-" + compact(body))
    page_records, pages = records_for_pages(edition, plan.owner, log)
    edition_record = revision(edition, EDITION, plan.owner, {**body, "pages": pages, "count": len(log)})
    approval_record = revision(approval(edition), PROOF, plan.owner, {**coords, "approved": str(edition_record.address)})
    edition_key = {"ref": str(edition_record.address), "approval": str(approval_record.address),
                   "stored_now": value["stored_now"]}
    known = list(current["editions"]) if current else []
    if edition_key not in known:
        known.append(edition_key)

    changed_scope = None
    schedule_proof = ()
    if state == "eligible" and native is not None:
        calendar, at = native
        operation = "v1-clock-" + compact(edition_key)
        initial, _, _ = apply(scope_record.address.campaign_id, None, Initialize(operation, calendar, at))
        payload = thaw(scope_record.payload)
        if scheduled.is_protected(payload.get(CALENDAR_KEY)):
            projection = scheduled.read(plan.store, scope_record)
            scheduled.write(payload, initial, projection)
            schedule_proof = projection.proof
        else:
            payload[CALENDAR_KEY] = state_to_payload(initial)
        changed_scope = ScopeRecord(scope_record.address, scope_record.schema, payload, owner=scope_record.owner,
                                    extra=scope_record.extra)
        _render(plan.store, changed_scope)
        state, observation = "initialized", {"edition": edition_key["ref"], "operation": operation}

    body = {**coords, "current": edition_key, "editions": known, "initialization": state, "observation": observation}
    if not _stage_selector(plan, ref, coords, body, (*page_records, edition_record, approval_record), opened, legacy):
        return None
    if changed_scope is not None:
        if target.outcome == "write":
            plan.puts[plan.puts.index(scope_record)] = changed_scope
        else:
            target.outcome = "write"
            plan.history_expected[target.path] = prior
            plan.puts.append(changed_scope)
        target.envelope = changed_scope
    plan.clock_watch[target.path] = prior
    plan.clock_watch.update(schedule_proof)
    was_initialized = state == "initialized" and observation["edition"] == edition_key["ref"]
    return {"native_clock_history": True, "native_clock_start": was_initialized}


def _stage_selector(plan, ref, coords, body, records, opened, legacy, *, retain_heads=False):
    index = revision(ref, INDEX, plan.owner, body)
    proof = revision(approval(ref), PROOF, plan.owner, {**coords, "approved": str(index.address)})
    documents = (*records, index, proof)
    heads = dict(opened.manifest.heads) if retain_heads else {}
    heads.update({f"{doc.address.kind}/{doc.address.entity_id}": doc.address.revision for doc in documents})
    header = SourceManifest(ref.source, plan.owner, extra={MARKER: coords}, heads=heads)
    return _stage_archive(plan, legacy, documents, header, opened.etag if opened else None)


def _stage_archive(plan, legacy, documents, header, expected):
    from ._plan import PRESENT, WRITE

    if any(not plan.store.definition_fits(record.address) for record in documents):
        plan._unresolve(legacy, "clock_destination_unavailable")
        return False
    targets, paths = [], []
    for record in (*documents, header):
        head = isinstance(record, SourceManifest)
        path = "/".join(manifest_parts(record.source) if head else address_parts(record.address))
        paths.append(path)
        kind = "clock_head" if head else "clock_revision"
        encoded = plan._rendered(path, kind, legacy, record)
        if encoded is None:
            break
        digest = etag(encoded)
        options = {"changed": lambda _: (WRITE, "")} if head else {}
        target = plan._decide(path, kind, legacy, encoded, record, digest, **options)
        matched = target.etag == (expected if head else digest)
        if target.outcome not in (PRESENT, WRITE) or not matched and not (head and target.outcome == WRITE):
            break
        targets.append(target)
    if len(paths) != len(targets):
        for path in paths:
            plan.targets.pop(path, None)
            plan.digests.pop(path, None)
        plan._unresolve(legacy, "clock_publication_unavailable")
        return False
    if targets[-1].outcome == WRITE:
        plan.source_expected[paths[-1]] = expected
    plan.clock_watch[paths[-1]] = expected
    for target in targets:
        plan._put(target)
    return True
