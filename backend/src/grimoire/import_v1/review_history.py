"""Inert, portable history of V1 saves, retained sends and continuity suggestions."""
from __future__ import annotations

import json
import math

from . import candidate_history
from .roll_history import parse

COMMITS, ATTEMPTS, CANDIDATES = "chronicle_saves", "retained_sends", "continuity_suggestions"
LIVE = {COMMITS: "reconcile_commit_effects", ATTEMPTS: "reconcile_send_history",
        CANDIDATES: "review_current_continuity"}
FILTERS = {"commits": ("completed", "unfinished", "epoch", "unverified"),
           "attempts": ("recorded", "unverified"),
           "continuity_candidates": ("dismissed", "settled", "recorded")}
MEMBERS = (("portable_review_history",),)
_SCHEMA = "grimoire.portable-review/1"
_SECRETS = {"api_key", "openrouter_key", "access_token", "refresh_token", "authorization", "password",
            "client_secret", "private_key", "credentials", "provider_key", "cookie", "bearer", "secret"}


def _name(key):
    return key.strip().lower().replace("-", "_")


def _unsafe(value):
    if isinstance(value, dict):
        return bool(value.duplicates) or any(_name(k) in _SECRETS or _unsafe(v) for k, v in value.items())
    if isinstance(value, list):
        return any(map(_unsafe, value))
    return type(value) is float and not math.isfinite(value)


def _local(key):
    name = _name(key)
    return (name in {"store", "store_root", "root", "token", "nonce", "lease", "operation", "suspended"}
            or name.endswith(("_token", "_root", "_nonce", "_lease")))


def _portable(value):
    if isinstance(value, list):
        return [_portable(v) for v in value]
    if not isinstance(value, dict):
        return value
    identity = "store" in value or "layer" in value and ("campaign" in value or "world" in value)
    return {k: _portable(v) for k, v in value.items()
            if not _local(k) and not (identity and _name(k) in ("campaign", "world"))}


def _count(n):
    return type(n) is int and n >= 0


def _identity(value):
    return (isinstance(value, dict) and value.keys() == {"store", "campaign", "world", "layer"}
            and all(isinstance(value[k], str) and value[k] for k in ("store", "campaign"))
            and (value["layer"] == "campaign" and value["world"] is None
                 or value["layer"] == "world" and isinstance(value["world"], str) and bool(value["world"])))


def _target(key, target):
    if (not key.isascii() or not key.isdigit() or not isinstance(target, dict)
            or not all(isinstance(target.get(k, ""), str) for k in ("kind", "id", "ref", "actor", "token", "suspended"))
            or type(target.get("retired", False)) is not bool
            or "source" in target and not _identity(target["source"])):
        return False
    if "copy_receipt" in target:
        copy = target["copy_receipt"]
        if not isinstance(copy, dict) or not all(_identity(copy.get(k)) for k in ("source", "owned")):
            return False
    if "relocating" in target:
        move = target["relocating"]
        if (not isinstance(move, dict) or move.keys() != {"operation", "kind", "id", "new_kind"}
                or not all(isinstance(v, str) and v for v in move.values())):
            return False
    return True


def _entry(entry):
    if not isinstance(entry, dict) or type(entry.get("done")) is not bool:
        return False
    progress = entry.get("progress", {})
    if (not isinstance(progress, dict) or entry.get("result") is not None and not isinstance(entry["result"], dict)
            or entry.get("claimed") is not None and not _count(entry["claimed"])
            or any(not isinstance(entry.get(k, ""), str) for k in ("sid", "at", "fingerprint"))):
        return False
    for block in (entry, progress):
        if "membership_targets" not in block:
            continue
        targets = block["membership_targets"]
        if not isinstance(targets, dict) or not all(_target(k, t) for k, t in targets.items()):
            return False
        journal, recorded = progress.get("journalled", []), progress.get("recorded", {})
        if (not isinstance(journal, list)
                or not all(isinstance(r, dict) and isinstance(r.get("ref", {}), dict) for r in journal)
                or not isinstance(recorded, dict) or not isinstance(progress.get("cited", {}), dict)
                or not all(isinstance(rows, list) and all(isinstance(r, dict) for r in rows)
                           for rows in recorded.values())):
            return False
    return True


