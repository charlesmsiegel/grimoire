"""V0.2.1 field definitions used to verify historical sprite certificates."""
import json
import re

from grimoire.images.expressions import VISIBLE_MOODS
from ._map import _sha


SPRITE_FIELDS = frozenset({"expression-outfit", "expression-mood"})
VISUAL_FIELDS = SPRITE_FIELDS | {"clothing", "visible_mood"}
# The order, labels and hints are part of the tagged release's narrative digest.
_DEFAULT_FIELDS = (
    ("clothing", "Clothing", "text", "present",
     "What they are wearing right now, briefly. Change it only when the post shows clothing put on, taken off or damaged."),
    ("position", "Position", "text", "present", "Where they are in the space, relative to people and things."),
    ("pose", "Pose", "text", "present", "Body posture right now."),
    ("holding", "Holding", "text", "present", "What is in their hands right now; empty when nothing."),
    ("condition", "Condition", "list", "present",
     "Visible physical states, one short item each (soaked, bleeding, limping, flushed, exhausted). Remove an item when it stops being true."),
    ("visible_mood", "Visible mood", "enum", "present", "The demeanour others can read from face, voice and body right now."),
    ("true_mood", "True mood", "text", "self", "What they actually feel, including toward others present."),
    ("intent", "Intent", "text", "self", "What they are trying to get out of this scene right now."),
    ("concealed", "Concealed", "text", "self", "Something on them or about them that others do not know."),
    ("attention", "Attention", "text", "present", "Who or what they are focused on right now."),
)
_PROPERTIES = ("label", "type", "aware", "hint", "options")


def _field_key(key):
    return isinstance(key, str) and (key in SPRITE_FIELDS or re.fullmatch(r"[a-z][a-z0-9_]{0,31}", key))


def _properties(raw):
    props = {key: raw[key] for key in _PROPERTIES if key in raw}
    if "label" in props:
        if not isinstance(props["label"], str) or not props["label"].strip():
            raise ValueError("invalid tracker field label")
        props["label"] = props["label"].strip()
    if "type" in props and props["type"] not in ("text", "enum", "list"):
        raise ValueError("invalid tracker field type")
    if "aware" in props and props["aware"] not in ("present", "self"):
        raise ValueError("invalid tracker field visibility")
    if "hint" in props and not isinstance(props["hint"], str):
        raise ValueError("invalid tracker field hint")
    if "options" in props:
        options = props["options"]
        if not isinstance(options, list) or not all(isinstance(option, str) and option.strip() for option in options):
            raise ValueError("invalid tracker field options")
        props["options"] = [option.strip() for option in options]
    return props


def _apply_layer(fields, layer, scene):
    added, changes, off = (layer.get(name) or default for name, default in
                           (("fields", []), ("change", {}), ("off", [])))
    if (layer.get("version", 1) != 1 or not isinstance(added, list) or not isinstance(changes, dict)
            or not isinstance(off, list) or not all(_field_key(key) for key in off) or (scene and changes)):
        raise ValueError("invalid tracker field layer")
    for key, raw in changes.items():
        if not _field_key(key) or key in SPRITE_FIELDS or not isinstance(raw, dict) or set(raw) - set(_PROPERTIES):
            raise ValueError("invalid tracker field change")
        props = _properties(raw)
        if key in fields:
            merged = {**fields[key], **props}
            if merged["type"] == "enum":
                if not merged.get("options"):
                    raise ValueError("missing tracker enum options")
            else:
                merged.pop("options", None)
            fields[key] = merged
    for key in off:
        if key in fields:
            fields[key]["off"] = True
    for raw in added:
        key = raw.get("key") if isinstance(raw, dict) else None
        if not _field_key(key) or key in fields:
            raise ValueError("invalid added tracker field")
        props = {"hint": "", **_properties(raw)}
        if not {"label", "type", "aware"} <= props.keys() or (props["type"] == "enum") != bool(props.get("options")):
            raise ValueError("invalid added tracker field properties")
        fields[key] = {"key": key, **props}


def _effective_fields(layers):
    fields = {key: {"key": key, "label": label, "type": kind, "aware": aware, "hint": hint}
              for key, label, kind, aware, hint in _DEFAULT_FIELDS}
    fields["visible_mood"]["options"] = sorted(VISIBLE_MOODS)
    fields.update({key: {"aware": "present"} for key in SPRITE_FIELDS})
    for index, layer in enumerate(layers):
        _apply_layer(fields, layer, scene=index == 2)
    return fields


def _narrative_fields(fields):
    narrative = [field for key, field in fields.items() if key not in SPRITE_FIELDS]
    return _sha(json.dumps(narrative, sort_keys=True))[:16], narrative


def narrative_field_proof(layers):
    """The full narrative definition list that the released Tracker hashed."""
    return _narrative_fields(_effective_fields(layers))


def visual_field_proof(layers):
    """Rebuild the release digest and the active, present-aware visual allowlist."""
    fields = _effective_fields(layers)
    digest, _ = _narrative_fields(fields)
    return digest, {key for key in VISUAL_FIELDS if not fields[key].get("off") and fields[key]["aware"] == "present"}
