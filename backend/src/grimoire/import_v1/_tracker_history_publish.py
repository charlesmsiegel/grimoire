"""Admit Tracker history after its source files and exact scene are reviewed."""

from grimoire.core.identity import ScopeRef
from grimoire.store import RecordNotFound, SourceManifest, StoreError
from grimoire.store.jsonfmt import etag

from .chronicle_records import revision
from .tracker_history_bindings import coordinates, response_ledger, response_members
from .tracker_history_records import (
    EDITION, MARKER, PLAY_WITNESS, SNAPSHOT, address, evidence_digest, head_path, held, play_witness_address,
    record_path, row_pages, snapshot_address,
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


def _play_record(plan, coordinate, snapshot, key, witness, layers, field_approvals, known_snapshot, legacy):
    fields = []
    scope = coordinate["scope"]
    for field in witness["fields"]:
        if field["origin"] == "builtins":
            fields.append({**field, "identity": f"builtin:{field['key']}"})
            continue
        matching = [row for row in layers if row["path"].casefold() == field["origin"].casefold()]
        identities = {token for row in matching if (token := row.get("field_incarnations", {}).get(field["key"])) is not None}
        if len(identities) == 1:
            fields.append({**field, "identity": identities.pop()})
    original = field_approvals.get(key)
    field_pin = None
    if original is not None:
        field_pin, original_fields = original
        by_key = {field["key"]: field for field in original_fields}
        historical = []
        for field in fields:
            if field["origin"] == "builtins":
                historical.append(field)
                continue
            earlier = by_key.get(field["key"])
            if (earlier is not None and earlier["type"] == field["type"]
                    and earlier["origin"].casefold() == field["origin"].casefold()):
                historical.append(earlier)
        if historical == fields:
            field_pin = None
        fields = historical
    elif key in field_approvals:
        fields = [field for field in fields if field["origin"] == "builtins"]
        plan._unresolve(legacy, "tracker_historical_field_identity_unavailable")
    elif known_snapshot:
        retired = {key for layer in layers for key in layer.get("retired_fields", ())}
        continuing = [field for field in fields if field["origin"] == "builtins" or field["key"] not in retired]
        if continuing != fields:
            plan._unresolve(legacy, "tracker_historical_field_identity_unavailable")
        fields = continuing
    evidence = {**witness, "fields": fields, **({"field_witness": field_pin} if field_pin is not None else {})}
    payload = {**coordinate, "key": key, "snapshot": str(snapshot.address), "evidence": evidence}
    try:
        record = revision(play_witness_address(snapshot.address.source, payload), PLAY_WITNESS, plan.owner, payload)
        if (plan.store.definition_fits(record.address) and not held(plan.store, record_path(record.address))
                and _select(plan, record.address, legacy, record) is not None):
            if field_pin is not None:
                plan.tracker_field_witnesses.setdefault((scope, coordinate["lifetime"]), {})[key] = field_pin
            return str(record.address)
    except (ValueError, TypeError, StoreError):
        pass
    plan._unresolve(legacy, "tracker_play_witness_unavailable")
    return None


def _field_approvals(plan, coordinate, keys):
    from .tracker_history_view import _UNAVAILABLE, registered_play_fields

    scope, lifetime = coordinate["scope"], coordinate["lifetime"]
    earlier = [entry for row in plan.receipts.mapping.get("tracker_history", ())
               if row["scope"] == scope and row["lifetime"] == lifetime
               for entry in row["inputs"].values() if entry["key"] in keys]
    known = {entry["key"] for entry in earlier}
    registered = {entry["key"] for entry in earlier if entry.get("play")}
    if not registered:
        return known, {}
    try:
        return known, registered_play_fields(plan.store, plan.owner, plan.archive_id, scope, lifetime, registered)
    except _UNAVAILABLE:
        return known, dict.fromkeys(registered)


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
    custom_fields = {key for key, witness in tracked.play.items()
                     if any(field["origin"] != "builtins" for field in witness["fields"])}
    known_snapshots, field_approvals = _field_approvals(plan, coordinate, custom_fields)
    layers = [row for row in plan.tracker_layers if row["target"] in (scope, campaign.world)
              or row.get("lifetime") == f"{scope}/tracker/{tracked.lifetime}"]
    keys = tracked.index.entries.keys() | tracked.snapshots.keys() | tracked.index.unknown
    staged_before = set(plan.targets)
    rows = {}
    snapshots = {}
    for key in sorted(keys):
        case = tracked.snapshots.get(key)
        index = tracked.index.entries.get(key)
        bound = bindings.get(key)
        status = case["status"] if case else "unavailable" if key in tracked.index.unknown else "absent"
        item = {"binding": bound, "index": index, "status": status, "snapshot": None}
        if case is not None:
            item["path"] = case["path"]
            if case["body"] is not None:
                record = _record(plan, coordinate, ref, key, case, originals.get(case["path"]), mapper.legacy(case["path"]))
                if record is None:
                    item["status"] = "unavailable"
                else:
                    item["snapshot"] = str(record.address)
                    if bound is not None and bound["active"] and not bound["hidden"]:
                        snapshots[key] = record
                    if key in snapshots and key not in tracked.play:
                        plan._unresolve(mapper.legacy(case["path"]), "tracker_actor_context_proof_pending", case["path"])
        rows[key] = item
    for key, witness in tracked.play.items():
        if key not in snapshots:
            continue
        legacy_snapshot = mapper.legacy(rows[key]["path"])
        parent = witness.get("checkpoint_parent")
        if parent is not None:
            parent_pin = rows.get(parent, {}).get("play_witness")
            if parent_pin is None:
                plan._unresolve(legacy_snapshot, "tracker_actor_context_proof_pending", rows[key]["path"])
                continue
            witness = {**witness, "checkpoint_parent": parent_pin}
        play = _play_record(plan, coordinate, snapshots[key], key, witness, layers, field_approvals,
                            key in known_snapshots, legacy_snapshot)
        if play is not None:
            rows[key]["play_witness"] = play
    for file, entry in inputs.items():
        key = entry["key"]
        entry["native"] = (tracked.index.state in ("recorded", "malformed") if key is None
                           else rows[key]["snapshot"] is not None)
        if (any(row.get("play_witness") for row in rows.values()) if key is None else rows[key].get("play_witness")):
            entry["play"] = True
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
