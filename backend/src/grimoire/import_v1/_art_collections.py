"""World-owned V1 image collections. An invalid collection grants no access to its members."""
from __future__ import annotations

import re
from collections.abc import Mapping

from grimoire.core.identity import OwnerRef
from grimoire.images import Placement
from grimoire.migrate_v1 import _text

from ._map import MISSING_NOTES, Placing


_MEMBER_NAME = re.compile(r"collection-image-[0-9a-f]{64}")
_MISSING_LIBRARY_MEMBER = "the V1 collection member is missing from this world's image library"


def collection_members(row: Mapping) -> list[str] | None:
    """Recheck the 0.2.1 grammar on a scanner row, including inventories from before this import.

    The scanner's valid flag proves the file parsed as exactly the format and members fields.
    It preserves every member in order, replacing a non-string with None. Its per-member resolution
    status does not establish the validity of the collection.
    """
    fmt, members = row.get("format"), row.get("members")
    if (row.get("valid") is not True or type(fmt) is not int or fmt not in (1, 2)
            or not _text.HEX32.fullmatch(row["id"]) or not isinstance(members, list)
            or not 1 <= len(members) <= 10000):
        return None
    rule = _MEMBER_NAME if fmt == 1 else _text.IMAGE_ID
    names = [entry.get("member") for entry in members]
    if any(not isinstance(name, str) or not rule.fullmatch(name) for name in names) or len(set(names)) != len(names):
        return None
    return names


def foreign_greeting_collections(images, owns):
    """Foreign manifests are evidence of which greeting keys exist, never selected pictures."""
    collections = {(r["world"], r["id"]): r for r in images["collections"]}
    valid = {}
    for reference in images["references"]:
        slot = reference.get("slot", {})
        path = reference["source"]
        if (slot.get("base") != "collection" or slot["scope"] != "world" or not owns(path)
                or not path.startswith("worlds/") or "/greetings/" not in path
                or path.split("/")[1] == slot["scope_id"]):
            continue
        row = collections.get((slot["scope_id"], slot["record"]))
        if row is None:
            continue
        if row["path"] not in valid:
            valid[row["path"]] = collection_members(row) is not None
        if not valid[row["path"]]:
            continue
        name = slot["name"]
        if name == "image":
            positions = range(len(row["members"]))
        else:
            match = re.fullmatch(r"members/(0|[1-9][0-9]{0,3})", name)
            if not match or int(match[1]) >= len(row["members"]):
                continue
            positions = (int(match[1]),)
        yield path, row, positions, name == "image"


def greeting_collection_keys(images, owns):
    result = {}
    for source, row, positions, cover in foreign_greeting_collections(images, owns):
        scope = f"/api/worlds/{row['world']}"
        collection = f"{scope}/image-collections/{row['id']}"
        answers = result.setdefault(source, {})
        for i in positions:
            member = row["members"][i]
            if member["status"] != "resolved":
                continue
            key = f"{collection}/members/{i}"
            if cover and row["format"] == 1:
                key = f"{scope}/images/{member['member']}"
            answers.setdefault(collection + "/image" if cover else key, {})[str(i)] = key
    return result


def missing_member_change(placing: Placing, previous, digest, path):
    """Recognize an older desired placement by all of its original fields, including its ordinal."""
    def missing(reason, **evidence):
        identity = {k: v for k, v in placing.placement.provenance.items() if k not in ("note", "v1_expected_blob")}
        provenance = {**identity, "note": MISSING_NOTES[reason], **evidence}
        return digest(Placement("unresolved", "gallery", provenance=provenance))

    if previous in (missing("dangling_object"),
                    missing("image_bytes_unavailable", v1_expected_blob=placing.collection_blob_sha256)):
        return "write", path
    if previous == missing("image_bytes_unavailable"):
        return ("collection_original_digest_unknown",
                f"{path}: the earlier import did not record the original blob digest; review this picture manually.")
    return "v1_changed", path


def map_collections(mapper, images, objects, blobs, library_slots):
    """Place the members in their world's scope. Only selected, mapped worlds can own collections."""
    for row in images.get("collections", ()):
        source = mapper.sel.worlds.get(row["world"])
        if source in mapper.out.sources:
            mapper.guarded(_map_collection, mapper, row, OwnerRef(source), objects, blobs, library_slots)


def _map_collection(mapper, row, owner, objects, blobs, library_slots):
    legacy = mapper.legacy(row["path"])
    if mapper.skipped(legacy):
        return
    members = collection_members(row)
    if members is None:
        mapper.unresolved(legacy, "invalid_collection")
        return
    for index, member in enumerate(members):
        provenance = {"legacy_id": legacy, "v1_collection": row["id"], "v1_member": member, "v1_index": index}
        needs = (owner,)
        collection_blob = None
        image = focus = crop = note = None
        if row["format"] == 1:
            key = (row["world"], member)
            if key not in library_slots:
                note = _MISSING_LIBRARY_MEMBER
                mapper.unresolved(legacy, "collection_member_missing", member)
            else:
                gallery = library_slots[key]
                if gallery is None:  # the reviewer declined this library placement or one of its inputs
                    continue
                needs += (gallery,)  # only use this slot if the planner can retain the same picture and crop
                base = gallery.placement
                image, focus, crop = base.image, base.focus, base.crop
                if image is None:
                    note = (base.provenance or {}).get("note") or _MISSING_LIBRARY_MEMBER
        else:
            image, reason = mapper.picture(owner.scope, member, objects, blobs, legacy)
            if image is None:
                if reason is None:  # a declined image object or its bytes
                    continue
                note = MISSING_NOTES[reason]
                obj = objects.get(member)
                if reason == "image_bytes_unavailable" and obj and obj.get("valid"):
                    collection_blob = provenance["v1_expected_blob"] = obj["blob_sha256"]
            else:
                collection_blob = objects[member]["blob_sha256"]
                needs += (image,)
        if note is not None:
            provenance["note"] = note
            placement = Placement("unresolved", "gallery", provenance=provenance)
        else:
            placement = Placement("set", "gallery", image, focus=focus, crop=crop, provenance=provenance)
        slot = f"v1-collection.{row['id']}.{index:04}"
        mapper.out.placings.append(Placing(owner, slot, placement, legacy, needs,
                                              collection_blob_sha256=collection_blob))
