"""Interpret the local files behind V1 cover and gallery slots in a reviewed inventory."""

from __future__ import annotations

from collections import defaultdict

from grimoire.core.identity import OwnerRef
from grimoire.images import Placement
from grimoire.migrate_v1 import _images, _layout, _text

from ._map import MISSING_NOTES, Placing, _focus, _sha


def _owner_key(owner):
    return tuple(owner[key] for key in ("scope", "scope_id", "base", "record", "version"))


def addressable(base, name):
    if not _text.valid_image_name(name) or name.casefold() == "promote-tmp":
        return False
    if base == "cover":
        return name == "cover"
    if base == "library":
        return (name.casefold() not in {"undescribed", "instantiate"}
                and not any(c in "()<>#?%\"'`\\ \t\r\n\v\f" for c in name))
    return True


def gallery_slot(name):
    # The original name can contain Unicode, exceed the native filename limit, or itself be "cover".
    return "v1-gallery." + _sha(name)[:32]


def with_loose_files(mapper, images, objects):
    """Prefer a resolved reference; use a single supported loose sibling for an otherwise missing slot.

    Old inventories already contain the loose path, digest and ambiguity decision. Derive its owner
    with the scanner's layout rules rather than requiring a new inventory or reading the real directory.
    """
    placements = list(images["placements"])
    indices = {(_owner_key(p["owner"]), p["name"]): i for i, p in enumerate(placements) if p["area"] == "record"}
    loose = defaultdict(list)
    for row in images.get("legacy_images", ()):
        coords = _layout.classify(tuple(row["path"].split("/")), False).coords
        if coords.get("base") not in {"cover", "library", "characters", "pcs"}:
            mapper.guarded(lambda r: mapper.out.not_imported.append(
                {"legacy_id": mapper.legacy(r["path"]), "family": "legacy_image"}), row)
            continue
        owner = {k: coords[k] for k in ("scope", "scope_id", "base", "record", "version")}
        loose[(_owner_key(owner), row["name"])].append((owner, row))
    for key, candidates in loose.items():
        owner, loose_file = candidates[0]
        name = loose_file["name"]
        at = indices.get(key)
        prior = placements[at] if at is not None else None
        if prior and prior["status"] == "resolved":
            continue
        if owner["scope"] == "world" and owner["scope_id"] not in mapper.sel.worlds:
            continue
        if owner["scope"] == "campaign" and owner["scope_id"] not in mapper.sel.campaigns:
            continue
        if not addressable(owner["base"], name):
            mapper.guarded(lambda p: mapper.unresolved(mapper.legacy(p), "not_addressable"), loose_file["path"])
            continue
        row = dict(prior) if prior else {
            "owner": owner, "path": loose_file["path"], "area": "record", "name": name, "focus": None,
            "legacy_id": None, "image": None,
            "slot": _images._slot({**owner, "area": "record", "name": name}),
        }
        if prior is None:
            # A refused LegacyId stays None and is reported through the normal placement reader.
            mapper.guarded(lambda: row.update(legacy_id=mapper.legacy(loose_file["path"])))
        if prior and prior.get("image"):
            # Declining the named object or its blob also declines its fallback.
            row["fallback_for"] = prior["image"]
        row["loose_files"] = tuple(file["path"] for _, file in candidates)
        if len(candidates) != 1 or loose_file.get("ambiguous"):
            row["status"] = "legacy_image_ambiguous"
        else:
            key_id = "loose:" + loose_file["path"]
            objects[key_id] = {"id": key_id, "path": loose_file["path"], "loose_sha256": loose_file["sha256"]}
            row.update(image=key_id, status="resolved")
            if row["slot"] == "avatar" and (prior is None or prior["status"] == "invalid"):
                # A readable avatar ref owns its crop, even when it specifies center or needs loose bytes.
                row["legacy_focus_directory"] = loose_file["path"].rsplit("/", 1)[0]
        if at is None:
            placements.append(row)
        else:
            placements[at] = row
    return placements


