"""Resolve a tagged V1 alternate set against the generation actually present in its scene."""
from __future__ import annotations

import hashlib
import json

from grimoire.migrate_v1._scenes import match_name, parse_posts

TRANSITION = "\u2063Scene"
SYNTHETIC = {TRANSITION, "\u2063Roll", "\u2063Note"}


def variant_id(segments):
    return hashlib.sha256(json.dumps(segments, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


def _segments(value):
    if not isinstance(value, list):
        return None
    result = []
    for item in value:
        if not isinstance(item, dict) or not isinstance(item.get("content"), str):
            return None
        speaker = item.get("speaker")
        if speaker is not None and not isinstance(speaker, str):
            return None
        content = item["content"].strip()
        if not content:
            continue
        label = speaker or "Grimoire"
        if label in ("You", "Grimoire") or len(label) > 64 or any(c in label for c in "*\n\r"):
            label = "Grimoire"
        parsed, _ = parse_posts(f"**{label}:** {content}\n", [])
        if len(parsed) != 1 or parsed[0].role != "assistant" or parsed[0].speaker in SYNTHETIC:
            return None
        segment = {"speaker": parsed[0].speaker, "content": parsed[0].content}
        if isinstance(item.get("connection"), str) and item["connection"]:
            segment["connection"] = item["connection"]
        result.append(segment)
    return result or None


def _same(left, right):
    return len(left) == len(right) and all(
        a["speaker"] == b["speaker"] and a["content"] == b["content"] and
        (not a.get("connection") or not b.get("connection") or a["connection"] == b["connection"])
        for a, b in zip(left, right))


def _model(row):
    return row["role"] == "assistant" and row.get("speaker") not in SYNTHETIC


def _before_transitions(posts, end):
    while end and posts[end - 1].get("speaker") == TRANSITION:
        end -= 1
    return end


def _slot(posts, sizes):
    end = _before_transitions(posts, len(posts))
    start = end
    while start and _model(posts[start - 1]):
        start -= 1
    try:
        bounds = [int(s.strip()) for s in (sizes or "").split(",") if s.strip()]
    except (AttributeError, ValueError):
        bounds = []
    if bounds and min(bounds) > 0:
        if sum(bounds) > sum(_model(p) for p in posts[:end]) or bounds[-1] > end - start:
            return None, end, None
        start = end - bounds[-1]
    if start == end:
        return None, end, None
    return _before_transitions(posts, start), end, start


def resolve_runs(source, posts, turn_sizes, seated_players):
    """Retain the first replay-equivalent run in source encounter order, exactly as at 0.2.1."""
    if not isinstance(source, dict) or not isinstance(source.get("runs"), list):
        return None
    anchor, end, start = _slot(posts, turn_sizes)
    key = source.get("anchor")
    if type(key) is not int or key not in (anchor, end):
        return None
    live = posts[start:end] if key == anchor and start is not None else None
    variants, comparable = [], []
    for run in source["runs"]:
        segments = _segments(run.get("segments")) if isinstance(run, dict) else None
        if not segments:
            continue
        replayed = [{**s, "speaker": None} if s["speaker"] and match_name(s["speaker"], seated_players)
                    else s for s in segments]
        if any(_same(other, replayed) for other in comparable):
            continue
        comparable.append(replayed)
        variants.append({**run, "id": variant_id(segments), "segments": replayed, "status": "complete"})
    if not variants:
        return None
    active = None
    hint, model = source.get("next_guidance", ""), source.get("next_model", "")
    if live:
        normalized = [{"speaker": p.get("speaker"), "content": p["content"],
                       **({"connection": p["connection"]} if p.get("connection") else {})} for p in live]
        active = next((i for i, run in enumerate(comparable) if _same(run, normalized)), None)
        if active is None:
            variants.append({"id": variant_id(normalized), "segments": normalized, "guidance": hint,
                             "model": model, "status": "complete"})
            active = len(variants) - 1
        elif hint or model:
            variants[active].update(guidance=hint, model=model)
    while len(variants) > 8:
        index = 1 if active == 0 else 0
        variants.pop(index)
        if active is not None and active > index:
            active -= 1
    return {"id": "legacy", "kind": "legacy", "active": variants[active]["id"] if active is not None else None,
            "ordinals": list(range(start, end)) if live else [], "anchor": key, "variants": variants,
            "next_guidance": "" if live else hint, "next_model": "" if live else model}
