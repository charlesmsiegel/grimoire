"""Synthetic V1 history can be read without admitting a live V2 chat or actor audience."""
from dataclasses import replace

import pytest

from grimoire.chats import chat_from_payload
from grimoire.core.identity import ChatRef, TranscriptRef
from grimoire.transcripts import page_from_payload


def test_recovered_envelopes_roundtrip_but_always_refuse_legacy_readers():
    from grimoire import recovered_history as h
    ref = ChatRef("fixture", "scene")
    source = h.HistorySource("sample", "campaign-one", "campaigns/campaign-one/scenes/01--fixture.md",
                             "e" * 64, 400, "historical-id")
    cast = (h.HistoricalAppearance("pcs/fable", "player", "default", "a" * 64, False,
                                   (h.Presence(1, 3),), "missing"),)
    original = h.RecoveredChat(ref, "Fable", source, cast, "cast_pending", page_count=3, first_page=4)
    for chat in (original, replace(original, future={"approved": True})):
        assert chat.page_count == 3 and chat.first_page == 4
        payload = h.recovered_chat_to_payload(chat)
        assert h.recovered_chat_from_payload(ref, h.RECOVERED_CHAT_SCHEMA, payload) == chat
        with pytest.raises(ValueError, match="schema"):
            chat_from_payload(ref, h.RECOVERED_CHAT_SCHEMA, payload)
    page_ref = TranscriptRef("fixture", "scene", 1)
    posts = (h.HistoricalPost(0, "repeat", "You", "user", "text", "first", True),
             h.HistoricalPost(1, "repeat", "Rowan", "unresolved", "text", "second", stamp="Rowan"),
             h.HistoricalPost(2, None, "Note", "system", "note", "owner-only-note"))
    page = h.HistoryPage(page_ref, source.sha256, posts)
    payload = h.history_page_to_payload(page)
    assert h.history_page_from_payload(page_ref, h.HISTORY_PAGE_SCHEMA, payload) == page
    with pytest.raises(ValueError, match="schema"):
        page_from_payload(page_ref, h.HISTORY_PAGE_SCHEMA, payload)
    with pytest.raises(ValueError):
        replace(posts[-1], kind="unknown")
    with pytest.raises(ValueError):
        replace(page, posts=(posts[1], posts[0]))
    with pytest.raises(ValueError):
        h.history_page_from_payload(page_ref, h.HISTORY_PAGE_SCHEMA, {**payload, "audience": ["actor"]})
    with pytest.raises(ValueError):
        h.recovered_chat_from_payload(ref, h.RECOVERED_CHAT_SCHEMA, {**h.recovered_chat_to_payload(original), "roster": []})
    with pytest.raises(ValueError):
        replace(source, path="../other/notes")
