"""The released sampler's portable filename and scene selector coordinates."""

from fnmatch import fnmatch

from grimoire.core.identity import validate_legacy_path

from ._text import safe_id


DIRECTORY = "sampler_presets"
FAMILY = "sampler_preset"
CLEAR = "\u2063none"


ROLE_NAMES = ("primary", "fast", "decision")
ATTEMPT_PRESETS = ("use_scene_preset", *(f"role_{name}_preset" for name in ROLE_NAMES),
                   *(f"role_{name}_fallback_preset" for name in ROLE_NAMES))


def _preset(value):
    value = value.strip()
    if not value or value == CLEAR:
        return value
    if not safe_id(value):
        return None
    try:
        validate_legacy_path(f"{DIRECTORY}/{value}.json")
    except ValueError:
        return None
    return value


def coordinate(meta):
    format = meta.get("inference_format", "").strip()
    result = {"format": format if format in ("", "1", "2") else "unrecognized", "retired": meta.get("inference_retired") == "1",
              "scene": _preset(meta.get("preset_scene", ""))}
    for field in ATTEMPT_PRESETS:
        if field in meta:
            result[field] = _preset(meta[field])
    return result


def paths(selection):
    choices = {selection[field] for field in ("scene", *ATTEMPT_PRESETS) if field in selection}
    return tuple(f"{DIRECTORY}/{value}.json" for value in sorted(value for value in choices if value != CLEAR and safe_id(value)))


def scoped_lookups(inventory, campaigns):
    """Potential sampler dependencies of the reviewed source campaigns, including missing requests."""
    if not campaigns:
        return {}
    local = inventory.get("campaigns", {})
    settings = (inventory.get("global", {}), *(local.get(campaign, {}) for campaign in sorted(campaigns)))
    lookups = inventory.get("lookups", {})
    return {path: lookups.get(path, {}) for coordinates in settings for path in paths(coordinates)}


def catalog_paths(snapshot):
    """Witness which physical files the released glob and subsequent lookup can reach."""
    result = {}
    for path, entry in snapshot.entries.items():
        if entry.layout.family != FAMILY or entry.kind != "file":
            continue
        name = path.rsplit("/", 1)[-1]
        requested = f"{DIRECTORY}/{name[:-5]}.json"
        if not fnmatch(name, "*.json") or not safe_id(name[:-5]):
            result[path] = "excluded"
            continue
        try:
            validate_legacy_path(requested)
        except ValueError:
            result[path] = "unavailable"
            continue
        found = snapshot.sampler_path(requested)
        result[path] = ("catalog" if found.get("path") == path else
                        "unavailable" if found["status"] == "unavailable" else "excluded")
    return result
