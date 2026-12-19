"""Qualify V1 Tracker certificates against the reviewed source inputs."""

from collections import ChainMap
from hashlib import sha256

from grimoire.migrate_v1 import decode_v1_text, parse_frontmatter, parse_posts

from ._stage_art import checkpoint_state
from ._stage_fields import narrative_field_proof
from .tracker_history_projection import _decode
from .tracker_layer_input import _lookup
from .tracker_play_evidence import newcomer_digest, verified_checkpoint, verified_snapshots
from .tracker_play_rules import rules_for_scene


def _read(mapper, names, path, watch):
    # A pins alias witness is for Director history only. In play the literal
    # path still owns the lookup even if a second hard link has the same bytes.
    if path.endswith("/pins.json") and path in mapper.entries:
        names = ChainMap({path.casefold(): [path]}, names)
    status, saved = _lookup(mapper.entries, names, path)
    if mapper.skipped(mapper.legacy(path)) or mapper.skipped(mapper.legacy(saved)):
        raise ValueError("declined Tracker proof input")
    if status == "absent":
        if names.get(path.casefold()):
            raise ValueError("unverified Tracker input spelling")
        watch[path] = None
        return None
    if status != "present":
        raise ValueError("unavailable Tracker proof input")
    if path.endswith("/pins.json") and saved != path:
        raise ValueError("unverified Tracker input spelling")
    row = mapper.entries[saved]
    raw = mapper.read(saved)
    digest = sha256(raw).hexdigest()
    if (digest, len(raw)) != (row["sha256"], row["size"]):
        raise ValueError("changed Tracker proof input")
    watch[saved] = digest
    return raw


def _definitions(mapper, names, paths, watch):
    layers = []
    for path in paths:
        raw = _read(mapper, names, path, watch)
        if raw is None:
            layers.append({})
            continue
        layer, exact = _decode(raw)
        if not exact or not isinstance(layer, dict):
            raise ValueError("unverified historical Tracker fields")
        layers.append(layer)
    digest, fields = narrative_field_proof(layers)
    origins = {row["key"]: "builtins" for row in fields}
    for path, layer in zip(paths, layers):
        for row in layer.get("fields") or ():
            origins[row["key"]] = path
    return digest, [{"key": row["key"], "type": row["type"], "origin": origins[row["key"]]} for row in fields]


def _present(appearances, ordinal):
    return {ref for ref, appearance in appearances.items() if (
        any(interval.start <= ordinal and (interval.end is None or ordinal < interval.end) for interval in appearance.presence)
        if appearance.presence else appearance.member
    )}


def _checkpoint(mapper, root, lifetime, post, watch):
    token = post.stage_token
    if not isinstance(token, str) or len(token) != 64 or any(c not in "0123456789abcdef" for c in token):
        return None
    path = f"{root}/scene-history/{lifetime}/{token}.json"
    found = checkpoint_state(mapper, path, lifetime, token)
    if found is not None:
        watch[path] = mapper.entries[path]["sha256"]
    return found


def _newcomer(mapper, names, campaign, ref, recorded, root, watch):
    relative = ref.replace(":", "/", 1)
    source = mapper.campaign_actors[campaign.v1_id].get(relative, {})
    version = next((row for row in source.get("versions", ()) if row["id"] == recorded), None)
    if version is None or version.get("malformed"):
        return None
    cast_file = _read(mapper, names, version["path"], watch)
    standing_path = f"{root}/{relative}/{'state.md' if ref.startswith('characters:') else 'play/state.md'}"
    standing = _read(mapper, names, standing_path, watch)
    return newcomer_digest(ref, recorded, cast_file, standing)


def _reuse_checkpoint(prior, proof, checkpoint, binding, actors, present, base_actors, earlier):
    if prior is None or checkpoint is None:
        return False
    _, evidence = prior
    return (evidence["proof"] == proof.certificate and evidence["fingerprint"] == proof.fingerprint
            and evidence["checkpoint"] == binding and evidence["actors"] == actors
            and evidence["present"].keys() == present
            and verified_checkpoint(present, base_actors, checkpoint, earlier, checkpoint.get("input_digests") or {}))


