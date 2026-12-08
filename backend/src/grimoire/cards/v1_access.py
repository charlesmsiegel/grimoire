"""Access policy shared by the V1 mapper and native record readers."""
from collections.abc import Mapping

from grimoire.context import MAX_ENTRIES, MAX_ENTRY_TEXT, MAX_KEYS, safe_text, valid_key
from grimoire.scene.model import MAX_TEXT as MAX_SCENE_LINE_TEXT


def classify(family, frontmatter):
    meta = frontmatter
    public = (meta.get("secrecy", "") in ("", "public")
              and not meta.get("owners") and not meta.get("known_by"))
    gates = []
    activation = "none"
    if family == "greetings":
        gates = [key for key in ("requires_tags", "present", "character", "location", "version",
                                 "phase", "sequence", "conditions") if meta.get(key)]
        if meta.get("predecessor_join", "all") not in ("", "all"):
            gates.append("predecessor_join")
        if meta.get("pcless") not in (None, "", "false"):
            gates.append("pcless")
    if family in ("items", "groups", "locations", "creatures") and any(
            meta.get(key) for key in ("keys", "secondary_keys", "scan_depth", "sticky", "cooldown",
                                      "priority", "keep", "recursion", "key_logic")):
        activation = "pending"
    if family == "lore":
        value = meta.get("keys")
        keys = [key.strip() for key in value.split(",") if key.strip()] if isinstance(value, str) else []
        defaults = {"secondary_keys": "", "key_logic": "and_any", "scan_depth": "", "sticky": "0",
                    "cooldown": "0", "priority": "100", "keep": "false", "recursion": "none"}
        simple = all(meta.get(key, "") in ("", default) for key, default in defaults.items())
        activation = ("literal_keys" if public and simple and 0 < len(keys) <= MAX_KEYS
                      and all(valid_key(key) for key in keys) else "pending")
    return {"audience": "common" if public else "owner", "activation": activation, "gates": gates}


def imported(payload):
    return "v1_access" in payload or "v1_record" in payload


def owner_projection(payload):
    policy = payload.get("v1_access")
    if not isinstance(policy, Mapping):
        return payload
    projected = dict(payload)
    for field in ("description", "entries", "openings"):
        if "authored_" + field in policy:
            projected[field] = policy["authored_" + field]
    return projected


def policy_matches(payload):
    record = payload.get("v1_record")
    policy = payload.get("v1_access")
    if not isinstance(record, Mapping) or not isinstance(policy, Mapping):
        return False
    meta = record.get("frontmatter")
    if not isinstance(meta, Mapping):
        return False
    family = record.get("family")
    slots = {"greetings": "authored_openings", "lore": "authored_entries",
             "items": "authored_description", "locations": "authored_description",
             "groups": "authored_description", "creatures": "authored_description"}
    scope = record.get("scope")
    if not isinstance(family, str) or family not in slots or scope not in ("world", "campaign"):
        return False
    slot = slots[family]
    expected = classify(family, meta)
    protected = (family in ("greetings", "lore") or scope == "campaign"
                 or expected["audience"] != "common" or expected["activation"] != "none")
    if set(policy) != (set(expected) | ({slot} if protected else set())):
        return False
    if not all(policy[key] == value or (key == "gates" and isinstance(policy[key], tuple)
               and list(policy[key]) == value) for key, value in expected.items()):
        return False
    if not protected:
        return True
    # The released readers only inspect these top-level fields. Structured edits must
    # keep the authored value in its guarded slot even when an imported file was edited by hand.
    if slot == "authored_description":
        return isinstance(policy[slot], str) and payload.get("description", "") == ""
    public_field = slot.removeprefix("authored_")
    return (isinstance(policy[slot], (list, tuple)) and all(isinstance(row, Mapping) for row in policy[slot])
            and isinstance(payload.get(public_field), (list, tuple)) and not payload[public_field])


def literal_limits(meta):
    """Only a positively matched current seed is available to V2's native V1 lore reader."""
    limits = ["earlier-post key matching"]
    if meta.get("recursion") != "none":
        limits.append("recursive lore activation")
    return limits


def content_issue(payload):
    """Explain why the current owner-editable body cannot be used by its native play reader."""
    policy = payload.get("v1_access")
    if not isinstance(policy, Mapping):
        return None
    if "authored_entries" in policy:
        entries = policy["authored_entries"]
        if not isinstance(entries, (list, tuple)) or not 0 < len(entries) <= MAX_ENTRIES:
            return "The lorebook needs between 1 and " + str(MAX_ENTRIES) + " entries."
        for entry in entries:
            text = entry.get("content") if isinstance(entry, Mapping) else None
            if not safe_text(text, MAX_ENTRY_TEXT):
                return f"Lore needs nonblank, safe text of at most {MAX_ENTRY_TEXT} characters per entry."
    if "authored_openings" in policy:
        openings = policy["authored_openings"]
        if not isinstance(openings, (list, tuple)) or not openings:
            return "The scenario needs an opening."
        for opening in openings:
            if not isinstance(opening, Mapping) or not isinstance(opening.get("id"), str) or not opening["id"]:
                return "Each opening needs an id."
            if not safe_text(opening.get("text"), MAX_SCENE_LINE_TEXT):
                return f"Openings need nonblank, safe text of at most {MAX_SCENE_LINE_TEXT} characters."
    return None


def scenario_openings(payload, evidence):
    if not imported(payload):
        return payload.get("openings")
    policy = payload.get("v1_access")
    if (policy_matches(payload) and payload["v1_record"].get("family") == "greetings"
            and policy["audience"] == "common" and not policy["gates"] and not content_issue(payload) and evidence()):
        return policy.get("authored_openings")
    return ()
