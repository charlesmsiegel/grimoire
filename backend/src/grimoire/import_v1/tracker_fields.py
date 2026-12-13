"""Stored tracker field directives and their projection over a verified parent."""

import json
from copy import deepcopy

from grimoire.images.expressions import VISIBLE_MOODS

from ._stage_fields import SPRITE_FIELDS, _DEFAULT_FIELDS, _PROPERTIES, _field_key, _properties


def builtins():
    fields = [{"key": key, "label": label, "type": kind, "aware": aware, "hint": hint}
              for key, label, kind, aware, hint in _DEFAULT_FIELDS]
    mood = next(field for field in fields if field["key"] == "visible_mood")
    mood["options"] = sorted(VISIBLE_MOODS)
    computed = (("expression-outfit", "Expression outfit", "Sprite outfit selected by the Decision model."),
                ("expression-mood", "Expression mood", "Sprite expression selected for that outfit."))
    for key, label, hint in computed:
        fields.append({"key": key, "label": label, "type": "text", "aware": "present", "computed": True, "hint": hint})
    return fields


def _empty_layer():
    return {"version": 1, "fields": [], "change": {}, "off": []}


def _valid_properties(raw):
    clean = _properties(raw)
    # Preserve valid siblings if legacy JSON contains a lone surrogate in one directive.
    json.dumps(clean, ensure_ascii=False).encode("utf-8")
    return clean


def _new_field(row):
    if not isinstance(row, dict) or not _field_key(row.get("key")):
        raise ValueError("field key")
    props = {"hint": "", **_valid_properties(row)}
    if not {"label", "type", "aware"} <= props.keys():
        raise ValueError("required field properties")
    if props["type"] == "enum" and not props.get("options") or props["type"] != "enum" and "options" in props:
        raise ValueError("enum options")
    return {"key": row["key"], **props}


def _change(key, row, scene):
    if not _field_key(key) or key in SPRITE_FIELDS or scene or not isinstance(row, dict) or set(row) - set(_PROPERTIES):
        raise ValueError("unsupported field change")
    return _valid_properties(row)


def _shape(raw, key, expected, findings):
    value = raw.get(key) or expected()
    if isinstance(value, expected):
        return value
    findings[key] = "tracker_layer_members_malformed"
    return expected()


def _read(raw, scene):
    data = _empty_layer()
    if not isinstance(raw, dict):
        return data, {"document": "tracker_layer_malformed"}
    if raw.get("version", 1) != 1:
        return data, {"document": "tracker_layer_version_unsupported"}
    findings = {}
    for index, row in enumerate(_shape(raw, "fields", list, findings), 1):
        try:
            data["fields"].append(_new_field(row))
        except ValueError:
            findings[f"fields/{index}"] = "tracker_field_malformed"
    for index, (key, row) in enumerate(_shape(raw, "change", dict, findings).items(), 1):
        try:
            data["change"][key] = _change(key, row, scene)
        except ValueError:
            location = key if _field_key(key) else str(index)
            findings[f"change/{location}"] = "tracker_field_change_unsupported"
    for index, key in enumerate(_shape(raw, "off", list, findings), 1):
        if not _field_key(key):
            findings[f"off/{index}"] = "tracker_field_key_invalid"
        elif key not in data["off"]:
            data["off"].append(key)
    return data, findings


def parse_layer(raw, *, scene):
    """Admit structural directives independently of current parent compatibility."""
    try:
        document = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        return _empty_layer(), {"document": "tracker_layer_malformed"}
    return _read(document, scene)


def project(inherited, directives):
    """Recheck saved directives on read without rewriting a dormant directive."""
    fields = {row["key"]: row for row in deepcopy(inherited)}
    findings = {}
    for key, change in directives["change"].items():
        if key not in fields:
            findings[f"change/{key}"] = "inherited_field_absent"
            continue
        candidate = {**fields[key], **deepcopy(change)}
        if candidate["type"] != "enum":
            candidate.pop("options", None)
        elif not candidate.get("options"):
            findings[f"change/{key}"] = "tracker_enum_options_unavailable"
            continue
        fields[key] = candidate
    added_keys = {row["key"] for row in directives["fields"]}
    for key in directives["off"]:
        if key in fields:
            fields[key]["off"] = True
        elif key not in added_keys:
            findings[f"off/{key}"] = "inherited_field_absent"
    for index, row in enumerate(directives["fields"], 1):
        key = row["key"]
        if key in fields:
            findings[f"fields/{index}"] = "inherited_field_collision"
        else:
            fields[key] = deepcopy(row)
    return list(fields.values()), findings


def validate_layer(raw, inherited, *, scene, previous=None):
    """Validate a native write strictly against its reviewed parent."""
    directives, findings = _read(raw, scene)
    if not findings:
        _, applicability = project(inherited, directives)
        findings = {key: reason for key, reason in applicability.items()
                    if reason != "inherited_field_absent" and not _retained(directives, previous, key)}
    if findings:
        raise ValueError(", ".join(f"{path}: {reason}" for path, reason in findings.items()))
    return directives


def _retained(directives, previous, location):
    if previous is None:
        return False
    kind, key = location.split("/", 1)
    if kind == "fields":
        return directives["fields"][int(key) - 1] in previous["fields"]
    return directives["change"][key] == previous["change"].get(key)
