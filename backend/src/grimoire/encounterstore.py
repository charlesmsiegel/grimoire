"""Native, admitted recording of tactical decisions in their owning chat."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import replace
from hashlib import sha256

from grimoire.chats import ChatCodecError, chat_from_payload
from grimoire.core.authority import DIRECTOR
from grimoire.core.entity import is_agent
from grimoire.core.identity import ChatRef, InstanceRef
from grimoire.effective import chat_snapshot
from grimoire.encounters import (
    AUDIENCES, KEY, MAX_OPERATION, MAX_RECEIPTS, MODULE, PRESS, SCHEMA, Decision, Encounter, EncounterRefused, Seat,
    State, decode, decision_payload, encode, encounter_view, receipt_view,
)
from grimoire.ledgers import DurableAuthority
from grimoire.peersync.pairing import pairing_ended
from grimoire.play.runner import SceneRunner
from grimoire.play.scene import Scene
from grimoire.rolls import dice_for
from grimoire.rollstore import system_draw
from grimoire.staging import sees
from grimoire.store import InvalidEnvelope, ScopeRecord, StoredScopeRecord, Transaction
from grimoire.store.envelope import scope_record_document
from grimoire.store.jsonfmt import is_etag, render, thaw
from grimoire.store.layout import address_parts
from grimoire.sync.turns import open_conflicts


def _line(scene: Scene) -> str:
    entries = [(item.record.turn_id, item.etag) for item in scene.turns.turns]
    return "sha256:" + sha256(json.dumps(entries, separators=(",", ":")).encode("utf-8")).hexdigest()


def _expected(stored: StoredScopeRecord, expected: str) -> None:
    if not is_etag(expected):
        raise EncounterRefused("invalid_field", "A decision needs the reviewed native chat revision.")
    if stored.etag != expected:
        raise EncounterRefused("changed", "The native chat changed since it was reviewed.")


def _record(stored: StoredScopeRecord, tactical: dict) -> ScopeRecord:
    payload = thaw(stored.record.payload)
    payload[KEY] = tactical
    return replace(stored.record, payload=payload)


def _reserve(stored: StoredScopeRecord, encounter: Encounter, state: State) -> None:
    if state.status != "active":
        return
    payload = encode(encounter)
    used = {encounter.opening, *(decision.operation for decision in encounter.decisions)}
    ids = (f"probe-{number:0{MAX_OPERATION - 6}d}" for number in range(MAX_RECEIPTS + 3))
    available = (operation for operation in ids if operation not in used)
    recorder = "human:" + "x" * 58  # longest director recorder allowed by the principal grammar
    if state.offer is not None:
        seat = encounter.seat(state.offer[1])
        respondent = encounter.by if seat.audience == "table" else recorder
        decline = Decision(next(available), "decline_surrender", respondent, seat.audience, seat.actor)
        payload["decisions"].append(decision_payload(decline))
    payload["decisions"].append(decision_payload(Decision(next(available), "abort", recorder, "director")))
    try:
        render(scope_record_document(_record(stored, payload), stored.etag))
    except InvalidEnvelope as error:
        raise EncounterRefused("too_large", "The native chat needs room for an encounter answer and closure.") from error


def _response(stored: StoredScopeRecord, value: tuple[Encounter, State] | None,
              receipt: Decision | None = None) -> dict:
    return {"chat": str(stored.record.address), "etag": stored.etag, "module": str(MODULE),
            "encounter": None if value is None else encounter_view(*value),
            "receipt": None if receipt is None else receipt_view(receipt)}


class EncounterLibrary:
    """Guard and commit tactical play through the owning chat's native store."""

    def __init__(self, runner: SceneRunner, handle: object) -> None:
        self.runner = runner
        self.store = runner.store
        self.handle = handle

    def _owner(self, audience: str, *, director: bool = False) -> str:
        authority = self.store.authority
        if (not isinstance(authority, DurableAuthority) or not authority.usable or not authority.issued(self.handle)
                or not self.handle.trusted or self.handle.principal not in authority.owners):
            raise EncounterRefused("not_authorized", "The admitted library owner must manage the encounter.")
        if type(audience) is not str or audience not in AUDIENCES or (director and audience != "director"):
            raise EncounterRefused("not_authorized", "Choose the authorized encounter role.")
        return self.handle.principal

    def _read(self, chat: ChatRef) -> tuple[StoredScopeRecord, tuple[Encounter, State] | None]:
        stored = self.store.read(chat)
        parts = address_parts(chat)
        path = "/".join(parts)
        held, complete = open_conflicts(self.store, "/".join(parts[:-1]), (path,),
                                        ended=lambda peer: pairing_ended(self.store, peer))
        if path in held or not complete:
            raise EncounterRefused("chat_conflict", "Resolve the chat's held or unclear versions before using its encounter.")
        try:
            record = chat_from_payload(chat, stored.record.schema, stored.record.payload)
        except ChatCodecError as error:
            raise EncounterRefused("encounter_unreadable", "The native chat cannot be interpreted.") from error
        if KEY not in record.extras:
            return stored, None
        raw = record.extras[KEY]
        if not isinstance(raw, Mapping) or raw.get("schema") != SCHEMA:
            raise EncounterRefused("unsupported_encounter", "An unsupported value occupies the encounter field.")
        try:
            return stored, decode(raw, chat)
        except (ValueError, TypeError) as error:
            raise EncounterRefused("encounter_unreadable", "The native encounter cannot be replayed.") from error

    def _scene(self, chat: ChatRef) -> Scene:
        scene = self.runner.read_scene(chat)
        if not scene.turns.complete or scene.turns.conflicted:
            raise EncounterRefused("scene_unreadable", "Resolve the chat's narrative line before playing an encounter.")
        if scene.paused:
            raise EncounterRefused("paused", "The current scene is paused.")
        if any(turn.open for turn in scene.records):
            raise EncounterRefused("scene_pending", "Close the open narrative turns before using the encounter.")
        if scene.staged is None or any(code == "stage" for code, _ in scene.problems):
            raise EncounterRefused("stage_unreadable", "The current staged cast cannot be established.")
        return scene

    def _live(self, encounter: Encounter, scene: Scene) -> None:
        if encounter.line != _line(scene):
            raise EncounterRefused("scene_changed", "The encounter belongs to a different narrative line.")
        if encounter.explicit_stage != (scene.stage is not None):
            raise EncounterRefused("stage_changed", "The encounter needs its original staging mode.")
        captured = chat_snapshot(self.store.load(), scene.chat)
        if captured.scope is None:
            raise EncounterRefused("scene_unreadable", "The chat's play scope cannot be established.")
        present = scene.on_stage
        for seat in encounter.seats:
            controller = encounter.by if seat.audience == "table" else DIRECTOR
            if seat.actor not in present or scene.controller(seat.actor) != controller:
                raise EncounterRefused("participant_changed", "An encounter participant or controller changed.")
            try:
                eligible = is_agent(captured.snapshot.entity(seat.actor))
            except (ValueError, LookupError):
                eligible = False
            if not eligible:
                raise EncounterRefused("participant_changed", "An effective participant cannot be established.")
            if scene.stage is not None:
                sight = sees(scene.stage, encounter.table, seat.actor)
                if not sight.ok or sight.assumed:
                    raise EncounterRefused("visibility_unestablished", "This encounter needs established sight of its participants.")

    def _stage(self, stored: StoredScopeRecord, encounter: Encounter) -> tuple[Transaction, str]:
        transaction = self.store.transaction()
        path = transaction.put(_record(stored, encode(encounter)), stored.etag)
        return transaction, path

    def _save(self, stored: StoredScopeRecord, value: tuple[Encounter, State], receipt: Decision | None = None) -> dict:
        result = _response(stored, value, receipt)
        transaction, path = self._stage(stored, value[0])
        result["etag"] = transaction.commit(self.handle).etags[path]
        return result

    def inspect(self, chat: ChatRef, audience: str) -> dict:
        with self.store.lock:
            by = self._owner(audience)
            stored, value = self._read(chat)
            if value is not None and audience == "table":
                encounter, _ = value
                if encounter.by != by:
                    raise EncounterRefused("not_authorized", "The table seat belongs to a different principal.")
                self._live(encounter, self._scene(chat))
            return _response(stored, value)

    def start(self, chat: ChatRef, audience: str, *, operation: str, expected: str, module: str,
              participants: tuple[InstanceRef, ...]) -> dict:
        with self.store.lock:
            by = self._owner(audience, director=True)
            stored, value = self._read(chat)
            if module != str(MODULE):
                raise EncounterRefused("unsupported_module", "Select the exact Arena Skirmish reference module.")
            scene = self._scene(chat)
            if value is not None:
                encounter, _ = value
                if encounter.opening != operation:
                    raise EncounterRefused("encounter_exists", "This chat already owns an encounter.")
                if encounter.by != by or tuple(seat.actor for seat in encounter.seats) != participants:
                    raise EncounterRefused("operation_used", "This id records a different encounter opening.")
                self._live(encounter, scene)
                return _response(stored, value)
            _expected(stored, expected)
            if any(scene.controller(actor) not in (by, DIRECTOR) for actor in participants):
                raise EncounterRefused("not_authorized", "Every seat must have a known controller for solo play.")
            seats = tuple(Seat(actor, "table" if scene.controller(actor) == by else "director") for actor in participants)
            try:
                encounter = Encounter(chat, operation, by, _line(scene), scene.stage is not None, seats)
            except ValueError as error:
                raise EncounterRefused("invalid_field", str(error)) from error
            self._live(encounter, scene)
            state = State()
            _reserve(stored, encounter, state)
            return self._save(stored, (encounter, state))

    def act(self, chat: ChatRef, audience: str, *, operation: str, expected: str, kind: str,
            actor: InstanceRef, target: InstanceRef | None) -> dict:
        if kind == "abort":
            raise EncounterRefused("invalid_field", "Use the director abort command to close an encounter.")
        return self._decide(chat, audience, operation, expected, kind, actor, target)

    def abort(self, chat: ChatRef, audience: str, *, operation: str, expected: str) -> dict:
        return self._decide(chat, audience, operation, expected, "abort", None, None)

    def _decide(self, chat: ChatRef, audience: str, operation: str, expected: str,
                kind: str, actor: InstanceRef | None, target: InstanceRef | None) -> dict:
        with self.store.lock:
            by = self._owner(audience, director=kind == "abort")
            stored, value = self._read(chat)
            if value is None:
                raise EncounterRefused("no_encounter", "Start an encounter before choosing an action.")
            encounter, state = value
            try:
                decision = Decision(operation, kind, by, audience, actor, target)
            except ValueError as error:
                raise EncounterRefused("invalid_field", str(error)) from error
            if kind != "abort":
                seat = encounter.seat(actor)
                if seat.audience != audience or (audience == "table" and encounter.by != by):
                    raise EncounterRefused("not_authorized", "This role cannot choose for the participant.")
                self._live(encounter, self._scene(chat))
            return self._record_decision(stored, encounter, state, decision, expected)

    def _record_decision(self, stored: StoredScopeRecord, encounter: Encounter, state: State,
                         decision: Decision, expected: str) -> dict:
        for old in encounter.decisions:
            if old.operation == decision.operation:
                if replace(old, face=None) != decision:
                    raise EncounterRefused("operation_used", "This id records a different encounter decision.")
                return _response(stored, (encounter, state), old)
        _expected(stored, expected)
        if decision.kind != "press":
            value = encounter.append(state, decision)
            _reserve(stored, *value)
            return self._save(stored, value, decision)

        sides, = dice_for(PRESS)
        candidate = encounter.append(state, replace(decision, face=sides))
        _reserve(stored, *candidate)
        transaction, _ = self._stage(stored, candidate[0])
        transaction.check(self.handle)
        face = system_draw(sides)
        if type(face) is not int or not 1 <= face <= sides:
            raise EncounterRefused("invalid_draw", "The die source did not provide a valid face.")
        rolled = replace(decision, face=face)
        return self._save(stored, encounter.append(state, rolled), rolled)
