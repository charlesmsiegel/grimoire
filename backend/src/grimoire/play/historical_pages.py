"""Derive ordinary story and verified audiences from current, source-qualified V1 history."""
from __future__ import annotations

from collections.abc import Mapping

from grimoire.chats import CHAT_SCHEMA, chat_from_payload
from grimoire.core.identity import LegacyId, TranscriptRef
from grimoire.recovered_history import RECOVERED_CHAT_SCHEMA, history_page_from_payload, recovered_chat_from_payload
from grimoire.scene.transcript import WitnessedPage
from grimoire.store import RecordNotFound
from grimoire.transcripts import MAX_LABEL, Post, Speaker, Variant


def history_record(stored, chat):
    if stored.schema == RECOVERED_CHAT_SCHEMA:
        body = stored.payload
    elif stored.schema == CHAT_SCHEMA and isinstance(stored.payload, Mapping) and "v1_history" in stored.payload:
        body = stored.payload["v1_history"]
    else:
        return None
    return recovered_chat_from_payload(chat, RECOVERED_CHAT_SCHEMA, body)


def _original_cast(store, stored, history):
    # Repairs only record FUTURE play. No replacement earns a historical presence interval.
    if stored.schema != CHAT_SCHEMA or history.status != "complete":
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


def story_pages(store, chat):
    """None means an ordinary chat; an incomplete recovered file refuses the entire projection."""
    try:
        stored = store.read(chat).record
    except RecordNotFound:
        return None
    history = history_record(stored, chat)
    if history is None:
        return None
    audience = _original_cast(store, stored, history)
    physical = store.chat_transcript(chat)
    if physical.problems or len(physical.records) != history.first_page - 1 + history.page_count:
        raise ValueError("historical page_gap or unreadable directory")
    result = []
    next_ordinal = 0
    for seq in range(history.first_page, history.first_page + history.page_count):
        address = TranscriptRef(chat.campaign_id, chat.chat_id, seq)
        if address not in physical.records:
            raise ValueError("historical page_gap")
        page = physical.records[address].record
        parsed = history_page_from_payload(address, page.schema, page.payload)
        if (page.owner != stored.owner or parsed.source_sha256 != history.source.sha256
                or parsed.posts[0].ordinal != next_ordinal):
            raise ValueError("historical page provenance or ordering differs")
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
            result.append(WitnessedPage(address, tuple(posts), {"sha256": history.source.sha256},
                                        witnesses=tuple(witnesses)))
    return result
