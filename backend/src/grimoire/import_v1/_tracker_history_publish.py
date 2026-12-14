"""Admit Tracker history after its source files and exact scene are reviewed."""

from grimoire.core.identity import ScopeRef
from grimoire.store import RecordNotFound, SourceManifest, StoreError
from grimoire.store.jsonfmt import etag

from .chronicle_records import revision
from .tracker_history_bindings import coordinates, response_ledger, response_members
from .tracker_history_records import (
    EDITION, MARKER, SNAPSHOT, address, evidence_digest, head_path, held, record_path, row_pages, snapshot_address,
)


def _ledger(plan, scope):
    admitted = {row["ref"] for row in plan.instruction_mapping if row["scope"] == scope and row["family"] == "responses"}
    raw = next((data for source, data, _ in plan.desired.instruction_files if str(source.pin) in admitted), None)
    return response_ledger(raw)


def _approve_scene(plan, tracked):
    scene = tracked.scene
    if scene is None:
        return None, None
    pin = str(scene.history.source.original_ref(scene.ref))
    if plan.scene_mapping.get(scene.ref, {}).get("original") != pin:
        return None, None
    return str(scene.ref), pin


def _select(plan, key, legacy, envelope, *, head=False):
    from ._plan import PRESENT, WRITE

    path = head_path(key) if head else record_path(key)
    data = plan._rendered(path, "tracker_history_head" if head else "tracker_history_record", legacy, envelope)
    if data is None:
        return None
    current = plan._decide(path, "tracker_history_head" if head else "tracker_history_record", legacy, data, envelope,
                           etag(data), changed=(lambda _: (WRITE, "")) if head else None)
    if current.outcome == WRITE or current.outcome == PRESENT and current.etag == etag(data):
        return current
    return None


def _record(plan, coordinate, ref, key, case, original, legacy):
    data = {**coordinate, "key": key, "path": case["path"], "original": original, "snapshot": case["body"]}
    try:
        record = revision(snapshot_address(ref.source, data), SNAPSHOT, plan.owner, data)
        if not plan.store.definition_fits(record.address):
            plan._unresolve(legacy, "tracker_snapshot_path_unstorable", case["path"])
            return None
        return record if _select(plan, record.address, legacy, record) is not None else None
    except (ValueError, TypeError, StoreError):
        plan._unresolve(legacy, "tracker_snapshot_record_unavailable", case["path"])
        return None


def _undo_pending(plan, before):
    new_paths = plan.targets.keys() - before
    for path in new_paths:
        plan.targets.pop(path)
        plan.digests.pop(path, None)


