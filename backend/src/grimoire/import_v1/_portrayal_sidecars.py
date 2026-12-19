"""Route exact released actor-sidecar paths under the reviewer's selected roots."""
from collections.abc import Mapping
from dataclasses import replace

from grimoire.core.identity import LegacyId, ScopeRef, SourceRef
from grimoire.migrate_v1._text import safe_id
from grimoire.store import StoreError, StoredDefinition
from grimoire.store.layout import manifest_parts
from grimoire.textapi.errors import ApiRefused

from ._map import MARKER, Definition, ImportRefused, _sha
from .portrayal_sidecars import (
    FIELD_FILES,
    SCHEMA,
    Coordinate,
    FieldEvidence,
    Setting,
    _state,
    capture,
)


def map_sidecars(mapper):
    campaigns = {c.v1_id: c for c in mapper.out.campaigns}
    campaign_rows = {c["id"]: c for c in mapper.m["campaigns"]}
    names = {a["path"]: a.get("name") for a in mapper.m["actors"]}
    directories = {LegacyId.parse(d.legacy_id).path.rpartition("/")[0]
                   for d in mapper.out.definitions.values() if "definition" in d.envelope_parts}
    appearances = {(c.v1_id, a.extras["v1"]["ref"]) for c in campaigns.values() for a in c.actors}
    folded_paths = {path.casefold() for path in mapper.entries}
    for path, entry in mapper.entries.items():
        parts = path.split("/")
        if entry["family"] == "campaign_group_state":
            mapper.guarded(_map_group_state, mapper, parts, entry, campaigns, campaign_rows, folded_paths)
            continue
        if parts[-1] == FIELD_FILES["state"]:
            _map_state(mapper, parts, entry, campaigns, campaign_rows, names, appearances)
            continue
        if len(parts) not in (3, 5) or entry["kind"] != "file" or parts[-3] != "characters":
            continue
        field = next((k for k, name in FIELD_FILES.items() if name == parts[-1]), None)
        if not field or not safe_id(parts[-2]):
            continue
        campaign = None
        if len(parts) == 3 and mapper.sel.standalone:
            source = f"roster:{mapper.archive}:characters"
        elif len(parts) == 5 and parts[0] == "worlds" and parts[1] in mapper.m.get("reviewed_full_worlds", mapper.sel.worlds):
            source = mapper.sel.worlds[parts[1]]
        elif len(parts) == 5 and parts[0] == "campaigns" and parts[1] in campaigns:
            campaign = campaigns[parts[1]]
            source = mapper.cast_source(campaign.campaign_id)
        else:
            continue
        if field in ("voice_drift", "dossier") and not campaign:
            continue
        folder = path.rpartition("/")[0]
        active = folder in directories or bool(campaign and (campaign.v1_id, "/".join(parts[2:4])) in appearances)
        if field == "dossier":
            active = (campaign.v1_id, "/".join(parts[2:4])) in appearances
        coord = Coordinate(mapper.archive, source, folder, field)
        row = campaign_rows[campaign.v1_id] if campaign else {}
        record = "/".join(parts[-3:-1])
        parent = None
        if campaign and campaign.world and record not in row["detached"]:
            parent = Coordinate(mapper.archive, campaign.world, f"worlds/{row['world']}/{record}", "voice_anchor")
        pending = bool(parent and row["world"] not in mapper.m.get("reviewed_full_worlds", mapper.sel.worlds))
        attachment = ("unverified campaign" if campaign and row["semantics"] != "resolved" else
                      "deleted actor" if record in row.get("deleted", ()) else "" if active else "unattached actor")
        mapper.guarded(_capture, mapper, coord, entry, attachment, campaign, names.get(folder), parent, pending)


def _map_state(mapper, parts, entry, campaigns, campaign_rows, names, appearances):
    """A campaign actor's play state sits beside a character's versions and under ``play/`` for a PC."""
    if entry["kind"] != "file" or parts[0] != "campaigns" or parts[1] not in campaigns:
        return
    if len(parts) == 5 and parts[2] == "characters":
        actor_dir = "/".join(parts[:4])
    elif len(parts) == 6 and parts[2] == "pcs" and parts[4] == "play":
        actor_dir = "/".join(parts[:4])
    else:
        return
    if not safe_id(parts[3]):
        return
    campaign, row = campaigns[parts[1]], campaign_rows[parts[1]]
    record = "/".join(parts[2:4])
    attachment = ("unverified campaign" if row["semantics"] != "resolved" else
                  "deleted actor" if record in row.get("deleted", ()) else
                  "" if (campaign.v1_id, record) in appearances else "unattached actor")
    coord = Coordinate(mapper.archive, mapper.cast_source(campaign.campaign_id), "/".join(parts[:-1]), "state")
    mapper.guarded(_capture, mapper, coord, entry, attachment, campaign, names.get(actor_dir), None, False)


