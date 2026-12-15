"""The released actor subject selections used by Tracker's ordinary play reader."""

from .tracker_history_projection import _decode


def rules_for_scene(raw, scene, actors):
    """Retain only reviewed actor rules for this campaign and the exact source scene."""
    if raw is None:
        return []
    rules, exact = _decode(raw)
    if not exact or not isinstance(rules, dict):
        raise ValueError("unavailable Tracker exclusion scope")
    result = []
    for key, row in rules.items():
        at, _, named = key.partition(":")
        affected = named if named in actors and at in ("*", scene) else None
        if not isinstance(row, dict):
            row = {}
        ref = row.get("ref")
        scope, mode = row.get("scope"), row.get("mode")
        sid = row.get("sid")
        if scope == "scene" and isinstance(sid, str) and sid and sid != scene and affected is None:
            continue
        created, ttl = row.get("created_posts", 0), row.get("ttl_posts", 0)
        known_actor = isinstance(ref, str) and ref in actors
        if (not known_actor or affected not in (None, ref) or mode not in ("pin", "exclude")
                or scope not in ("campaign", "scene") or scope == "scene" and sid != scene
                or any(type(value) is not int or value < 0 for value in (created, ttl))):
            for uncertain in dict.fromkeys((affected, ref if known_actor else None)):
                if uncertain is not None:
                    result.append({"ref": uncertain, "scope": "campaign", "mode": "unavailable",
                                   "created": 0, "ttl": 0})
            continue
        result.append({"ref": ref, "scope": scope, "mode": mode, "created": created,
                       "ttl": ttl if scope == "scene" else 0})
    return result



def native_post_count(records):
    return sum(len(turn.posts) + (len(turn.kept.lines) if turn.kept else 0) for turn in records)


def excluded_subjects(rules, posts):
    """Resolve standing and scene rules at an exact full-transcript count."""
    modes, unavailable = {}, set()
    for rule in rules:
        ref = rule["ref"]
        ttl = rule["ttl"]
        if rule["mode"] == "unavailable" or ttl and posts is None:
            unavailable.add(ref)
            continue
        if ttl and min(ttl, ttl - (posts - rule["created"])) <= 0:
            continue
        if rule["scope"] == "scene" or ref not in modes:
            modes[ref] = rule["mode"]
    return unavailable | {ref for ref, mode in modes.items() if mode == "exclude"}
