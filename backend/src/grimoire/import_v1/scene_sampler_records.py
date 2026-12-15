"""Portable authored sampler editions and exact originals from the released reader."""

from __future__ import annotations

import json
from hashlib import sha256
from math import isfinite

from grimoire.core.identity import LegacyId, ScopeRef, SourceRef
from grimoire.migrate_v1._sampling import ATTEMPT_PRESETS, FAMILY, paths
from grimoire.scene_material import SourceFile
from grimoire.store import StoreError
from grimoire.store.jsonfmt import etag, render
from grimoire.store.layout import address_parts

from .chronicle_records import _LegacyObject, _has_repeated_fields, custody, revision


LIBRARY = "library:scene-sampling"
SCHEMA = "grimoire.v1-sampler-preset/1"
SELECTION_SCHEMA = "grimoire.v1-scene-sampler-selection/1"
# The tagged llm_sampling validator's portable sanity limits, independent of provider capability.
_BOUNDS = {"temperature": (0, 5), "top_p": (0, 1), "top_k": (0, 1000), "min_p": (0, 1),
           "repetition_penalty": (0, 3), "frequency_penalty": (-2, 2), "presence_penalty": (-2, 2),
           "max_tokens": (1, 200000)}
CONTROLS = {*_BOUNDS, "stop", "reasoning_effort"}
_PRESET_MEMBERS = {"name", "notes", "source", "params"}


def _valid_control(key, value):
    if key == "stop":
        return isinstance(value, list) and len(value) <= 16 and all(isinstance(item, str) and 0 < len(item) <= 200 for item in value)
    if key == "reasoning_effort":
        return isinstance(value, str) and value in ("off", "low", "medium", "high", "max")
    low, high = _BOUNDS[key]
    return (type(value) in (int, float) and low <= value <= high and isfinite(value)
            and (key not in ("top_k", "max_tokens") or value == int(value)))


def _listed_names(keys):
    return sorted(key for key in keys if key.isprintable() and len(key) <= 240)[:128]


def parse_preset(identity, raw):
    diagnostics = {"unknown_controls": [], "unknown_members": [], "invalid_controls": [], "unrepresentable_controls": []}
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_LegacyObject)
    except (ValueError, RecursionError):
        value = None
    if not isinstance(value, _LegacyObject):
        return None, "source_unreadable", diagnostics
    params = value.get("params")
    recognized = {key: val for key, val in params.items() if key in CONTROLS} if isinstance(params, dict) else {}
    unknown_keys = params.keys() - CONTROLS if isinstance(params, dict) else ()
    unknown_members = value.keys() - _PRESET_MEMBERS
    diagnostics["unknown_controls"] = _listed_names(unknown_keys)
    diagnostics["unknown_members"] = _listed_names(unknown_members)
    diagnostics["invalid_controls"] = sorted(key for key, val in recognized.items() if not _valid_control(key, val))
    unrepresentable = diagnostics["unrepresentable_controls"]
    if len(diagnostics["unknown_controls"]) != len(unknown_keys):
        unrepresentable.append("unknown_control_names")
    if len(diagnostics["unknown_members"]) != len(unknown_members):
        unrepresentable.append("unknown_member_names")
    for key, val in tuple(recognized.items()):
        try:
            if len(render({"value": val})) > 48 * 1024:
                raise ValueError("The typed control is too large.")
        except (StoreError, ValueError):
            unrepresentable.append(key)
            del recognized[key]
    projected = {"id": identity, "params": recognized}
    for field, fallback in (("name", identity), ("notes", ""), ("source", "")):
        text = value.get(field)
        if not isinstance(text, str) or field == "name" and not text.strip():
            projected[field] = fallback
            continue
        try:
            if len(text.encode("utf-8")) > 32 * 1024:
                raise ValueError("The field is too large.")
        except ValueError:
            unrepresentable.append(field)
            projected[field] = fallback
        else:
            projected[field] = text
    disposition = "available" if recognized else "known_empty"
    if _has_repeated_fields(value):
        disposition = "source_ambiguous"
    try:
        if len(render(projected)) > 256 * 1024:
            return None, "source_unrepresentable", diagnostics
    except (StoreError, ValueError):
        return None, "source_unrepresentable", diagnostics
    return projected, disposition, diagnostics


def _temperature_valid(value):
    return _valid_control("temperature", value)


def preset_record(file, data, owner):
    identity = file.path.rsplit("/", 1)[-1][:-5]
    preset, status, diagnostics = parse_preset(identity, data)
    key = sha256(render({"scope": file.scope, "path": file.path, "sha256": file.sha256})).hexdigest()[:32]
    temperature = preset["params"].get("temperature") if preset is not None else None
    state = "absent" if preset is None or "temperature" not in preset["params"] else (
        "verification_pending" if _temperature_valid(temperature) else "invalid_temperature")
    if "temperature" in diagnostics["unrepresentable_controls"]:
        state = "invalid_temperature"
    return revision(SourceRef(file.pin.source, "sampler-preset", f"s-{key}"), SCHEMA, owner,
                    {"id": identity, "scope": file.scope, "archive": file.archive, "source": preset, "disposition": status,
                     "original": custody(file), **diagnostics,
                     "temperature_status": state})


