"""Read the portable part of the released Tracker's index and snapshots."""

from dataclasses import dataclass
from datetime import datetime
import json
import re

from grimoire.migrate_v1._layout import TRACKER_KEY as KEY, TRACKER_IDENTITY as ID

DIGEST = re.compile(r"[0-9a-f]{64}")
FIELDS_DIGEST = re.compile(r"[0-9a-f]{16}")
FIELD = re.compile(r"(?:[a-z][a-z0-9_]{0,31}|expression-outfit|expression-mood)")
ACTOR = re.compile(r"(?:characters|pcs):[^/\\:\x00-\x1f\x7f]+")
SOURCE_ID = re.compile(r"[^/\\:\x00-\x1f\x7f]+")
EXPRESSION_ID = re.compile(r"[a-z][a-z0-9_-]{0,63}")
EXPRESSION_RESERVED = re.compile(r"(?:con|prn|aux|nul|(?:com|lpt)[1-9])")
EXPRESSION_FIELDS = {"expression-outfit", "expression-mood"}
INDEX_FIELD_BYTES = 48 * 1024
FLAGS = ("upstream_changed", "text_changed")
STATUSES = ("ok", "pending", "failed")
REASONS = {
    "interrupted": "interrupted",
    "the scene was replaced before the update started": "scene_replaced",
    "the update could not be started": "update_not_started",
}
EXPRESSION_REASONS = {
    "No valid selection was returned",
    "Historical actor version is no longer available",
    "Historical sprite collection changed before publication",
}


@dataclass(frozen=True)
class IndexProjection:
    entries: dict
    state: str
    original_allowed: bool
    omissions: tuple[str, ...] = ()
    scope_omitted: bool = False
    unknown: frozenset[str] = frozenset()


@dataclass(frozen=True)
class SnapshotProjection:
    body: dict | None
    original_allowed: bool
    omissions: tuple[str, ...] = ()


def _decode(raw):
    if raw is None:
        return None, False
    unambiguous = True

    def object_pairs(pairs):
        nonlocal unambiguous
        obj = dict(pairs)
        unambiguous &= len(obj) == len(pairs)
        return obj

    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=object_pairs), unambiguous
    except (ValueError, RecursionError):
        return None, False


def _pattern(value, pattern):
    return isinstance(value, str) and pattern.fullmatch(value) is not None and _text(value)


def _text(value):
    if not isinstance(value, str):
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _actor(value):
    return _pattern(value, ACTOR) and value.split(":", 1)[1] not in (".", "..")


def _source_id(value):
    return _pattern(value, SOURCE_ID) and value == value.rstrip(". ")


def _expression_id(value):
    return _pattern(value, EXPRESSION_ID) and not EXPRESSION_RESERVED.fullmatch(value)


def _field_pair(row):
    return isinstance(row, list) and len(row) >= 2 and _actor(row[0]) and _pattern(row[1], FIELD)


def _strict_value(value):
    return _text(value) or isinstance(value, list) and all(_text(item) for item in value)


def _change(row):
    return (_field_pair(row) and len(row) == 3 and
            (row[2] is None or (_expression_id(row[2]) if row[1] in EXPRESSION_FIELDS else _strict_value(row[2]))))


def _touched(row):
    return _field_pair(row) and len(row) == 2


def _items(rows, check):
    return [row for row in rows if check(row)] if isinstance(rows, list) else []


def _listed(raw, field, check):
    return field not in raw or isinstance(raw[field], list) and all(check(row) for row in raw[field])


def _bounded_entries(rows):
    shown = []
    size = 0
    for row in rows:
        width = len(json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode())
        if size + width <= INDEX_FIELD_BYTES:
            shown.append(row)
            size += width
    return shown, len(rows) - len(shown)


