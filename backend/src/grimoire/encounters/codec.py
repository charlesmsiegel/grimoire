"""The versioned encounter extension of a native chat payload."""

from collections.abc import Mapping

from grimoire.core.identity import ChatRef, InstanceRef

from .model import MAX_RECEIPTS, MAX_SEATS, MODULE, Decision, Encounter, Seat, State

KEY = "tactical_encounter"
SCHEMA = "grimoire.encounter/0"
_HEADER = {"schema", "chat", "module", "opening", "by", "line", "explicit_stage", "seats", "decisions"}
_SEAT = {"actor", "audience"}
_ACTION = {"operation", "kind", "by", "audience", "actor", "target", "face"}


def _object(value: object, keys: set[str]) -> Mapping:
    if not isinstance(value, Mapping) or set(value) != keys:
        raise ValueError("unexpected fields in encounter record")
    return value


def _items(value: object, maximum: int) -> list | tuple:
    if not isinstance(value, (list, tuple)) or len(value) > maximum:
        raise ValueError("invalid encounter list")
    return value


def _seat(value: object) -> Seat:
    fields = _object(value, _SEAT)
    return Seat(InstanceRef.parse(fields["actor"]), fields["audience"])


def _actor(value: object) -> InstanceRef | None:
    return None if value is None else InstanceRef.parse(value)


def _decision(value: object) -> Decision:
    fields = _object(value, _ACTION)
    return Decision(fields["operation"], fields["kind"], fields["by"], fields["audience"],
                    _actor(fields["actor"]), _actor(fields["target"]), fields["face"])


def decode(value: object, chat: ChatRef) -> tuple[Encounter, State]:
    """Interpret a supported payload only in the exact chat that owns it."""
    fields = _object(value, _HEADER)
    if fields["schema"] != SCHEMA or fields["module"] != str(MODULE) or fields["chat"] != str(chat):
        raise ValueError("encounter schema, module or owning chat differs")
    encounter = Encounter(chat, fields["opening"], fields["by"], fields["line"], fields["explicit_stage"],
                          tuple(_seat(item) for item in _items(fields["seats"], MAX_SEATS)),
                          tuple(_decision(item) for item in _items(fields["decisions"], MAX_RECEIPTS)))
    return encounter, encounter.replay()


def decision_payload(decision: Decision) -> dict:
    return {"operation": decision.operation, "kind": decision.kind, "by": decision.by, "audience": decision.audience,
            "actor": None if decision.actor is None else str(decision.actor),
            "target": None if decision.target is None else str(decision.target), "face": decision.face}


def _seat_payload(seat: Seat) -> dict:
    return {"actor": str(seat.actor), "audience": seat.audience}


def encode(encounter: Encounter) -> dict:
    return {"schema": SCHEMA, "chat": str(encounter.chat), "module": str(MODULE), "opening": encounter.opening,
            "by": encounter.by, "line": encounter.line, "explicit_stage": encounter.explicit_stage,
            "seats": [_seat_payload(seat) for seat in encounter.seats],
            "decisions": [decision_payload(decision) for decision in encounter.decisions]}


def receipt_view(decision: Decision) -> dict:
    return {**decision_payload(decision), "outcome": decision.outcome}


def encounter_view(encounter: Encounter, state: State) -> dict:
    """Report the committed state and the slot or response the user can choose next."""
    offer = state.offer
    waiting = None if offer is None else {"offered_by": str(offer[0]), "recipient": str(offer[1])}
    next_actor = encounter.seats[state.slot].actor if state.status == "active" and offer is None else None
    return {"opening": encounter.opening, "seats": [_seat_payload(seat) for seat in encounter.seats],
            "status": state.status, "round": state.rounds_completed + 1, "rounds_completed": state.rounds_completed,
            "next_actor": str(next_actor) if next_actor is not None else None,
            "prone": sorted(map(str, state.prone)), "pending_surrender": waiting,
            "receipts": [receipt_view(decision) for decision in encounter.decisions]}
