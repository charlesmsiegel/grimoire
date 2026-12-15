"""Admit tracker directives after their owners and exact originals are reviewed."""

from grimoire.core.identity import ScopeRef
from grimoire.migrate_v1._layout import TRACKER_FIELD_LAYER
from grimoire.store import InvalidEnvelope, RecordNotFound, SourceManifest, StoreError
from grimoire.store.jsonfmt import etag, thaw

from .chronicle_records import revision
from .tracker_fields import parse_layer
from .tracker_layer_records import LAYER_SCHEMA, MARKER, address, field_lineage, head_path, held, record_path, source_approval
from .tracker_layer_view import MISSING, _selected, _source_layer


def _begin_play_review(plan, ref):
    prior = plan.receipts.report.get("tracker_play_layers", {}).get(ref.source, {})
    current = {**prior, "approval": None}
    plan.tracker_play_layers[ref.source] = current
    return current


def _staged_layer(plan, level, target, source, raw, *, properties=None, scene=None, recorded_absence=False):
    from ._plan import PRESENT, WRITE

    ref = address(plan.archive_id, level, target)
    play_review = _begin_play_review(plan, ref)
    path, source_path = head_path(ref), source["path"]
    legacy = f"v1:{plan.archive_id}:{source_path}"
    coordinate = {"archive": plan.archive_id, "level": level, "target": target}
    payload = {**coordinate, **source, **(properties or {})}
    if source["status"] == "skipped":
        return None
    if raw is not None:
        directives, findings = parse_layer(raw, scene=level == "scene")
        payload.update(directives=directives, findings=findings,
                       status="malformed" if "document" in findings else "available")
        for key, reason in findings.items():
            plan._unresolve(legacy, reason, key)
    elif source["status"] == "present":
        payload.update(status="unavailable", original=None)
    directives = payload.get("directives") if payload["status"] in ("available", "absent") else None
    remembered = play_review.get("field_lineage")
    lineage = field_lineage(coordinate, directives, remembered)
    if lineage is not None:
        play_review["field_lineage"] = lineage
    proof = {**coordinate, "path": source_path, "status": payload["status"], "original": payload.get("original")}
    if scene is not None:
        proof.update(target=scene["chat"], lifetime=target, scene_original=scene["original"])
    if recorded_absence:
        plan.tracker_layers.append({**proof, "ref": None, "absence": payload})
        play_review["approval"] = source_approval(None, payload)
        return True
    try:
        current = None
        try:
            current = plan.store.read_source(ref.source)
        except RecordNotFound:
            pass
        if current is not None and (current.manifest.owner != plan.owner or current.manifest.extra.get(MARKER) != coordinate):
            plan._unresolve(legacy, "tracker_layer_scope_unverified", path)
            return None
        previous_paths = {}
        previous, previous_pin = None, None
        if current is not None:
            try:
                previous, previous_pin = _selected(plan.store, plan.owner, ref, coordinate, previous_paths)
            except MISSING:
                previous_paths.clear()
                previous_pin = ref.at(current.manifest.heads["layer/source"])
                previous_path = record_path(previous_pin)
                if held(plan.store, path, (previous_path,)):
                    plan._unresolve(legacy, "tracker_layer_conflict", path)
                    return None
                data = plan.store.read_exact(previous_path)
                previous_paths[previous_path] = etag(data) if data is not None else None
        if remembered is None and previous_pin is not None:
            prior = (previous or {}).get("field_lineage")
            lineage = field_lineage(coordinate, directives, prior, seed=str(previous_pin))
        if lineage is not None:
            play_review["field_lineage"] = lineage
            payload["field_lineage"] = lineage
            proof["field_incarnations"] = lineage["owned"]
            if lineage.get("retired"):
                proof["retired_fields"] = lineage["retired"]
        record = revision(ref, LAYER_SCHEMA, plan.owner, payload)
        destination = record_path(record.address)
        if not plan.store.definition_fits(record.address) or not plan.store.manifest_fits(ref.source):
            plan._unresolve(legacy, "tracker_layer_path_unstorable", destination)
            return None
        if held(plan.store, path, (destination,)):
            plan._unresolve(legacy, "tracker_layer_conflict", path)
            return None
    except (InvalidEnvelope, StoreError, OSError, ValueError):
        plan._unresolve(legacy, "tracker_layer_destination_unavailable", path)
        return None
    header = SourceManifest(ref.source, plan.owner, heads={"layer/source": record.address.revision},
                            extra={MARKER: coordinate})
    header_bytes = plan._rendered(path, "tracker_head", legacy, header)
    record_bytes = plan._rendered(destination, "tracker_layer", legacy, record)
    if header_bytes is None or record_bytes is None:
        return None
    head = plan._decide(path, "tracker_head", legacy, header_bytes, header, etag(header_bytes), changed=lambda _: (WRITE, ""))
    if head.outcome not in (PRESENT, WRITE):
        return None
    layer = plan._decide(destination, "tracker_layer", legacy, record_bytes, record, etag(record_bytes))
    if layer.outcome not in (PRESENT, WRITE) or layer.etag != etag(record_bytes):
        if head.outcome == WRITE:
            plan.targets.pop(path)
            plan.digests.pop(path, None)
        return None
    current_etag = current.etag if current is not None else None
    if head.outcome == WRITE:
        plan.source_expected[path] = current_etag
    plan.tracker_heads[path] = (current_etag, destination, previous_paths)
    plan._put(layer)
    plan._put(head)
    plan.tracker_layers.append({**proof, "ref": str(record.address)})
    play_review["approval"] = str(record.address)
    return str(record.address)


