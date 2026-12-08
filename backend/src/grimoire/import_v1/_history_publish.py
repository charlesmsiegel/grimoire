"""Publish a verified scene, preserving local edits and immutable legacy transcript pages."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import asdict, replace

from grimoire.chats import CHAT_SCHEMA, chat_from_payload
from grimoire.core.identity import TranscriptRef, TurnRef
from grimoire.scene.model import parse_turn_id
from grimoire.history_original import original_records
from grimoire.recovered_history import (
    HISTORY_PAGE_SCHEMA, RECOVERED_CHAT_SCHEMA, HistoryPage, history_page_to_payload,
    recovered_chat_from_payload, recovered_chat_to_payload,
)
from grimoire.store import InvalidEnvelope, ScopeRecord, StoreError, etag
from grimoire.store.jsonfmt import MAX_FILE_BYTES, render
from grimoire.store.layout import address_parts
from grimoire.transcripts import MAX_POSTS_PER_PAGE, TRANSCRIPT_SCHEMA, page_from_payload

from ._map import MARKER


def _path(ref):
    return "/".join(address_parts(ref))


def local_state(store, ref, cache):
    """Scan a campaign once per read pass; a turn's address also protects a hand-edited payload."""
    if ref.campaign_id not in cache:
        seen = set()
        for scan in (store.campaign_turns, store.campaign_bookmarks, store.campaign_wrapups,
                     store.campaign_continuity, store.campaign_accepted):
            found = scan(ref.campaign_id)
            if found.problems:
                cache[ref.campaign_id] = None
                return "scene_state_unreadable"
            for address, stored in found.records.items():
                payload = stored.record.payload
                if not isinstance(payload, Mapping):
                    cache[ref.campaign_id] = None
                    return "scene_state_unreadable"
                if isinstance(address, TurnRef) and (turn := parse_turn_id(address.turn_id)):
                    seen.add(turn[0])
                for key in ("chat", "scene"):
                    if isinstance(payload.get(key), str):
                        seen.add(payload[key])
        cache[ref.campaign_id] = seen
    seen = cache[ref.campaign_id]
    if seen is None:
        return "scene_state_unreadable"
    if ref.chat_id in seen or str(ref) in seen:
        return "scene_played_or_referenced"
    return None


def _groups(plan, scene):
    groups, size = [], 0
    for post in scene.historical_posts:
        try:
            cost = len(render(asdict(post))) + 128
        except InvalidEnvelope:
            cost = MAX_FILE_BYTES + 1
        if cost > MAX_FILE_BYTES - 4096:
            plan._unresolve(scene.legacy_id, "transcript_unrepresentable",
                            f"ordinal {post.ordinal}, {len(post.text.encode('utf-8'))} UTF-8 bytes")
            return []
        if not groups or size + cost > MAX_FILE_BYTES // 2 or len(groups[-1]) >= MAX_POSTS_PER_PAGE:
            groups.append([])
            size = 0
        groups[-1].append(post)
        size += cost
    return groups


def _original(plan, scene):
    records = original_records(scene.ref, scene.history.source, scene.original, plan.owner)
    targets = []
    for record in records:
        path = _path(record.address)
        data = plan._rendered(path, "original", scene.legacy_id, record)
        if data is None:
            return None
        target = plan._decide(path, "original", scene.legacy_id, data, record, etag(data))
        targets.append(target)
        if (target.outcome not in ("present", "write") or
                target.outcome == "present" and (path not in plan.receipts.written or target.etag != etag(data))):
            plan._unresolve(scene.legacy_id, "scene_original_conflict", path)
            for item in targets:
                if item.outcome == "write":
                    plan.targets.pop(item.path)
            return None
    return targets


