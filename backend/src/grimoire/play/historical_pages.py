"""Derive ordinary story and verified audiences from current, source-qualified V1 history."""
from __future__ import annotations

from grimoire.scene_responses.schemas import base_schema

from collections.abc import Mapping
from collections import Counter
from dataclasses import replace
from hashlib import sha256
from types import MappingProxyType

from grimoire.chats import CHAT_SCHEMA, chat_from_payload
from grimoire.core.authority import AuthorityError, DIRECTOR
from grimoire.core.identity import LegacyId, TranscriptRef
from grimoire.evals.text import has_words
from grimoire.generation.brief import ReviewedHistoricalGrant, ReviewedHistoricalPost
from grimoire.imagestore import ART_PIN, pinned_base
from grimoire.import_v1.history_knowledge import (
    actor_proof, denial_address, original_posts, post_access_candidates, projection_proof,
    response_author_evidence, scoped_policy,
)
from grimoire.import_v1.replay_safety import visibility
from grimoire.ledgers.security import DurableAuthority
from grimoire.ledgers.sovereignty import SovereigntyLedger
from grimoire.recovered_history import RECOVERED_CHAT_SCHEMA, page_set_gap, recovered_chat_from_payload, verified_page
from grimoire.scene.transcript import WitnessedPage
from grimoire.store import RecordNotFound, StoreError
from grimoire.store.envelope import record_document
from grimoire.store.jsonfmt import etag, render
from grimoire.store.layout import address_parts
from grimoire.transcripts import MAX_LABEL, Post, Speaker, Variant


def witnessed_page(address, posts, origin, *, witnesses, access_only=frozenset()):
    """Parse legacy routes at the adapter edge, retaining every alt text and occurrence index."""
    from grimoire.migrate_v1._images import _route
    from grimoire.migrate_v1._text import image_occurrences, is_external

    by_post = {}
    for post in posts:
        matches = tuple((start, end, alt, url if not is_external(url) and _route(url) is not None else None)
                        for start, end, alt, url in image_occurrences(post.text or ""))
        if matches:
            by_post[post.post_id] = matches
    return WitnessedPage(address, posts, origin, witnesses=witnesses, image_occurrences=MappingProxyType(by_post),
                         access_only=access_only)


def history_record(stored, chat):
    if base_schema(stored.schema) == RECOVERED_CHAT_SCHEMA:
        body = stored.payload
    elif base_schema(stored.schema) == CHAT_SCHEMA and isinstance(stored.payload, Mapping) and "v1_history" in stored.payload:
        body = stored.payload["v1_history"]
    else:
        return None
    return recovered_chat_from_payload(chat, RECOVERED_CHAT_SCHEMA, body)


def _original_cast(store, stored, history):
    # Repairs only record FUTURE play. No replacement earns a historical presence interval.
    if base_schema(stored.schema) != CHAT_SCHEMA or history.status != "complete":
        return {}
    chat = chat_from_payload(history.ref, stored.schema, stored.payload)
    appearances = {a.ref: a for a in history.appearances if a.member and a.availability == "available"}
    legacy = str(LegacyId(history.source.archive_id, f"campaigns/{history.source.campaign}/appearances.json"))
    found = {}
    for entry in chat.roster:
        if entry.introduced_seq:
            continue
        try:
            instance = store.read(entry.actor).envelope
        except RecordNotFound:
            continue
        meta = instance.payload.get("v1") if isinstance(instance.payload, Mapping) else None
        if instance.owner != stored.owner or not isinstance(meta, Mapping) or meta.get("legacy_id") != legacy:
            continue
        appearance = appearances.get(meta.get("ref"))
        if (appearance is not None and appearance.base_sha256 and meta.get("base_sha256") == appearance.base_sha256
                and meta.get("role") == appearance.role):
            found[entry.actor] = appearance.presence
    return found


