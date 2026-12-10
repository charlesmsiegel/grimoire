"""Owner-facing inline images from the requested native document revision."""
import re
from collections.abc import Mapping
from urllib.parse import quote, unquote, urlsplit

from grimoire.cards.v1_access import owner_projection
from grimoire.core.identity import ImageRef, LegacyId, OwnerRef, SourceRef
from grimoire.images import Shown
from grimoire.import_v1._scope_art import gallery_slot
from grimoire.migrate_v1 import _images, _text
from grimoire.store import StoredDefinition
from grimoire.textapi import ApiRefused


def _fields(payload):
    projected = owner_projection(payload)
    if isinstance(projected.get("description"), str):
        yield "description", projected["description"]
    for group, field in (("openings", "text"), ("entries", "content")):
        rows = projected.get(group, ())
        if isinstance(rows, (list, tuple)):
            for index, row in enumerate(rows):
                if isinstance(row, Mapping) and isinstance(row.get(field), str):
                    yield f"{group}/{index}/{field}", row[field]


def _targets(api, ref, owner):
    from grimoire.import_v1 import read_receipts

    targets = {}
    receipt = read_receipts(api.store, owner.archive_id)
    for group in ("definitions", "records"):
        for item in receipt.mapping.get(group, ()):
            try:
                legacy = LegacyId.parse(item["legacy_id"])
                target = SourceRef.parse(item["ref"])
            except (ValueError, KeyError, TypeError):
                continue
            if target.source == ref.source and legacy.archive_id == owner.archive_id:
                targets[legacy.path] = target.unpinned()
    return targets


def _campaign_art(api, ref, owner, sid):
    from grimoire.import_v1 import read_receipts
    from grimoire.play.post_art import CampaignScopeArtwork

    receipt = read_receipts(api.store, owner.archive_id)
    header = str(LegacyId(owner.archive_id, f"campaigns/{sid}/campaign.md"))
    campaigns = {r["campaign_id"] for r in receipt.mapping.get("campaigns", ()) if r["legacy_id"] == header}
    if len(campaigns) != 1 or _targets(api, ref, owner).get(owner.path) != ref.unpinned():
        return None
    cid = campaigns.pop()
    if ref.source != f"cast:{owner.archive_id}:{cid}":
        return None
    art = CampaignScopeArtwork(api.store, api.images, api.owner, cid, owner.archive_id, sid)
    return art if art.cast == ref.source and art.overlay.get("verified") else None


def _greeting_key(url, world, greeting):
    if url.startswith("/api/worlds/"):
        path = "/".join(quote(unquote(part), safe="") for part in urlsplit(url).path.split("/"))
        prefix = f"/api/worlds/{quote(world, safe='')}/greetings/{quote(greeting, safe='')}/images/"
        return unquote(path[len(prefix):]) if path.startswith(prefix) else path
    return re.sub(r"^https?:", lambda m: m[0].lower(), quote(url, safe=":/?#[]@!$&'()*+,;=%-._~"),
                  flags=re.IGNORECASE)