def _recorded(entry, actors):
    flag_values = entry.get("flags")
    flags = {flag: flag_values.get(flag) is True if isinstance(flag_values, dict) else False for flag in FLAGS}
    status = entry["status"]
    error = entry.get("error")
    reason = REASONS.get(error, "source_diagnostic_omitted") if isinstance(error, str) else None
    touched = []
    for pair in _items(entry.get("touched"), _touched):
        if pair not in touched:
            touched.append(pair)
    changes = _items(entry.get("changed"), _change)
    scope_omitted = False
    if actors is not None:
        selected_changes = [row for row in changes if row[0] in actors]
        selected_touched = [row for row in touched if row[0] in actors]
        scope_omitted = len(selected_changes) != len(changes) or len(selected_touched) != len(touched)
        changes, touched = selected_changes, selected_touched
    changes, lost_changes = _bounded_entries(changes)
    touched, lost_touched = _bounded_entries(touched)
    omitted = {name: count for name, count in (("changed", lost_changes), ("touched", lost_touched)) if count}
    result = {"recorded_status": status, "display_status": "failed" if status == "pending" else status,
              "evidence": "recorded", "reason": "interrupted" if status == "pending" else reason,
              "flags": flags, "changed": changes, "touched": touched, **({"omitted": omitted} if omitted else {})}
    return result, scope_omitted


def _entry_omissions(entry):
    checks = {
        "index_entry_metadata": entry.keys() <= {"status", "changed", "flags", "error", "touched", "flag_seq", "mark_gen"},
        "index_changes": _listed(entry, "changed", _change),
        "index_touched": _listed(entry, "touched", _touched),
        "index_diagnostic": "error" not in entry or isinstance(entry["error"], str) and entry["error"] in REASONS,
        "index_flags": "flags" not in entry or isinstance(entry["flags"], dict)
        and entry["flags"].keys() <= set(FLAGS) and all(type(flag) is bool for flag in entry["flags"].values()),
        "index_counters": all(counter not in entry or type(entry[counter]) is int for counter in ("flag_seq", "mark_gen")),
    }
    return {name for name, valid in checks.items() if not valid}


def _reconstructed():
    return {"recorded_status": None, "display_status": "ok", "evidence": "reconstructed", "reason": None,
            "flags": None, "changed": None, "touched": None}


def _version_one(doc, members):
    return doc.keys() <= members and type(doc.get("version")) is int and doc["version"] == 1


def read_index(raw, snapshot_stems, *, state="available", keys=None, actors=None):
    """Read recorded statuses independently of evidence from snapshot filenames."""
    if state not in ("available", "directory"):
        return IndexProjection({}, state, False)
    snapshots = {key for key in snapshot_stems if _pattern(key, KEY)}
    if keys is not None:
        snapshots.intersection_update(keys)
    doc, safe = _decode(raw)
    entries = doc.get("entries") if isinstance(doc, dict) else None
    if not isinstance(entries, dict):
        damaged = raw is not None or state == "directory"
        return IndexProjection({key: _reconstructed() for key in sorted(snapshots)},
                               "malformed" if damaged else "absent", False, ("index_envelope",) if damaged else ())
    omissions = set() if safe and _version_one(doc, {"version", "entries"}) else {"index_envelope"}
    rows, unknown = {}, set()
    scope_omitted = False
    for key, entry in entries.items():
        if not _pattern(key, KEY):
            omissions.add("index_entry_key")
        elif keys is not None and key not in keys:
            scope_omitted = True
        elif isinstance(entry, dict) and entry.get("status") in STATUSES:
            rows[key], omitted_actors = _recorded(entry, actors)
            scope_omitted |= omitted_actors
            omissions.update(_entry_omissions(entry))
        else:
            omissions.add("index_entry_status")
            unknown.add(key)
            if key in snapshots:
                rows[key] = _reconstructed()
    return IndexProjection(rows, "recorded", not omissions and not scope_omitted, tuple(sorted(omissions)),
                           scope_omitted, frozenset(unknown))


