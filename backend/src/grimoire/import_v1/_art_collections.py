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
            else:
                needs += (image,)
        if note is not None:
            provenance["note"] = note
            placement = Placement("unresolved", "gallery", provenance=provenance)
        else:
            placement = Placement("set", "gallery", image, focus=focus, crop=crop, provenance=provenance)
        slot = f"v1-collection.{row['id']}.{index:04}"
        mapper.out.placings.append(Placing(owner, slot, placement, legacy, needs))