def _map_group_state(mapper, parts, entry, campaigns, campaign_rows, folded_paths):
    from .group_state import PENDING_OPERATIONS

    campaign = campaigns.get(parts[1])
    if campaign is None or entry["kind"] != "file":
        return
    gid = parts[3]
    row = campaign_rows[campaign.v1_id]
    logical = f"groups/{gid}"
    local = f"{row['path']}/{logical}.md"
    parent = f"worlds/{row['world']}/{logical}.md" if row["world"] else None
    origin = None
    attachment = "unattached group"
    if row["semantics"] != "resolved":
        attachment = "unverified campaign"
    elif parts[2] != "groups" or parts[4] != "state.md" or (local not in mapper.entries and local.casefold() in folded_paths):
        attachment = "group_state_case_unverified"
    elif local in mapper.entries:
        origin = local
    elif logical in row["deleted"] or logical in row["detached"]:
        attachment = "missing effective group"
    elif parent in mapper.entries:
        origin = parent
    elif parent and parent.casefold() in folded_paths:
        attachment = "group_state_case_unverified"
    coord = Coordinate(mapper.archive, mapper.cast_source(campaign.campaign_id), "/".join(parts[:-1]),
                       "group_state", parts[-1] if parts[-1] != "state.md" else None)
    group = {"campaign": campaign.campaign_id, "origin": mapper.legacy(origin) if origin else None}
    legacy = mapper.legacy(coord.path)
    if not mapper.skipped(legacy):
        mapper.out.not_imported.append({"legacy_id": legacy, "family": "campaign_group_state",
                                       "reason": "group_state_consumers_pending", "gates": list(PENDING_OPERATIONS)})
    _capture(mapper, coord, entry, "" if origin else attachment, campaign, None, None, False, group)


def _capture(mapper, coord, entry, attachment, campaign, name, parent, pending, group=None):
    legacy = mapper.legacy(coord.path)
    if mapper.skipped(legacy):
        return
    try:
        raw = mapper.read(coord.path)
    except (KeyError, ValueError):
        mapper.unresolved(legacy, "sidecar_unreadable")
        return
    if _sha(raw) != entry["sha256"]:
        mapper.unresolved(legacy, "sidecar_digest_mismatch")
        return
    if coord.field in {"tagline", "voice_anchor"} and not mapper.allow_original(coord.path, raw):
        return
    if coord.source in mapper.out.sources:
        raise ImportRefused("Two source identities claim the same portrayal field.", "duplicate_target")
    info = {"title": "Portrayal guidance", "legacy_id": legacy, "links": [], "portrayal": coord.fields}
    if campaign:
        info["campaign_id"] = campaign.campaign_id
    mapper.out.sources[coord.source] = info
    setting = Setting.read(coord.field, raw, None)
    status = "malformed" if setting.malformed else "unattached" if attachment else "available"
    if status != "available":
        mapper.unresolved(legacy, "sidecar_" + status)
    for row in capture(coord, raw, mapper.owner):
        item = {"name": None, "schema": row.extra["schema"], "payload": row.payload}
        if row.address.kind == "guidance":
            item.update(sidecar_status=status, coordinate=coord, original_setting=setting, original_bytes=raw,
                        attachment=attachment, parent_anchor=parent, parent_pending=pending)
            item["family_name"] = name
            if group is not None:
                item["group"] = group
        mapper.out.definitions[row.address] = Definition(row.address, legacy, item)


def _projected_manifest(plan, source):
    from ._plan import WRITE

    target = plan.targets.get("/".join(manifest_parts(source)))
    if target is not None and target.outcome == WRITE:
        return target.envelope
    found = plan.store.check_source(source)
    return None if isinstance(found, str) else found.manifest


def _projected_definition(plan, ref):
    from ._plan import WRITE, _path_of

    target = plan.targets.get(_path_of(ref))
    if target is not None and target.outcome == WRITE:
        return target.envelope
    found = plan.store.check_definition(ref)
    return found.envelope if isinstance(found, StoredDefinition) else None


