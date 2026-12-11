"""Apply one reviewed whole-generation selection to its original canonical post slots."""
from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Mapping
from dataclasses import replace

from grimoire.core.identity import SourceRef
from grimoire.store import RecordEnvelope, RecordNotFound, StoredDefinition
from grimoire.store.jsonfmt import thaw


class ChoiceRefused(ValueError):
    def __init__(self, reason, message):
        self.reason = reason
        super().__init__(message)


STATE = "grimoire.v1-scene-choices/1"


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


def _pin(history, payload):
    key = "s-" + _digest([str(history.ref), history.source.sha256, payload])[:32]
    return SourceRef("import:" + history.source.archive_id, "response-state", key, "r1")


def read_state(store, history, record):
    raw = record.extra.get("response_state")
    if raw is None:
        return {"chat": str(history.ref), "source_sha256": history.source.sha256, "choices": {}, "edits": {},
                "invalidation": {}, "previous": None}
    ref = SourceRef.parse(raw)
    found = store.check_definition(ref)
    if (not isinstance(found, StoredDefinition) or found.envelope.owner != record.owner
            or found.envelope.extra.get("schema") != STATE or not isinstance(found.envelope.payload, Mapping)):
        raise ChoiceRefused("response_state_unavailable", "The selected response revision is unavailable.")
    data = thaw(found.envelope.payload)
    if (data.get("chat") != str(history.ref) or data.get("source_sha256") != history.source.sha256
            or ref != _pin(history, data)):
        raise ChoiceRefused("response_state_unavailable", "The response revision does not belong to this history.")
    return data


def put_state(store, history, current, state, handle, *, transaction=None):
    data = {**state, "previous": current.record.extra.get("response_state")}
    ref = _pin(history, data)
    envelope = RecordEnvelope(ref, data, owner=current.record.owner, extra={"schema": STATE})
    txn = transaction if transaction is not None else store.transaction()
    try:
        prior = store.read(ref)
    except RecordNotFound:
        txn.put(envelope, None)
    else:
        if prior.envelope != envelope:
            raise ChoiceRefused("response_conflict", "The candidate revision already has different content.")
    txn.put(replace(current.record, extra={**current.record.extra, "response_state": str(ref)}), current.etag)
    if transaction is None:
        txn.commit(handle)


def _original_ordinals(group):
    return set(group["ordinals"])


def _belongs(post, group):
    if group["kind"] == "response":
        return post.get("response_id") == group["id"]
    return post.get("choice_group") == group["id"] or post["ordinal"] in _original_ordinals(group)


def invalidation(posts, group, *, covered):
    members = [(i, p) for i, p in enumerate(posts) if _belongs(p, group)]
    start = members[0][0] if members else group.get("anchor", len(posts))
    hidden = max((str(p["excluded"]) for _, p in members if p.get("excluded")), default=None)
    return {"first": start, "excluded": hidden, "summary_invalidated": start < covered and hidden is None,
            "scene_break_reset": True}


def _visible_segments(parts):
    """Remove private Markdown comments across part boundaries, including a hidden part's speaker label."""
    inside = False
    for part in parts:
        text = part["content"]
        hidden_label = inside
        visible = []
        offset = 0
        while offset < len(text):
            marker = "-->" if inside else "<!--"
            pos = text.find(marker, offset)
            if pos < 0:
                if not inside:
                    visible.append(text[offset:])
                break
            if not inside:
                visible.append(text[offset:pos])
            offset = pos + len(marker)
            inside = not inside
        yield {**part, "content": "".join(visible).strip(), "hidden_label": hidden_label}


