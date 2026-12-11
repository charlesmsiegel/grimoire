"""Resolve the three imported standing sections. Inspector labels never enter generation text."""
from __future__ import annotations

import json
from grimoire.scene_material import read_file
from grimoire.scene_responses.library import source_files

CATALOG = {"world_default_prompt": ("world_default", "World default prompt"),
           "campaign_default_prompt": ("campaign_default", "Campaign default prompt"),
           "scene_focus": ("focus", "Scene focus")}


def describe(store, history, record, owner):
    enabled = record.extra.get("prompt_layout", {}).get("enabled") is True
    sources = source_files(store, history, owner, record) if enabled else {}
    pin = sources.get("prompt_layout.json")
    entries = []
    if pin:
        try:
            doc = json.loads(read_file(store, pin, owner))
        except (ValueError, RecursionError):
            doc = {}
        if isinstance(doc, dict) and isinstance(doc.get("sections"), list):
            entries = doc["sections"]
    seen, order = {}, []
    for row in entries:
        if not isinstance(row, dict):
            continue
        sid = row.get("id")
        if not isinstance(sid, str) or sid not in CATALOG or sid in seen:
            continue
        label = row.get("label")
        seen[sid] = {"level": CATALOG[sid][0], "enabled": row.get("enabled") is not False,
                     "label": (label.strip()[:60] if isinstance(label, str) else "") or CATALOG[sid][1]}
        order.append(sid)
    prior = None
    for sid, (level, label) in CATALOG.items():
        if sid not in seen:
            order.insert(0 if prior is None else order.index(prior) + 1, sid)
            seen[sid] = {"level": level, "enabled": True, "label": label}
        prior = sid
    return {"enabled": enabled, "sections": [seen[sid] for sid in order]}
