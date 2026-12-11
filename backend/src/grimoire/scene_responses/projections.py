"""Audience-safe comparison of candidate parts at their displayed history depth."""
from __future__ import annotations

from .selection import _visible_segments


def visible_candidate(variant, *, rules=None, ordinals=(), total=0):
    out = {k: variant[k] for k in ("id", "status", "guidance", "model", "connection", "created",
                                     "parent", "extends", "mode") if k in variant}
    made_by = variant.get("made_by")
    if isinstance(made_by, dict):
        out["made_by"] = {k: made_by[k] for k in ("kind", "phase", "mode", "guidance", "key")
                          if isinstance(made_by.get(k), str)}
    if isinstance(variant.get("handoff"), str):
        out["handoff"] = variant["handoff"]
    parts = variant.get("segments") or variant.get("posts") or [variant]
    if not all(isinstance(p, dict) and isinstance(p.get("content"), str) for p in parts):
        parts = []
    visible = []
    for index, part in enumerate(_visible_segments(parts)):
        if not part["content"]:
            continue
        slot = ordinals[min(index, len(ordinals) - 1)] if ordinals else 0
        row = {"content": part["content"], "index": index, "speaker": None if part["hidden_label"] else part.get("speaker")}
        # A regular edit must not replace a hidden comment with its truncated visible projection.
        if part["content"] == parts[index]["content"].strip() and not part["hidden_label"]:
            row["raw"] = parts[index]["content"]
        if rules:
            post = {**part, "connection": part.get("connection", variant.get("connection")), "role": "assistant"}
            row["content"] = rules.run(post, "display", max(0, total - 1 - slot))[0]
        visible.append(row)
    out["parts"] = visible
    out["content"] = "\n\n".join(p["content"] for p in visible)
    if "segments" in variant:
        out["segments"] = [{"speaker": p["speaker"], "content": p["content"]} for p in visible]
    return out