def _publish(plan, mapper, scope, campaign, tracked, ledger, owned_originals):
    from ._plan import WRITE

    if not tracked.stored_files and tracked.directory_state != "unavailable" and not any(
        old["scope"] == scope and old["lifetime"] == tracked.lifetime and old["ref"] is not None
        for old in plan.receipts.mapping.get("tracker_history", ())
    ):
        return
    coordinate = {"archive": plan.archive_id, "scope": scope, "lifetime": tracked.lifetime, "campaign": campaign.v1_id}
    ref = address(plan.archive_id, scope, tracked.lifetime)
    path = head_path(ref)
    legacy = mapper.legacy(tracked.index_path)
    originals = {file: pin for file, pin in tracked.originals.items() if pin in owned_originals}
    chat, scene_original = _approve_scene(plan, tracked)
    if chat is None:
        plan._unresolve(legacy, "tracker_history_scene_assignment_pending", tracked.folder)
    inputs = {}
    for key, file in ((None, tracked.index_path), *((key, row["path"]) for key, row in tracked.snapshots.items())):
        entry = mapper.entries.get(file)
        if entry is not None and entry["sha256"]:
            inputs[file] = {"sha256": entry["sha256"], "key": key, "native": False}
    approval = {"scope": scope, "lifetime": tracked.lifetime, "chat": chat, "inputs": inputs,
                "scene_original": scene_original, "originals": originals, "ref": None}
    plan.tracker_history_mapping.append(approval)
    if not plan.store.definition_fits(ref.at("r-" + "0" * 26)):
        plan._unresolve(legacy, "tracker_history_path_unstorable", tracked.folder)
        return
    if held(plan.store, path):
        plan._unresolve(legacy, "tracker_history_conflict", tracked.folder)
        return
    try:
        current = plan.store.read_source(ref.source)
    except RecordNotFound:
        current = None
    if current is not None and (current.manifest.owner != plan.owner or current.manifest.extra.get(MARKER) != coordinate):
        plan._unresolve(legacy, "tracker_history_scope_unverified", tracked.folder)
        return

    bindings = coordinates(tracked.scene, response_members(ledger, tracked.lifetime)) if chat is not None else {}
    keys = tracked.index.entries.keys() | tracked.snapshots.keys() | set(bindings)
    staged_before = set(plan.targets)
    rows = {}
    for key in sorted(keys):
        case = tracked.snapshots.get(key)
        index = tracked.index.entries.get(key)
        if case is None and index is None:
            continue
        bound = bindings.get(key)
        item = {"binding": bound, "index": index, "status": case["status"] if case else "absent", "snapshot": None}
        if case is not None:
            item["path"] = case["path"]
            if case["body"] is not None:
                record = _record(plan, coordinate, ref, key, case, originals.get(case["path"]), mapper.legacy(case["path"]))
                if record is None:
                    item["status"] = "unavailable"
                else:
                    item["snapshot"] = str(record.address)
        rows[key] = item
    for file, entry in inputs.items():
        key = entry["key"]
        entry["native"] = (tracked.index.state in ("recorded", "malformed") if key is None
                           else rows[key]["snapshot"] is not None)
    data = {**coordinate, "chat": chat, "scene_original": scene_original,
            "removed": not tracked.stored_files and tracked.directory_state != "unavailable",
            "directory": tracked.directory_state, "inputs_digest": evidence_digest(inputs),
            "index": {"path": tracked.index_path, "state": tracked.index.state}, "originals_digest": evidence_digest(originals)}
    try:
        shape, pages = row_pages(ref, coordinate, plan.owner, rows)
        for page in pages:
            if not plan.store.definition_fits(page.address) or _select(plan, page.address, legacy, page) is None:
                raise ValueError("A Tracker history page is unavailable.")
        edition = revision(ref, EDITION, plan.owner, {**data, **shape})
        if not plan.store.definition_fits(edition.address):
            raise ValueError("Tracker history edition exceeds the portable path budget")
        selected = _select(plan, edition.address, legacy, edition)
        header = SourceManifest(ref.source, plan.owner, heads={"edition/history": edition.address.revision}, extra={MARKER: coordinate})
        head = _select(plan, ref, legacy, header, head=True) if selected is not None else None
        required = tuple(sorted(set(plan.targets) - staged_before - {path}))
        if head is None or held(plan.store, path, required):
            raise ValueError("Tracker history edition is held or unavailable")
    except (ValueError, TypeError, StoreError):
        _undo_pending(plan, staged_before)
        plan._unresolve(legacy, "tracker_history_edition_unavailable", tracked.folder)
    else:
        expected = current.etag if current else None
        if head.outcome == WRITE:
            plan.source_expected[path] = expected
        plan.tracker_history_heads[path] = expected, required
        for added in sorted(set(plan.targets) - staged_before):
            plan._put(plan.targets[added])
        approval.update(ref=str(edition.address))


def publish(plan, mapper, campaign):
    scope = str(ScopeRef(campaign.campaign_id))
    reviewed = mapper.tracker_history_inputs.get(campaign.v1_id, ())
    if not reviewed:
        return
    admitted = {row["ref"] for row in plan.instruction_mapping if row["scope"] == scope}
    ledger = _ledger(plan, scope)
    with plan.store.read_pass():
        for tracked in reviewed:
            try:
                _publish(plan, mapper, scope, campaign, tracked, ledger, admitted)
            except (StoreError, OSError, TypeError, ValueError):
                plan._unresolve(mapper.legacy(tracked.index_path), "tracker_history_destination_unavailable", tracked.folder)