def actor_layers(mapper, placements, layers):
    """Add loose overlay rows and mark local paths already handled by a layer or a tombstone."""
    local = {}
    worlds = defaultdict(list)
    for p in placements:
        if p["area"] != "record" or p["owner"]["base"] not in ("characters", "pcs"):
            continue
        scope, scope_id, *actor = _owner_key(p["owner"])
        if scope == "world":
            worlds[scope_id].append(p)
        else:
            local[scope_id, *actor, p["name"]] = p
    by_key = {(layer["campaign"], layer["world_placement"]): layer for layer in layers}
    layered_paths = {layer["campaign_placement"] for layer in layers if "campaign_placement" in layer}
    mapped_actors = {c.v1_id: {a.definition for a in c.actors} for c in mapper.out.campaigns}
    for campaign in mapper.m["campaigns"]:
        if campaign["id"] not in mapped_actors or campaign.get("layout") != "overlay":
            continue
        cid = campaign["id"]
        hidden = set(campaign["deleted"])
        detached = set(campaign["detached"])
        for world in worlds[campaign["world"]]:
            o = world["owner"]
            name = world["name"]
            mine = local.get((cid, o["base"], o["record"], o["version"], name))
            old = by_key.get((cid, world["path"]))
            record = f"{o['base']}/{o['record']}"
            hidden_here = record in hidden or record in detached or f"assets/{record}/{o['version']}/{name}" in hidden
            local_changed = mine is not None and bool(mine.get("loose_files"))
            if (not hidden_here and name == "avatar" and (mine is None or mine["status"] == "invalid")
                    and mapper.portrayals.get((o["scope_id"], o["base"], o["record"], o["version"])) in mapped_actors[cid]):
                focus = mapper.legacy_avatar_focus(f"campaigns/{cid}/{record}/assets/{o['version']}")
                if focus is not None:
                    if mine is not None:
                        layered_paths.add(mine["path"])
                    # No local picture is required to re-crop this campaign's inherited avatar.
                    mine = {**focus, "owner": {**o, "scope": "campaign", "scope_id": cid}, "name": name,
                            "area": "record", "slot": "avatar", "status": "focus_only", "image": None}
                    if mine["focus"] is None:  # an explicit center must override the world's crop
                        mine["focus"] = 50
                    placements.append(mine)
                    local_changed = True
            if old and (hidden_here or not local_changed):
                if hidden_here and mine:
                    # The world slot authorizes the hide. A suppressed file gives it no new provenance.
                    layered_paths.add(mine["path"])
                continue
            state = "inherited"
            if hidden_here:
                state = "hidden"
            elif mine and mine["status"] != "invalid":
                state = "focus_override" if mine["status"] == "focus_only" else "overridden"
            layer = dict(campaign=cid, world_placement=world["path"], name=name, slot=world["slot"], state=state)
            if mine:
                layered_paths.add(mine["path"])
                if state in ("focus_override", "overridden"):
                    layer["campaign_placement"] = mine["path"]
            by_key[cid, world["path"]] = layer
    return by_key.values(), layered_paths


def scope_placement(mapper, row, campaigns, objects, blobs, library_slots):
    owner, name = row["owner"], row["name"]
    if owner["scope"] == "world":
        scope = mapper.sel.worlds.get(owner["scope_id"])
        if scope not in mapper.out.sources:
            return
    else:
        campaign = campaigns.get(owner["scope_id"])
        if not campaign:
            return
        scope = "campaign:" + campaign.campaign_id
    legacy = mapper.legacy_of(row)
    is_cover = owner["base"] == "cover"
    world_name = owner["scope_id"], name
    world_library = not is_cover and owner["scope"] == "world"
    if not addressable(owner["base"], name):
        mapper.unresolved(legacy, "not_addressable", name)
        return
    if mapper.declined_placement(row, objects, blobs):
        if world_library:
            library_slots[world_name] = None
        return
    slot = "cover" if is_cover else gallery_slot(name)
    missing = None
    image = None
    if row["status"] == "resolved":
        image, missing = mapper.picture(scope, row["image"], objects, blobs, legacy)
        if image is None and missing is None:
            if world_library:
                library_slots[world_name] = None
            return
    else:
        missing = row["status"]
        mapper.unresolved(legacy, missing, name)
    provenance = {"legacy_id": legacy, "v1_name": name}
    if missing:
        provenance["note"] = MISSING_NOTES.get(missing, "The V1 picture is unavailable: " + missing)
        placement = Placement("unresolved", "gallery", provenance=provenance)
    else:
        placement = Placement("set", "gallery", image, focus=_focus(row.get("focus")), provenance=provenance)
    subject = OwnerRef(scope)
    needs = (subject, image) if image else (subject,)
    placing = Placing(subject, slot, placement, legacy, needs)
    mapper.out.placings.append(placing)
    if world_library:
        library_slots[world_name] = placing
