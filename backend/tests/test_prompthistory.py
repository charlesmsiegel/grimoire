"""A bounded history retains only known native lineage in the admitted session."""

from dataclasses import replace

import pytest

from grimoire.core.identity import ChatRef, InstanceRef
from grimoire.core.inference import InferenceStage
from grimoire.prompthistory import (
    MAX_CHATS, MAX_SNAPSHOT_BYTES, MAX_SNAPSHOTS, BufferedPrompt, CaptureRef, HistoryRefused, PromptHistory,
)
from grimoire.scene import CallRecord, SceneLine, Take, TurnRecord
from grimoire.scenestore import StoredTurn

CHAT = ChatRef("harbor", "ledger")
ACTOR = InstanceRef(CHAT.campaign_id, "character", "ferryman")
CREATED = "2026-01-01T00:00:00Z"


def recorded(number=1):
    record = TurnRecord(CHAT, number, "prompt")
    call = CallRecord("reply", InferenceStage.NPC_GENERATION, ACTOR.instance_id, 1, "accepted")
    line = SceneLine(f"{record.turn_id}.1.1", ACTOR, "Ferryman", "I see the marker.", ())
    take = Take(1, "proposed", "generated", (ACTOR,), (line,), (call,), "complete")
    stored = StoredTurn(record.with_take(take), f"revision-{number}")
    ref = CaptureRef(record.ref, 1, ACTOR, str(call.call_id(CHAT.campaign_id, record.plan_turn(1))))
    prompt = BufferedPrompt.build(ref, {"messages": [{"role": "user", "content": f"Look at marker {number}."}]})
    assert prompt is not None
    return stored, prompt


def enabled():
    session = PromptHistory()
    assert session.admit(CHAT, CREATED) is False
    assert session.configure(CHAT, True) is True
    ticket = session.ticket(CHAT, CREATED)
    assert ticket is not None
    return session, ticket


def test_disabled_admissions_count_towards_capacity_and_tickets_never_revive():
    session, original_ticket = enabled()
    turn, proposed = recorded()
    session.configure(CHAT, False)
    other = [ChatRef(CHAT.campaign_id, f"queue-{i}") for i in range(MAX_CHATS)]
    for chat in other:
        session.admit(chat, CREATED)
        session.configure(chat, True)
        session.configure(chat, False)
    with pytest.raises(HistoryRefused) as refused:
        session.configure(CHAT, True)
    assert refused.value.reason == "history_unavailable"
    session.admit(CHAT, CREATED)
    session.configure(CHAT, True)
    ticket = session.ticket(CHAT, CREATED)
    assert ticket is not original_ticket
    session.publish(CHAT, CREATED, original_ticket, turn, [proposed])
    assert session.project(CHAT, CREATED, ticket, {turn.record.ref: turn})["snapshots"] == []
    for chat in other[1:]:
        session.configure(chat, True)
    with pytest.raises(HistoryRefused) as refused:
        session.admit(other[0], CREATED)
    assert refused.value.reason == "history_capacity"


def test_bounds_eviction_and_fresh_result_objects():
    session, ticket = enabled()
    rows = [recorded(number) for number in range(1, MAX_SNAPSHOTS + 2)]
    turns = {turn.record.ref: turn for turn, _ in rows}
    for turn, prompt in rows:
        session.publish(CHAT, CREATED, ticket, turn, [prompt])
    entries = session.project(CHAT, CREATED, ticket, turns)["snapshots"]
    assert len(entries) == MAX_SNAPSHOTS and entries[0] == rows[-1][1].ref.view()
    assert rows[0][1].ref.view() not in entries
    ref = rows[-1][1].ref
    before = session.project(CHAT, CREATED, ticket, turns, ref)
    before["snapshot"]["messages"][0]["content"] = "mutated by the caller"
    after = session.project(CHAT, CREATED, ticket, turns, ref)
    assert after["snapshot"]["messages"][0]["content"] != "mutated by the caller"
    assert BufferedPrompt.build(ref, {"content": "é" * MAX_SNAPSHOT_BYTES}) is None
    assert BufferedPrompt.build(ref, {"content": "\ud800"}) is None


def test_unknown_replacement_retires_even_an_identical_address_after_a_known_local_write():
    session, ticket = enabled()
    landed, prompt = recorded()
    session.publish(CHAT, CREATED, ticket, landed, [prompt])
    kept_take = replace(landed.record.takes[0], state="kept")
    kept = replace(landed, record=landed.record.with_take(kept_take), etag="kept-revision")
    session.advance(landed, kept, verified=True)
    assert session.project(CHAT, CREATED, ticket, {kept.record.ref: kept}, prompt.ref)["status"] == "recorded"
    peer = replace(kept, etag="unknown-peer-revision")
    assert session.project(CHAT, CREATED, ticket, {peer.record.ref: peer}, prompt.ref)["status"] == "unavailable"
    assert session.project(CHAT, CREATED, ticket, {kept.record.ref: kept}, prompt.ref)["status"] == "unavailable"


def test_close_clears_scope_and_keeps_late_completions_ineligible():
    session, ticket = enabled()
    store, other = object(), object()
    assert session.bind(store) and not session.bind(other)
    landed, prompt = recorded()
    session.close()
    session.publish(CHAT, CREATED, ticket, landed, [prompt])
    assert session.project(CHAT, CREATED, ticket, {landed.record.ref: landed}, prompt.ref)["status"] == "unavailable"
    assert not session.bind(store)
