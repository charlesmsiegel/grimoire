"""Historical campaign weather, with the 0.2.1 reader's repairs kept in memory."""
from __future__ import annotations

from collections import Counter
import json
import re

from .continuity import DecisionObject

WEATHER, CLIMATE = "weather_history", "campaign_climate"
LIVE = {WEATHER: "resume_weather", CLIMATE: "apply_campaign_climate"}
FILTERS = {"weather": ("manual", "extractor", "other"), "climate": ("configured", "unset")}
BLOCKS = ("dawn", "morning", "afternoon", "evening", "night")
AXES = ("condition", "temperature", "wind")
_FIELDS = {"id", "tiebreak", "note", "seq", "source", "set_at", "from", "to", "from_fixed", "to_fixed",
           "suppress", *AXES}
_DEFAULT = "_default"


def _text(value):
    return isinstance(value, str) and not re.search(r"[\ud800-\udfff]", value)


def _valid_id(value):
    return _text(value) and re.fullmatch(r"[A-Za-z0-9._-]+", value) and value.strip(".")


def _generated(key, index, taken):
    clean = re.sub(r"[^A-Za-z0-9._-]+", "-", key) or "loc"
    stem = candidate = f"ovr-{clean}-{index}"
    suffix = 2
    while candidate in taken:
        candidate = f"{stem}-{suffix}"
        suffix += 1
    return candidate


def _ordinal(pair):
    if isinstance(pair, list) and len(pair) == 2 and all(type(n) is int for n in pair):
        return pair[0] * len(BLOCKS) + pair[1]
    return None


def _normalize(key, index, record, ids, taken):
    ident = record.get("id")
    collision = _valid_id(ident) and ids[ident] > 1
    repaired = False
    if not _valid_id(ident) or collision or ident in taken:
        ident = _generated(key, index, taken)
        repaired = True
    taken.add(ident)
    row = {"location": key, "id": ident}
    tie = record.get("tiebreak")
    if not _text(tie) or not tie or collision:
        tie = ident
        repaired = True
    row["tiebreak"] = tie
    for name in ("note", "set_at"):
        value = record.get(name, "")
        if not _text(value):
            value, repaired = "", True
        row[name] = value
    seq = record.get("seq", 0)
    if type(seq) is not int:
        seq = 0
        repaired = True
    row["seq"] = seq
    for field in ("from", "to", "source", *AXES):
        if field in record:
            value = record[field]
            if _text(value) or field == "to" and value is None:
                row[field] = value
            else:
                repaired = True
    source = row.get("source")
    row["status"] = source if source in ("manual", "extractor") else "other"
    if "suppress" in record:
        raw = record["suppress"]
        clean = [axis for axis in raw if axis in AXES] if isinstance(raw, list) else []
        if clean:
            row["suppress"] = clean
        if clean != raw or any(row.get(axis) for axis in clean):
            repaired = True
    start = _ordinal(record.get("from_fixed"))
    end = _ordinal(record.get("to_fixed"))
    if start is None or record.get("to_fixed") is not None and (end is None or end <= start):
        return None, True
    for bound in ("from_fixed", "to_fixed"):
        if bound in record:
            point = record[bound]
            if point is not None and not 0 <= point[1] < len(BLOCKS):
                # V1 still interprets out-of-range indices as offsets from dawn.
                point = list(divmod(_ordinal(point), len(BLOCKS)))
                repaired = True
            row[bound] = point
    if not row.get("suppress") and not any(row.get(axis) for axis in AXES):
        repaired = True
    return row, repaired or bool(record.keys() - _FIELDS)


def _spans(doc):
    rows, issues, taken = [], [], set()
    for number, (key, records) in enumerate(doc.items(), 1):
        if not _text(key) or not key or key in doc.duplicates or not isinstance(records, list):
            issues.append(f"location {number}")
            continue
        ids = Counter(r["id"] for r in records if isinstance(r, dict) and _valid_id(r.get("id")))
        seen = set()
        for index, record in enumerate(records):
            spot = f"location {number} span {index + 1}"
            if not isinstance(record, DecisionObject) or record.duplicates:
                issues.append(spot)
                continue
            # V1 collapses identical payloads before assigning missing or collided IDs.
            try:
                fingerprint = json.dumps({k: v for k, v in record.items() if k != "id"},
                                         sort_keys=True, allow_nan=False)
            except (ValueError, RecursionError):
                issues.append(spot)
                continue
            if fingerprint in seen:
                issues.append(spot + " (duplicate)")
                continue
            seen.add(fingerprint)
            row, repaired = _normalize(key, index, record, ids, taken)
            if repaired:
                issues.append(spot)
            if row is not None:
                rows.append(row)
    return rows, issues


def project(family, doc):
    if family == WEATHER:
        return _spans(doc)
    if "default_climate" in doc.duplicates:
        return [], ["duplicate climate selection"]
    wanted = doc.get("default_climate", "")
    if not _text(wanted):
        return [], ["invalid climate selection"]
    issues = ["unknown climate fields"] if doc.keys() - {"default_climate"} else []
    return [{"id": wanted, "status": "configured" if wanted else "unset"}], issues


def for_display(rows):
    """Only after precedence is resolved, protect large integers from browser rounding."""
    for row in rows:
        if abs(row["seq"]) >= 2**53:
            row["seq"] = str(row["seq"])
        for bound in ("from_fixed", "to_fixed"):
            point = row.get(bound)
            if point and abs(point[0]) >= 2**53:
                row[bound] = [str(point[0]), point[1]]


def preview(rows, day, block, location):
    moment = day * len(BLOCKS) + BLOCKS.index(block)
    result = {axis: None for axis in AXES}
    ranks = {}
    for row in rows:
        if row["location"] not in (_DEFAULT, location) or moment < _ordinal(row["from_fixed"]):
            continue
        end = _ordinal(row.get("to_fixed"))
        if end is not None and moment >= end:
            continue
        rank = ({"manual": 2, "extractor": 1}.get(row["status"], 0), row["location"] != _DEFAULT,
                row["seq"], row["set_at"], row["tiebreak"])
        for axis in AXES:
            if axis in ranks and ranks[axis] >= rank:
                continue
            suppressed = axis in row.get("suppress", ())
            if suppressed or row.get(axis):
                ranks[axis] = rank
                result[axis] = {"mode": "suppress" if suppressed else "set", "id": row["id"],
                                "location": row["location"], "value": None if suppressed else row[axis]}
    return result
