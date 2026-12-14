"""Bind stored Tracker keys to the exact historical scene they describe."""

from collections import Counter, defaultdict
import json

from grimoire.migrate_v1 import decode_v1_text, parse_frontmatter, parse_posts
from grimoire.migrate_v1._layout import TRACKER_IDENTITY


_SYNTHETIC = {"\u2063Roll", "\u2063Scene", "\u2063Note"}
_VARIANT_STATES = {"complete", "pending", "paused", "incomplete", "failed", "discarded", "cancelled"}


def _id(value):
    return isinstance(value, str) and TRACKER_IDENTITY.fullmatch(value) is not None


def response_members(ledger, identity):
    scenes = ledger.get("scenes") if isinstance(ledger, dict) else None
    scene = scenes.get(identity) if isinstance(scenes, dict) else None
    responses = scene.get("responses") if isinstance(scene, dict) else None
    return responses if isinstance(responses, dict) else {}


def response_ledger(raw):
    try:
        return json.loads(raw) if raw is not None else {}
    except (ValueError, RecursionError):
        return {}


def _variant_rows(response, rid):
    if not isinstance(response, dict) or response.get("id", rid) != rid:
        return {}
    variants = response.get("variants")
    if not isinstance(variants, list):
        return {}
    candidates = [row for row in variants if isinstance(row, dict) and _id(row.get("id"))]
    counts = Counter(row["id"] for row in candidates)
    return {row["id"]: row for row in candidates if counts[row["id"]] == 1}


def _variant_posts(variant):
    posts = variant.get("posts")
    if not posts:
        return (variant.get("post_id"),)
    if not isinstance(posts, list):
        return ()
    return tuple(row.get("post_id") if isinstance(row, dict) else None for row in posts)


def _response_parts(responses, posts):
    variants = {}
    owners = defaultdict(set)
    ends = {}
    for post in posts:
        if _id(post.post_id):
            rid = post.response.get("response_id")
            owners[post.post_id].add(rid if _id(rid) else None)
    for rid, response in responses.items():
        rows = response.get("variants") if isinstance(response, dict) else None
        if not _id(rid) or not isinstance(rows, list):
            continue
        choices = variants[rid] = _variant_rows(response, rid)
        for variant in rows:
            if not isinstance(variant, dict):
                continue
            part_ids = _variant_posts(variant)
            valid = {post_id for post_id in part_ids if _id(post_id)}
            for post_id in valid:
                owners[post_id].add(rid)
            vid = variant.get("id")
            if _id(vid) and choices.get(vid) is variant and part_ids and len(valid) == len(part_ids):
                ends[rid, vid] = part_ids[-1]
    return variants, owners, ends


def coordinates(scene, responses):
    """The V1 post/response walk plus inactive variants and per-key exclusion."""
    _, body = parse_frontmatter(decode_v1_text(scene.original))
    posts, _ = parse_posts(body, scene.stage_players)
    if len(posts) != len(scene.historical_posts):
        return {}
    ids = Counter(post.post_id for post in posts if _id(post.post_id))
    variants, response_owners, variant_ends = _response_parts(responses, posts)
    response_parts = defaultdict(list)
    ambiguous = set()
    coordinates = {}
    for post, historical in zip(posts, scene.historical_posts):
        if post.speaker in _SYNTHETIC:
            continue
        rid = post.response.get("response_id")
        if (post.index != historical.ordinal or historical.kind not in ("text", "comment")
                or post.post_id is not None and (ids[post.post_id] != 1
                    or historical.original_id != post.post_id and historical.kind != "comment")):
            if _id(rid):
                ambiguous.add(rid)
            continue
        hidden = post.excluded or historical.excluded or historical.kind == "comment"
        if _id(rid):
            response_parts[rid].append((post, hidden))
        elif rid is None and post.role == "user" and _id(post.post_id):
            key = "p-" + post.post_id
            coordinates[key] = {"ordinal": post.index, "post_id": post.post_id, "hidden": hidden, "active": True}
    for rid, parts in response_parts.items():
        if rid in ambiguous:
            continue
        last = parts[-1][0]
        response = responses.get(rid)
        choices = variants.get(rid)
        if not choices:
            continue
        hidden = any(hidden for _, hidden in parts)
        for vid, variant in choices.items():
            status = variant.get("status")
            key = f"r-{rid}-{vid}"
            active = response.get("active_variant") == vid
            post_id = last.post_id if active else variant_ends.get((rid, vid))
            if response_owners.get(post_id) != {rid}:
                post_id = None
            coordinates[key] = {"ordinal": last.index, "post_id": post_id, "hidden": hidden,
                                "active": active, "response": rid, "variant": vid,
                                "variant_status": status if isinstance(status, str) and status in _VARIANT_STATES else None,
                                "parts": [post.index for post, _ in parts]}
    return coordinates