def _group_binding(plan, campaign, source_file, candidates, overlay):
    identities = {pin.unpinned() for pin in candidates}
    if len(identities) != 1 or not overlay.get("admitted"):
        return {}
    from ._authored_overlay import SCHEMA as OVERLAY_SCHEMA
    from ._authored_records import record_origin

    policy = _projected_definition(plan, SourceRef.parse(overlay["ref"]))
    if (policy is None or policy.owner != plan.owner or policy.extra.get("schema") != OVERLAY_SCHEMA
            or not isinstance(policy.payload, Mapping)):
        return {}
    ref = next(iter(identities))
    origin = LegacyId.parse(source_file)
    folder = LegacyId.parse(policy.payload["owner"]).path.removesuffix("/campaign.md")
    coordinate = origin.path.rsplit("/groups/", 1)[-1].removesuffix(".md")
    logical = f"groups/{coordinate}"
    if logical in policy.payload["local"]:
        expected_path, expected_source = f"{folder}/{logical}.md", f"cast:{origin.archive_id}:{campaign}"
        source_origin = LegacyId(origin.archive_id, folder)
    elif policy.payload["verified"] and policy.payload["parent"] and all(
        logical not in policy.payload[key] for key in ("deleted", "detached")
    ):
        from .authored_scope import _sample_rows

        scope = str(ScopeRef(campaign))
        samples = _projected_manifest(plan, f"samples:{origin.archive_id}:{campaign}")
        if (samples is not None and samples.owner == plan.owner and samples.extra.get("sample_scope") == scope
                and any(row["family"] == "groups" and row["id"] == coordinate
                        for row in _sample_rows(plan.store, samples, scope, inherited=False))):
            return {}
        expected_path = f"worlds/{policy.payload['v1_parent']}/{logical}.md"
        expected_source = policy.payload["parent"]
        source_origin = LegacyId(origin.archive_id, f"worlds/{policy.payload['v1_parent']}/world.md")
    else:
        return {}
    if (origin.path, ref.source) != (expected_path, expected_source):
        return {}
    manifest = _projected_manifest(plan, ref.source)
    if (manifest is None or manifest.owner != plan.owner or manifest.extra.get(MARKER) != {
        "archive_id": origin.archive_id, "legacy_id": str(source_origin)
    }):
        return {}
    key = f"{ref.kind}/{ref.entity_id}"
    head = manifest.heads.get(key)
    if head:
        definition = _projected_definition(plan, ref.at(head))
    elif key in plan.source_components.get(ref.source, {}).get("heads", {}):
        return {}  # A canonical explicit head was removed by its owner.
    else:
        definition = _implicit_group_head(plan, ref, candidates)
    if definition is None or definition.owner != plan.owner:
        return {}
    if record_origin(definition.payload, source_file, ref.kind) is None:
        return {}
    return {"group": str(ref), "group_legacy_id": source_file}


def _implicit_group_head(plan, ref, candidates):
    """The direct importer may leave the sole revision of a world definition implicit."""
    from ._plan import WRITE, _path_of

    found = plan.store.check_definition(ref)
    pending = [plan.targets[_path_of(pin)].envelope for pin in candidates
               if _path_of(pin) in plan.targets and plan.targets[_path_of(pin)].outcome == WRITE]
    if isinstance(found, StoredDefinition):
        return found.envelope if not pending else None
    if found in ("missing_source", "missing_entity") and len(pending) == 1:
        return pending[0]
    return None


def _group_field_ready(plan, coord, evidence):
    field = _projected_manifest(plan, coord.source)
    if (field is None or field.owner != plan.owner or field.extra.get("portrayal") != coord.fields
            or field.extra.get(MARKER) != {"archive_id": coord.archive, "legacy_id": coord.legacy}
            or "guidance/current" not in field.heads):
        return False
    current = plan.store.check_source(coord.source)
    if not isinstance(current, str):
        try:
            return _state(plan.store, coord, plan.owner, evidence)[2] is not None
        except (ApiRefused, KeyError, ValueError, TypeError, OSError, StoreError):
            return False
    if current != "missing_source":
        return False
    planned = _projected_definition(plan, coord.ref.at(field.heads["guidance/current"]))
    if planned is None or planned.owner != plan.owner or planned.extra.get("schema") != SCHEMA:
        return False
    return all(_projected_definition(plan, SourceRef.parse(chunk)) is not None
               for chunk in planned.payload["original"]["chunks"])


