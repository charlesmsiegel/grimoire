"""The Arena Skirmish transition and native replay contract."""

from copy import deepcopy

import pytest

from grimoire.core.identity import ChatRef, InstanceRef
from grimoire.encounters import Decision, Encounter, EncounterRefused, Seat, State, decode, encode

CHAT = ChatRef("arena", "ring")
PC, ONE, TWO = (InstanceRef("arena", "character", name) for name in ("pc", "one", "two"))
OWNER = "human:owner"


def started():
    return Encounter(CHAT, "open", OWNER, "sha256:" + "a" * 64, False,
                     (Seat(PC, "table"), Seat(ONE, "director"), Seat(TWO, "director")))


def wait_for(count):
    encounter, state = started(), State()
    for slot in range(count):
        seat = encounter.seats[state.slot]
        encounter, state = encounter.append(state, Decision(f"wait-{slot}", "wait", OWNER, seat.audience, seat.actor))
    return encounter, state


def test_receipts_always_leave_an_abort_slot():
    encounter, state = wait_for(127)
    seat = encounter.seats[state.slot]
    with pytest.raises(EncounterRefused) as refused:
        encounter.append(state, Decision("one-more", "wait", OWNER, seat.audience, seat.actor))
    assert refused.value.reason == "encounter_full"
    finished, result = encounter.append(state, Decision("close", "abort", OWNER, "director"))
    assert result.status == "aborted" and len(finished.decisions) == 128
    assert decode(encode(finished), CHAT) == (finished, result)


def test_last_allowed_offer_leaves_an_answer_and_abort():
    late, late_state = wait_for(126)
    with pytest.raises(EncounterRefused) as refused:
        late.append(late_state, Decision("later", "offer_surrender", OWNER, "table", PC, ONE))
    assert refused.value.reason == "encounter_full"
    encounter, state = wait_for(125)
    offered, waiting = encounter.append(state, Decision("offer", "offer_surrender", OWNER, "director", TWO, PC))
    accepted, won = offered.append(waiting, Decision("accept", "accept_surrender", OWNER, "table", PC))
    assert won.status == "surrendered" and decode(encode(accepted), CHAT) == (accepted, won)
    resumed, due = offered.append(waiting, Decision("decline", "decline_surrender", OWNER, "table", PC))
    assert due.offer is None and resumed.seats[due.slot].actor == PC
    ended, final = resumed.append(due, Decision("close", "abort", OWNER, "director"))
    assert len(ended.decisions) == 128 and decode(encode(ended), CHAT) == (ended, final)


def test_replay_rejects_forged_roles_turns_fields_and_faces():
    encounter = started()
    encounter, state = encounter.append(State(), Decision("press", "press", OWNER, "table", PC, ONE, 20))
    record = encode(encounter)
    for name, invalid in (("audience", "director"), ("by", "human:other"), ("actor", str(TWO)),
                          ("face", None), ("face", True), ("outcome", "failure"), ("operation", "open")):
        altered = deepcopy(record)
        altered["decisions"][0][name] = invalid
        with pytest.raises(ValueError):
            decode(altered, CHAT)
    with pytest.raises(ValueError, match="owning chat"):
        decode(record, ChatRef("arena", "another-ring"))
    assert decode(record, CHAT) == (encounter, state)