def _prior_pages(plan, scene, existing):
    prefix = _path(TranscriptRef(scene.ref.campaign_id, scene.ref.chat_id, 1)).rsplit("/", 1)[0] + "/"
    expected = {p: h for p, h in plan.receipts.written.items() if p.startswith(prefix)}
    actual = {_path(ref): page.etag for ref, page in existing.records.items()}
    if existing.problems or expected != actual:
        return "scene_transcript_changed"
    ordinal = 0
    for seq, (ref, page) in enumerate(existing.records.items(), 1):
        body = page.record.payload
        if (ref.seq != seq or page.record.owner != plan.owner or page.record.schema != TRANSCRIPT_SCHEMA
                or not isinstance(body, Mapping) or not isinstance(body.get("origin"), Mapping)
                or body["origin"].get("sha256") != scene.history.source.sha256
                or body["origin"].get("legacy_id") != scene.legacy_id):
            return "scene_page_provenance_unverified"
        try:
            posts = page_from_payload(ref, page.record.schema, body).posts
            for post in posts:
                original = scene.extras[MARKER]["posts"][ordinal]
                if (hashlib.sha256(post.text.encode()).hexdigest() != original["content_sha256"]
                        or post.source.get("v1_index") != ordinal
                        or post.source.get("v1_post_id") != original["post_id"] or post.speaker.actor is not None
                        or post.speaker.label != original["speaker"] or post.audience != "unknown"):
                    return "scene_page_provenance_unverified"
                ordinal += 1
        except (ValueError, IndexError, KeyError):
            return "scene_page_provenance_unverified"
    if existing.records and ordinal != len(scene.historical_posts):
        return "scene_page_provenance_unverified"
    return None


def _historical(record):
    if record.schema == RECOVERED_CHAT_SCHEMA:
        return recovered_chat_from_payload(record.address, record.schema, record.payload)
    if record.schema == CHAT_SCHEMA and isinstance(record.payload, Mapping) and "v1_history" in record.payload:
        return recovered_chat_from_payload(record.address, RECOVERED_CHAT_SCHEMA, record.payload["v1_history"])
    return None


def _mapping(history, record, status):
    cast = []
    if record.schema == CHAT_SCHEMA:
        chat = chat_from_payload(history.ref, record.schema, record.payload)
        cast = [str(b.actor) for b in chat.active_bindings()]
    return {"original": str(history.source.original_ref(history.ref)), "history_status": status, "cast": cast}


def _report_original(plan, scene, record, reason):
    pin = scene.history.source.original_ref(scene.ref)
    targets = _original(plan, scene)
    if targets is not None:
        for item in targets:
            plan._put(item)
        plan.scene_mapping[scene.ref] = _mapping(scene.history, record, reason)
        plan._unresolve(scene.legacy_id, reason, str(pin))