def card_occurrences(api, ref):
    if api.text.player != api.owner:
        raise ApiRefused("not_owner", "This source sheet belongs to the library owner.")
    stored = api.store.check_definition(ref)
    if not isinstance(stored, StoredDefinition) or stored.envelope.owner != api.owner:
        raise ApiRefused("missing_definition", str(ref))
    payload = stored.envelope.payload
    v1 = payload.get("v1_record") or payload.get("v1") if isinstance(payload, Mapping) else None
    if not isinstance(v1, Mapping):
        return []
    try:
        owner = LegacyId.parse(v1["legacy_id"])
    except (KeyError, ValueError, TypeError):
        return []
    parts = owner.path.split("/")
    if len(parts) < 4 or parts[0] not in ("worlds", "campaigns"):
        return []
    resolved, collections = {}, {}
    targets = None
    campaign_art = _campaign_art(api, ref, owner, parts[1]) if parts[0] == "campaigns" else None
    rows = []
    keys = []
    for field, text in _fields(payload):
        for offset, end, alt, url in _text.image_occurrences(text):
            entry = {"offset": offset, "end": end, "alt": alt, "field": field, "status": "unrecognized"}
            rows.append(entry)
            keys.append(url)
            if _text.is_external(url):
                entry["status"] = "external"
                continue
            route = _images._route(url)
            if route is None:
                continue
            scope, sid, family, actor, version, name = route
            if (scope + "s", sid) != tuple(parts[:2]):
                entry["status"] = "outside_owner"
                continue
            if scope == "campaign":
                if campaign_art is None:
                    entry["status"] = "campaign_overlay_unavailable"
                else:
                    image = campaign_art.image(url)
                    if image is None:
                        entry["status"] = "missing"
                    else:
                        entry.update(status="shown", image=str(image))
                continue
            if family == "collection":
                if actor not in collections:
                    try:
                        collections[actor] = api._collection(ref.source, actor, 0, 10000)["members"]
                    except ApiRefused:
                        collections[actor] = []
                members = collections[actor]
                if name == "image":
                    slot = next((m for m in members if m["state"] == "shown"), None)
                else:
                    member = re.fullmatch(r"members/(0|[1-9][0-9]{0,4})", name)
                    slot = next((m for m in members if m["index"] == int(member[1])), None) if member else None
                entry["status"] = "missing"
                if slot and slot["state"] == "shown":
                    entry.update(status="shown", image=slot["image"])
                continue
            names = _text.decoded_names(name)
            if family == "library":
                subject = OwnerRef(ref.source)
                names = [gallery_slot(n) for n in names]
            else:
                if family in ("characters", "pcs"):
                    path = f"{scope}s/{sid}/{family}/{actor}/{version}." + ("json" if family == "characters" else "md")
                else:
                    path = f"{scope}s/{sid}/{family}/{actor}.md"
                if path == owner.path:
                    subject = ref.unpinned()
                else:
                    if targets is None:
                        targets = _targets(api, ref, owner)
                    subject = targets.get(path)
                if subject is None:
                    entry["status"] = "target_unavailable"
                    continue
            if subject not in resolved:
                resolved[subject] = api.images.effective_placements(subject)
            entry["status"] = "missing"
            for spelling in names:
                slot = resolved[subject].slot(spelling)
                if slot is not None:
                    if isinstance(slot, Shown) and slot.image.scope == ref.source:
                        entry.update(status="shown", image=str(slot.image))
                    break
    if parts[0] == "worlds" and parts[2] == "greetings" and rows:
        from grimoire.placement_metadata import apply_local, local_metadata, shared_metadata
        view = api.store.load()
        local = local_metadata(view, ref.source, ref.unpinned(), api.owner)
        images = {}
        for row, url in zip(rows, keys):
            key = _greeting_key(url, parts[1], parts[3].removesuffix(".md"))
            if row["status"] not in ("shown", "external"):
                # The greeting owns its tags even when its catalogued target lives on another device.
                if row["status"] == "outside_owner" and local:
                    listed = local[1].get("listed_subject_keys", ())
                    if key in listed:
                        apply_local(row, local, key)
                    elif re.fullmatch(r"/api/worlds/[^/]+/image-collections/[0-9a-f]{32}/image", key):
                        prefix = key.removesuffix("/image") + "/members/"
                        answers = []
                        covers = local[1].get("collection_subject_keys")
                        if isinstance(covers, Mapping):
                            keys = covers.get(key, {})
                        else:
                            # Existing format-2 imports used the addressed member URL for both forms.
                            keys = {m[len(prefix):]: m for m in listed if isinstance(m, str) and m.startswith(prefix)}
                        if not isinstance(keys, Mapping):
                            continue
                        for index, member in keys.items():
                            if not isinstance(member, str) or not index.isascii() or not index.isdigit() or len(index) > 4:
                                continue
                            answer = {}
                            apply_local(answer, local, member)
                            if "subjects" in answer:
                                answers.append({"index": int(index), "subjects": answer["subjects"]})
                        if answers:
                            row.update(member_subjects=sorted(answers, key=lambda a: a["index"]),
                                       placement_metadata=str(local[0]))
                continue
            if "image" in row:
                image = ImageRef.parse(row["image"])
                if image not in images:
                    obj, _ = api.images.read_image(image)
                    images[image] = shared_metadata(view, image, obj)
                row.update(images[image])
            apply_local(row, local, key)
    return rows
