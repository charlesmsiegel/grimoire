"""Read public checkpoints only at their exact scene and content-addressed token."""
from collections import Counter
import json
import re

from grimoire.historical_stage import checkpoint_ref, stage_base_ref, stage_ref
from ._map import Definition, _display, _sha, revision_of, storable
from ._stage_tracker import sprite_evidence


def capture_stage(mapper, campaign, scene, definitions, earlier_heads):
    history, historical = scene.history, scene.historical_posts
    identity = history.source.scene_id
    if not isinstance(identity, str) or not re.fullmatch("[0-9a-f]{32}", identity) or history.status == "scene_identity_duplicate":
        return
    source = mapper.cast_source(campaign.campaign_id)
    appearances = {app.ref.replace("/", ":", 1): app for app in history.appearances
                   if app.member and app.availability == "available"}
    actor_refs = {a.extras["v1"]["ref"].replace("/", ":", 1): a for a in campaign.actors}
    manual = presentation(mapper, campaign.v1_id, identity)
    tracked, choices = sprite_evidence(mapper, campaign, scene)
    ids = Counter(post.original_id for post in historical)
    cache = {}
    legacy = mapper.legacy(history.source.path)
    folder = f"campaigns/{campaign.v1_id}/scene-history/{identity}/"

    def at(ordinal):
        token = scene.stage_tokens.get(ordinal)
        if not isinstance(token, str) or not re.fullmatch("[0-9a-f]{64}", token):
            return None
        if token not in cache:
            cache[token] = checkpoint(mapper, f"{folder}{token}.json", identity, token)
        return cache[token]

    def qualified(stage):
        stage = {**stage, "actors": [dict(actor) for actor in stage["actors"]]}
        for actor in stage["actors"]:
            appearance = appearances.get(actor["ref"])
            instance = actor_refs.get(actor["ref"])
            if instance and appearance and appearance.version == actor["version_id"]:
                actor.update(instance=str(instance.ref), base=str(instance.definition))
        if stage.get("location_id") and campaign.world:
            stage["world_source"] = campaign.world
            stage["world_id"] = mapper.out.sources.get(campaign.world, {}).get("world")
        return stage

    def publish(ref, payload, name, provenance=legacy):
        ref = ref.at(revision_of(_sha(json.dumps(payload, sort_keys=True))))
        if not storable(ref):
            mapper.unresolved(provenance, "unstorable_id", str(ref))
            return
        mapper.out.sources.setdefault(source, {"campaign_id": campaign.campaign_id,
            "title": _display(f"{campaign.title} cast", campaign.v1_id),
            "legacy_id": mapper.legacy(f"campaigns/{campaign.v1_id}"), "links": []})
        definitions[ref] = Definition(ref, provenance, {"name": name,
            "schema": f"grimoire.{ref.kind}.v1", "payload": payload})

    identity_payload = {"chat": str(history.ref), "source": history.source.sha256}
    prefix_end = min(scene.stage_tokens, default=len(historical))
    legacy_stage = qualified({
        "status": "legacy_cast", "location_id": scene.stage_location,
        "actors": [{"ref": app.ref.replace("/", ":", 1), "version_id": app.version}
                   for app in history.appearances if app.member and app.availability == "available"],
    })
    unavailable = {"status": "checkpoint_unavailable", "actors": [], "location_id": None}
    if any(post.kind == "text" and not post.excluded for post in historical):
        publish(stage_base_ref(history),
                {**identity_payload, "legacy_prefix_end": prefix_end, "legacy": legacy_stage},
                "Historical stage baseline")

    narrative = versions = {}
    for post in historical:
        if post.ordinal in tracked:
            narrative = tracked[post.ordinal]
            source_stage = at(post.ordinal)
            source_actors = source_stage["actors"] if source_stage else ()
            source_refs = Counter(actor["ref"] for actor in source_actors)
            versions = {a["ref"]: a["version_id"] for a in source_actors if source_refs[a["ref"]] == 1}
        if post.kind != "text" or post.excluded:
            continue
        recorded = at(post.ordinal)
        saved = manual.get(post.original_id, {}) if ids[post.original_id] == 1 else {}
        if recorded is None and not saved and not earlier_heads:
            continue
        post_stage = stage_ref(history, post.ordinal)
        if recorded is None and not saved and post_stage.entity_id not in earlier_heads:
            continue
        stage = (qualified(recorded) if recorded is not None else
                 {**(legacy_stage if post.ordinal < prefix_end else unavailable)})
        if recorded is not None and ids[post.original_id] == 1:
            target_refs = Counter(actor["ref"] for actor in stage["actors"])
            for actor in stage["actors"]:
                ref, version = actor["ref"], actor["version_id"]
                if target_refs[ref] != 1 or "instance" not in actor:
                    continue
                if versions.get(ref) == version:
                    actor.update(narrative.get(ref, {}))
                choice = choices.get(post.ordinal, {}).get(ref)
                if choice and choice[0] == version:
                    actor.update(expression_outfit=choice[1], expression_mood=choice[2])
        stage["override"] = {"actors": saved.get("actors", {}), "background": saved.get("background")}
        payload = {**identity_payload, "ordinal": post.ordinal,
                   "post_id": post.original_id, "stage": stage}
        publish(post_stage, payload, "Historical stage")

    # A selected historical variant may name a checkpoint that the original transcript never used.
    for path in mapper.checkpoints_by_folder.get(folder.rstrip("/"), ()):
        token = path[len(folder):-5]
        value = cache[token] if token in cache else checkpoint(mapper, path, identity, token)
        if value is None or source not in mapper.out.sources:
            continue
        payload = {**identity_payload, "scene": identity, "token": token,
                   "stage": qualified(value)}
        publish(checkpoint_ref(history, token), payload, "Historical checkpoint", mapper.legacy(path))


