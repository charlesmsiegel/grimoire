"""A future cast is one owner's decision for one recovered chat. Control remains device-local."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import replace

from grimoire.chats import ChatCodecError, ChatRecord, Launch, NewBinding, scope_from_payload
from grimoire.core.authority import DIRECTOR, controller_of
from grimoire.core.entity_codec import definition_from_payload, instance_from_payload
from grimoire.core.identity import InstanceRef, LegacyId, SourceRef
from grimoire.core.index import MissingDefinition
from grimoire.core.json_value import thaw
from grimoire.core.portrayal import compose
from grimoire.recovered_history import RECOVERED_CHAT_SCHEMA, chat_id_of, file_chat_id, recovered_chat_from_payload, recovered_chat_to_payload
from grimoire.security import is_human
from grimoire.store import StoredDefinition
from grimoire.store.jsonfmt import is_etag

DECISION_SCHEMA = "grimoire.v1-future-cast/1"
CHOICE_FIELDS = {"slot", "actor", "role", "pin"}


class CastRefused(ChatCodecError):
    def __init__(self, reason: str, detail: str):
        super().__init__(detail, reason)


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _eligible(history):
    source = history.source
    campaign = str(LegacyId(source.archive_id, f"campaigns/{source.campaign}/campaign.md"))
    allowed = {chat_id_of(campaign, source.scene_id)} if source.scene_id else set()
    if source.scene_id and history.status == "scene_identity_reconciled":
        allowed.add(file_chat_id(str(LegacyId(source.archive_id, source.path))))
    if (history.status not in {"cast_review_required", "scene_authorship_unresolved", "scene_identity_reconciled"}
            or history.ref.chat_id not in allowed):
        raise CastRefused("history_review_required", "The original scene or its historical cast is unverified.")


def verify_identity(view, history, stored):
    from grimoire.import_v1 import ImportRefused
    from grimoire.import_v1._scene_identity import verified_identity
    from grimoire.store import StoreError

    try:
        witness = verified_identity(view, history, stored)
        if witness:
            return witness if isinstance(witness, str) else None
    except (ImportRefused, StoreError, LookupError, ValueError, TypeError, AttributeError):
        pass
    raise CastRefused("history_review_required", "The archive receipt has not verified this scene's identity for play.")


def witnessed_history(history, witness):
    # A readmission receipt can restore review to a preserved, locally edited duplicate.
    return replace(history, status="scene_identity_reconciled") if witness else history


def _scope(view, history, owner):
    found = view.scopes.get(history.ref.scope)
    if found is None or found.record.owner != owner:
        raise CastRefused("history_scope_changed", "This scene no longer has its owner's campaign scope.")
    try:
        scope = scope_from_payload(history.ref.scope, found.record.schema, found.record.payload)
    except ValueError as error:
        raise CastRefused("history_scope_changed", "The campaign scope cannot be read.") from error
    source = history.source
    campaign = str(LegacyId(source.archive_id, f"campaigns/{source.campaign}/campaign.md"))
    if scope.extras.get("v1_import") != {"archive_id": source.archive_id, "legacy_id": campaign}:
        raise CastRefused("history_scope_changed", "The campaign does not belong to this original archive.")
    sources = {f"cast:{source.archive_id}:{history.ref.campaign_id}"}
    if scope.world is not None:
        sources.add(scope.world.source)
    return found, scope, sources


def _actor(view, ref, owner, sources):
    stored = view.instances.get(ref)
    if not stored or stored.envelope.owner != owner or ref.kind != "character":
        return None
    env = stored.envelope
    try:
        instance = instance_from_payload(ref, env.extra.get("schema"), env.payload)
        source = instance.source
        if source is None or source.source not in sources or source.kind != "character":
            return None
        if view.index.check(source) is not None:
            return None

        def read(pin):
            stored_source = view.sources.get(pin.source)
            definition = view.index.resolve(pin)
            if (stored_source is None or stored_source.manifest.owner != owner or
                    not isinstance(definition, StoredDefinition) or definition.envelope.owner != owner):
                raise ValueError("The selected actor's source ancestry is inaccessible.")
            envelope = definition.envelope
            return definition_from_payload(definition.ref, envelope.extra.get("schema"), envelope.payload), definition.etag

        definition = view.index.resolve(source)
        effective = compose(definition.ref, view.index, read)
        chain = [(str(node.ref), node.etag) for node in effective.chain]
        links = sorted({(str(link.subject), link.relation, str(link.object), link.declared_by)
                        for node in effective.chain for link in view.index.links_for(node.ref)})
    except (ValueError, MissingDefinition):
        return None
    return {"actor": str(ref), "pin": str(definition.ref), "name": instance.local_name or effective.name,
            "actor_etag": stored.etag, "definition_basis": digest([chain, links])}


def _roles(controller, owner):
    if controller == DIRECTOR:
        return ["character"]
    if controller == owner:
        return ["persona", "character"]
    # A campaign owner can select an existing co-player's character, keeping its actual control.
    return ["character"] if isinstance(controller, str) and is_human(controller) else []


def actor_options(view, history, owner, controls):
    _eligible(history)
    _, _, sources = _scope(view, history, owner)
    choices = []
    for ref in sorted(view.instances, key=str):
        if ref.campaign_id != history.ref.campaign_id:
            continue
        actor = _actor(view, ref, owner, sources)
        if actor is not None:
            controller = controller_of(ref.campaign_id, ref.instance_id, controls)
            choices.append({key: actor[key] for key in ("actor", "pin", "name")} |
                           {"controller": controller, "roles": _roles(controller, owner)})
    return choices


def _choices(history, bindings):
    slots = [a.ref for a in history.appearances]
    if not isinstance(bindings, (tuple, list)) or len(bindings) != len(slots):
        raise CastRefused("invalid_selection", "Choose an actor or an explicit absence for every historical slot.")
    by_slot = {}
    actors = set()
    for row in bindings:
        if not isinstance(row, Mapping) or set(row) != CHOICE_FIELDS or not isinstance(row["slot"], str):
            raise CastRefused("invalid_selection", "Choose a slot, actor, role and exact source pin.")
        slot = row["slot"]
        if slot not in slots or slot in by_slot:
            raise CastRefused("invalid_selection", "The selection repeats a slot or names a different scene.")
        actor = row["actor"]
        if actor is None:
            if row["role"] is not None or row["pin"] is not None:
                raise CastRefused("invalid_selection", "An absent slot cannot have a role or source pin.")
        else:
            if (type(actor) is not str or actor in actors or row["role"] not in ("persona", "character")
                    or type(row["pin"]) is not str):
                raise CastRefused("invalid_selection", "A chosen actor must appear once, with a role and exact pin.")
            actors.add(actor)
        by_slot[slot] = dict(row)
    return [by_slot[slot] for slot in slots]


def review(view, history, owner, bindings, controls=None, *, witness=None):
    """Rebuild the portable evidence and planned V2 bindings from one library view."""
    _eligible(history)
    found, scope, sources = _scope(view, history, owner)
    choices = _choices(history, bindings)
    evidence = []
    projected = ChatRecord.start(history.ref, Launch("premise", premise="Continue the recovered scene."),
                                 scope.created_at, label=history.label)
    for row in choices:
        if row["actor"] is None:
            continue
        try:
            ref = InstanceRef.parse(row["actor"])
        except ValueError as error:
            raise CastRefused("invalid_selection", "Select an existing campaign actor.") from error
        actor = _actor(view, ref, owner, sources) if ref.campaign_id == history.ref.campaign_id else None
        if not actor or actor["pin"] != row["pin"]:
            raise CastRefused("history_cast_changed", "The selected actor or exact definition is outside this campaign or changed.")
        if controls is not None:
            controller = controller_of(ref.campaign_id, ref.instance_id, controls)
            if row["role"] not in _roles(controller, owner):
                raise CastRefused("history_control_changed", "Assign the intended campaign controller before reviewing this cast.")
        pin = SourceRef.parse(actor["pin"])
        try:
            # Seq > 0 and NOT_WITNESSED: this binding starts after the historical transcript.
            projected = projected.attach(NewBinding(pin, row["role"], pin.revision, ref), scope.created_at)
        except ValueError as error:
            raise CastRefused("invalid_selection", str(error)) from error
        evidence.append([row["actor"], actor["actor_etag"], actor["definition_basis"]])
    base = recovered_chat_to_payload(replace(history, future=None))
    basis = digest([str(history.ref), owner, base, found.etag, choices, evidence])
    return choices, projected, digest([basis, witness]) if witness else basis


def _receipt(history, value):
    fields = {"schema", "owner", "bindings", "controllers", "basis", "expected"}
    if (not isinstance(value, dict) or set(value) - {"admission"} != fields or value["schema"] != DECISION_SCHEMA
            or "admission" in value and not is_etag(value["admission"])
            or not isinstance(value["owner"], str) or not isinstance(value["controllers"], dict)
            or not all(isinstance(v, str) and len(v) == 64 and all(c in "0123456789abcdef" for c in v)
                       for v in (value["basis"], value["expected"]))):
        raise CastRefused("history_review_required", "Review the scene's future cast before continuing.")
    choices = _choices(history, value["bindings"])
    if set(value["controllers"]) != {r["actor"] for r in choices if r["actor"] is not None}:
        raise CastRefused("history_review_required", "The approved controller list is incomplete.")
    for row in choices:
        if row["actor"] is not None and row["role"] not in _roles(value["controllers"][row["actor"]], value["owner"]):
            raise CastRefused("history_review_required", "The approved controller and role disagree.")


def decision(history):
    _eligible(history)
    value = thaw(history.future)
    if not isinstance(value, dict):
        raise CastRefused("history_review_required", "Review the scene's future cast before continuing.")
    prior = value.pop("prior", [])
    _receipt(history, value)
    if not isinstance(prior, list):
        raise CastRefused("history_review_required", "The previous cast approvals cannot be read.")
    seen = {value["expected"]}
    for earlier in prior:
        _receipt(history, earlier)
        if earlier["owner"] != value["owner"] or earlier["expected"] in seen:
            raise CastRefused("history_review_required", "The cast approval history has conflicting receipts.")
        seen.add(earlier["expected"])
    return {**value, "prior": prior}


def check_turn_cast(turns, approval):
    """Every native branch must agree on the saved actors, roles, pins and controllers."""
    if turns.conflicted or not turns.complete:
        raise CastRefused("history_cast_reconciliation_required",
                          "Resolve the incomplete or conflicting native turns, then review this scene's cast.")
    if not turns.turns and not turns.set_aside:
        return False
    matches = set()
    if approval is not None:
        matches = {receipt["expected"] for receipt in (*approval["prior"], approval)
                   if receipt["bindings"] == approval["bindings"] and receipt["controllers"] == approval["controllers"]}
    for branch in (turns.turns, turns.set_aside):
        for stored in branch:
            revision = stored.record.extras.get("v1_future_cast")
            if not isinstance(revision, str) or revision not in matches:
                raise CastRefused("history_cast_reconciliation_required",
                                  "Restore the chat backup containing the cast approval used by its native turns.")
    return True


def controllers(choices, controls):
    actors = (InstanceRef.parse(row["actor"]) for row in choices if row["actor"] is not None)
    return {str(ref): controller_of(ref.campaign_id, ref.instance_id, controls) for ref in actors}


def projection(view, ref, stored):
    try:
        history = recovered_chat_from_payload(ref, stored.record.schema, stored.record.payload)
    except ValueError as error:
        raise CastRefused("history_review_required", "The historical chat cannot be decoded.") from error
    witness = verify_identity(view, history, stored)
    history = witnessed_history(history, witness)
    approved = decision(history)
    if approved.get("admission") != witness:
        raise CastRefused("history_review_required", "Identity was reconciled. Review the future cast again before playing.")
    if approved["owner"] != stored.record.owner:
        raise CastRefused("history_scope_changed", "The approving owner has changed.")
    _, projected, basis = review(view, history, stored.record.owner, approved["bindings"], witness=witness)
    if basis != approved["basis"]:
        raise CastRefused("history_cast_changed", "The reviewed scene, scope, actor or pinned definition has changed.")
    return projected, approved


def check_controls(approved, controls):
    if controllers(approved["bindings"], controls) != approved["controllers"]:
        raise CastRefused("history_control_changed", "This device's campaign controllers differ from the approved cast.")