def publish(plan, scene, ordinary, desired, incomplete):
    """Decide the chat, all pages and source attachments before adding a single write to the batch."""
    path = _path(scene.ref)
    target = plan._decide(path, "chat", scene.legacy_id, None)
    if target.outcome == "removed":
        plan._unresolve(scene.legacy_id, "scene_deleted_in_v2")
        return
    if target.outcome == "conflict":
        return
    existing = plan.store.chat_transcript(scene.ref)
    first_page = 1
    history = scene.history
    if target.outcome != "write":
        try:
            stored = plan.store.read(scene.ref).record
        except (StoreError, ValueError, OSError):
            plan._unresolve(scene.legacy_id, "scene_provenance_unverified")
            return
        if stored.owner != plan.owner:
            plan._unresolve(scene.legacy_id, "scene_owner_mismatch")
            return
        try:
            prior_history = _historical(stored)
        except ValueError:
            plan._unresolve(scene.legacy_id, "scene_provenance_unverified")
            return
        if prior_history is not None:
            try:
                plan.scene_mapping[scene.ref] = _mapping(prior_history, stored, prior_history.status)
            except ValueError:
                plan._unresolve(scene.legacy_id, "scene_provenance_unverified")
                return
            if prior_history.source != history.source:
                plan.scene_mapping.pop(scene.ref)
                plan._unresolve(scene.legacy_id, "v1_changed", path)
                return
            # A repair or authored change is local V2 state. Never reconstruct it from V1.
            if prior_history.status != "complete" and history.status == "complete" and not incomplete:
                plan._unresolve(scene.legacy_id, "cast_not_bound", str(scene.ref))
            if stored.schema == CHAT_SCHEMA:
                plan._cast_bound(scene.ref, scene.legacy_id, scene.cast)
            if existing.problems or len(existing.records) != prior_history.first_page - 1 + prior_history.page_count:
                plan._unresolve(scene.legacy_id, "scene_transcript_changed")
            else:
                for ref, page in existing.records.items():
                    plan._decide(_path(ref), "transcript", scene.legacy_id, None)
                    if page.etag != plan.receipts.written.get(_path(ref)):
                        plan._unresolve(scene.legacy_id, "scene_transcript_changed", _path(ref))
            _original(plan, scene)
            return
        marker = stored.payload.get(MARKER) if isinstance(stored.payload, Mapping) else None
        proof = next((r for r in plan.receipts.mapping.get("scenes", ()) if r.get("chat") == str(scene.ref)
                      and r.get("legacy_id") == scene.legacy_id and r.get("sha256") == history.source.sha256), None)
        if (not proof or not isinstance(marker, Mapping) or marker.get("sha256") != history.source.sha256
                or marker.get("legacy_id") != scene.legacy_id or plan.receipts.desired.get(path) != desired):
            if isinstance(marker, Mapping) and marker.get("sha256") != history.source.sha256:
                plan._unresolve(scene.legacy_id, "v1_changed", path)
            plan._unresolve(scene.legacy_id, "scene_provenance_unverified")
            return
        try:
            prior = chat_from_payload(scene.ref, stored.schema, stored.payload)
        except ValueError:
            plan._unresolve(scene.legacy_id, "scene_provenance_unverified")
            return
        if {b.actor for b in prior.active_bindings()} != set(scene.cast):
            incomplete = True
        reason = _prior_pages(plan, scene, existing) or local_state(plan.store, scene.ref, plan.local_scene_state)
        if not reason and (prior.seq or target.outcome == "kept"):
            reason = "scene_edited_in_v2"
        if reason:
            _report_original(plan, scene, stored, reason)
            return
        # Preserve untouched, complete scenes' existing cast and initial roster.
        ordinary = stored
        first_page += len(existing.records)
        for ref in existing.records:
            plan._decide(_path(ref), "transcript", scene.legacy_id, None)
    elif existing.records or existing.problems or local_state(plan.store, scene.ref, plan.local_scene_state):
        target.outcome = "conflict"
        plan._unresolve(scene.legacy_id, "scene_target_has_local_state")
        return

    groups = _groups(plan, scene)
    if scene.historical_posts and not groups:
        history = replace(history, status="transcript_unrepresentable")
    elif incomplete and history.status == "complete":
        history = replace(history, status="cast_review_required")
    history = replace(history, page_count=len(groups), first_page=first_page)
    fields = recovered_chat_to_payload(history)
    if history.status == "complete":
        # Old receipts hash the scanner proof, which can include stamps inside Markdown comments.
        # Keep that hash for reconciliation without publishing hidden labels in a generic chat.
        marker = scene.extras[MARKER]
        proofs = marker["posts"]
        if (len(proofs) > 64 or any(post.kind == "comment" for post in scene.historical_posts)
                or len(json.dumps(proofs, ensure_ascii=True)) > 8192):
            marker = {k: v for k, v in marker.items() if k != "posts"}
            marker.update(post_count=len(proofs), proof_digest=desired)
        record = replace(ordinary, payload={**ordinary.payload, MARKER: marker, "v1_history": fields})
    else:
        record = ScopeRecord(scene.ref, RECOVERED_CHAT_SCHEMA, fields, owner=plan.owner)
    if plan._rendered(path, "chat", scene.legacy_id, record) is None:
        return
    pages = []
    for number, group in enumerate(groups, first_page):
        ref = TranscriptRef(scene.ref.campaign_id, scene.ref.chat_id, number)
        payload = history_page_to_payload(HistoryPage(ref, history.source.sha256, tuple(group)))
        page = ScopeRecord(ref, HISTORY_PAGE_SCHEMA, payload, owner=plan.owner, extra={"v1_scene": scene.legacy_id})
        data = plan._rendered(_path(ref), "transcript", scene.legacy_id, page)
        if data is None:
            return
        pages.append((ref, page, data))
    attachments = _original(plan, scene)
    if attachments is None:
        if target.outcome == "write":
            target.outcome = "conflict"
        return
    for item in attachments:
        plan._put(item)
    for ref, page, data in pages:
        plan._put(plan._decide(_path(ref), "transcript", scene.legacy_id, data, page, etag(data)))
    if target.outcome == "present":
        plan.history_expected[path] = target.etag
        plan.desired.flags.append({"code": "scene_history_upgrade", "chat": str(scene.ref)})
    target.outcome, target.envelope = "write", record
    plan.scene_mapping[scene.ref] = _mapping(history, record, history.status)
    plan.digests[path] = desired
    plan._put(target)
    plan.upgrading.add(scene.ref)
    plan.transcripts[scene.ref] = first_page - 1 + len(pages)