def review_files(plan, mapping):
    """Classify the selected files against the anchors in this review and any earlier reviewed native state."""
    from ._plan import _path_of

    files = [(ref, d) for ref, d in plan.desired.definitions.items()
             if "sidecar_status" in d.envelope_parts and plan._usable(_path_of(ref))]
    selected = {d.envelope_parts["coordinate"]: d.envelope_parts["original_setting"] for _, d in files}
    evidence = FieldEvidence(plan.store)
    states = {}

    def current(coord):
        if coord not in states:
            original = selected.get(coord)
            source, data, _, stored = _state(plan.store, coord, plan.owner, evidence)
            edited = bool(data and data["setting"] is not None)
            states[coord] = (stored if source and (edited or original is None) else original, edited)
        return states[coord]

    def applicability(item):
        coord, setting = item["coordinate"], item["original_setting"]
        if setting.malformed:
            return "retained", "malformed text"
        if item["attachment"]:
            return "retained", item["attachment"]
        if current(coord)[1]:
            return "retained", "native edit kept"
        if coord.field == "state":
            from .play_state import read_original
            if coord.folder.split("/")[2] == "pcs":
                return "inactive", "player character"
            return ("inactive", "blank") if read_original(item["original_bytes"]).blank else ("active", "authored text")
        if setting.disabled and not setting.text:
            return "disabled", "campaign opt-out" if coord.folder.startswith("campaigns/") else "anchor disabled"
        if not setting.text:
            return "inactive", "blank"
        if coord.field != "voice_drift":
            return "active", "authored text"
        anchor, _ = current(replace(coord, field="voice_anchor"))
        if not (anchor and (anchor.text or anchor.disabled or anchor.malformed)) and item["parent_anchor"]:
            parent = item["parent_anchor"]
            anchor, _ = current(parent)
            worlds = plan.receipts.report.get("scope_history", {}).get("worlds", {})
            world_review = worlds.get(parent.folder.split("/")[1], {}).get("status")
            if anchor is None and item["parent_pending"] and world_review not in ("reviewed_complete", "reviewed_with_omissions"):
                return "pending", "parent anchor needs review"
        if anchor and (anchor.malformed or (anchor.disabled and not anchor.text)):
            return "inactive", "anchor disabled" if anchor.disabled else "malformed anchor"
        if not anchor or not anchor.text:
            return "inactive", "no active anchor"
        if not setting.matches_anchor(anchor.text, anchor.nonce):
            return "stale", "anchor fingerprint changed"
        return "active", "matching anchor" if setting.fingerprint else "legacy note without fingerprint"

    rows = []
    records = {}
    if any(item.envelope_parts.get("group") for _, item in files):
        for group in (*plan.receipts.mapping.get("records", ()), *mapping["records"]):
            pin = SourceRef.parse(group["ref"])
            if pin.kind == "organization":
                records.setdefault(group["legacy_id"], set()).add(pin)
    campaigns = {row["campaign_id"] for row in mapping["campaigns"]}
    for ref, definition in files:
        item = definition.envelope_parts
        if item["coordinate"].field == "group_state":
            status, reason = item["sidecar_status"], item["attachment"] or "malformed text"
            campaign, origin = item["group"]["campaign"], item["group"]["origin"]
            overlay = f"overlay:{item['coordinate'].archive}:{campaign}"
            candidates = records.get(origin, ())
            overlay_review = plan.source_components.get(overlay, {}).get("overlay_review", {})
            binding = {}
            if status == "available":
                if campaign in campaigns and _group_field_ready(plan, item["coordinate"], evidence):
                    binding = _group_binding(plan, campaign, origin, candidates, overlay_review)
                if binding:
                    reason = "director editor"
                else:
                    status, reason = "unattached", "group needs verified source"
                    plan._unresolve(definition.legacy_id, "group_state_binding_pending")
            rows.append({"legacy_id": definition.legacy_id, "ref": str(ref), "status": status, "family_name": None,
                         "applicability": "inactive" if binding else "retained", "reason": reason,
                         "campaign": campaign, **binding})
            continue
        try:
            active, reason = applicability(item)
        except (ApiRefused, ValueError, KeyError, TypeError):
            active, reason = "pending", "native guidance unavailable"
        rows.append({"legacy_id": definition.legacy_id, "ref": str(ref), "status": item["sidecar_status"],
                     "family_name": item["family_name"], "applicability": active, "reason": reason})
    return rows