def checkpoint(mapper, path, identity, token):
    entry = mapper.entries.get(path)
    if not entry or entry.get("kind") != "file" or not entry.get("sha256") or mapper.skipped(mapper.legacy(path)):
        return None
    try:
        data = mapper.read(path)
        raw = json.loads(data)
        state = raw["state"]
        if (_sha(data) != entry["sha256"] or type(raw["format"]) is not int or raw["format"] != 1
                or _sha(json.dumps([identity, state], sort_keys=True, separators=(",", ":"))) != token):
            return None
        actors = [{"ref": a["ref"], "version_id": a["version_id"]} for a in state["actors"]]
        if not all(isinstance(r["ref"], str) and isinstance(r["version_id"], str) for r in actors):
            return None
        location = state.get("location_id")
        return {"status": "recorded", "actors": actors, "location_id": location if isinstance(location, str) else None}
    except (OSError, KeyError, ValueError, TypeError, RecursionError):
        return None

def presentation(mapper, campaign, identity):
    path = f"campaigns/{campaign}/scene-history/{identity}/presentation.json"
    entry = mapper.entries.get(path)
    if not entry or entry.get("kind") != "file" or mapper.skipped(mapper.legacy(path)):
        return {}
    try:
        data = mapper.read(path)
        raw = json.loads(data)
        if _sha(data) != entry.get("sha256") or type(raw["format"]) is not int or raw["format"] != 1:
            raise ValueError("invalid presentation")
        for post, row in raw["posts"].items():
            if (not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", post) or not re.fullmatch("[0-9a-f]{32}", row["revision"])
                    or not isinstance(row["actors"], dict)
                    or not (row["background"] is None or isinstance(row["background"], str))):
                raise ValueError("invalid presentation")
            for actor in row["actors"].values():
                if (not isinstance(actor, dict) or set(actor) - {"outfit", "expression", "hidden"}
                        or any(type(value) is not (bool if key == "hidden" else str) for key, value in actor.items())):
                    raise ValueError("invalid actor presentation")
        return raw["posts"]
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        mapper.unresolved(mapper.legacy(path), "historical_presentation_unavailable")
        return {}