def story_pages(store, chat, phase="stored", *, choices=None):
    """None means an ordinary chat; an incomplete recovered file refuses the entire projection."""
    try:
        current = store.read(chat)
    except RecordNotFound:
        return None
    stored = current.record
    history = history_record(stored, chat)
    replay = visibility(store, current, history)
    if replay.accepted == 0 or replay.projection_problem:
        return []
    if history is None:
        return None
    audience = _original_cast(store, stored, history)
    ledger = scoped_policy(store, stored, history) if phase == "prompt" else None
    candidates = {}
    if replay.accepted is None and (stored.extra.get("response_state") or stored.extra.get("response_files")):
        projected = _selected_pages(store, current, history, audience, phase, ledger, candidates, choices=choices)
        return _apply_knowledge(store, stored, history, audience, ledger, candidates, projected)
    physical = store.chat_transcript(chat)
    if physical.problems or page_set_gap(history, physical.records) is not None:
        raise ValueError("historical page_gap or unreadable directory")
    result = []
    next_ordinal = 0
    for address, entry in sorted(physical.records.items(), key=lambda item: item[0].seq):
        parsed = verified_page(history, stored.owner, address, entry.record, next_ordinal)
        if parsed is None:
            continue
        posts, witnesses, access_only = [], [], set()
        for row in parsed.posts:
            next_ordinal += 1
            if not replay.permits(row.ordinal) or row.kind != "text" or row.excluded:
                continue
            # The historical owner view reads the typed original, including unresolved labels.
            # A copied or prompted line must be ordinary prose and retain the exact speaker label.
            if row.role == "unresolved" or len(row.label) > MAX_LABEL:
                continue
            role = row.role
            if row.label == "Grimoire" and row.stamp is None:
                role = "narrator"
            present = frozenset(actor for actor, intervals in audience.items() if any(
                span.start <= row.ordinal and (span.end is None or row.ordinal < span.end) for span in intervals))
            if not present and ledger is None:
                continue  # the dedicated human history view can still show this line in its original context
            post_id = f"p{row.ordinal + 1:06d}"
            if not present:
                access_only.add(post_id)
            candidates[post_id] = (row.ordinal, row.original_id, None, "", None, None, row.text)
            posts.append(Post(post_id, Speaker(role, None, row.label), (Variant(row.text),), 0,
                              source={"v1_index": row.ordinal, "v1_post_id": row.original_id},
                              extras={"v1_narrator": True} if role == "narrator" else {}))
            witnesses.append(present)
        if posts:
            result.append(witnessed_page(address, tuple(posts), {"sha256": history.source.sha256},
                                        witnesses=tuple(witnesses), access_only=frozenset(access_only)))
    return _apply_knowledge(store, stored, history, audience, ledger, candidates, result, replay=replay)


def _apply_knowledge(store, stored, history, audience, ledger, candidates, pages, *, replay=None):
    if ledger is None or ledger.intact and not ledger.entries:
        return pages
    if not ledger.intact:
        return [replace(page, witnesses=(frozenset(),) * len(page.posts)) for page in pages]
    from grimoire.effective import chat_snapshot
    from grimoire.history_original import OriginalUnavailable, read_original
    from grimoire.store import StoreError
    try:
        proof, unique_scene, receipt = projection_proof(store, stored, history)
        originals = original_posts(read_original(store, history.ref, history.source, stored.owner))
        refs = {ref: store.read(ref).envelope.payload["v1"]["ref"].replace("/", ":", 1) for ref in audience}
        named = _named_actors(store, stored, history, chat_snapshot, receipt) if unique_scene else {}
        replay_parts = {}
        if replay is not None and replay.response_file is not None:
            from grimoire.import_v1._replay_response_proof import accepted_parts
            from grimoire.scene_material import read_file

            replay_parts = accepted_parts(read_file(store, replay.response_file, stored.owner),
                                          history.source, originals, replay.accepted)
    except (OriginalUnavailable, StoreError, ValueError, KeyError, TypeError, OSError):
        return [replace(page, witnesses=(frozenset(),) * len(page.posts)) for page in pages]
    original_counts = Counter(denial_address(post) for post in originals)
    coordinates, available = {}, []
    authors = frozenset(refs.values())
    for post_id, (ordinal, pid, rid, part, verified, author, raw) in candidates.items():
        if ordinal in replay_parts:
            witness, response, source_text = replay_parts[ordinal]
            if witness["post_id"] == pid:
                rid, part = witness["response_id"], witness["response_part"]
                verified, raw = witness, source_text
                source_author = response.get("actor_ref")
                author = source_author if source_author in authors else None
        old = originals[ordinal] if type(ordinal) is int and 0 <= ordinal < len(originals) else None
        unkeyed = old is not None and bool(old.response.get("legacy_unkeyed"))
        if isinstance(rid, str) and original_counts[f"r-{rid}", part]:
            coordinate = (f"r-{rid}", part)
        elif old is not None and old.post_id and old.post_id == pid:
            coordinate = denial_address(old)
        else:
            coordinate = ("", "")
        coordinates[post_id] = (("", "") if unkeyed else coordinate, author)
        if unkeyed or original_counts[coordinate] != 1:
            continue
        if verified is not None:
            available.append((coordinate, verified["variant"], raw))
        elif old is not None and not old.excluded and old.post_id == pid and coordinate[0].startswith("p-"):
            available.append((coordinate, "", old.content))
    eligible = {}
    for page in pages:
        for post in page.posts:
            if post.speaker.role not in ("user", "character", "assistant") or post.speaker.label == "Grimoire":
                continue
            text = _without_media(post.text, page.image_occurrences.get(post.post_id, ()))
            if has_words(text):
                eligible[post.post_id] = text
    visible = Counter(coordinate for coordinate, _ in coordinates.values())
    active = {coordinates[post][0] for post in eligible}
    fingerprints = {coordinate: (variant, sha256(raw.encode("utf-8")).hexdigest()[:16])
                    for coordinate, variant, raw in available if coordinate in active and visible[coordinate] == 1}
    projected = {coordinates[post][0]: text for post, text in eligible.items() if coordinates[post][0] in fingerprints}
    proof = (proof, tuple(sorted((str(actor), person[2]) for actor, person in named.items())))
    return [_apply_page_access(page, ledger, refs, named, coordinates, projected, fingerprints, proof)
            for page in pages]


