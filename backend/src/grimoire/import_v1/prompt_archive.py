"""Read V1's owner-only frozen inspector records. Never compose a new prompt."""
from __future__ import annotations

import base64
import hashlib
import json
import math
import re
from collections import Counter

from .continuity import DecisionObject
from .portable_settings import sensitive
from .scene_sampler_records import CONTROLS

ID = re.compile(r"[0-9]{1,18}")
_META = {"id": str, "task": str, "ts": str, "model": str, "total_tokens": int,
         "dropped_tokens": int, "budget_tokens": int}
_SECTION = {"label": str, "text": str, "tier": str, "dropped": bool, "trimmed": int, "tokens": int}
# Structured inspector data from store/context/assemble/_inspection.py.
_DETAILS = set("""
    id ref name label text title type reason tier shed source kind role key index start end scene
    identity date location admitted_by rounds ranks excerpts evidence_ids posts summary tokens
    coverage ceiling budget_from query_digest unselected candidates epistemic plan items entries
    rank match matched score via terms keys depth chain always active trigger value status query
    basis class state parts names speaker post post_id position questions selected citations
    semantic lexical direct actor actors character evidence anchor link links count dropped
    clipped truncated trimmed pinned kept available total limit included excluded
    secrecy priority keep level round signal verdict tiers admitted agreement eligible rerank
    owner owner_presence every structural refs relation cosine backend subjects scene_keys
    terminal sufficiency sufficiency_source cheap_retrieval_failed e0 steps task outcome ms rows plans gain
    perspective decided pending header stood known_to suspected_by slices part access by_ref variant digest shown
    secondary seed remaining from_post needs_history scopes max_scenes retrievals embeds
""".split())
_SAMPLING = {"preset_id", "preset_name", "scope", "kind", "applied", "dropped", "verified", "structured",
             "call_cap", "name", "reason", "value", "state", "control", "param", *CONTROLS}
_STATUSES = {"world_default_prompt", "campaign_default_prompt", "scene_focus"}


def parse(raw):
    doc = json.loads(raw.decode("utf-8"), object_pairs_hook=DecisionObject)
    if not isinstance(doc, DecisionObject):
        raise ValueError
    return doc


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def _safe(value, keys, depth=0):
    if depth > 24:
        return False
    if isinstance(value, DecisionObject):
        return not value.duplicates and all(k in keys and _safe(v, keys, depth + 1) for k, v in value.items())
    if isinstance(value, list):
        return all(_safe(v, keys, depth + 1) for v in value)
    if isinstance(value, str):
        return not sensitive(value) and not re.search(r"[\ud800-\udfff]", value)
    return not isinstance(value, float) or math.isfinite(value)


def _fields(row, required):
    return (isinstance(row, DecisionObject) and not row.duplicates.intersection(required)
            and all(type(row.get(k)) is t and _safe(row[k], ()) for k, t in required.items()))


def _metadata(row, *, index=False):
    required = {**_META, "scene": str} if index else _META
    if not _fields(row, required) or not ID.fullmatch(row["id"]):
        raise ValueError
    result = {k: row[k] for k in required}
    if "operation" in row:
        if not _fields(row, {"operation": str}):
            raise ValueError
        result["operation"] = row["operation"]
    return result


def listing(raw):
    doc = parse(raw)
    # V1 discards the entire index when it cannot read the next entry number.
    try:
        int(doc.get("next", 1))
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError("Unreadable prompt index") from error
    if "next" in doc.duplicates:
        raise ValueError("Ambiguous prompt index")
    if "entries" in doc.duplicates or not isinstance(doc.get("entries"), list) or len(doc["entries"]) > 100_000:
        raise ValueError
    rows = []
    for row in doc["entries"]:
        try:
            rows.append(_metadata(row, index=True))
        except ValueError:
            continue
    result = {"entries": rows}
    if _fields(doc, {"next": int}):
        result["next"] = doc["next"]
    # An unusable row can still make a healthy peer's identifier ambiguous.
    if any(isinstance(r, DecisionObject) and "id" in r.duplicates for r in doc["entries"]):
        return result, {}, True
    counts = Counter(r["id"] for r in doc["entries"] if isinstance(r, dict) and isinstance(r.get("id"), str))
    unique = {row["id"]: row for row in rows if counts[row["id"]] == 1}
    partial = (bool(doc.duplicates) or result != doc or len(rows) != len(unique)
               or any(r.duplicates for r in doc["entries"] if isinstance(r, DecisionObject)))
    return result, unique, partial