def capture_play(mapper, campaign, tracker, bindings, candidates, names, prior_tracker):
    """Retain proof coordinates and digests, leaving private values in the typed snapshot."""
    scene = tracker.scene
    active = {key: row for key, row in bindings.items() if row["active"] and not row["hidden"]}
    if scene is None or not active:
        return {}
    root = f"campaigns/{campaign.v1_id}"
    world = mapper.out.sources.get(campaign.world, {}).get("world")
    if not world:
        return {}
    _, body = parse_frontmatter(decode_v1_text(scene.original))
    posts, _ = parse_posts(body, scene.stage_players)
    actors = {row.extras["v1"]["ref"].replace("/", ":", 1): row for row in campaign.actors}
    actor_pins = {ref: {"instance": str(row.ref), "base": str(row.definition)} for ref, row in actors.items()}
    watch = {scene.history.source.path: scene.history.source.sha256}
    paths = (f"worlds/{world}/tracker.json", f"{root}/tracker.json", f"{tracker.folder}/fields.json")
    try:
        if _read(mapper, names, f"{root}/appearances.json", watch) is None:
            return {}
        _read(mapper, names, "config.md", watch)
        pins = _read(mapper, names, f"{root}/pins.json", watch)
        rules = rules_for_scene(pins, scene.history.source.path.rsplit("/", 1)[-1][:-3], actors)
        definition, fields = _definitions(mapper, names, paths, watch)
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return {}
    raw = {}
    for key, (path, content, status) in candidates.items():
        body, safe = _decode(content)
        raw[key] = body if safe and status == "available" else None
    proven = verified_snapshots(posts, tracker.lifetime, active, tracker.index, raw, definition)
    appearances = {row.ref.replace("/", ":", 1): row for row in scene.history.appearances}
    witnesses, checkpoints = {}, {}
    checkpoint_parent = None
    earlier_witnesses = None
    for key, proof in proven.items():
        ordinal = active[key]["ordinal"]
        present = _present(appearances, ordinal)
        if any(ref not in actors or appearances[ref].availability != "available" for ref in present):
            break
        prior = proof.certificate["predecessor"]
        earlier = prior["key"] if prior else None
        base_actors = proven[earlier].actors.keys() if earlier else set()
        dependencies = {}
        try:
            checkpoint = _checkpoint(mapper, root, tracker.lifetime, posts[ordinal], dependencies)
            if checkpoint is None:
                break
            path, = dependencies
            checkpoint_binding = {"path": path, "sha256": dependencies[path]}
            if earlier is not None and earlier not in witnesses:
                break
            inputs = {ref: _newcomer(mapper, names, campaign, ref, appearances[ref].version, root, dependencies)
                      for ref in sorted(present - base_actors)}
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            break
        reused = None
        if not verified_checkpoint(present, base_actors, checkpoint, checkpoints.get(earlier), inputs):
            if prior_tracker is None:
                break
            if earlier_witnesses is None:
                earlier_witnesses = prior_tracker(scene.ref, proven)
            previous = earlier_witnesses.get(key)
            if not _reuse_checkpoint(previous, proof, checkpoint, checkpoint_binding,
                                     actor_pins, present, base_actors, checkpoints.get(earlier)):
                break
            reused = previous
        versions = {row["ref"]: row["version_id"] for row in checkpoint["actors"] if row["ref"] in present}
        if any(appearances[ref].version != version for ref, version in versions.items()):
            break
        tracker.play_paths.update(dependencies)
        path = candidates[key][0]
        tracker.play_paths.add(path)
        checkpoints[key] = checkpoint
        witnesses[key] = {"proof": proof.certificate, "fingerprint": proof.fingerprint, "fields": fields,
                          "present": versions, "order": list(proof.actors), "rules": rules, "checkpoint": checkpoint_binding,
                          "actors": actor_pins}
        if reused is not None:
            pin, evidence = reused
            witnesses[key]["checkpoint_witness"] = evidence.get("checkpoint_witness", pin)
            tracker.prior_play[key] = pin
        if checkpoint_parent is not None:
            witnesses[key]["checkpoint_parent"] = checkpoint_parent
        if reused is not None or checkpoint_parent is not None:
            checkpoint_parent = key
    if witnesses:
        tracker.play_paths.update(watch)
    return witnesses
