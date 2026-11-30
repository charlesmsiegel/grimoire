"""Seal native cases and admit observations through the existing knowledge ledger."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from hashlib import sha256
from secrets import token_hex

from grimoire.chats import ChatCodecError, chat_from_payload
from grimoire.core.authority import DIRECTOR
from grimoire.core.entity_codec import CodecError, instance_from_payload
from grimoire.core.identity import AcceptedRef, ChatRef, InstanceRef, RelationRef, paired_instances
from grimoire.core.knowledge import Knowledge, KnowledgeError, Moment, Perception
from grimoire.effects import parse_token
from grimoire.evidencestore import EvidenceLibrary, EvidenceWriteError
from grimoire.evidencestore.library import MAX_SEQUENCE_STEP, CampaignKnowledge, device_batch_tag
from grimoire.graph import Relation
from grimoire.graph.codec import relation_from_payload
from grimoire.ledgers import DurableAuthority
from grimoire.mysteries import KEY, SCHEMA, Case, Clue, MysteryRefused, Pair, Selector, parse_case
from grimoire.party import MEMBERSHIP
from grimoire.peersync.pairing import pairing_ended
from grimoire.play.accept import next_sequence
from grimoire.play.runner import SceneRunner
from grimoire.play.scene import Scene
from grimoire.staging import sees
from grimoire.store import RecordNotFound, StoreError, StoredScopeRecord
from grimoire.store.envelope import parse_scope_record
from grimoire.store.jsonfmt import is_etag, parse_strict, thaw
from grimoire.store.layout import ACCEPTED, EVIDENCE, EVENTS, RELATIONS, address_parts
from grimoire.sync.turns import open_conflicts

_NONCE = re.compile(r"[0-9a-f]{32}")
_DEVICE_TAG = re.compile(r"[0-9a-f]{8}")
RECEIPT = re.compile(r"mystery-[0-9a-f]{64}")
_PROVENANCE = "mystery-clue"


@dataclass(frozen=True, slots=True)
class _Sealed:
    case: Case
    nonce: str
    explicit_stage: bool
    submission: dict

    def receipt(self, chat: ChatRef, actor: InstanceRef, selector: Selector) -> str:
        method, subject = selector
        fields = json.dumps([self.nonce, str(chat), str(actor), method, str(subject)], separators=(",", ":"))
        return "mystery-" + sha256(fields.encode("utf-8")).hexdigest()


def _not_authorized() -> MysteryRefused:
    return MysteryRefused("not_authorized", "Choose the admitted director or your current on-stage table actor.")


def _unavailable() -> MysteryRefused:
    return MysteryRefused("mystery_source", "The case's established source records could not be verified.")


def _latest(knowledge: Knowledge) -> int:
    return max((record.moment.sequence for family in (knowledge.events, knowledge.propositions, knowledge.rulings,
                                                      knowledge.evidence, knowledge.beliefs, knowledge.disclosures)
                for record in family), default=0)


class MysteryLibrary:
    def __init__(self, runner: SceneRunner, handle: object) -> None:
        self.runner = runner
        self.store = runner.store
        self.handle = handle

    def _owner(self) -> str:
        authority = self.store.authority
        if (not isinstance(authority, DurableAuthority) or not authority.usable or not authority.issued(self.handle)
                or not self.handle.trusted or self.handle.principal not in authority.owners):
            raise _not_authorized()
        return self.handle.principal

    def _clear(self, folder: str, paths: tuple[str, ...], *, entire: bool = False) -> bool:
        held, complete = open_conflicts(self.store, folder, paths, ended=lambda peer: pairing_ended(self.store, peer))
        return complete and not (held if entire else held.keys() & set(paths))

    def _read(self, chat: ChatRef) -> tuple[StoredScopeRecord, _Sealed | None]:
        parts = address_parts(chat)
        if not self._clear("/".join(parts[:-1]), ("/".join(parts),)):
            raise MysteryRefused("chat_conflict", "Resolve the native chat versions before using this mystery.")
        stored = self.store.read(chat)
        try:
            record = chat_from_payload(chat, stored.record.schema, stored.record.payload)
        except ChatCodecError:
            raise MysteryRefused("mystery_unreadable", "The native chat cannot be interpreted.") from None
        if KEY not in record.extras:
            return stored, None
        raw = thaw(record.extras[KEY])
        if not isinstance(raw, Mapping) or raw.get("schema") != SCHEMA:
            raise MysteryRefused("mystery_unsupported", "An unsupported value occupies the chat's mystery field.")
        nonce = raw.get("nonce")
        if (raw.keys() != {"schema", "chat", "nonce", "explicit_stage", "case"} or raw["chat"] != str(chat)
                or type(raw["explicit_stage"]) is not bool
                or type(nonce) is not str or _NONCE.fullmatch(nonce) is None):
            raise MysteryRefused("mystery_unreadable", "The sealed case cannot be interpreted in this chat.")
        try:
            case = parse_case(raw["case"], chat)
        except MysteryRefused:
            raise MysteryRefused("mystery_unreadable", "The sealed case cannot be interpreted in this chat.") from None
        return stored, _Sealed(case, nonce, raw["explicit_stage"], raw["case"])

    def _scene(self, chat: ChatRef) -> Scene:
        scope = "/".join(address_parts(chat.scope))
        if not self._clear(scope, (scope,)):
            raise MysteryRefused("scene_unreadable", "The play scope versions could not be verified.")
        scene = self.runner.read_scene(chat)
        unreadable = any(code == "stage" or (code == "snapshot" and detail in {"undecodable_scope", "orphan_chat"})
                         for code, detail in scene.problems)
        if (not scene.turns.complete or scene.turns.conflicted or scene.turns.fork is not None or scene.staged is None
                or unreadable):
            raise MysteryRefused("scene_unreadable", "The scene or its staging cannot be verified.")
        if scene.paused or any(turn.open for turn in scene.records):
            raise MysteryRefused("scene_pending", "Finish the current scene interruption or open turn before investigating.")
        return scene

    def _table(self, chat: ChatRef, actor: InstanceRef, owner: str) -> Scene:
        scene = self._scene(chat)
        if scene.controller(actor) != owner or not self._on_stage(scene, actor):
            raise _not_authorized()
        return scene

    def _instance_clear(self, actor: InstanceRef) -> bool:
        parts = address_parts(actor)
        return self._clear("/".join(parts[:-2]), ("/".join(parts),))

    def _membership_clear(self, scene: Scene, actor: InstanceRef) -> bool:
        """A held reserve relation can change who is on stage, including through a party anchor."""
        if scene.staged is None:
            return False
        chain, _ = dict(scene.staged.basis)[actor]
        members = {actor, *(anchor for _, _, anchor, _, _ in chain)}
        folder = f"campaigns/{actor.campaign_id}/{RELATIONS}"
        held, complete = open_conflicts(self.store, folder, ended=lambda peer: pairing_ended(self.store, peer),
                                        require_kept=True)
        if not complete:
            return False
        try:
            for path, alternatives in held.items():
                for data in (self.store.read_exact(path), *alternatives):
                    if data is None:
                        continue
                    record, _ = parse_scope_record(parse_strict(data))
                    if not isinstance(record.address, RelationRef) or "/".join(address_parts(record.address)) != path:
                        return False
                    relation = relation_from_payload(record.address, record.schema, record.payload)
                    if (isinstance(relation, Relation) and relation.predicate in MEMBERSHIP
                            and relation.subject in members and relation.holds_at(scene.staged.as_of)):
                        return False
        except (OSError, StoreError, ValueError):
            return False
        return True

    def _on_stage(self, scene: Scene, actor: InstanceRef) -> bool:
        return (actor in scene.on_stage and actor in scene.names and self._instance_clear(actor)
                and self._membership_clear(scene, actor))

    @staticmethod
    def _check_mode(scene: Scene, sealed: _Sealed) -> None:
        if (scene.stage is not None) != sealed.explicit_stage:
            raise MysteryRefused("stage_changed", "The case needs the staging mode in which it was sealed.")

    def _reachable(self, scene: Scene, actor: InstanceRef, subject: InstanceRef) -> None:
        if not self._on_stage(scene, subject):
            raise MysteryRefused("lead_unavailable", "The requested lead is unavailable from the current stage.")
        if scene.stage is not None:
            sight = sees(scene.stage, actor, subject)
            if not sight.ok or sight.assumed:
                raise MysteryRefused("lead_unavailable", "The requested lead is unavailable from the current stage.")

    def _ledger(self, chat: ChatRef, case: Case, owner: str) -> CampaignKnowledge:
        campaign = chat.campaign_id
        prefix = f"campaigns/{campaign}"
        refs = tuple(AcceptedRef(campaign, pin.event.record_id) for pin in case.sources)
        event_paths = tuple("/".join(address_parts(pin.event)) for pin in case.sources)
        accepted_paths = tuple("/".join(address_parts(ref)) for ref in refs)
        if (not self._clear(f"{prefix}/{EVENTS}", event_paths)
                or not self._clear(f"{prefix}/{EVIDENCE}", (), entire=True)
                or not self._clear(f"{prefix}/{ACCEPTED}", accepted_paths)):
            raise _unavailable()
        try:
            accepted = self.store.campaign_accepted(campaign)
            ledger = EvidenceLibrary(self.store, self.handle, owner=owner).read(campaign, requested_by=DIRECTOR)
            if accepted.problems or any(ref in accepted.records for ref in refs) or ledger.problems or ledger.quarantined:
                raise _unavailable()
            disclosed = {entry.event_id for entry in ledger.knowledge.disclosures}
            for pin in case.sources:
                event = pin.event.record_id
                if (event in disclosed or ledger.origins.get(f"event:{event}") != chat or not is_etag(pin.etag)
                        or self.store.read(pin.event).etag != pin.etag
                        or parse_token(ledger.knowledge.event(event).provenance) is not None):
                    raise _unavailable()
            incident = ledger.knowledge.event(case.incident.event.record_id)
        except (StoreError, KnowledgeError):
            raise _unavailable() from None
        if len(incident.participants) != 1:
            raise _unavailable()
        window = next((name for name, sequence in case.windows if sequence == incident.moment.sequence), None)
        if window is None:
            raise _unavailable()
        case.validate_answer((incident.participants[0], window))
        return ledger

    @staticmethod
    def _held(chat: ChatRef, sealed: _Sealed, ledger: CampaignKnowledge, actor: InstanceRef) -> dict[str, Clue]:
        eligible = {sealed.receipt(chat, actor, clue.selector): clue for clue in sealed.case.clues}
        held = {}
        for item in ledger.knowledge.evidence_held_by(actor):
            native = item.evidence_id
            base, _, tag = native.rpartition("-")
            receipt = base if _DEVICE_TAG.fullmatch(tag) is not None else native
            if receipt not in eligible:
                continue
            clue = eligible[receipt]
            if (not isinstance(item, Perception) or not item.confirmed or item.channel != clue.selector[0]
                    or item.event_id != clue.source.event.record_id or item.percept != clue.observation
                    or item.provenance != _PROVENANCE or item.moment.scene_id != chat.chat_id
                    or item.moment.turn_id is not None or ledger.origins.get(f"evidence:{native}") != chat):
                raise _unavailable()
            held[receipt] = clue
        return held

    def inspect(self, chat: ChatRef, audience: str, actor: InstanceRef | None) -> dict:
        with self.store.lock:
            owner = self._owner()
            if audience == "director" and actor is None:
                stored, sealed = self._read(chat)
                return {"etag": stored.etag, "sealed": sealed is not None}
            if audience != "table" or actor is None:
                raise _not_authorized()
            scene = self._table(chat, actor, owner)
            _, sealed = self._read(chat)
            if sealed is None:
                return {"mystery": None}
            self._check_mode(scene, sealed)
            ledger = self._ledger(chat, sealed.case, owner)
            held = self._held(chat, sealed, ledger, actor)
            observations = [sealed.case.observation(clue, receipt) for receipt, clue in sorted(held.items())]
            return {"mystery": {**sealed.case.briefing(), "observations": observations}}

    def seal(self, chat: ChatRef, audience: str, expected: str, submission: dict) -> dict:
        with self.store.lock:
            owner = self._owner()
            if audience != "director":
                raise _not_authorized()
            stored, sealed = self._read(chat)
            if not is_etag(expected):
                raise MysteryRefused("invalid_field", "Sealing needs the reviewed native chat revision.")
            if sealed is None and expected != stored.etag:
                raise MysteryRefused("changed", "The native chat changed after its review.")
            case = parse_case(submission, chat)
            if sealed is not None:
                if submission != sealed.submission:
                    raise MysteryRefused("already_sealed", "This chat's fixed case is already sealed.")
                self._ledger(chat, sealed.case, owner)
                return {"etag": stored.etag, "sealed": True}
            self._ledger(chat, case, owner)
            scene = self._scene(chat)
            investigators = scene.players
            if (len(investigators) != 1 or scene.controller(investigators[0]) != owner
                    or not self._on_stage(scene, investigators[0])):
                raise _not_authorized()
            instances = set(self.store.campaign_instances(chat.campaign_id))
            registered = instances - paired_instances(instances)
            if any(actor not in registered or scene.controller(actor) != DIRECTOR or not self._instance_clear(actor)
                   for actor in case.suspects):
                raise MysteryRefused("invalid_case", "Every suspect must be an exact director-controlled instance.")
            for actor in case.suspects:
                try:
                    envelope = self.store.read(actor).envelope
                    instance_from_payload(actor, envelope.extra.get("schema", ""), envelope.payload)
                except (StoreError, CodecError, ValueError):
                    raise MysteryRefused("invalid_case", "Every suspect must be an exact director-controlled instance.") from None
            for subject in dict.fromkeys(clue.selector[1] for clue in case.clues):
                self._reachable(scene, investigators[0], subject)
            payload = thaw(stored.record.payload)
            payload[KEY] = {"schema": SCHEMA, "chat": str(chat), "nonce": token_hex(16),
                            "explicit_stage": scene.stage is not None, "case": submission}
            tx = self.store.transaction()
            path = tx.put(replace(stored.record, payload=payload), stored.etag)
            return {"etag": tx.commit(self.handle).etags[path], "sealed": True}

    def _session(self, chat: ChatRef, actor: InstanceRef) -> tuple[str, Scene, _Sealed, CampaignKnowledge]:
        owner = self._owner()
        scene = self._table(chat, actor, owner)
        _, sealed = self._read(chat)
        if sealed is None:
            raise MysteryRefused("no_mystery", "This chat has no sealed mystery.")
        self._check_mode(scene, sealed)
        return owner, scene, sealed, self._ledger(chat, sealed.case, owner)

    def investigate(self, chat: ChatRef, actor: InstanceRef, selector: Selector) -> dict:
        with self.store.lock:
            owner, scene, sealed, ledger = self._session(chat, actor)
            method, subject = selector
            if subject not in sealed.case.suspects:
                raise MysteryRefused("invalid_field", "Choose an exact subject from the public suspect list.")
            self._reachable(scene, actor, subject)
            clue = next((item for item in sealed.case.clues if item.selector == selector), None)
            if clue is None:
                return {"status": "no_evidence"}
            receipt = sealed.receipt(chat, actor, selector)
            if receipt not in self._held(chat, sealed, ledger, actor):
                tag = device_batch_tag(self.store)
                if tag is None:
                    raise MysteryRefused("device_identity", "The current device identity could not be verified.")
                native = f"{receipt}-{tag}" if tag else receipt
                high = _latest(ledger.knowledge)
                sequence = next_sequence(self.runner, chat.campaign_id, high)
                if sequence > high + MAX_SEQUENCE_STEP:
                    # A private 020 observation can advance its ledger even when a separate 021 clock is far ahead.
                    sequence = high + 1
                moment = Moment(sequence, chat.chat_id)
                observation = Perception(chat.campaign_id, native, actor, clue.source.event.record_id, method,
                                         clue.observation, moment, _PROVENANCE, True)
                try:
                    EvidenceLibrary(self.store, self.handle, owner=owner).append(
                        chat.campaign_id, (observation,), chat=chat).commit()
                except (EvidenceWriteError, KnowledgeError, OSError):
                    raise MysteryRefused("mystery_write", "The clue observation could not be recorded.") from None
            return {"status": "observed", "observation": sealed.case.observation(clue, receipt)}

    def deduce(self, chat: ChatRef, actor: InstanceRef, pair: Pair, receipts: tuple[str, ...]) -> dict:
        with self.store.lock:
            _, _, sealed, ledger = self._session(chat, actor)
            if pair not in sealed.case.pairs:
                raise MysteryRefused("invalid_field", "Choose a suspect and window from the public briefing.")
            held = self._held(chat, sealed, ledger, actor)
            if any(receipt not in held for receipt in receipts):
                raise MysteryRefused("unheld_clue", "Use only clues this actor has observed in this case.")
            status = sealed.case.verdict(pair, tuple(held[receipt] for receipt in receipts))
            return {"status": status, "receipts": list(receipts)}
