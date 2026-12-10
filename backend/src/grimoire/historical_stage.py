"""Scoped presentation evidence at one exact imported post."""
import hashlib
import json
from collections.abc import Mapping

from grimoire.core.identity import LegacyId, SourceRef


def stage_archive_source(archive_id, campaign_id):
    return f"view:{archive_id}:{campaign_id}"


def legacy_stage_source(archive_id, campaign_id):
    return f"cast:{archive_id}:{campaign_id}"


def stage_source(store, history):
    """Older imports keep their presentation records and edits under their original source."""
    archive_id, campaign_id = history.source.archive_id, history.ref.campaign_id
    source = stage_archive_source(archive_id, campaign_id)
    found = store.check_source(source)
    if isinstance(found, str):
        if found != "missing_source":
            return source
    else:
        marker = found.manifest.extra.get("v1_import")
        expected = LegacyId(archive_id, f"campaigns/{history.source.campaign}/scene-history")
        if isinstance(marker, Mapping) and marker.get("legacy_id") == str(expected):
            return source
    return legacy_stage_source(archive_id, campaign_id)


def stage_ref(history, ordinal, *, source=None):
    coordinate = json.dumps([str(history.ref), history.source.sha256, ordinal], separators=(",", ":"))
    key = hashlib.sha256(coordinate.encode()).hexdigest()[:32]
    return SourceRef(source or stage_archive_source(history.source.archive_id, history.ref.campaign_id),
                     "historical-stage", "p-" + key)


def checkpoint_ref(history, token, *, source=None):
    key = stage_ref(history, ["checkpoint", history.source.scene_id, token], source=source)
    return SourceRef(key.source, "historical-checkpoint", key.entity_id)


def stage_base_ref(history, *, source=None):
    key = stage_ref(history, ["base"], source=source)
    return SourceRef(key.source, "historical-stage-base", key.entity_id)


def presentation_ref(history, ordinal, proof=None, *, source=None):
    coordinates = ordinal if proof is None else ["response", proof["response_id"], proof["variant"],
                                                proof["post_id"], proof["response_part"]]
    return presentation_for_stage(stage_ref(history, coordinates, source=source))


def presentation_for_stage(base):
    return SourceRef(base.source, "stage-presentation", "view-" + base.entity_id)


def checkpoint_stage(store, history, token, owner, proof=None, *, source=None):
    import re
    from grimoire.store import StoredDefinition
    from grimoire.store.jsonfmt import thaw
    if not isinstance(token, str) or not re.fullmatch("[0-9a-f]{64}", token):
        return None
    source = source or stage_source(store, history)
    manifest = store.check_source(source)
    if isinstance(manifest, str) or manifest.manifest.owner != owner:
        return None
    found = store.check_definition(checkpoint_ref(history, token, source=source))
    if not isinstance(found, StoredDefinition) or found.envelope.owner != owner:
        return None
    payload = thaw(found.envelope.payload)
    revision = "v1-" + hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]
    if (found.ref.revision != revision or found.envelope.extra.get("schema") != "grimoire.historical-checkpoint.v1"
            or not isinstance(payload, dict) or payload.get("source") != history.source.sha256
            or payload.get("chat") != str(history.ref) or payload.get("scene") != history.source.scene_id
            or payload.get("token") != token):
        return None
    stage = {**payload["stage"], "source": history.source.sha256, "revision": revision,
             "override": {"actors": {}, "background": None}}
    if proof is None:
        return stage
    return _presentation(store.check_definition, found.ref,
                         presentation_ref(history, None, proof, source=source), stage, owner)


def stage_lookup(store, history, owner):
    """Read a page against one stage namespace, verifying the shared record once."""
    source = stage_source(store, history)
    base = stage_base_ref(history, source=source)
    manifest = store.check_source(source)
    if isinstance(manifest, str):
        return (lambda ref: manifest), None, source
    if manifest.manifest.owner != owner:
        return (lambda ref: "excluded_source"), None, source
    known = set(store.source_entities(source))
    known.update(tuple(key.split("/", 1)) for key in manifest.manifest.heads)
    baseline = _stage_evidence(store.check_definition(base), history, owner)

    def lookup(ref):
        if (ref.kind, ref.entity_id) not in known:
            return "missing_entity"
        return store.check_definition(ref)

    return lookup, baseline, source


def _stage_evidence(found, history, owner):
    from grimoire.store import StoredDefinition
    from grimoire.store.jsonfmt import thaw

    if not isinstance(found, StoredDefinition) or found.envelope.owner != owner:
        return None
    payload = found.envelope.payload
    if not isinstance(payload, Mapping):
        return None
    revision = "v1-" + hashlib.sha256(json.dumps(thaw(payload), sort_keys=True).encode()).hexdigest()[:16]
    if (found.ref.revision != revision or found.envelope.extra.get("schema") != f"grimoire.{found.ref.kind}.v1"
            or payload.get("chat") != str(history.ref) or payload.get("source") != history.source.sha256):
        return None
    return found.ref, payload


