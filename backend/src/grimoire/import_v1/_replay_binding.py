"""Validate the owner's assignment of a replay edition to a witnessed scene lifetime."""
from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping

from grimoire.migrate_v1 import decode_v1_text, parse_frontmatter
from grimoire.migrate_v1._scenes import RESERVED_LABELS, RESPONSE_METADATA, parse_posts, post_address
from grimoire.migrate_v1._text import safe_id
from grimoire.scene_responses.legacy import SYNTHETIC
from grimoire.store.jsonfmt import is_etag

from ._map import ImportRefused
from ._replay_response_proof import accepted_responses, response_files
from .history_knowledge import original_posts


FIELDS = frozenset(("campaign", "replay_sha256", "scene_path", "scene_sha256", "identity"))
RESPONSE_FIELDS = tuple(key for key in RESPONSE_METADATA if key.startswith("response_") or key == "context_changed")


def selection_bindings(raw, campaigns):
    if not isinstance(raw, (tuple, list)) or len(raw) > 128:
        raise ImportRefused("Choose at most one replay assignment per included campaign.", "invalid_selection")
    found = {}
    for row in raw:
        if not isinstance(row, Mapping) or set(row) != FIELDS or any(type(value) is not str for value in row.values()):
            raise ImportRefused("The replay assignment has invalid source coordinates.", "invalid_selection")
        campaign = row["campaign"]
        path = row["scene_path"].split("/")
        if (campaign not in campaigns or campaign in found or path[:3] != ["campaigns", campaign, "scenes"]
                or len(path) != 4 or not path[3].endswith(".md") or not safe_id(path[3][:-3])
                or not all(is_etag("sha256:" + row[key]) for key in ("replay_sha256", "scene_sha256"))
                or not safe_id(row["identity"])):
            raise ImportRefused("The replay assignment does not identify a selected campaign and exact scene.", "invalid_selection")
        found[campaign] = dict(row)
    return tuple(found[key] for key in sorted(found))


def _minimum_posts(steps):
    return sum(1 if row["kind"] == "generation" else row["messages"] for row in steps)


def queue_position(summary, counts, rows):
    cut, mark, done = (counts[key] for key in ("cut", "mark", "done"))
    if (any(number is None or number < 0 for number in (cut, mark, done))
            or done > summary["steps"] or mark - cut < done or done == 0 and mark != cut):
        return None
    accepted = [row for row in rows if "message" not in row and row["step"] <= done]
    if accepted and (accepted[-1].get("kind") != "generation"
                     or any(row.get("problem") for row in rows if row["step"] <= done)
                     or mark - cut < _minimum_posts(accepted)):
        return None
    return {"mark": mark, "done": done}


def counters_continue(previous, current, rows):
    old_mark, old_done = previous["mark"], previous["done"]
    mark, done = current["mark"], current["done"]
    # The released accept writer advances both counters in the same saved record.
    if done <= old_done:
        return done == old_done and mark == old_mark
    accepted = (row for row in rows if "message" not in row and old_done < row["step"] <= done)
    return mark - old_mark >= _minimum_posts(accepted)


def _continues_boundary(previous, saved, queue, counts, rows, scene_digest):
    if saved is not None and not counters_continue(saved, counts, rows):
        return False
    if previous is None:
        return True
    if queue is not None and queue == previous["queue"]:
        return counters_continue(previous, counts, rows)
    if saved is not None and saved.get("scene_sha256") != scene_digest:
        return False
    if counts["mark"] <= previous["mark"] or previous["landed"] == previous["mark"]:
        return True
    # A different backlog can cross a waiting boundary only with new acceptance of this scene revision.
    return saved is not None and saved["mark"] <= previous["mark"]


def bind(plan, mapper, campaign, source, summary, counts, messages, previous, boundaries, queue, queue_progress):
    offered = []
    disputed = False
    source_scenes = defaultdict(list)
    for row in mapper.m["scenes"]:
        if row.get("campaign") == campaign.v1_id:
            source_scenes[row.get("identity")].append(row)
    responses = response_files(plan, campaign)
    for scene in campaign.scenes:
        history = scene.history.source
        matches = source_scenes.get(history.scene_id, ())
        if scene.ref not in plan.scene_mapping or not history.scene_id or len(matches) != 1:
            continue
        posts = original_posts(scene.original)
        if not _within_bounds(counts, summary, messages, posts):
            continue
        header, body = parse_frontmatter(decode_v1_text(scene.original))
        physical, _ = parse_posts(body, scene.stage_players)
        proof = accepted_responses(scene, physical, counts["mark"], campaign, mapper, responses)
        if proof is None or (counts["mark"] > counts["cut"] and (
                matches[0].get("authorship") != "resolved" or
                not _tracked_acceptance(header, physical, counts, messages, proof))):
            disputed = True
            continue
        prior = boundaries.get(history.scene_id)
        saved = queue_progress["scenes"].get(history.scene_id)
        if ((saved is None and queue_progress["disputed"])
                or not _continues_boundary(prior, saved, queue, counts, messages, history.sha256)):
            disputed = True
            continue
        row = {"campaign": campaign.v1_id, "replay_sha256": source.sha256, "scene_path": history.path,
               "scene_sha256": history.sha256, "identity": history.scene_id}
        binding = {**row, "chat": str(scene.ref), "landed": len(posts), "size": history.size,
                   "notice": {"pending": len(posts) > counts["mark"] + max(counts["staged"], 0), "gone": False}}
        binding["responses"] = proof or None
        offered.append((row, binding))
    choice = next((value for value in mapper.sel.replay_bindings if value["campaign"] == campaign.v1_id), None)
    if choice is not None:
        match = next((binding for row, binding in offered if row == choice), None)
        if match is None:
            raise ImportRefused("The replay or qualified scene changed. Review a fresh assignment.", "stale_replay_binding")
        return match, None, (match,)
    if previous is not None:
        prior = {"responses": None, **previous}
        match = next((binding for _, binding in offered if binding == prior), None)
        if match is not None:
            return match, None, (match,)
    plan.replay_candidates.extend(row for row, _ in offered)
    problem = "replay_acceptance_unverified" if disputed and not offered else "replay_binding_required"
    return None, problem, tuple(binding for _, binding in offered)