def _named_actors(store, stored, history, capture, receipt):
    if base_schema(stored.schema) != CHAT_SCHEMA:
        return {}
    authority = store.authority
    if not isinstance(authority, DurableAuthority):
        return {}
    try:
        state = SovereigntyLedger(authority).load(history.ref.campaign_id, verify=True)
    except (AuthorityError, StoreError, ValueError):
        return {}
    controls = {event.actor_id: event for event in state.control_history}
    roles = {a.ref: a for a in history.appearances if a.availability == "available" and a.role == "npc"}
    legacy = str(LegacyId(history.source.archive_id, f"campaigns/{history.source.campaign}/appearances.json"))
    scope = capture(store.load(), history.ref)
    result = {}
    for binding in scope.chat.active_bindings():
        actor = binding.actor
        if binding.role not in ("character", "actor") or actor is None:
            continue
        control = controls.get(actor.instance_id)
        if control is None or control.controller_id != DIRECTOR:
            continue
        try:
            stored_actor = store.read(actor)
            instance = stored_actor.envelope
            meta = instance.payload.get("v1", {})
            identity = meta.get("ref")
            if (instance.owner != stored.owner or meta.get("legacy_id") != legacy or meta.get("role") != "npc"
                    or not isinstance(identity, str) or not meta.get("base_sha256")):
                continue
            entity = scope.snapshot.entity(actor)
            if entity.resolved_source is None or entity.resolved_source != scope.snapshot.instance(actor).source:
                continue
            appearance = roles.get(identity)
            attended = appearance is not None and appearance.base_sha256 == meta["base_sha256"]
            if not attended and not _campaign_actor(receipt, stored_actor, legacy, identity, entity.resolved_source):
                continue
            proof = actor_proof(store, history.ref, actor, entity.resolved_source, stored.owner, stored_actor.etag)
            result[actor] = (identity.replace("/", ":", 1), entity.name, (control, proof))
        except (ValueError, RecordNotFound):
            continue
    counts = Counter(ref for ref, _, _ in result.values())
    return {actor: person for actor, person in result.items() if counts[person[0]] == 1}


def _campaign_actor(receipt, stored, legacy, identity, source):
    """A later entrant needs the exact imported campaign instance, regardless of past attendance."""
    record = stored.envelope
    actor = record.address
    approved = receipt["written"].get("/".join(address_parts(actor)))
    if approved != stored.etag:
        if approved is None or record.base is None or pinned_base(record.extra.get(ART_PIN)) != record.base:
            return False
        # Binding the existing instance may freeze its art. The rest must still match the imported bytes.
        original = record_document(record, None)
        original.pop(ART_PIN)
        if etag(render(original)) != approved:
            return False
    return any((row.get("ref"), row.get("legacy_id"), row.get("v1_ref"), row.get("derives_from"), row.get("role"))
               == (str(actor), legacy, identity, str(source), "npc") for row in receipt["mapping"].get("actors", ()))


