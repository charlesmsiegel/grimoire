"""Route exact released actor-sidecar paths under the reviewer's selected roots."""
from dataclasses import replace

from grimoire.core.identity import LegacyId
from grimoire.migrate_v1._text import safe_id
from grimoire.textapi.errors import ApiRefused

from ._map import Definition, ImportRefused, _sha
from .portrayal_sidecars import Coordinate, FieldEvidence, FIELD_FILES, Setting, _state, capture


def map_sidecars(mapper):
    campaigns = {c.v1_id: c for c in mapper.out.campaigns}
    campaign_rows = {c["id"]: c for c in mapper.m["campaigns"]}
    names = {a["path"]: a.get("name") for a in mapper.m["actors"]}
    directories = {LegacyId.parse(d.legacy_id).path.rpartition("/")[0]
                   for d in mapper.out.definitions.values() if "definition" in d.envelope_parts}
    appearances = {(c.v1_id, a.extras["v1"]["ref"]) for c in campaigns.values() for a in c.actors}
    for path, entry in mapper.entries.items():
        parts = path.split("/")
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


def _capture(mapper, coord, entry, attachment, campaign, name, parent, pending):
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
        mapper.out.definitions[row.address] = Definition(row.address, legacy, item)


def review_files(plan):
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
    for ref, definition in files:
        item = definition.envelope_parts
        try:
            active, reason = applicability(item)
        except (ApiRefused, ValueError, KeyError, TypeError):
            active, reason = "pending", "native guidance unavailable"
        rows.append({"legacy_id": definition.legacy_id, "ref": str(ref), "status": item["sidecar_status"],
                     "family_name": item["family_name"], "applicability": active, "reason": reason})
    return rows