def _commits(doc):
    version = doc.get("v")
    if version is None or isinstance(version, dict):
        tokens, scenes = doc, {}
    elif type(version) is int and version == 2 and doc.keys() == {"v", "tokens", "scenes"}:
        tokens, scenes = doc["tokens"], doc["scenes"]
    else:
        raise ValueError
    if not isinstance(tokens, dict) or not isinstance(scenes, dict) or len(tokens) + len(scenes) > 100_000:
        raise ValueError
    strict = all(map(_entry, tokens.values())) and all(map(_count, scenes.values()))
    rows, changed = [], False
    for key, entry in tokens.items():
        if not _entry(entry):
            continue
        portable = _portable(entry)
        changed |= portable != entry
        rows.append({"id": key, "status": ("completed" if entry["done"] else "unfinished") if strict else "unverified",
                     "scene": entry.get("sid"), "when": entry.get("at"), "detail": json.dumps(portable, ensure_ascii=False)})
    rows.extend({"id": key, "status": "epoch" if strict else "unverified", "epoch": str(epoch)}
                for key, epoch in scenes.items() if _count(epoch))
    return rows, [] if strict else ["incomplete save account"], changed or not strict


def _attempts(doc):
    if len(doc) > 100_000:
        raise ValueError
    rows, issues = [], []
    for pos, (key, stamp) in enumerate(doc.items(), 1):
        # V1 concatenates the two identifiers. Either may itself contain a colon.
        if ":" not in key[1:-1]:
            issues.append(f"send {pos}")
            continue
        valid = isinstance(stamp, str) and bool(stamp)
        if not valid:
            issues.append(f"send {pos}")
        rows.append({"id": key, "when": stamp if valid else "", "status": "recorded" if valid else "unverified"})
    return rows, issues, bool(issues)


def _trace_unsafe(value):
    return _unsafe(value) or _portable(value) != value


def capture(family, data):
    doc = parse(data)
    if not isinstance(doc, dict):
        raise ValueError
    context = {}
    if family == CANDIDATES:
        rows, issues, context = candidate_history.project(doc, _trace_unsafe)
        modified = True
    else:
        if _unsafe(doc):
            raise ValueError
        rows, issues, modified = (_commits if family == COMMITS else _attempts)(doc)
    if len(issues) > 100:
        issues = issues[:100] + [f"{len(issues) - 100} more entries"]
    envelope = {"schema": _SCHEMA, "family": family, "context": context, "records": rows, "issues": issues}
    encoded = json.dumps(envelope, ensure_ascii=False, allow_nan=False).encode()
    return encoded if modified else data, modified


def decode(family, data, portable):
    doc = parse(data)
    if not isinstance(doc, dict):
        raise ValueError
    if not portable:
        if family == CANDIDATES or _unsafe(doc):
            raise ValueError
        rows, issues, changed = (_commits if family == COMMITS else _attempts)(doc)
        if changed:
            raise ValueError
        return rows, issues
    if (doc.get("schema") != _SCHEMA or doc.get("family") != family or not isinstance(doc.get("records"), list)
            or not isinstance(doc.get("issues"), list) or _unsafe(doc)):
        raise ValueError
    rows = doc["records"]
    if family == CANDIDATES:
        rows = [candidate_history.display(record) for record in rows]
    return rows, doc["issues"]


def declined(mapper, campaign):
    from grimoire.migrate_v1._layout import ACTOR_BASES, FLAT_KINDS

    prefixes = [f"v1:{mapper.archive}:campaigns/{campaign.v1_id}/"]
    if campaign.world:
        world = mapper.out.sources[campaign.world]["world"]
        prefixes.append(f"v1:{mapper.archive}:worlds/{world}/")
    for skip in mapper.sel.skip:
        for prefix in prefixes:
            if skip.startswith(prefix):
                path = skip[len(prefix):].casefold().split("/")
                if len(path) >= 4 and path[2] == "assets":
                    continue
                # The V1 checkpoint can repeat both sides of an edit and the
                # attribution later published to several other ledgers.
                if path[0] in {*ACTOR_BASES, *FLAT_KINDS, "sheets", "appearances.json", "knowledge.json",
                               "events.json", "commitments.json", "plot.json", "continuity.json", "journal.json",
                               "changes.json", "provenance.json", "facts.json", "weather.json", "relationships.json",
                               "relationship_history.json", "chronicle.json", "timeline.md", "membership_review_tokens.json"}:
                    return True
                if path[0] == "scenes" and len(path) == 2 and path[1].endswith(".md"):
                    return True
    return False