def _details(value, depth=0, field=None):
    """Keep the supported inspector fields even if a sibling is private or unrecognized."""
    if depth > 24:
        raise ValueError
    if isinstance(value, DecisionObject):
        if field in {"names", "by_ref"}:
            result = {}
            for k, v in value.items():
                if not re.fullmatch(r"(?:characters|pcs):[^:\s]+", k) or k in value.duplicates or sensitive(k):
                    continue
                if field == "names" and isinstance(v, str) and _safe(v, ()):
                    result[k] = v
                elif field == "by_ref" and isinstance(v, DecisionObject):
                    result[k] = {part: classes for part, classes in v.items()
                                 if (part == "summary" or part.isascii() and part.isdigit())
                                 and part not in v.duplicates and isinstance(classes, list)
                                 and all(isinstance(c, str) and _safe(c, ()) for c in classes)}
            return result
        return {k: _details(v, depth + 1, k) for k, v in value.items() if k in _DETAILS and k not in value.duplicates
                and (isinstance(v, (list, dict)) or _safe(v, ()))}
    if isinstance(value, list):
        return [_details(v, depth + 1) for v in value if isinstance(v, (list, dict)) or _safe(v, ())]
    return value


def _names(row, entries):
    refs = set()
    for item in entries:
        reason = item.get("reason") if isinstance(item, dict) else None
        if not isinstance(reason, dict):
            continue
        presence = reason.get("owner_presence")
        for ref in (reason.get("owner"), reason.get("via"), presence.get("via") if isinstance(presence, dict) else None):
            if isinstance(ref, str) and re.fullmatch(r"(?:characters|pcs|lore|items|groups|creatures|locations):[^:]+", ref):
                refs.add(ref)
    return {k: v for k, v in row.items() if k in refs and k not in row.duplicates
            and isinstance(v, str) and not sensitive(k + ":" + v) and _safe(v, ())}


def _section(row):
    if not _fields(row, _SECTION):
        raise ValueError
    result = {k: row[k] for k in _SECTION}
    for key, kind in (("id", str), ("pinned", bool), ("sources", list), ("history", dict),
                      ("entries", list), ("held_back", list), ("notes", list), ("names", dict)):
        if key in row.duplicates or not isinstance(row.get(key), kind):
            continue
        value = row[key]
        if key == "names":
            result[key] = _names(value, result.get("entries", []))
        elif isinstance(value, (list, dict)):
            result[key] = _details(value)
        elif _safe(value, ()):
            result[key] = value
    return result


def payload(raw, ident):
    doc = parse(raw)
    result = _metadata(doc)
    if result["id"] != ident or "sections" in doc.duplicates or not isinstance(doc.get("sections"), list):
        raise ValueError
    sections = result["sections"] = []
    partial = bool(doc.duplicates)
    for row in doc["sections"]:
        try:
            sections.append(_section(row))
            partial |= bool(row.duplicates)
        except ValueError:
            partial = True
    for key, fields in (("token_count", {"tokenizer", "native"}), ("model_window", {"value", "source"}),
                        ("sampling", _SAMPLING), ("counted_with", ()), ("prompt_field_statuses", _STATUSES)):
        if key in doc and key not in doc.duplicates and _safe(doc[key], fields):
            result[key] = doc[key]
    return result, partial or result != doc


def pack(raw, entry, index_digest):
    data, partial = payload(raw, entry["id"])
    # Each version carries the exact row that associated it with a scene.
    saved = {"entry": entry, "index_sha256": index_digest, "partial": partial}
    if partial:
        saved["payload"] = data
    else:
        saved["original"] = base64.b64encode(raw).decode("ascii")
    return encode(saved)


def unpack(raw, ident, parent):
    data = parse(raw)
    if (data.duplicates or not re.fullmatch("[a-f0-9]{64}", data["index_sha256"])
            or data["entry"]["id"] != ident or _metadata(data["entry"], index=True) != data["entry"]):
        raise ValueError
    portable = {"entry": data["entry"], "index_sha256": data["index_sha256"]}
    original = None
    if data["partial"] is False:
        original = base64.b64decode(data["original"], validate=True)
        if hashlib.sha256(original).hexdigest() != parent:
            raise ValueError
    elif data["partial"] is not True:
        raise ValueError
    clean, bad = payload(original if original is not None else encode(data["payload"]), ident)
    if bad:
        raise ValueError
    return {**portable, "payload": clean}, data["partial"], original
