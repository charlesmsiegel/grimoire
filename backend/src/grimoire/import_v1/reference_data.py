"""Project portable V1 reference data without loading providers or calendar code."""
from __future__ import annotations

import json
import math
import re

from grimoire.migrate_v1._text import parse_frontmatter, safe_id

from . import preserved_files
from .continuity import DecisionObject

LIBRARY = "library:v1-reference"
STYLE, PRICING, CHORES = "custom_style", "model_rates", "chore_dismissals"
TAGS, CALENDAR = "world_tags", "world_calendar"
ROOT_FILES = {"pricing.json": PRICING, "chores.json": CHORES}
WORLD_FILES = {"tags.md": TAGS, "calendar.json": CALENDAR}
LIBRARY_KINDS = {STYLE, PRICING, CHORES, preserved_files.CONFIG, preserved_files.PLUGIN,
                 preserved_files.source_editions.LIBRARY}
PENDING = {**preserved_files.PENDING, STYLE: "apply_custom_style", PRICING: "use_custom_prices", CHORES: "restore_dismissals",
           TAGS: "resolve_world_tags", CALENDAR: "use_world_calendar"}
_RATES = ("prompt_usd_per_1k", "completion_usd_per_1k", "cache_read_usd_per_1k", "cache_write_usd_per_1k")
_CAMPAIGN = {"unreviewed", "open-scenes", "sheets", "anchors", "taglines", "avatars", "cover", "owed",
             "continuity-overlaps", "continuity-closures"}
_CHORES = _CAMPAIGN | {"world-describe", "world-taglines", "world-anchors", "world-avatars", "world-covers",
                       "world-subjects", "unpriced", "unpriced-models", "embeddings"}


def coordinate(path):
    parts = path.split("/")
    if family := preserved_files.coordinate(parts):
        return family
    if len(parts) == 1:
        return ROOT_FILES.get(path.lower())
    if len(parts) == 3 and parts[0] == "worlds":
        return WORLD_FILES.get(parts[2].lower())
    if len(parts) == 2 and parts[0].lower() == "styles" and parts[1].lower().endswith(".md"):
        if safe_id(parts[1][:-3]):
            return STYLE
    return None


def _text(value):
    return isinstance(value, str) and not re.search(r"[\ud800-\udfff]", value)


def _rate(value):
    if type(value) in (str, int, float):
        try:
            rate = float(value)
            if math.isfinite(rate) and rate >= 0:
                return rate
        except (ValueError, OverflowError):
            pass
    return None


def _pricing(doc):
    table = {}
    partial = bool(doc.duplicates)
    for key, item in doc.items():
        if (not _text(key) or key in doc.duplicates or len(table) >= 500
                or not isinstance(item, DecisionObject) or item.duplicates):
            partial = True
            continue
        rates = {k: rate for k in _RATES if (rate := _rate(item.get(k))) is not None}
        if not all(k in rates for k in _RATES[:2]):
            partial = True
            continue
        partial |= rates.keys() != item.keys()
        table[key] = rates
    return table, partial


def rate_for(rows, model):
    """The historical table alone. Provider-specific rates remain device-local."""
    table = {r["id"]: r for r in rows}
    if model:
        if model in table:
            return table[model]
        prefix = max((k for k in table if k.endswith("*") and model.startswith(k[:-1])), key=len, default=None)
        if prefix:
            return table[prefix]
    return table.get("")


def _chores(doc):
    ignored = doc.get("ignored", [])
    if not isinstance(ignored, list) or "ignored" in doc.duplicates:
        raise ValueError
    ids = []
    for value in ignored:
        if _text(value):
            campaign, _, chore = value.rpartition(":")
            if value in _CHORES or safe_id(campaign) and chore in _CAMPAIGN:
                ids.append(value)
    return {"ignored": sorted(set(ids))}, bool(doc.keys() - {"ignored"}) or len(ids) != len(ignored)


def _day_count(value, warning):
    default = 7 if warning else 30
    try:
        if type(value) not in (str, int, float):
            raise ValueError
        n = int(value)
        if n < 0 or n == 0 and not warning:
            raise ValueError
        return (min(365, n) if warning else n), False
    except (TypeError, ValueError, OverflowError):
        return default, True


def _integer_field(value):
    if type(value) not in (str, int, float):
        return False
    try:
        int(value)
        return True
    except (ValueError, OverflowError):
        return False


