"""The rules and replay of one Arena Skirmish encounter."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

from grimoire.core.identity import ChatRef, InstanceRef, SourceRef, validate_segment
from grimoire.principals import is_human
from grimoire.rolls import resolve
from grimoire.rulesets import D20Check

MODULE = SourceRef.parse("builtin:grimoire/ruleset/arena-skirmish@r1")
PRESS = D20Check("strength", "balance", 11, 0)
MAX_RECEIPTS = 128
MAX_OPERATION = 64
MIN_SEATS = 2
MAX_SEATS = 4
AUDIENCES = frozenset({"director", "table"})
RESPONSES = frozenset({"accept_surrender", "decline_surrender"})
TARGETED = frozenset({"press", "offer_surrender"})
ACTIONS = TARGETED | RESPONSES | {"wait", "rise", "abort"}


class EncounterRefused(ValueError):
    """A tactical decision refused by the current state or authority."""

    def __init__(self, reason: str, message: str) -> None:
        self.reason = reason
        super().__init__(message)


def operation_id(value: str) -> None:
    validate_segment(value, "operation")
    if len(value) > MAX_OPERATION:
        raise ValueError(f"operation needs at most {MAX_OPERATION} characters")


@dataclass(frozen=True, slots=True)
class Seat:
    """One qualified participant and the role that controls its choices."""

    actor: InstanceRef
    audience: str

    def __post_init__(self) -> None:
        if type(self.actor) is not InstanceRef or type(self.audience) is not str or self.audience not in AUDIENCES:
            raise ValueError("a seat needs a qualified actor and one authority role")


@dataclass(frozen=True, slots=True)
class Decision:
    """One explicit decision, with a raw face only when a press resolves."""

    operation: str
    kind: str
    by: str
    audience: str
    actor: InstanceRef | None = None
    target: InstanceRef | None = None
    face: int | None = None

    def __post_init__(self) -> None:
        operation_id(self.operation)
        if type(self.kind) is not str or self.kind not in ACTIONS or not is_human(self.by):
            raise ValueError("a decision needs a supported action and a human recorder")
        if type(self.audience) is not str or self.audience not in AUDIENCES:
            raise ValueError("choose the table or director role")
        if self.kind == "abort":
            if self.actor is not None or self.audience != "director":
                raise ValueError("an abort belongs to the director and names no actor")
        elif type(self.actor) is not InstanceRef:
            raise ValueError("an action needs a qualified actor")
        if (self.kind in TARGETED and type(self.target) is not InstanceRef
                or self.kind not in TARGETED and self.target is not None):
            raise ValueError("only press and offer_surrender require a qualified target")
        if self.face is not None and (self.kind != "press" or type(self.face) is not int or not 1 <= self.face <= 20):
            raise ValueError("only a press can record the face of a d20")

    @property
    def outcome(self) -> str | None:
        if self.face is None:
            return None
        return "success" if resolve(PRESS, (self.face,)).success else "failure"


@dataclass(frozen=True, slots=True)
class State:
    """The tactical state produced by replaying the encounter journal."""

    slot: int = 0
    rounds_completed: int = 0
    prone: frozenset[InstanceRef] = frozenset()
    offer: tuple[InstanceRef, InstanceRef] | None = None
    status: str = "active"


@dataclass(frozen=True, slots=True)
class Encounter:
    """The opening agreement and ordered, already committed decisions."""

    chat: ChatRef
    opening: str
    by: str
    line: str
    explicit_stage: bool
    seats: tuple[Seat, ...]
    decisions: tuple[Decision, ...] = ()

    def __post_init__(self) -> None:
        operation_id(self.opening)
        if type(self.chat) is not ChatRef or not is_human(self.by) or type(self.explicit_stage) is not bool:
            raise ValueError("the opening needs a qualified chat, human recorder and staging mode")
        if type(self.line) is not str or not re.fullmatch(r"sha256:[0-9a-f]{64}", self.line):
            raise ValueError("the opening needs its active line digest")
        if type(self.seats) is not tuple or not MIN_SEATS <= len(self.seats) <= MAX_SEATS:
            raise ValueError("choose two to four participants")
        if any(type(seat) is not Seat or seat.actor.campaign_id != self.chat.campaign_id for seat in self.seats):
            raise ValueError("every participant must belong to the chat's campaign")
        if (len({seat.actor for seat in self.seats}) != len(self.seats)
                or sum(seat.audience == "table" for seat in self.seats) != 1):
            raise ValueError("choose distinct participants with one table controller")
        if type(self.decisions) is not tuple or len(self.decisions) > MAX_RECEIPTS:
            raise ValueError("the encounter receipts exceed their bound")

    @property
    def table(self) -> InstanceRef:
        return next(seat.actor for seat in self.seats if seat.audience == "table")

    def seat(self, actor: InstanceRef | None) -> Seat:
        for seat in self.seats:
            if seat.actor == actor:
                return seat
        raise EncounterRefused("not_participant", "The actor is outside this encounter.")

    def replay(self) -> State:
        """Rebuild and validate the encounter from its native decisions."""
        state = State()
        seen = {self.opening}
        for index, decision in enumerate(self.decisions):
            if type(decision) is not Decision or decision.operation in seen:
                raise ValueError("each encounter receipt needs its own operation id")
            seen.add(decision.operation)
            state = _advance(self, state, decision, index)
        return state

    def append(self, state: State, decision: Decision) -> tuple[Encounter, State]:
        """Apply one decision to the current replayed state."""
        if decision.operation == self.opening or any(old.operation == decision.operation for old in self.decisions):
            raise EncounterRefused("operation_used", "This operation id records a different encounter decision.")
        after = _advance(self, state, decision, len(self.decisions))
        return replace(self, decisions=(*self.decisions, decision)), after


def _advance(encounter: Encounter, state: State, decision: Decision, receipts: int) -> State:
    if state.status != "active":
        raise EncounterRefused("encounter_closed", "The encounter already ended.")
    if decision.kind == "abort":
        if receipts >= MAX_RECEIPTS:
            raise EncounterRefused("encounter_full", "The encounter has no remaining receipt slots.")
        return replace(state, offer=None, status="aborted")

    seat = encounter.seat(decision.actor)
    if seat.audience != decision.audience or (seat.audience == "table" and decision.by != encounter.by):
        raise EncounterRefused("not_authorized", "This role cannot choose for the participant.")
    if state.offer is not None:
        if decision.kind not in RESPONSES or seat.actor != state.offer[1]:
            raise EncounterRefused("surrender_pending", "Only the designated recipient can answer the offer.")
        status = "surrendered" if decision.kind == "accept_surrender" else "active"
        return replace(state, offer=None, status=status)
    if decision.kind in RESPONSES:
        raise EncounterRefused("no_offer", "There is no surrender offer to answer.")
    if seat != encounter.seats[state.slot]:
        raise EncounterRefused("out_of_turn", "It is another participant's turn.")

    return _take_turn(encounter, state, seat, decision, receipts)


def _take_turn(encounter: Encounter, state: State, seat: Seat, decision: Decision, receipts: int) -> State:
    # An offer needs an answer, and a decline still leaves an optional abort.
    slots_needed = 3 if decision.kind == "offer_surrender" else 2
    if receipts + slots_needed > MAX_RECEIPTS:
        raise EncounterRefused("encounter_full", "The remaining receipts are needed to close the encounter.")
    posture, offer = state.prone, None
    if decision.kind == "press":
        posture = _press(posture, seat, encounter.seat(decision.target), decision)
    elif decision.kind == "rise":
        if seat.actor not in posture:
            raise EncounterRefused("upright", "Only a prone participant can rise.")
        posture = posture - {seat.actor}
    elif decision.kind == "offer_surrender":
        target = encounter.seat(decision.target)
        if seat.audience == target.audience:
            raise EncounterRefused("invalid_target", "Offer surrender to a participant on the opposing side.")
        offer = seat.actor, target.actor

    completed, slot = divmod(state.slot + 1, len(encounter.seats))
    return State(slot, state.rounds_completed + completed, posture, offer)


def _press(prone: frozenset[InstanceRef], seat: Seat, target: Seat, decision: Decision) -> frozenset[InstanceRef]:
    if seat == target:
        raise EncounterRefused("invalid_target", "Choose another participant.")
    if seat.actor in prone:
        raise EncounterRefused("prone", "A prone participant must rise before pressing.")
    if target.actor in prone:
        raise EncounterRefused("target_prone", "Choose an upright participant to press.")
    if decision.face is None:
        raise ValueError("a committed press needs one recorded face")
    return prone | {target.actor} if decision.outcome == "success" else prone
