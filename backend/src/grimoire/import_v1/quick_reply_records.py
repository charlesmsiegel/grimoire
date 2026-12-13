"""Reviewed quick replies, their scoped head and V1's ordered layering."""
from __future__ import annotations

import json
import re
from hashlib import sha256

from grimoire.core.identity import SourceRef
from grimoire.mechanics.v1.dice import parse
from grimoire.store import InvalidEnvelope, SourceManifest
from grimoire.store.jsonfmt import DocumentTooLarge, render

from .chronicle_records import _token, revision as typed_revision

SCHEMA = "grimoire.v1-quick-replies/1"
MARKER = "v1_quick_replies"
FAMILY = "quick_replies"
KNOWN = frozenset(("send", "direct", "roll", "task", "opener"))
TASKS = frozenset(("rolling_summary", "scene_break", "next_scene"))
_ID = re.compile(r"[0-9A-Za-z_-]{1,64}\Z")


def address(archive, scope):
    coordinate = render({"archive": archive, "scope": str(scope)})
    return SourceRef("v1-quick:" + _token(sha256(coordinate).digest()), "replies", "current")


def revision(ref, payload, owner):
    return typed_revision(ref, SCHEMA, owner, payload)


def manifest(record):
    ref, body = record.address, record.payload
    identity = {"archive": body["archive"], "scope": body["scope"]}
    return SourceManifest(ref.source, record.owner, heads={f"{ref.kind}/{ref.entity_id}": ref.revision},
                          extra={MARKER: identity})


def read_set(raw, *, campaign):
    """Keep future entries and record which rows V1 had to salvage."""
    if raw is None:
        return [], {}, False, [], []
    try:
        body = json.loads(raw.decode("utf-8"), object_pairs_hook=_LegacyObject)
    except (ValueError, RecursionError):
        return [], {"document": "unreadable_quick_replies"}, False, [], []
    if not isinstance(body, dict) or body.get("version") != 1 or not isinstance(body.get("replies"), list):
        return [], {"document": "unsupported_quick_replies"}, False, [], []
    kept, pending = [], {}
    if body.repeated:
        pending["document_fields"] = "quick_reply_fields_repeated"
    seen = set()
    reserved = []
    masks = []
    for position, row in enumerate(body["replies"], 1):
        rid = row.get("id") if isinstance(row, dict) else None
        if not isinstance(rid, str) or not rid or rid in seen:
            pending[str(position)] = "missing_or_repeated_id"
            continue
        index = str(position)
        if _repeated(row):
            pending[index] = "quick_reply_fields_repeated"
        try:
            normalized = normalize(row, campaign=campaign, keep_future=True)
        except (TypeError, ValueError):
            pending[index] = "unreadable_quick_reply"
            continue
        seen.add(rid)
        try:
            render({"reply": normalized})
        except InvalidEnvelope as error:
            pending[index] = "quick_reply_too_large" if isinstance(error, DocumentTooLarge) else "unreadable_quick_reply"
            if _ID.fullmatch(rid):
                if not normalized.get("hidden") and normalized["kind"] not in KNOWN:
                    reserved.append(rid)
                elif campaign:
                    masks.append(rid)
        else:
            kept.append(normalized)
    return kept, pending, not pending, reserved, masks


class _LegacyObject(dict):
    def __init__(self, pairs):
        super().__init__(pairs)
        self.repeated = len(self) != len(pairs)


def _repeated(row):
    remaining = [row]
    while remaining:
        value = remaining.pop()
        if isinstance(value, _LegacyObject):
            if value.repeated:
                return True
            remaining.extend(value.values())
        elif isinstance(value, list):
            remaining.extend(value)
    return False


def normalize(row, *, campaign, keep_future=False):
    if not isinstance(row, dict):
        raise TypeError("A quick reply must be an object.")
    rid, kind = row.get("id"), row.get("kind")
    if not isinstance(rid, str) or not rid:
        raise ValueError("A quick reply needs a stable ID.")
    if row.get("hidden"):
        if not campaign or not _ID.fullmatch(rid) or set(row) != {"id", "hidden"} or row["hidden"] is not True:
            raise ValueError("A campaign hide needs exactly the ID of the inherited reply.")
        return row
    if not isinstance(kind, str) or not kind:
        raise ValueError("A quick reply needs an action.")
    if kind not in KNOWN:
        if keep_future:
            return row
        raise ValueError("That action needs a future quick-reply reader.")
    label = row.get("label")
    if not _ID.fullmatch(rid) or not isinstance(label, str) or not 1 <= len(label.strip()) <= 40:
        raise ValueError("A quick reply needs a valid ID and a label up to 40 characters.")
    result = {"id": rid, "label": label.strip(), "kind": kind}
    if kind in ("send", "direct"):
        text, mode = row.get("text"), row.get("mode") or "send"
        if not isinstance(text, str) or not text.strip() or len(text) > 2000 or mode not in ("insert", "send"):
            raise ValueError("Choose nonempty shortcut text and its insert or send mode.")
        result.update(text=text, mode=mode)
    elif kind == "roll":
        notation, label = row.get("notation"), row.get("roll_label")
        if not isinstance(notation, str) or not notation.strip() or (label is not None and not isinstance(label, str)):
            raise ValueError("Choose dice notation and an optional label.")
        parse(notation.strip())
        result["notation"] = notation.strip()
        collapsed = " ".join((label or "").split())
        if len(collapsed) > 80:
            raise ValueError("A roll label is at most 80 characters.")
        if collapsed:
            result["roll_label"] = collapsed
    elif kind == "task":
        task = row.get("task")
        if not isinstance(task, str) or task not in TASKS:
            raise ValueError("Choose a recognized scene task.")
        result["task"] = task
    return result


def layer(world, campaign):
    inherited = [row for row in world if row.get("kind") in KNOWN]
    authored = {row["id"]: row for row in campaign if row.get("hidden") or row.get("kind") in KNOWN}
    current = [authored.pop(row["id"], row) for row in inherited] + list(authored.values())
    return [row for row in current if not row.get("hidden")]
