"""Verify V0.2.1 certificates and extract only public historical sprite inputs."""
from collections import Counter, defaultdict
import hashlib
import json
import re

from grimoire.images.expressions import VISIBLE_MOODS
from grimoire.migrate_v1 import decode_v1_text, parse_frontmatter, parse_posts
from ._map import _sha
from ._stage_fields import SPRITE_FIELDS, visual_field_proof


_ID = re.compile(r"[0-9a-f]{32}")
_META = ("post_id", "response_id", "response_part", "scene_state_token", "excluded")
_SYNTHETIC = {"\u2063Roll", "\u2063Scene", "\u2063Note"}


def _id(value):
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def _digest(body):
    return _sha(json.dumps(body, sort_keys=True, separators=(",", ":")))


def _json_object(mapper, path, *, rebuildable=False):
    entry = mapper.entries.get(path)
    if entry is None:
        return None
    legacy = mapper.guarded(mapper.legacy, path)
    if not legacy or mapper.skipped(legacy) or entry.get("kind") != "file" or not entry.get("sha256"):
        raise ValueError("unreviewed stage evidence")
    data = mapper.read(path)
    if _sha(data) != entry["sha256"]:
        raise ValueError("changed stage evidence")
    try:
        raw = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError):
        if rebuildable:
            return None
        raise
    if isinstance(raw, dict):
        return raw
    if not rebuildable:
        raise ValueError("invalid stage evidence")
    return None


def _tracked(posts, variants):
    """Use the active response variant, with a response owned by its final part."""
    keys, owners = {}, {}
    parts = defaultdict(list)
    for post in posts:
        if post.speaker in _SYNTHETIC:
            continue
        rid = post.response.get("response_id")
        if _id(rid):
            parts[rid].append(post.index)
        elif not rid and post.role == "user" and _id(post.post_id):
            keys[post.index] = "p-" + post.post_id
    owners.update(keys)
    for rid, indices in parts.items():
        response = variants.get(rid, {})
        active = response.get("active_variant")
        if not _id(active) or sum(v.get("id") == active for v in response.get("variants", [])) != 1:
            continue
        key = f"r-{rid}-{active}"
        keys[indices[-1]] = key
        owners.update(dict.fromkeys(indices, key))
    return keys, owners


def _normalized_snapshot(raw):
    snapshot = {}
    for ref, entry in raw.items():
        if not isinstance(entry, dict):
            continue
        stored = entry.get("fields")
        values = {}
        for key, row in stored.items() if isinstance(stored, dict) else ():
            if not isinstance(row, dict):
                continue
            value, aware = row.get("value"), row.get("aware")
            if isinstance(value, list):
                value = [item for item in value if isinstance(item, str)]
            elif not isinstance(value, str):
                continue
            if aware != "present":
                aware = [ref for ref in aware if isinstance(ref, str)] if isinstance(aware, list) else []
            values[key] = {"value": value, "aware": aware}
            if row.get("set_by") == "user":
                values[key]["set_by"] = "user"
        snapshot[ref] = {"present": entry.get("present") is True, "fields": values}
    return snapshot


def _visible(entry, allowed):
    if not entry.get("present"):
        return {}
    return {key: row["value"] for key, row in entry["fields"].items()
            if key in allowed and row["aware"] == "present" and isinstance(row["value"], str)}


def sprite_evidence(mapper, campaign, scene):
    """Read per-post visual evidence without publishing tracker state or certificates."""
    identity = scene.history.source.scene_id
    folder = f"campaigns/{campaign.v1_id}/tracker/{identity}"
    world = mapper.out.sources.get(campaign.world, {}).get("world")
    if folder not in mapper.stage_tracker_folders or not world or not scene.stage_tokens:
        return {}, {}
    try:
        return _read_evidence(mapper, campaign, scene, identity, world, folder)
    except (OSError, ValueError, AttributeError, TypeError, RecursionError):
        return {}, {}


def _read_evidence(mapper, campaign, scene, identity, world, folder):
    field_paths = (f"worlds/{world}/tracker.json", f"campaigns/{campaign.v1_id}/tracker.json", f"{folder}/fields.json")
    definition, public = visual_field_proof([_json_object(mapper, path) or {} for path in field_paths])
    ledger = _json_object(mapper, f"campaigns/{campaign.v1_id}/responses.json") or {}
    variants = ledger.get("scenes", {}).get(identity, {}).get("responses", {})
    raw_index = _json_object(mapper, f"{folder}/index.json", rebuildable=True) or {}
    index = raw_index.get("entries")
    _, body = parse_frontmatter(decode_v1_text(scene.original))
    posts, _ = parse_posts(body, scene.stage_players)
    keys, owners = _tracked(posts, variants)
    ids = Counter(post.post_id for post in posts)
    hidden = {key for at, key in owners.items() if posts[at].excluded or scene.historical_posts[at].kind == "comment"}
    ambiguous = {key for at, key in owners.items() if not _id(posts[at].post_id) or ids[posts[at].post_id] != 1}
    prefix = hashlib.sha256()
    base = None
    choices, by_ordinal = {}, {}
    for post in posts:
        message = {name: post.response[name] for name in _META if name in post.response}
        message.update(role=post.role, content=post.content)
        if post.speaker:
            message["speaker"] = post.speaker
        prefix.update(_digest(message).encode())
        key = keys.get(post.index)
        if key is None or key in hidden:
            continue
        status = index.get(key, {}) if isinstance(index, dict) else {"status": "ok"}
        if isinstance(status, dict) and status.get("status") in ("pending", "failed"):
            continue
        # A valid index with no row does not adopt a snapshot that was never marked ready.
        if isinstance(index, dict) and key not in index:
            continue
        try:
            raw = _json_object(mapper, f"{folder}/{key}.json")
        except (OSError, ValueError, RecursionError):
            break
        if raw is None or not isinstance(raw.get("snapshot"), dict):
            continue
        expected = {"format": 1, "scene_identity": identity, "post_id": post.post_id, "key": key,
                    "prefix": prefix.hexdigest(), "fields": definition, "predecessor": base}
        if key in ambiguous or raw.get("provenance") != expected:
            break
        snapshot = _normalized_snapshot(raw["snapshot"])
        selected = raw.get("expressions")
        decisions = {}
        if (SPRITE_FIELDS <= public and isinstance(selected, dict) and selected.get("scene_identity") == identity
                and selected.get("key") == key and selected.get("post_id") == post.post_id
                and isinstance(selected.get("versions"), dict)):
            for ref, row in snapshot.items():
                values = _visible(row, SPRITE_FIELDS)
                if values.keys() == SPRITE_FIELDS and isinstance(selected["versions"].get(ref), str):
                    decisions[ref] = (selected["versions"][ref], values["expression-outfit"], values["expression-mood"])
        narrative = {}
        for ref, row in snapshot.items():
            values = _visible(row, public - SPRITE_FIELDS)
            mood = values.get("visible_mood")
            if mood not in VISIBLE_MOODS:
                values.pop("visible_mood", None)
            if values:
                narrative[ref] = values
            for field in SPRITE_FIELDS:
                row["fields"].pop(field, None)
        raw["snapshot"] = snapshot
        raw.pop("expressions", None)
        base = {"key": key, "fingerprint": _digest(raw)}
        by_ordinal[post.index] = narrative
        if decisions:
            choices[key] = decisions
    return by_ordinal, {at: choices[key] for at, key in owners.items() if key in choices}