def _apply_page_access(page, ledger, refs, named, coordinates, projected, fingerprints, proof):
    witnesses, grants = [], []
    for post, present in zip(page.posts, page.witnesses, strict=True):
        (key, part), author = coordinates[post.post_id]
        allowed = set(present)
        for actor in present | named.keys():
            ref, name, _ = named.get(actor, (refs.get(actor), None, ()))
            options = post_access_candidates(ledger, ref, name, key, part, author=author, fingerprints=fingerprints)
            decision, _ = options[0]
            if decision is not None or ref is None:
                allowed.discard(actor)
            if decision is not None and actor in named and (key, part) in projected:
                quoted = []
                for state, entry_id in options:
                    if state == "unaware":
                        break
                    subject = tuple((row["key"], row["part"]) for row in ledger.entries[entry_id]["subject"]["posts"])
                    quoted.append(ReviewedHistoricalGrant(entry_id, state, projected[key, part],
                                                          tuple((member, projected[member]) for member in subject)))
                grants.append((actor, ReviewedHistoricalPost((key, part), tuple(quoted), options[-1][0] == "unaware")))
        witnesses.append(frozenset(allowed))
    return replace(page, witnesses=tuple(witnesses), reviewed_access=tuple(grants), knowledge_proof=proof)


def _without_media(text, occurrences):
    offset = 0
    parts = []
    for start, end, _, _ in occurrences:
        parts.append(text[offset:start])
        offset = end
    return ("".join(parts) + text[offset:]).strip()


def _selected_pages(store, current, history, audience, phase, ledger, candidates, *, choices=None):
    stored = current.record
    from grimoire.scene_responses.library import load_choices
    from grimoire.transcripts import MAX_POSTS_PER_PAGE

    from grimoire.scene_responses.evidence import source_part
    if choices is None:
        choices = load_choices(store, history, current, stored.owner)
    groups, rows = choices
    raw_rows = rows
    author_evidence = ledger is not None and groups and response_author_evidence(store, history.ref, stored, history)
    if phase in ("display","prompt") and stored.extra.get("response_rules"):
        from grimoire.scene_responses.regex import Rules
        rows = Rules(store, history, stored, stored.owner).project(rows, phase)
    native = {store.read(actor).envelope.payload["v1"]["ref"]: actor for actor in audience}
    pages, posts, witnesses, access_only = [], [], [], set()

    def flush():
        ref = TranscriptRef(history.ref.campaign_id, history.ref.chat_id, history.first_page + len(pages))
        pages.append(witnessed_page(ref, tuple(posts), {"sha256": history.source.sha256},
                                   witnesses=tuple(witnesses), access_only=frozenset(access_only)))
        posts.clear()
        witnesses.clear()
        access_only.clear()

    for index, row in enumerate(rows):
        if (row["kind"] != "text" or row["role"] == "unresolved" or row.get("excluded") or
                not row["content"] or len(row["label"]) > MAX_LABEL or not isinstance(row["audience"], Mapping)):
            continue
        present = frozenset(native[ref] for ref, seen in row["audience"].items() if seen is True and ref in native)
        if not present and ledger is None:
            continue
        source = {"v1_index": row["ordinal"], "v1_post_id": row.get("post_id")}
        part = source_part(groups, row, history.source.sha256)
        if part is not None:
            source["v1_response"] = part
        elif row.get("response_id"):
            source["v1_response_unverified"] = True
        post_id = f"p{index + 1:06d}"
        if not present:
            access_only.add(post_id)
        posts.append(Post(post_id, Speaker(row["role"], None, row["label"]),
                          (Variant(row["content"]),), 0,
                          source=source))
        author = groups[part["response_id"]]["record"].get("actor_ref") if part is not None and author_evidence else None
        if not isinstance(author, str) or author.replace(":", "/", 1) not in native:
            author = None
        candidates[post_id] = (row["ordinal"], row.get("post_id"), row.get("response_id"),
                               row.get("response_part") or "", part if author_evidence else None, author,
                               raw_rows[index]["content"])
        witnesses.append(present)
        if len(posts) == MAX_POSTS_PER_PAGE:
            flush()
    if posts:
        flush()
    return pages