def capture(mapper, manifest):
    inventory = manifest.get("scene_sampling", {})
    scenario = inventory.get("campaigns", {})
    global_settings = inventory.get("global", {})
    whole = manifest.get("artwork_whole_library")
    catalog = inventory.get("catalog", {})
    destinations = {}
    looked_up = inventory.get("lookups", {})
    for campaign in mapper.out.campaigns:
        roots = (*paths(global_settings), *paths(scenario.get(campaign.v1_id, {})))
        for legacy in roots:
            found = looked_up.get(legacy, {})
            if found.get("status") == "present":
                destinations.setdefault(found["path"], set()).add(str(ScopeRef(campaign.campaign_id)))
    for path, row in mapper.entries.items():
        if row["family"] != FAMILY or row["kind"] != "file" or not row.get("sha256"):
            continue
        selected = destinations.get(path, ())
        scopes = (LIBRARY,) if whole and (catalog.get(path) == "catalog" or selected) else sorted(selected)
        if not scopes or mapper.skipped(mapper.legacy(path)):
            continue
        raw = mapper.read(path)
        for scope in scopes:
            source = SourceFile(mapper.archive, scope, path, FAMILY, row["sha256"], row["size"])
            mapper.out.instruction_files.append((source, raw, "verified_original"))


def _settings_witness(mapper, path, coordinates):
    legacy = mapper.legacy(path)
    row = mapper.entries.get(path)
    if mapper.skipped(legacy):
        status = "unavailable"
    elif row is None:
        status = "absent" if path == "config.md" else "unavailable"
    elif row["kind"] != "file" or not row["sha256"] or not coordinates:
        status = "unavailable"
    else:
        status = "verified"
    return {"path": path, "status": status, "sha256": row["sha256"] if row is not None else None,
            "coordinates": coordinates if status == "verified" else {}}


def _lookups(plan, mapper, scope, settings):
    selected = {}
    for path in sorted({path for source in settings for path in paths(source["coordinates"])}):
        lookup = mapper.scene_sampling.get("lookups", {}).get(path, {})
        physical = lookup.get("path")
        witnessed = mapper.entries.get(physical)
        admitted = [item for item in plan.instruction_mapping if item["family"] == FAMILY
                    and item["scope"] in (scope, LIBRARY) and item["path"] == physical
                    and witnessed is not None and item["sha256"] == witnessed["sha256"]]
        if mapper.skipped(mapper.legacy(path)) or physical is not None and mapper.skipped(mapper.legacy(physical)):
            result = {"status": "declined"}
        elif lookup.get("status") == "absent":
            result = {"status": "absent"}
        elif lookup.get("status") == "present" and len(admitted) == 1:
            result = {"status": "admitted", "edition": admitted[0]["native_sampler_preset"], "physical": physical}
        else:
            result = {"status": "unavailable"}
        selected[path.split("/")[-1][:-5]] = result | {"path": path}
    return selected


def publish_selections(plan, mapper, admitted):
    from ._plan import PRESENT, WRITE

    selections = mapper.scene_sampling
    previous = {row["scope"]: row for row in plan.receipts.mapping.get("scene_sampling", ())}
    for campaign, _ in admitted.values():
        scope = str(ScopeRef(campaign.campaign_id))
        global_input = _settings_witness(mapper, "config.md", selections.get("global", {}))
        campaign_input = _settings_witness(mapper, f"campaigns/{campaign.v1_id}/campaign.md",
                                           selections.get("campaigns", {}).get(campaign.v1_id, {}))
        settings = (global_input, campaign_input)
        if scope not in previous and not any(source["coordinates"].get(field, "") != ""
                                             for source in settings for field in ("scene", *ATTEMPT_PRESETS)):
            continue
        for source in settings:
            if source["coordinates"].get("scene", "") is None:
                plan._unresolve(str(LegacyId(plan.archive_id, source["path"])), "sampler_scene_selector_invalid")
        lookups = _lookups(plan, mapper, scope, settings)
        coordinate = {
            "archive": plan.archive_id, "scope": scope, "source_campaign": campaign.v1_id,
            "global": global_input, "campaign": campaign_input, "lookups": lookups,
        }
        key = sha256(render(coordinate)).hexdigest()[:32]
        ref = SourceRef(f"import:{plan.archive_id}", "sampler-selection", f"c-{key}")
        record = revision(ref, SELECTION_SCHEMA, plan.owner, coordinate)
        path = "/".join(address_parts(record.address))
        legacy = str(LegacyId(plan.archive_id, campaign_input["path"]))
        prior = previous.get(scope, {})
        historic = list(prior.get("editions", [prior["ref"]] if prior else []))
        pin = str(record.address)
        if pin in historic and pin != prior.get("ref"):
            plan._unresolve(legacy, "sampler_earlier_selection_pending")
            continue
        data = plan._rendered(path, "sampler_selection", legacy, record)
        if data is None:
            continue
        target = plan._decide(path, "sampler_selection", legacy, data, record, etag(data))
        if target.outcome == WRITE or target.outcome == PRESENT and plan.receipts.written.get(path) == target.etag:
            plan._put(target)
            if pin not in historic:
                historic.append(pin)
            plan.sampler_selections.append({"scope": scope, "ref": pin, "editions": historic, "lookups": lookups,
                                            "status": "provider_review_pending"})
        else:
            plan._unresolve(legacy, "sampler_selection_unavailable")