def publish_tracker_layers(plan, mapper, admitted):
    settings = mapper.m.get("tracker_settings")
    if not settings:
        return
    worlds, campaigns, scenes = mapper.tracker_layer_inputs
    active_input = any(row["status"] != "absent" for scope in (worlds, campaigns, scenes) for row in scope.values())
    settings_rows = (settings["library"], *settings["campaigns"].values())
    for setting in settings_rows:
        if setting["status"] == "invalid" or setting["status"] == "unavailable":
            plan._unresolve(mapper.legacy(setting["path"]), f"tracker_setting_{setting['status']}", "tracker")
    previously_published = {(row["level"], row.get("lifetime", row["target"])) for row in plan.receipts.mapping.get("tracker_layers", ())
                            if row["ref"] is not None}
    prior_campaigns = {row["target"] for row in plan.receipts.mapping.get("tracker_layers", ()) if row["level"] == "campaign"}
    absent = not active_input and all(row["status"] in ("absent", "key_absent") for row in settings_rows)
    admitted_originals = {row["ref"] for row in plan.instruction_mapping}
    captured = {str(source.pin): raw for source, raw, _ in plan.desired.instruction_files if source.family == TRACKER_FIELD_LAYER}
    full_worlds = mapper.m.get("reviewed_full_worlds", mapper.sel.worlds)
    whole = (plan.reviewed_scope or {}).get("whole_library", mapper.m.get("reviewed_whole_library", False))
    campaign_rows = {row["id"]: row for row in mapper.m["campaigns"]}

    def stage(level, target, source, properties=None, *, scene=None, original_scope=None):
        original = source.get("original")
        raw = captured.get(original)
        if raw is not None and original in admitted_originals:
            holder = original_scope or {"level": level, "target": scene["chat"] if scene else target}
            plan.tracker_originals.append({"archive": plan.archive_id, **holder,
                                           "path": source["path"], "ref": original})
        elif original is not None:
            source = {**source, "original": None}
        evidence_only = absent and level != "world-dependency" and (level, target) not in previously_published
        return _staged_layer(plan, level, target, source, raw, properties=properties, scene=scene, recorded_absence=evidence_only)

    with plan.store.read_pass():
        library = stage("library", plan.archive_id, settings["library"]) if whole else None
        live_worlds = {}
        for wid in sorted(full_worlds):
            target = mapper.sel.worlds[wid]
            if plan._source_usable(target):
                live_worlds[wid] = stage("world", target, worlds[wid])
        for campaign, _ in admitted.values():
            scope = str(ScopeRef(campaign.campaign_id))
            row = campaign_rows[campaign.v1_id]
            wid = row.get("world")
            if wid in live_worlds:
                parent = {"mode": "live", "target": campaign.world}
            elif wid in worlds and row["world_status"] == "resolved":
                inherited = stage("world-dependency", scope, worlds[wid], {"world": campaign.world})
                parent = {"mode": "pinned", "ref": inherited, "target": campaign.world}
            else:
                parent = {"mode": "unavailable" if wid else "builtins"}
            default = {"mode": "live"} if library else {"mode": "pinned", "setting": settings["library"]}
            if scope in prior_campaigns:
                try:
                    _, _, _, previous, _ = _source_layer(plan.store, plan.owner, plan.archive_id, "campaign", scope, {})
                except MISSING:
                    plan._unresolve(campaign.legacy_id, "tracker_campaign_policy_unavailable")
                    _begin_play_review(plan, address(plan.archive_id, "campaign", scope))
                    continue
                default = thaw(previous["default"])
                if previous["parent"].get("target") == campaign.world and previous["parent"]["mode"] in ("live", "pinned"):
                    parent = thaw(previous["parent"])
            stage("campaign", scope, campaigns[campaign.v1_id],
                  {"parent": parent, "default": default, "reviewed_default": settings["library"],
                   "setting": settings["campaigns"][campaign.v1_id]})
            associated = set()
            for scene in campaign.scenes:
                source = scenes.get(scene.legacy_id)
                opened = plan.scene_mapping.get(scene.ref, {})
                if source is not None and not source.get("ambiguous") and opened.get("original") is not None:
                    lifetime = f"{scope}/tracker/{source['identity']}"
                    stage("scene", lifetime, source, {"parent": scope},
                          scene={"chat": str(scene.ref), "original": opened["original"]})
                    associated.add(scene.legacy_id)
            for legacy, source in scenes.items():
                if source["campaign"] != scope or legacy in associated or source["status"] != "present":
                    continue
                lifetime = f"{scope}/tracker/{source['identity']}"
                stage("unassigned-scene", lifetime, source, {"parent": scope},
                      original_scope={"level": "campaign", "target": scope})
                plan._unresolve(legacy, "tracker_scene_assignment_pending", source["path"])
