"""Replay the released Tracker certificate chain without using director display as proof."""

from dataclasses import dataclass
from hashlib import sha256
import json

from grimoire.migrate_v1 import decode_v1_text, parse_frontmatter

from ._stage_tracker import _META, SPRITE_FIELDS, _digest, _normalized_snapshot
from .play_state import read_original
from .tracker_history_projection import DIGEST


@dataclass(frozen=True, slots=True)
class VerifiedSnapshot:
    certificate: dict
    fingerprint: str
    actors: dict


def verified_snapshots(posts, lifetime, bindings, index, snapshots, definition):
    """Verify recorded active results in transcript order and stop at the first unsound base."""
    if index.state != "recorded" or "index_envelope" in index.omissions:
        return {}
    active = {binding["ordinal"]: key for key, binding in bindings.items() if binding["active"] and not binding["hidden"]}
    prefix = sha256()
    predecessor = None
    verified = {}
    for post in posts:
        message = {name: post.response[name] for name in _META if name in post.response}
        message.update(role=post.role, content=post.content)
        if post.speaker:
            message["speaker"] = post.speaker
        prefix.update(_digest(message).encode("ascii"))
        key = active.get(post.index)
        if key is None:
            continue
        if key in index.unknown:
            break
        result = index.entries.get(key)
        if result is None and key not in snapshots:
            continue
        if result is None or result["evidence"] != "recorded":
            break
        if result["recorded_status"] in ("pending", "failed"):
            continue
        certificate = {"format": 1, "scene_identity": lifetime, "post_id": post.post_id, "key": key,
                       "prefix": prefix.hexdigest(), "fields": definition, "predecessor": predecessor}
        proof = _snapshot_proof(snapshots.get(key), certificate, bindings[key]["post_id"])
        if proof is None:
            break
        verified[key] = proof
        predecessor = {"key": key, "fingerprint": proof.fingerprint}
    return verified


def _snapshot_proof(raw, certificate, bound_post):
    if (not isinstance(raw, dict) or not bound_post or certificate["post_id"] != bound_post
            or raw.get("provenance") != certificate or raw.get("fields_digest") != certificate["fields"]
            or not isinstance(raw.get("snapshot"), dict)):
        return None
    actors = _normalized_snapshot(raw["snapshot"])
    for actor in actors.values():
        for key in SPRITE_FIELDS:
            actor["fields"].pop(key, None)
    body = {key: value for key, value in raw.items() if key != "expressions"}
    body["snapshot"] = actors
    try:
        return VerifiedSnapshot(certificate, _digest(body), actors)
    except (TypeError, ValueError, RecursionError):
        return None


def _versions(checkpoint):
    actors = checkpoint.get("actors") if isinstance(checkpoint, dict) else None
    if not isinstance(actors, list):
        return None
    versions = {}
    for actor in actors:
        if not isinstance(actor, dict):
            return None
        ref, version = actor.get("ref"), actor.get("version_id")
        if not isinstance(ref, str) or not isinstance(version, str) or not version or ref in versions:
            return None
        versions[ref] = version
    return versions


def verified_checkpoint(present, prior, checkpoint, earlier, inputs):
    """Authenticate each present newcomer input and each retained actor version."""
    current = _versions(checkpoint)
    if current is None or not present <= current.keys():
        return False
    stored = checkpoint.get("input_digests")
    new = present - prior
    if new and (not isinstance(stored, dict) or not all(
            isinstance(inputs.get(ref), str) and DIGEST.fullmatch(inputs[ref]) and stored.get(ref) == inputs[ref] for ref in new)):
        return False
    retained = present & prior
    if not retained:
        return True
    versions = _versions(earlier)
    return versions is not None and all(versions.get(ref) == current[ref] for ref in retained)


def newcomer_digest(ref, version, portrayal, standing):
    """Rebuild the released newcomer digest from independently verified source bytes."""
    kind, _, actor = ref.partition(":")
    if not isinstance(portrayal, bytes):
        return None
    try:
        if kind == "characters":
            payload = json.loads(portrayal.decode("utf-8"))
            card = payload.get("data") if isinstance(payload, dict) else None
            if not isinstance(card, dict):
                return None
            name = _text(card.get("name"))
            description = _text(card.get("description"))
        elif kind == "pcs":
            meta, body = parse_frontmatter(decode_v1_text(portrayal))
            name = _text(meta.get("name"))
            description = "\n\n".join(part for part in (_text(meta.get("summary")), body.strip()) if part)
        else:
            return None
        state = read_original(standing)
        if state is None:
            return None
        newcomer = {"ref": ref, "name": name or actor, "description": description, "state": state.current_state}
        return sha256(json.dumps([version, newcomer], sort_keys=True).encode("utf-8")).hexdigest()
    except (UnicodeError, ValueError, TypeError, RecursionError):
        return None


def _text(value):
    return value.strip() if isinstance(value, str) else ""