def _fields(raw):
    fields = {}
    for field, row in raw.items() if isinstance(raw, dict) else ():
        if not _pattern(field, FIELD) or not isinstance(row, dict):
            continue
        value = row.get("value")
        if field in EXPRESSION_FIELDS:
            if _expression_id(value) and row.get("aware") == "present":
                fields[field] = {"value": value, "aware": "present"}
            continue
        if isinstance(value, list):
            value = [item for item in value if _text(item)]
        elif not _text(value):
            continue
        aware = row.get("aware")
        fields[field] = {"value": value, "aware": "present" if aware == "present" else _items(aware, _actor)}
        if row.get("set_by") == "user":
            fields[field]["set_by"] = "user"
    return fields


def _provenance(raw, key, lifetime, post_id):
    if not isinstance(raw, dict):
        return None
    parent = raw.get("predecessor")
    if parent is not None and (not isinstance(parent, dict) or parent.keys() != {"key", "fingerprint"}
                              or not _pattern(parent["key"], KEY) or not _pattern(parent["fingerprint"], DIGEST)):
        return None
    if (set(raw) != {"format", "scene_identity", "post_id", "key", "prefix", "fields", "predecessor"}
            or type(raw["format"]) is not int or raw["format"] != 1 or raw["scene_identity"] != lifetime or raw["key"] != key
            or post_id is None or raw["post_id"] != post_id or not _pattern(raw["prefix"], DIGEST)
            or not _pattern(raw["fields"], FIELDS_DIGEST)):
        return None
    return raw


def _expressions(raw, key, lifetime, post_id):
    if (not isinstance(raw, dict) or raw.get("scene_identity") != lifetime or raw.get("key") != key
            or raw.get("post_id") is not None and raw["post_id"] != post_id):
        return None
    result = {name: raw[name] for name in ("scene_identity", "key")}
    result["post_id"] = raw.get("post_id")
    for name, check in (
        ("versions", _source_id),
        ("collections", lambda value: _pattern(value, DIGEST)),
        ("errors", lambda value: isinstance(value, str) and value in EXPRESSION_REASONS),
    ):
        values = raw.get(name)
        if isinstance(values, dict):
            result[name] = {actor: value for actor, value in values.items() if _actor(actor) and check(value)}
    return result


def _timestamp(value):
    if not isinstance(value, str) or len(value) > 32:
        return False
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return False
    return True


def read_snapshot(raw, key, lifetime, *, response_post=None):
    """Keep typed historical values while screening diagnostics from raw custody."""
    doc, safe = _decode(raw)
    if not isinstance(doc, dict) or not isinstance(doc.get("snapshot"), dict):
        return SnapshotProjection(None, False, ("snapshot_envelope",) if raw is not None else ())
    snapshot = {actor: {"present": entry.get("present") is True, "fields": _fields(entry.get("fields"))}
                for actor, entry in doc["snapshot"].items() if _actor(actor) and isinstance(entry, dict)}
    body = {"snapshot": snapshot}
    if type(doc.get("version")) is int and doc["version"] == 1:
        body["version"] = 1
    for name, check in (("at", _timestamp), ("model", _text), ("fields_digest", lambda value: _pattern(value, FIELDS_DIGEST))):
        if check(doc.get(name)):
            body[name] = doc[name]
    post_id = key[2:] if key.startswith("p-") else response_post
    if not _pattern(post_id, ID):
        post_id = None
    for name, reader in (("provenance", _provenance), ("expressions", _expressions)):
        metadata = reader(doc.get(name), key, lifetime, post_id)
        if metadata is not None:
            body[name] = metadata
    omissions = {f"snapshot_{name}" for name in body.keys() | doc.keys()
                 if name in {"snapshot", "at", "model", "fields_digest", "provenance", "expressions"}
                 and (body.get(name) != doc.get(name) or (name in body) != (name in doc))}
    if not safe or not _version_one(doc, {"version", "snapshot", "at", "model", "fields_digest", "provenance", "expressions"}):
        omissions.add("snapshot_envelope")
    if any(type(doc["snapshot"][actor].get("present")) is not bool for actor in snapshot):
        omissions.add("snapshot_snapshot")
    return SnapshotProjection(body, not omissions, tuple(sorted(omissions)))