def project_variant(posts, group, variant):
    if variant.get("status") != "complete":
        raise ChoiceRefused("variant_incomplete", "Only a completed candidate can be selected.")
    members = [(i, p) for i, p in enumerate(posts) if _belongs(p, group)]
    at = members[0][0] if members else group.get("anchor")
    if at is None or at > len(posts):
        raise ChoiceRefused("stale_anchor", "The response no longer has its reviewed position.")
    old = {p.get("post_id"): p for _, p in members if p.get("post_id")}
    kept = [p for p in posts if not _belongs(p, group)]
    model = group.get("record", {})
    raw = variant.get("segments") if group["kind"] == "legacy" else variant.get("posts") or [variant]
    if (not isinstance(raw, list) or not raw or not all(isinstance(p, dict) and isinstance(p.get("content"), str)
            and p["content"].strip() for p in raw)):
        raise ChoiceRefused("variant_malformed", "The saved candidate has an unreadable part.")
    stamp = invalidation(posts, group, covered=0)["excluded"]
    default_ordinal = members[0][1]["ordinal"] if members else max(at - 1, 0)
    cursor = at
    for i, part in enumerate(_visible_segments(raw)):
        post_id = part.get("post_id") or uuid.uuid5(uuid.NAMESPACE_URL, "grimoire-post:" + variant["id"] +
                                                   (f"-{i}" if i else "")).hex
        if not isinstance(post_id, str) or any(p.get("post_id") == post_id for p in kept):
            raise ChoiceRefused("ambiguous_post_id", "Another canonical post already has the saved part’s identity.")
        after = part.get("after_post_id")
        if i and after:
            anchors = [j + 1 for j, p in enumerate(kept) if p.get("post_id") == after]
            if len(anchors) > 1:
                raise ChoiceRefused("ambiguous_post_id", "The recorded preceding post is ambiguous.")
            if anchors:
                cursor = anchors[0]
        previous = old.get(post_id, {})
        label = part.get("speaker", model.get("speaker")) or "Grimoire"
        if not isinstance(label, str) or label.startswith("\u2063") or label == "You":
            raise ChoiceRefused("response_authorship_unverified", "The response has an unsupported speaker.")
        row = {"post_id": post_id, "role": "assistant", "label": label, "speaker": part.get("speaker", model.get("speaker")),
               "ordinal": previous.get("ordinal", default_ordinal), "kind": "text", "choice_group": group["id"],
               "response_part": part.get("response_part") or "", "content": part["content"],
               "audience": previous.get("audience", part.get("audience", {}))}
        if group["kind"] == "response":
            row["response_id"] = group["id"]
        token = part.get("scene_state_token", variant.get("scene_state_token"))
        if isinstance(token, str) and token:
            row["scene_state_token"] = token
        if stamp:
            row["excluded"] = stamp
        if part.get("connection", variant.get("connection")):
            row["connection"] = part.get("connection", variant.get("connection"))
        if part["hidden_label"]:
            row.update(label="", role="unresolved", kind="comment", audience={}, excluded=stamp or True)
        kept.insert(cursor, row)
        cursor += 1
    return [{**p, "context_changed": True} if j > at and p.get("response_id") else p for j, p in enumerate(kept)]


def apply_state(groups, posts, state):
    for group_id, variants in state["edits"].items():
        if group_id not in groups:
            raise ChoiceRefused("response_basis_changed", "A revised reply has no verified source group.")
        groups[group_id]["variants"] = [*groups[group_id]["variants"], *variants]
    for group_id, variant_id in state["choices"].items():
        group = groups.get(group_id)
        selected = next((v for v in group["variants"] if v["id"] == variant_id), None) if group else None
        if not selected:
            raise ChoiceRefused("response_basis_changed", "A selected reply has no verified source candidate.")
        posts = project_variant(posts, group, selected)
        group.update(active=variant_id, edited=False)
    for group_id, hidden in state.get("retired", {}).items():
        group = groups.get(group_id)
        if group is None or not isinstance(hidden, list) or not all(isinstance(v, str) for v in hidden):
            raise ChoiceRefused("response_basis_changed", "The retired alternates have no verified source group.")
        if group["active"] in hidden:
            raise ChoiceRefused("response_basis_changed", "The current response was marked as retired.")
        hidden_ids = set(hidden)
        group["variants"] = [v for v in group["variants"] if v["id"] not in hidden_ids]
    retired = {rid for impact in state["invalidation"].values() for rid in impact.get("superseded_rounds", ())}
    if retired:
        for group in groups.values():
            if "rounds" in group:
                group["rounds"] = {rid: ({**r, "status": "superseded"} if rid in retired and isinstance(r, dict) else r)
                                   for rid, r in group["rounds"].items()}
    return posts


def revised_variant(group, variant, text, index=0):
    if not isinstance(text, str) or not text.strip():
        raise ChoiceRefused("invalid_field", "Enter the revised response.")
    key = "segments" if group["kind"] == "legacy" else "posts"
    parts = list(variant.get(key) or [variant])
    if type(index) is not int or not 0 <= index < len(parts):
        raise ChoiceRefused("invalid_field", "Choose an existing response part.")
    parts[index] = {**parts[index], "content": text}
    updates = {key: parts, "content": "\n\n".join(p["content"] for p in parts)}
    revision = "edit-" + _digest([group["id"], variant["id"], index, text])[:32]
    return {**variant, **updates, "id": revision, "parent": variant["id"], "status": "complete",
            "stored_rewrites": {}, "made_by": {"kind": "owner_edit"}}
