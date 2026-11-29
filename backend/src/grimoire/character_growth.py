"""Native recording of abilities learned by one campaign actor in play.

The actor owns the training record. Each chat still resolves its own authored source, which
supplies the abilities that apply alongside the ones the actor has learned.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from hashlib import sha256
import json

from grimoire.chats import ChatCodecError, chat_from_payload
from grimoire.core.abilities import Abilities, Ability
from grimoire.core.authority import DIRECTOR
from grimoire.core.entity import GROWTH_KEY, EntityError, EntityInstance, LearnedAbility, is_agent
from grimoire.core.entity_codec import ability_to_payload, growth_to_payload, instance_from_payload, learned_to_payload
from grimoire.core.facet_errors import FacetError
from grimoire.core.identity import ChatRef, InstanceRef, SourceRef
from grimoire.effective import chat_snapshot
from grimoire.ledgers import DurableAuthority
from grimoire.peersync.pairing import pairing_ended
from grimoire.play.runner import SceneRunner
from grimoire.store.jsonfmt import is_etag, thaw
from grimoire.store.layout import address_parts
from grimoire.store.loader import CampaignRecords, LibraryView, StoredRecord
from grimoire.sync.turns import open_conflicts


class GrowthRefused(ValueError):
    """The owner can resolve or re-review a failed learning decision."""

    def __init__(self, reason: str, message: str) -> None:
        self.reason = reason
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class _Binding:
    chat: ChatRef
    source: SourceRef | None
    abilities: Abilities


@dataclass(frozen=True, slots=True)
class _Review:
    record: StoredRecord
    instance: EntityInstance
    bindings: tuple[_Binding, ...]
    chat: ChatRef
    by: str
    audience: str

    def basis(self) -> str:
        digest = sha256()

        def include(value: dict) -> None:
            digest.update(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8"))
            digest.update(b"\n")

        # A review spans every active binding. Frame each separately from its native file size limit.
        include({"actor": str(self.instance.ref), "chat": str(self.chat), "by": self.by, "audience": self.audience})
        for frame in self.bindings:
            include({"chat": str(frame.chat), "source": str(frame.source) if frame.source else None,
                     "abilities": [ability_to_payload(ability) for ability in frame.abilities.abilities],
                     "extras": thaw(frame.abilities.extras)})
        return "sha256:" + digest.hexdigest()

    def view(self, revision: str, status: str) -> dict:
        binding = next(frame for frame in self.bindings if frame.chat == self.chat)
        return {"chat": str(self.chat), "actor": str(self.instance.ref), "audience": self.audience,
                "etag": revision, "basis": self.basis(), "status": status,
                "abilities": [ability_to_payload(ability) for ability in binding.abilities.abilities],
                "learned": [learned_to_payload(entry) for entry in self.instance.learned]}


class GrowthLibrary:
    """Inspect or extend the native instance through an admitted local table."""

    def __init__(self, runner: SceneRunner, handle: object) -> None:
        self.runner = runner
        self.store = runner.store
        self.handle = handle

    def _recorder(self, chat: ChatRef, actor: InstanceRef, audience: str) -> str:
        authority = self.store.authority
        if (not isinstance(authority, DurableAuthority) or not authority.usable or not authority.issued(self.handle)
                or not self.handle.trusted or self.handle.principal not in authority.owners):
            raise GrowthRefused("not_authorized", "The admitted library owner must record character growth.")
        if audience not in ("table", "director") or actor.campaign_id != chat.campaign_id:
            raise GrowthRefused("invalid_field", "Choose the actor's chat and the table or director audience.")
        scene = self.runner.read_scene(chat)
        if scene.staged is None or any(code == "stage" for code, _ in scene.problems):
            raise GrowthRefused("cast_unreadable", "The current cast cannot be established.")
        if actor not in scene.cast:
            raise GrowthRefused("not_present", "The actor is not in this chat's cast.")
        by = self.handle.principal
        if scene.controller(actor) != (by if audience == "table" else DIRECTOR):
            raise GrowthRefused("not_authorized", "This audience does not control the actor.")
        return by

    def _check_conflicts(self, chat: ChatRef, actor: InstanceRef, chats: CampaignRecords) -> None:
        instance_path = "/".join(address_parts(actor))
        chat_folder = "/".join(address_parts(chat)[:-1])

        def ended(peer: str) -> bool:
            return pairing_ended(self.store, peer)

        held, complete = open_conflicts(self.store, chat_folder, ("/".join(address_parts(ref)) for ref in chats.records),
                                        ended=ended)
        if held or not complete:
            raise GrowthRefused("chat_conflict", "Resolve the campaign's held chat versions before recording learning.")
        held, complete = open_conflicts(self.store, instance_path.rsplit("/", 2)[0], (instance_path,), ended=ended)
        if instance_path in held or not complete:
            raise GrowthRefused("actor_conflict", "Resolve the actor's held versions before recording learning.")

    @staticmethod
    def _bindings(view: LibraryView, chats: CampaignRecords, actor: InstanceRef) -> tuple[_Binding, ...]:
        bindings = []
        for ref, record in sorted(chats.records.items(), key=lambda pair: str(pair[0])):
            try:
                decoded = chat_from_payload(ref, record.record.schema, record.record.payload)
            except ChatCodecError:
                raise GrowthRefused("chats_unreadable", "A campaign chat cannot be interpreted by this version.") from None
            if not any(binding.actor == actor for binding in decoded.active_bindings()):
                continue
            if ref not in view.chats or view.chats[ref].etag != record.etag:
                raise GrowthRefused("changed", "A chat binding changed while reading the campaign.")
            try:
                captured = chat_snapshot(view, ref)
                if captured.scope is None:
                    raise ValueError("missing campaign scope")
                effective = captured.snapshot.entity(actor)
            except (ValueError, LookupError) as error:
                if isinstance(error, EntityError) and error.reason == "duplicate_ability":
                    raise GrowthRefused("growth_conflict", "Authored and learned ability IDs conflict in an active binding.") from None
                raise GrowthRefused("binding_unreadable", "A chat's effective actor binding cannot be resolved.") from None
            if not is_agent(effective):
                raise GrowthRefused("not_agent", "Learning needs an effective agent in every active binding.")
            abilities = effective.facets.get(Abilities) or Abilities()
            bindings.append(_Binding(ref, effective.resolved_source, abilities))
        return tuple(bindings)

    def _review(self, chat: ChatRef, actor: InstanceRef, audience: str) -> _Review:
        by = self._recorder(chat, actor, audience)
        chats = self.store.campaign_chats(actor.campaign_id)
        if chats.problems:
            raise GrowthRefused("chats_unreadable", "Every campaign chat must be readable to check the actor's bindings.")
        self._check_conflicts(chat, actor, chats)

        view = self.store.load()
        stored = view.instances.get(actor)
        if stored is None:
            raise GrowthRefused("growth_unreadable", "The native actor record cannot be read.")
        envelope = stored.envelope
        try:
            instance = instance_from_payload(actor, envelope.extra.get("schema"), envelope.payload)
        except ValueError:
            raise GrowthRefused("growth_unreadable", "The native actor record cannot be interpreted.") from None
        bindings = self._bindings(view, chats, actor)
        if not any(frame.chat == chat for frame in bindings):
            raise GrowthRefused("not_present", "The actor has no active binding in this chat.")
        return _Review(stored, instance, bindings, chat, by, audience)

    def inspect(self, chat: ChatRef, actor: InstanceRef, audience: str) -> dict:
        with self.store.lock:
            review = self._review(chat, actor, audience)
            return review.view(review.record.etag, "ready")

    def learn(self, chat: ChatRef, actor: InstanceRef, audience: str, *, ability: Ability, history: str,
              expected: str, basis: str) -> dict:
        if not is_etag(expected) or not is_etag(basis):
            raise GrowthRefused("invalid_field", "Learning needs the reviewed actor revision and basis.")
        with self.store.lock:
            review = self._review(chat, actor, audience)
            entry = LearnedAbility(ability, history, chat, review.by, audience)
            for old in review.instance.learned:
                if old.ability.id == ability.id:
                    if old == entry:
                        return review.view(review.record.etag, "already_learned")
                    raise GrowthRefused("duplicate_ability", "This ability already has a learning entry.")
            if expected != review.record.etag or basis != review.basis():
                raise GrowthRefused("changed", "The actor or the reviewed ability basis changed.")
            if GROWTH_KEY in review.instance.extras:
                raise GrowthRefused("growth_slot_occupied", "Existing user data occupies the learning field.")
            try:
                added = tuple(replace(frame, abilities=replace(
                    frame.abilities, abilities=(*frame.abilities.abilities, ability))) for frame in review.bindings)
            except FacetError as error:
                raise GrowthRefused(error.reason, str(error)) from None
            instance = replace(review.instance, learned=(*review.instance.learned, entry))
            envelope = review.record.envelope
            payload = thaw(envelope.payload)
            payload[GROWTH_KEY] = growth_to_payload(instance.learned)
            result = replace(review, instance=instance, bindings=added).view(expected, "learned")
            transaction = self.store.transaction()
            path = transaction.put(replace(envelope, payload=payload), expected)
            committed = transaction.commit(self.handle)
            result["etag"] = committed.etags[path]
            return result