def stage_read(store, history, post, owner, page_stages=None):
    from grimoire.store.jsonfmt import thaw

    single_read = page_stages is None
    if single_read:
        source = stage_source(store, history)
        manifest = store.check_source(source)
        if isinstance(manifest, str) or manifest.manifest.owner != owner:
            return None, None
        page_stages = store.check_definition, None, source
    lookup, baseline, source = page_stages
    found = lookup(stage_ref(history, post.ordinal, source=source))
    shared = found == "missing_entity"
    if shared:
        if single_read:
            baseline = _stage_evidence(lookup(stage_base_ref(history, source=source)), history, owner)
        evidence = baseline
    else:
        evidence = _stage_evidence(found, history, owner)
    if evidence is None:
        return None, None
    base, payload = evidence
    revision = base.revision
    if shared:
        end = payload.get("legacy_prefix_end")
        if type(end) is not int or end < 0 or not isinstance(payload.get("legacy"), Mapping):
            return None, None
        stage = (thaw(payload["legacy"]) if post.ordinal < end else
                 {"status": "checkpoint_unavailable", "actors": [], "location_id": None})
        # The stored baseline is shared. Its editable revision still proves this exact post.
        revision = "v1-" + hashlib.sha256(json.dumps(
            [str(base), post.ordinal, post.original_id], separators=(",", ":")).encode()).hexdigest()[:16]
    else:
        if payload.get("ordinal") != post.ordinal or payload.get("post_id") != post.original_id:
            return None, None
        stage = thaw(payload["stage"])
    stage.setdefault("override", {"actors": {}, "background": None})
    stage.update(source=history.source.sha256, revision=revision)
    return _presentation(lookup, base, presentation_ref(history, post.ordinal, source=source), stage, owner), base


def _presentation(lookup, base, target, stage, owner):
    from grimoire.store import StoredDefinition
    from grimoire.store.jsonfmt import thaw

    override = lookup(target)
    if isinstance(override, StoredDefinition):
        data = thaw(override.envelope.payload)
        if (override.envelope.owner != owner or override.envelope.extra.get("schema") != PRESENTATION
                or not isinstance(data, dict) or data.get("base") != str(base)
                or (base.kind == "historical-stage-base" and data.get("target") != str(target))
                or override.ref.revision != edit_revision(data)):
            return None
        stage.update(override=data["override"], revision=override.ref.revision)
    elif override != "missing_entity":
        return None
    return stage


PRESENTATION = "grimoire.historical-stage-presentation.v1"


def edit_revision(data):
    return "r-" + hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:32]


def stage_visuals(api, history, stage, view, cache):
    from grimoire.core.identity import InstanceRef
    from grimoire.images import Shown
    from grimoire.images.expressions import stage_choices, stage_outfits
    from grimoire.mediaapi.views import expression_appearance

    for actor in stage["actors"]:
        actor["candidates"], actor["outfits"] = [], {}
        ref, base = actor.get("instance"), actor.get("base")
        if not isinstance(ref, str) or not isinstance(base, str):
            continue
        try:
            instance = InstanceRef.parse(ref)
        except ValueError:
            continue
        native = view.instances.get(instance)
        if (instance.campaign_id != history.ref.campaign_id or native is None
                or native.envelope.derived_from != base or native.envelope.owner != api.owner):
            continue
        if instance not in cache:
            resolution = api.images.effective_placements(instance)
            cache[instance] = (expression_appearance(view, instance, resolution, None, None, False) or {},
                               {s.slot: str(s.image) for s in resolution.slots if isinstance(s, Shown)})
        appearance, slots = cache[instance]
        outfits = appearance.get("outfits", {})
        actor["outfits"] = {name: sorted(slot[len("expr." + name + "."):] for slot in slots
                                         if slot.startswith("expr." + name + ".")) for name in outfits}
        manual = stage["override"]["actors"].get(actor["ref"], {})
        default = appearance.get("default_outfit")
        _, _, actor["automatic_outfit"] = stage_outfits(outfits, default, slots, actor.get("clothing"),
                                                        actor.get("expression_outfit"), actor.get("expression_mood"))
        for row in stage_choices(outfits, default, slots, actor.get("clothing"),
                                 actor.get("visible_mood"), actor.get("expression_outfit"),
                                 actor.get("expression_mood"), manual):
            if row["slot"] in slots:
                actor["candidates"].append({**row, "image": slots[row["slot"]]})
    stage["backgrounds"] = []
    stage["background_image"] = None
    location = stage.get("location_id")
    if location:
        from grimoire.import_v1._authored_records import record_id
        from grimoire.import_v1.authored_scope import authored_evidence
        from grimoire.mediaapi.views import gallery_order
        from grimoire.core.index import MissingDefinition

        scopes = [(f"cast:{history.source.archive_id}:{history.ref.campaign_id}", "campaigns", history.source.campaign)]
        if stage.get("world_source") and stage.get("world_id"):
            scopes.append((stage["world_source"], "worlds", stage["world_id"]))
        key = (history.ref.campaign_id, tuple(scopes), location)
        if key not in cache:
            cache[key] = []
            for source, parent, rid in scopes:
                target = SourceRef(source, "location", record_id(f"{parent}/{rid}/locations/{location}.md"))
                try:
                    record = view.index.resolve(target)
                except MissingDefinition:
                    continue
                if authored_evidence(api.store, record.ref, history.ref.campaign_id):
                    slots = api.images.effective_placements(target).slots
                    cache[key] = [{"name": s.slot, "image": str(s.image)} for s in
                                  sorted(slots, key=lambda s: gallery_order(s.slot))
                                  if isinstance(s, Shown) and s.role in ("avatar", "gallery")]
                break
        stage["backgrounds"] = cache[key]
        selected = stage["override"].get("background")
        if selected != "none" and cache[key]:
            chosen = next((s for s in cache[key] if s["name"] == selected), cache[key][0])
            stage["background_image"] = chosen["image"]
    return stage
