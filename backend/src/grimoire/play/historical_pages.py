"""Derive ordinary story and verified audiences from current, source-qualified V1 history."""
from __future__ import annotations

from grimoire.scene_responses.schemas import base_schema

from collections.abc import Mapping
from types import MappingProxyType

from grimoire.chats import CHAT_SCHEMA, chat_from_payload
from grimoire.core.identity import LegacyId, TranscriptRef
from grimoire.recovered_history import RECOVERED_CHAT_SCHEMA, page_set_gap, recovered_chat_from_payload, verified_page
from grimoire.scene.transcript import WitnessedPage
from grimoire.store import RecordNotFound
from grimoire.transcripts import MAX_LABEL, Post, Speaker, Variant


def witnessed_page(address, posts, origin, *, witnesses):
    """Parse legacy routes at the adapter edge, retaining every alt text and occurrence index."""
    from grimoire.migrate_v1._images import _route
    from grimoire.migrate_v1._text import image_occurrences, is_external

    by_post = {}
    for post in posts:
        matches = tuple((start, end, alt, url if not is_external(url) and _route(url) is not None else None)
                        for start, end, alt, url in image_occurrences(post.text or ""))
        if matches:
            by_post[post.post_id] = matches
    return WitnessedPage(address, posts, origin, witnesses=witnesses, image_occurrences=MappingProxyType(by_post))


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


def story_pages(store, chat, phase="stored"):
    """None means an ordinary chat; an incomplete recovered file refuses the entire projection."""
    try:
        stored = store.read(chat).record
    except RecordNotFound:
        return None
    history = history_record(stored, chat)
    if history is None:
        return None
    audience = _original_cast(store, stored, history)
    if stored.extra.get("response_state") or stored.extra.get("response_files"):
        return _selected_pages(store, stored, history, audience, phase)
    physical = store.chat_transcript(chat)
    if physical.problems or page_set_gap(history, physical.records) is not None:
        raise ValueError("historical page_gap or unreadable directory")
    result = []
    next_ordinal = 0
    for address, entry in sorted(physical.records.items(), key=lambda item: item[0].seq):
        parsed = verified_page(history, stored.owner, address, entry.record, next_ordinal)
        if parsed is None:
            continue
        posts, witnesses = [], []
        for row in parsed.posts:
            next_ordinal += 1
            if row.kind != "text" or row.excluded:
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
            if not present:
                continue  # the dedicated human history view can still show this line in its original context
            posts.append(Post(f"p{row.ordinal + 1:06d}", Speaker(role, None, row.label), (Variant(row.text),), 0,
                              source={"v1_index": row.ordinal, "v1_post_id": row.original_id},
                              extras={"v1_narrator": True} if role == "narrator" else {}))
            witnesses.append(present)
        if posts:
            result.append(witnessed_page(address, tuple(posts), {"sha256": history.source.sha256},
                                        witnesses=tuple(witnesses)))
    return result


def _selected_pages(store, stored, history, audience, phase):
    from grimoire.scene_responses.library import load_choices
    from grimoire.transcripts import MAX_POSTS_PER_PAGE

    current = store.read(history.ref)
    from grimoire.scene_responses.evidence import source_part
    groups, rows = load_choices(store, history, current, stored.owner)
    if phase in ("display","prompt") and stored.extra.get("response_rules"):
        from grimoire.scene_responses.regex import Rules
        rows = Rules(store, history, stored, stored.owner).project(rows, phase)
    native = {store.read(actor).envelope.payload["v1"]["ref"]: actor for actor in audience}
    pages, posts, witnesses = [], [], []

    def flush():
        ref = TranscriptRef(history.ref.campaign_id, history.ref.chat_id, history.first_page + len(pages))
        pages.append(witnessed_page(ref, tuple(posts), {"sha256": history.source.sha256},
                                   witnesses=tuple(witnesses)))
        posts.clear()
        witnesses.clear()

    for index, row in enumerate(rows):
        if (row["kind"] != "text" or row["role"] == "unresolved" or row.get("excluded") or
                not row["content"] or len(row["label"]) > MAX_LABEL or not isinstance(row["audience"], Mapping)):
            continue
        present = frozenset(native[ref] for ref, seen in row["audience"].items() if seen is True and ref in native)
        if not present:
            continue
        source = {"v1_index": row["ordinal"], "v1_post_id": row.get("post_id")}
        part = source_part(groups, row, history.source.sha256)
        if part is not None:
            source["v1_response"] = part
        elif row.get("response_id"):
            source["v1_response_unverified"] = True
        posts.append(Post(f"p{index + 1:06d}", Speaker(row["role"], None, row["label"]),
                          (Variant(row["content"]),), 0,
                          source=source))
        witnesses.append(present)
        if len(posts) == MAX_POSTS_PER_PAGE:
            flush()
    if posts:
        flush()
    return pages
