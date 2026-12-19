"""Historical campaign choices. No current V2 decisions are made here."""
from __future__ import annotations

import json
import re

from .continuity import DecisionObject

PROGRESS = "greeting_progress"
NOTICES = "notice_history"
RULES = "context_rules"
HOLDS = "world_update_holds"
MARKS = ("played", "completed", "skipped")
FILTERS = {"played": MARKS, "notices": ("event", "holiday", "unknown"),
           "pins": ("pin", "exclude"), "sync_pins": ("held", "released")}
_TARGETS = ("characters", "pcs", "lore", "locations", "items", "groups", "creatures")


def _safe(value):
    try:
        json.dumps(value, ensure_ascii=False, allow_nan=False).encode()
    except (ValueError, RecursionError):
        return False
    return True


def _progress(doc):
    rows, issues = [], []
    for number, (section, ids) in enumerate(doc.items(), 1):
        if section not in MARKS or section in doc.duplicates or not isinstance(ids, list):
            issues.append(f"greeting section {number}")
            continue
        seen = set()
        for index, gid in enumerate(ids, 1):
            if not isinstance(gid, str) or not gid.strip() or not _safe(gid):
                issues.append(f"{section} {index}")
            elif gid not in seen:
                rows.append({"id": gid, "status": section})
                seen.add(gid)
    return rows, issues


def _notice(key, value):
    kind, _, rest = key.partition(":")
    day, _, subject = rest.partition(":")
    known = kind in ("event", "holiday") and re.fullmatch(r"-?[0-9]+", day) and subject.strip()
    row = {"id": key, "status": kind if known else "unknown"}
    if known:
        row.update(day=day, subject=subject)
    bad = not known
    for field in ("scene", "noticed_at"):
        if isinstance(value.get(field), str):
            row[field] = value[field]
        else:
            bad = True
    return row, bad or bool(value.keys() - {"scene", "noticed_at"})


def _rule(key, value):
    ref = value.get("ref")
    mode, scope = value.get("mode"), value.get("scope")
    if not isinstance(ref, str) or mode not in FILTERS["pins"] or scope not in ("campaign", "scene"):
        return None, True
    kind, _, target = ref.partition(":")
    if kind not in _TARGETS or not target.strip():
        return None, True
    row = {"id": key, "ref": ref, "status": mode, "scope": scope}
    bad = bool(value.keys() - {"ref", "mode", "scope", "sid", "created", "ttl_posts", "created_posts"})
    for field in ("ttl_posts", "created_posts"):
        count = value.get(field, 0)
        valid = type(count) is int and count >= 0
        bad |= not valid
        row[field] = count if valid else 0
    for field in ("sid", "created"):
        text = value.get(field, "")
        bad |= not isinstance(text, str)
        row[field] = text if isinstance(text, str) else ""
    return row, bad or (scope == "scene" and not row["sid"].strip())


def _hold(key, value):
    if type(value) is not bool:
        return None, True
    kind, _, target = key.partition("/")
    return {"id": key, "status": "held" if value else "released"}, not kind or not target


_READERS = {RULES: _rule, NOTICES: _notice, HOLDS: _hold}
FAMILIES = frozenset({PROGRESS, *_READERS})


def project(family, doc):
    if family == PROGRESS and isinstance(doc, list):
        doc = DecisionObject([("played", doc)])
    if not isinstance(doc, DecisionObject):
        raise ValueError("Expected campaign choices")
    if family == PROGRESS:
        return _progress(doc)
    rows, issues = [], []
    for index, (key, value) in enumerate(doc.items(), 1):
        if (key in doc.duplicates or not _safe([key, value])
                or family != HOLDS and (not isinstance(value, DecisionObject) or value.duplicates)):
            issues.append(f"record {index}")
            continue
        row, bad = _READERS[family](key, value)
        if bad or not key.strip():
            issues.append(f"record {index}")
        if row:
            rows.append(row)
    return rows, issues


def preview(rows, scene, posts):
    """Resolve V1 overrides in file order before filtering the displayed rows."""
    selected = {}
    for row in rows:
        ref = row["ref"]
        row["effect"] = "shadowed"
        if row["scope"] == "campaign":
            selected.setdefault(ref, row)
        elif row["sid"] != scene:
            row["effect"] = "other scene"
        else:
            ttl = row["ttl_posts"]
            if ttl:
                row["remaining"] = min(ttl, ttl - (posts - row["created_posts"]))
                if row["remaining"] <= 0:
                    row["effect"] = "expired"
                    continue
            selected[ref] = row
    for row in selected.values():
        row["effect"] = "selected"