def _holiday(item):
    if not isinstance(item, DecisionObject) or item.duplicates:
        return False
    if not _text(item.get("name")) or not item["name"].strip():
        return False
    if not (_text(item.get("month")) or type(item.get("month")) is int):
        return False
    if item.keys() == {"name", "month", "day"}:
        return _integer_field(item["day"])
    return (item.keys() == {"name", "month", "nth", "weekday"}
            and _integer_field(item["nth"]) and _integer_field(item["weekday"]))


def _block(value, primary):
    block = {"provider": "gregorian", "region": "US", "custom_holidays": [], "anchor": None}
    if value is None:
        return block if primary else None, False
    if not isinstance(value, DecisionObject):
        return None, True
    if not value and not primary:
        return None, False
    partial = bool(value.duplicates or value.keys() - block.keys())
    for key in ("provider", "region"):
        if key in value:
            if key in value.duplicates or not _text(value[key]):
                return None, True
            block[key] = value[key]
    anchor = value.get("anchor")
    if anchor is not None:
        if ("anchor" not in value.duplicates and isinstance(anchor, DecisionObject) and not anchor.duplicates
                and anchor.keys() == {"native", "gregorian"} and all(_text(v) for v in anchor.values())):
            block["anchor"] = anchor
        else:
            partial = True
    holidays = value.get("custom_holidays", [])
    if not isinstance(holidays, list) or "custom_holidays" in value.duplicates:
        return block, True
    block["custom_holidays"] = [item for item in holidays if _holiday(item)]
    return block, partial or len(block["custom_holidays"]) != len(holidays)


def _calendar(doc):
    result = {}
    partial = bool(doc.duplicates)
    for key in ("primary", "secondary"):
        if key in doc.duplicates:
            raise ValueError
        result[key], bad = _block(doc.get(key), key == "primary")
        if key == "primary" and result[key] is None:
            raise ValueError
        partial |= bad
    for key, default in (("stale_after_days", 30), ("warn_days", 7)):
        value = doc.get(key, default) if key not in doc.duplicates else default
        result[key], bad = _day_count(value, key == "warn_days")
        partial |= bad
    confirmed = doc.get("confirmed", False)
    result["confirmed"] = bool(confirmed) if "confirmed" not in doc.duplicates else False
    return result, partial or type(confirmed) is not bool or bool(doc.keys() - result.keys())


def _markdown(family, path, text):
    # A copied V1 connection can have a perfectly ordinary Markdown filename.
    # Inspect every declaration before duplicate keys collapse in parse_frontmatter.
    for line in text.lstrip("\ufeff").splitlines():
        key, colon, _ = line.partition(":")
        if colon and key.strip().casefold() in {"api_key", "openrouter_key"}:
            raise ValueError("Connection fields cannot be transferred as reference text")
    meta, body = parse_frontmatter(text)
    header = text.partition("\n")[2] if text.startswith("---\n") else ""
    lines = header.split("\n")
    end = lines.index("---") if "---" in lines else None
    fields = [line for line in lines[:end] if line.strip()]
    partial = text.startswith("---\n") and (end is None or len(meta) != len(fields) or "" in meta)
    if family == TAGS:
        return [{"id": k, "label": v} for k, v in meta.items()], partial or bool(body.strip())
    ident = path.rsplit("/", 1)[1][:-3]
    tags = [tag.strip() for tag in meta.get("tags", "").split(",") if tag.strip()]
    style = {"id": ident, "name": meta.get("name", ident), "description": meta.get("description", ""),
             "tags": tags, "built_in": False}
    return [{"meta": style, "body": body}], partial or bool(meta.keys() - {"name", "description", "tags"})


def project(family, path, data):
    """Return reader rows, review flag and the only bytes eligible for publication."""
    text = data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    if family in (STYLE, TAGS):
        rows, partial = _markdown(family, path, text)
        return rows, partial, data
    doc = json.loads(text, object_pairs_hook=DecisionObject)
    if not isinstance(doc, DecisionObject):
        raise ValueError
    safe, partial = {PRICING: _pricing, CHORES: _chores, CALENDAR: _calendar}[family](doc)
    if family == PRICING:
        rows = [{"id": k, "rates": v} for k, v in safe.items()]
    elif family == CHORES:
        rows = [{"id": k} for k in safe["ignored"]]
    else:
        rows = [safe]
    if partial:
        data = json.dumps(safe, allow_nan=False, ensure_ascii=False).encode()
    return rows, partial, data