def _tracked_acceptance(header, posts, counts, rows, proof):
    """Compare the claimed newly accepted range with V1's tracked trailing model groups."""
    try:
        sizes = [int(token) for token in header.get("turn_sizes", "").split(",") if token.strip()]
    except ValueError:
        return False
    if not sizes or min(sizes) <= 0:
        return False
    blocks = [post.index for post in posts if post.role == "assistant" and post.speaker not in SYNTHETIC]
    first = len(blocks) - sum(sizes)
    cut, mark = counts["cut"], counts["mark"]
    if first < 0 or first and blocks[first - 1] >= cut:
        return False
    completed = 0
    last_end = None
    split_links = {tuple(pair) for pair in proof.get("splits", ())}
    split_at = {index: pair for pair in split_links for index in pair}
    continuations = dict(proof.get("continuations", ()))
    if (any(left < cut <= right for left, right in split_links) or
            any(roll is not None and roll < cut <= after for after, roll in continuations.items())):
        return False
    for size in sizes:
        group = tuple(blocks[first:first + size])
        start, end = group[0], group[-1]
        first += size
        if end < cut:
            continue
        if start >= mark:
            break
        if start < cut or end >= mark:
            return False
        witnessed = {split_at[index] for index in group if index in split_at}
        if witnessed:
            if len(witnessed) != 1:
                return False
            (pair,) = witnessed
            if group not in (pair, (pair[0],), (pair[1],)):
                return False
        if size != 1 and any(index in continuations for index in group):
            return False
        if (last_end, start) not in split_links:
            completed += 1
        last_end = end
    required = sum(row["step"] <= counts["done"] and "message" not in row
                   and row["kind"] in ("generation", "kept") for row in rows)
    return last_end == mark - 1 and completed == required


def _within_bounds(counts, summary, rows, posts):
    cut, mark, done, staged, staged_steps = (counts[key] for key in ("cut", "mark", "done", "staged", "staged_steps"))
    if (queue_position(summary, counts, rows) is None or staged is None or staged_steps is None
            or staged < 0 or staged_steps < 0 or mark + staged > len(posts)):
        return False
    steps = [row for row in rows if "message" not in row]
    pending = steps[done:]
    next_generation = next((index for index, row in enumerate(pending)
                            if row.get("kind") == "generation" and not row.get("problem")), None)
    if next_generation is None:
        return False
    known = {}
    pending_ids = set()
    pending_by_text = defaultdict(list)
    for row in rows:
        message = row.get("original")
        if row["step"] <= done:
            continue
        if mark > cut and row.get("problem"):
            return False
        if message is None:
            continue
        post_id = post_address(message.get("post_id"))
        if post_id is not None:
            pending_ids.add(post_id)
        key = (message["speaker"] or None, message["content"], bool(message.get("excluded")))
        pending_by_text[key].append((post_id, message))
    for ordinal, post in enumerate(posts):
        post_id = post_address(post.post_id)
        key = (post.speaker, post.content, post.excluded)
        if cut <= ordinal < mark and any((post_id is None or original_id is None) and _same_material(message, post)
                                        for original_id, message in pending_by_text.get(key, ())):
            return False
        if post_id is None:
            continue
        if post_id in pending_ids and not mark <= ordinal < mark + staged:
            return False
        identity = (post.speaker, post.role, post.content, post.excluded, post.response)
        if post_id in known and known[post_id] != identity:
            return False
        known[post_id] = identity
    if staged == 0:
        return staged_steps == 0
    if staged_steps <= 0 or staged_steps != next_generation:
        return False
    leading = pending[:staged_steps]
    if any(row.get("kind") not in ("kept", "verbatim") or row.get("problem") for row in leading):
        return False
    positions = {step["step"] for step in leading}
    expected = [row.get("original") if not row.get("problem") else None
                for row in rows if "message" in row and row["step"] in positions]
    return (len(expected) == staged and all(message is not None and _same_post(message, post)
                                          for message, post in zip(expected, posts[mark:mark + staged], strict=True)))


def _same_post(message, post):
    identity = post_address(message.get("post_id"))
    # The tagged stage writer gives an older unkeyed original a fresh UUID.
    same_id = (re.fullmatch(r"[0-9a-f]{32}", post.post_id or "") is not None
               if identity is None else identity == post.post_id)
    return same_id and _same_material(message, post)


def _same_material(message, post):
    return (message["content"] == post.content and (message["speaker"] or None) == post.speaker
            and (post.marker not in RESERVED_LABELS or message["role"] == post.role)
            and bool(message.get("excluded")) == post.excluded
            and all(message.get(key) == post.response.get(key) for key in RESPONSE_FIELDS))
