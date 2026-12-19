"""Publish a verified scene, preserving local edits and immutable legacy transcript pages."""
from __future__ import annotations

from grimoire.chats.schemas import carry_protection
from grimoire.scene_responses.schemas import base_schema, protected_schema

import hashlib
import json
from collections.abc import Mapping
from dataclasses import asdict, replace

from grimoire import history_directions
from grimoire.chats import CHAT_SCHEMA, chat_from_payload
from grimoire.core.identity import TranscriptRef, TurnRef
from grimoire.scene.model import parse_turn_id
from grimoire.history_original import original_records
from grimoire.migrate_v1._layout import TRACKER_FIELD_LAYER
from grimoire.recovered_history import (
    HISTORY_PAGE_SCHEMA, RECOVERED_CHAT_SCHEMA, HistoryPage, history_page_to_payload,
    page_set_gap, recovered_chat_from_payload, recovered_chat_to_payload, verified_page,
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
    if base_schema(record.schema) == RECOVERED_CHAT_SCHEMA:
        return recovered_chat_from_payload(record.address, record.schema, record.payload)
    if base_schema(record.schema) == CHAT_SCHEMA and isinstance(record.payload, Mapping) and "v1_history" in record.payload:
        return recovered_chat_from_payload(record.address, RECOVERED_CHAT_SCHEMA, record.payload["v1_history"])
    return None


def _mapping(history, record, status):
    cast = []
    if base_schema(record.schema) == CHAT_SCHEMA:
        chat = chat_from_payload(history.ref, record.schema, record.payload)
        cast = [str(b.actor) for b in chat.active_bindings()]
    return {"original": str(history.source.original_ref(history.ref)), "history_status": status, "cast": cast}


def _report_original(plan, scene, record, reason):
    pin = scene.history.source.original_ref(scene.ref)
    targets = _original(plan, scene)
    if targets is not None:
        for item in targets:
            plan._put(item)
        plan.scene_mapping[scene.ref] = {**_mapping(scene.history, record, reason), "transcript_unavailable": reason}
        plan._unresolve(scene.legacy_id, reason, str(pin))


def _verified_native_history(plan, scene, history, existing, *, keep_directions=False):
    if existing.problems or page_set_gap(history, existing.records) is not None:
        return "scene_transcript_changed"
    next_ordinal = 0
    note_keys = set()
    for ref, stored in existing.records.items():
        key = _path(ref)
        if stored.etag != plan.receipts.written.get(key):
            return "scene_transcript_changed"
        try:
            parsed = verified_page(history, plan.owner, ref, stored.record, next_ordinal)
        except (ValueError, KeyError, TypeError):
            return "scene_page_provenance_unverified"
        if parsed is not None:
            for post in parsed.posts:
                if next_ordinal >= len(scene.historical_posts):
                    return "scene_page_provenance_unverified"
                expected = scene.historical_posts[next_ordinal]
                # Another V1 appearance selection can change inferred roles. The file's
                # original post position, stamp, text and exclusions still have to match.
                if replace(post, role=expected.role) != expected:
                    return "scene_page_provenance_unverified"
                next_ordinal += 1
                if post.kind == "note":
                    note = history_directions.direction_ref(history, post.ordinal)
                    note_keys.add((note.kind, note.entity_id))
        plan._decide(key, "transcript", scene.legacy_id, None)
    if note_keys and not keep_directions:
        source = history_directions.source_for(history.source.archive_id)
        if source not in plan.direction_entities:
            plan.direction_entities[source] = set(plan.store.source_entities(source))
        if note_keys & plan.direction_entities[source]:
            return "scene_edited_in_v2"
    if next_ordinal != len(scene.historical_posts):
        return "scene_page_provenance_unverified"
    for record in original_records(scene.ref, history.source, scene.original, plan.owner):
        key = _path(record.address)
        expected = plan.receipts.written.get(key)
        raw = plan._rendered(key, "original", scene.legacy_id, record)
        if not expected or raw is None or etag(raw) != expected:
            return "scene_original_conflict"
        target = plan._decide(key, "original", scene.legacy_id, None)
        if target.outcome != "present" or target.etag != expected:
            return "scene_original_conflict"
    if note_keys and not keep_directions:
        plan.direction_absences.setdefault(source, set()).update(note_keys)
    return None


def _readmit_kept_history(plan, scene, record, target, prior, existing, *, keep_edits=False):
    """An owner-edited scene needs a fresh receipt, without rewriting the chat, notes or native turns."""
    from ._receipts import ReceiptHistory
    from ._scene_identity import history_base, written_history

    proof = plan.receipts.report.get("scene_identities", {}).get(str(scene.ref), {})
    if (base_schema(record.schema) != RECOVERED_CHAT_SCHEMA or not proof or proof["unique"] and "admitted_run" not in proof or
            scene.history.status not in ("complete", "cast_review_required", "scene_authorship_unresolved",
                                         "scene_identity_reconciled")):
        return False
    state = local_state(plan.store, scene.ref, plan.local_scene_state)
    if target.outcome == "present" and prior.status == "scene_identity_duplicate" and not (state or keep_edits or proof["unique"]):
        return False  # the normal in-place transition can preserve the imported envelope
    reason = None
    if (prior.status not in {"scene_identity_duplicate", "cast_review_required", "scene_identity_reconciled",
                             "scene_authorship_unresolved"} or proof.get("campaign") != prior.source.campaign or proof.get("legacy_id") != scene.legacy_id or
            proof.get("sha256") != prior.source.sha256 or proof.get("identity") != prior.source.scene_id):
        reason = "scene_provenance_unverified"
    elif state == "scene_state_unreadable":
        reason = state
    else:
        # Older native proofs include the V1 title. Once readmitted, only the title and the
        # independently receipted future are editable without changing historical identity.
        labels = ("",) if proof.get("admitted_run") else (prior.label, scene.label)
        if proof.get("base") is None:
            # A first collision on a pre-witness receipt can leave the native chat untouched.
            # Recover its exact last write before accepting a new physical-identity admission.
            name = f"import:{prior.source.archive_id}"
            receipts = ReceiptHistory(prior.source.archive_id, plan.store.read_source(name).manifest,
                                      plan.store.source_entities(name), plan.store.check_definition)
            _, fields = receipts.read(receipts.head)
            verified = written_history(receipts, fields, record, replace(prior, label=scene.label), for_play=False)
        else:
            verified = any(proof["base"] == history_base(record, prior, label) for label in labels)
        if not verified:
            reason = "scene_provenance_unverified"
    if not reason:
        reason = _verified_native_history(plan, scene, prior, existing, keep_directions=True)
    if reason:
        plan.scene_mapping[scene.ref] = _mapping(prior, record, reason)
        plan._unresolve(scene.legacy_id, reason, str(scene.ref))
        return True
    plan.transcripts[scene.ref] = prior.first_page - 1 + prior.page_count
    if not proof["unique"]:
        plan.readmissions[scene.ref] = history_base(record, prior, "")
        plan.desired.flags.append({"code": "scene_identity_changed", "chat": str(scene.ref),
                                   "status": "scene_identity_reconciled"})
    plan.scene_mapping[scene.ref] = _mapping(prior, record, "scene_identity_reconciled")
    return True


def _identity_change(plan, scene, stored, target, prior, existing, desired):
    """Reclassify an unchanged native chat in place. Its pages, original and address stay fixed."""
    status = scene.history.status
    if "scene_identity_duplicate" not in (status, prior.status):
        return False
    if status in ("complete", "cast_review_required", "scene_authorship_unresolved"):
        status = "scene_identity_reconciled"
    reason = local_state(plan.store, scene.ref, plan.local_scene_state)
    if not reason and (target.outcome != "present" or prior.future is not None or (
            base_schema(stored.schema) == CHAT_SCHEMA and chat_from_payload(scene.ref, stored.schema, stored.payload).seq)):
        reason = "scene_edited_in_v2"
    if not reason and status == prior.status:
        return False
    if not reason and (plan.receipts.desired.get(target.path) != desired or
                       not plan.scene_claims.by_file.get(scene.legacy_id)):
        reason = "scene_provenance_unverified"
    if not reason:
        reason = _verified_native_history(plan, scene, prior, existing)
    if reason == "scene_edited_in_v2" and _readmit_kept_history(
            plan, scene, stored, target, prior, existing, keep_edits=True):
        return True
    if reason:
        plan.scene_mapping[scene.ref] = _mapping(prior, stored, reason)
        plan._unresolve(scene.legacy_id, reason, str(scene.ref))
        return True
    history = replace(prior, status=status)
    schema = carry_protection(stored.schema, RECOVERED_CHAT_SCHEMA)
    extra = stored.extra
    from grimoire.chats.schemas import KNOWLEDGE_BINDING

    binding = extra.get(KNOWLEDGE_BINDING)
    if isinstance(binding, Mapping) and base_schema(binding.get("identity_schema")) == CHAT_SCHEMA:
        compatible = carry_protection(binding["identity_schema"], RECOVERED_CHAT_SCHEMA)
        extra = {**extra, KNOWLEDGE_BINDING: {**binding, "identity_schema": compatible}}
    record = replace(stored, schema=schema, extra=extra, payload=recovered_chat_to_payload(history))
    record = _with_response_files(plan, scene, record)
    plan.history_expected[target.path] = target.etag
    target.outcome, target.envelope = "write", record
    plan._put(target)
    plan.digests[target.path] = desired
    plan.upgrading.add(scene.ref)
    plan.transcripts[scene.ref] = history.first_page - 1 + history.page_count
    plan.scene_mapping[scene.ref] = _mapping(history, record, status)
    plan.desired.flags.append({"code": "scene_identity_changed", "chat": str(scene.ref), "status": status})
    return True


def _with_response_files(plan, scene, record):
    from grimoire.core.identity import ScopeRef
    from grimoire.migrate_v1._layout import TRACKER_INDEX, TRACKER_SNAPSHOT
    from grimoire.migrate_v1._sampling import FAMILY as SAMPLER
    from ._instruction_sources import CHRONICLE_FILES, COMMITMENTS, REPLAY
    from grimoire.migrate_v1._layout import ROLL_FILES, STORY_FILES
    from .reference_data import PENDING as REFERENCE_FILES
    from .quick_reply_records import FAMILY as QUICK_REPLIES

    campaign = next(c for c in plan.desired.campaigns if c.campaign_id == scene.ref.campaign_id)
    own = str(ScopeRef(campaign.campaign_id))
    scene_path = scene.history.source.path
    scene_stem = scene_path[:-3]
    pins = []
    has_rules = False
    for item in plan.instruction_mapping:
        if item["scope"] not in (own, campaign.world):
            continue
        family, path = item["family"], item["path"]
        if family in (
            "history_knowledge", "change_journal", "campaign_facts", "relationship_standing", "relationship_history",
            QUICK_REPLIES, TRACKER_FIELD_LAYER, TRACKER_INDEX, TRACKER_SNAPSHOT, REPLAY,
            "campaign_clock", "campaign_calendar", "scheduled_events_source", COMMITMENTS, SAMPLER,
        ) or family in CHRONICLE_FILES or family in STORY_FILES.values() or family in REFERENCE_FILES:
            continue
        # Replay only accepts the literal V1 witness names. Aliases are Director history only.
        if family in ROLL_FILES.values() and path.rsplit("/", 1)[-1] not in ROLL_FILES:
            continue
        if family in ("alternates", "steering", "review_witness") and not path.startswith(scene_stem + "."):
            continue
        if family == "rewrites" and path.rsplit("/", 1)[-1] != f"{scene.history.source.scene_id}.json":
            continue
        if family == "response_snapshot":
            selected = plan.response_snapshots.get(own, {}).get(scene.history.source.scene_id, ())
            if path.partition("/response-prompts/")[2] not in selected:
                continue
        has_rules |= family.endswith("_regex")
        pins.append(item["ref"])
    if record.extra.get("response_files"):
        from grimoire.scene_responses.library import pinned_files
        from grimoire.history_original import OriginalUnavailable
        try:
            previous = pinned_files(plan.store, scene.history, record, plan.owner)
        except OriginalUnavailable:
            plan._unresolve(scene.legacy_id, "prior_instruction_original_unavailable")
            return record
        selected = {str(s.pin):s for s, _, _ in plan.desired.instruction_files if str(s.pin) in pins}
        active = {source.path:source for source in selected.values()}
        for path, (_, prior) in previous.items():
            candidate = active.get(path)
            if candidate is None or candidate.pin == prior.pin:
                active[path] = prior
                continue
            same_parent = (candidate.parent_sha256 or candidate.sha256) == (prior.parent_sha256 or prior.sha256)
            if same_parent and not candidate.parent_sha256:
                continue
            if same_parent and prior.parent_sha256 and set(prior.members) <= set(candidate.members):
                continue
            if not same_parent or prior.parent_sha256 and not set(candidate.members) <= set(prior.members):
                plan._unresolve(scene.legacy_id, "instruction_source_revision_conflict", path)
            active[path] = prior
        pins = [str(source.pin) for source in active.values()]
        has_rules = any(source.family.endswith("_regex") for source in active.values())
    if not pins:
        return record
    return replace(record, schema=protected_schema(record.schema), extra={
        **record.extra, **({"prompt_layout": plan.desired.prompt_layout} if plan.desired.prompt_layout else {}),
        "response_files": sorted(pins), "response_rules": has_rules, "response_players": scene.response_players})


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
            if _readmit_kept_history(plan, scene, stored, target, prior_history, existing):
                return
            if _identity_change(plan, scene, stored, target, prior_history, existing, desired):
                return
            # A repair or authored change is local V2 state. Never reconstruct it from V1.
            if prior_history.status != "complete" and history.status == "complete" and not incomplete:
                plan._unresolve(scene.legacy_id, "cast_not_bound", str(scene.ref))
            if base_schema(stored.schema) == CHAT_SCHEMA:
                plan._cast_bound(scene.ref, scene.legacy_id, scene.cast)
            if existing.problems or len(existing.records) != prior_history.first_page - 1 + prior_history.page_count:
                plan._unresolve(scene.legacy_id, "scene_transcript_changed")
            else:
                for ref, page in existing.records.items():
                    plan._decide(_path(ref), "transcript", scene.legacy_id, None)
                    if page.etag != plan.receipts.written.get(_path(ref)):
                        plan._unresolve(scene.legacy_id, "scene_transcript_changed", _path(ref))
            _original(plan, scene)
            upgraded = _with_response_files(plan, scene, stored)
            if upgraded != stored:
                if (target.outcome != "present" or existing.problems or prior_history.future is not None
                        or local_state(plan.store, scene.ref, plan.local_scene_state)
                        or any(page.etag != plan.receipts.written.get(_path(ref))
                               for ref, page in existing.records.items())):
                    plan._unresolve(scene.legacy_id, "scene_response_upgrade_blocked")
                elif plan._rendered(path, "chat", scene.legacy_id, upgraded) is not None:
                    plan.history_expected[path] = target.etag
                    target.outcome, target.envelope = "write", upgraded
                    plan.digests[path] = desired
                    plan._put(target)
                    plan.upgrading.add(scene.ref)
                    plan.transcripts[scene.ref] = len(existing.records)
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
    record = _with_response_files(plan, scene, record)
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
