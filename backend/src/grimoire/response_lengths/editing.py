"""Reviewed owner edits to response preferences with stable native scope addresses."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from grimoire.chats.codec import chat_from_payload, scope_from_payload
from grimoire.core.identity import ChatRef, ScopeRef, SourceRef, validate_segment
from grimoire.import_v1._map import MARKER
from grimoire.import_v1._plan import receipt_source
from grimoire.recovered_history import RECOVERED_CHAT_SCHEMA, recovered_chat_from_payload
from grimoire.scene_instructions.records import Field, current, digest, stage
from grimoire.scene_responses.schemas import base_schema
from grimoire.store import StoredSource
from grimoire.store.layout import address_parts

from .records import library_scope
from .values import LEGACY_FIELDS, TARGET_FIELDS, ResponseLengthError, stored_count


_COUNTS = TARGET_FIELDS | {f"length_{key}" for key in LEGACY_FIELDS}
_EDITABLE = _COUNTS | {"budget_enabled", "adopt_archive", "preset_choice"}


@dataclass(frozen=True, slots=True)
class ScopeSettings:
    field: Field
    edits: dict
    revision: str
    expected: str
    definition: SourceRef | None


def _archive_basis(store, archive: str, owner: str) -> str:
    validate_segment(archive, "archive_id")
    checked = store.check_source(receipt_source(archive))
    if not isinstance(checked, StoredSource) or checked.manifest.owner != owner:
        raise ResponseLengthError("Choose a reviewed archive owned by this library.")
    return checked.etag


def _chat_lifetime(scope, record):
    historical = base_schema(record.schema) == RECOVERED_CHAT_SCHEMA
    evidence = record.payload if historical else record.payload.get("v1_history")
    if evidence is not None:
        source = recovered_chat_from_payload(scope, RECOVERED_CHAT_SCHEMA, evidence).source
        return [source.archive_id, source.path, source.scene_id or source.sha256]
    return chat_from_payload(scope, record.schema, record.payload).created_at


def scope_field(store, owner: str, scope: ChatRef | ScopeRef | str):
    if isinstance(scope, str):
        if not scope.startswith("library:"):
            raise ResponseLengthError("Choose an archive, campaign or chat.")
        archive = scope.removeprefix("library:")
        basis = _archive_basis(store, archive, owner)
        address, lifetime = library_scope(archive), archive
    else:
        address = str(scope)
        stored = store.read(scope)
        campaign_ref = ScopeRef(scope.campaign_id)
        campaign = stored if scope == campaign_ref else store.read(campaign_ref)
        if stored.record.owner != owner or campaign.record.owner != owner:
            raise ResponseLengthError("Only the owner can edit these response preferences.")
        if isinstance(scope, ChatRef):
            lifetime = _chat_lifetime(scope, stored.record)
        else:
            lifetime = scope_from_payload(scope, stored.record.schema, stored.record.payload).created_at
        marker = campaign.record.payload.get(MARKER)
        archive = marker.get("archive_id") if isinstance(marker, Mapping) else None
        inherited = _archive_basis(store, archive, owner) if archive else None
        basis = digest([stored.etag, campaign.etag, inherited])
    field = Field("native", address, "response-lengths", "settings", digest([owner, address, lifetime]), None)
    return field, basis


def read_scope(store, owner: str, scope: ChatRef | ScopeRef | str) -> ScopeSettings:
    field, basis = scope_field(store, owner, scope)
    value, version, found = current(store, field, owner)
    if value is not None:
        if not isinstance(value, dict) or set(value) - _EDITABLE:
            raise ResponseLengthError("This response preference uses an unsupported native format.")
        for key in value.keys() & _COUNTS:
            count = value[key]
            if count is not None and (type(count) is not int or count <= 0):
                raise ResponseLengthError("This native response length needs a reviewed positive whole number.")
        if value.get("budget_enabled") is not None and type(value["budget_enabled"]) is not bool:
            raise ResponseLengthError("This native response budget visibility needs review.")
        choice = value.get("preset_choice")
        if choice is not None and (not isinstance(choice, dict) or set(choice) != {"archive", "key"}
                                   or not isinstance(choice["key"], str)
                                   or choice["archive"] is not None and not isinstance(choice["archive"], str)):
            raise ResponseLengthError("This native response preset choice needs review.")
        if value.get("adopt_archive") is not None and (isinstance(scope, str) or not isinstance(value["adopt_archive"], str)):
            raise ResponseLengthError("This native archive choice needs review.")
    edits = value or {}
    archive = edits.get("adopt_archive")
    adopted = _archive_basis(store, archive, owner) if archive is not None else None
    definition = field.ref.at(found.manifest.heads["direction/value"]) if found else None
    return ScopeSettings(field, edits, version, digest([version, basis, adopted]), definition)


def _changed(store, owner: str, scope: ChatRef | ScopeRef | str, edits: Mapping) -> tuple[dict, dict]:
    if not isinstance(edits, Mapping) or not edits or set(edits) - _EDITABLE:
        raise ResponseLengthError("Supply one or more known response preference fields.")
    parsed = {}
    proposed_basis = {}
    for name, value in edits.items():
        if name in _COUNTS:
            count = stored_count(value)
            if value is not None and (type(value) not in (str, int) or count is None):
                raise ResponseLengthError("A response length must be a positive whole number or inherit.")
            parsed[name] = count
        elif name == "budget_enabled":
            if value is not None and type(value) is not bool:
                raise ResponseLengthError("Choose show, hide or inherit for the response budget.")
            parsed[name] = value
        elif name == "adopt_archive":
            if isinstance(scope, str) or value is not None and not isinstance(value, str):
                raise ResponseLengthError("Choose a reviewed archive for this campaign or chat.")
            if value is not None:
                from .library import adoption_basis

                campaign = store.read(ScopeRef(scope.campaign_id))
                if campaign.record.payload.get(MARKER) is not None:
                    raise ResponseLengthError("This playable scope already inherits its imported archive.")
                validate_segment(value, "archive_id")
                proposed_basis[name] = adoption_basis(store, value, owner)
            parsed[name] = value
        elif name == "preset_choice":
            if value is not None:
                if not isinstance(value, dict) or set(value) != {"archive", "key"} or not isinstance(value["key"], str):
                    raise ResponseLengthError("Choose a preset from this scope's reviewed catalog.")
                from .library import choice_basis

                proposed_basis[name] = choice_basis(store, owner, scope, value, edits)
            parsed[name] = value
    return parsed, proposed_basis


def preview(store, owner: str, scope: ChatRef | ScopeRef | str, edits: Mapping, expected: str) -> dict:
    previous = read_scope(store, owner, scope)
    if previous.definition is not None:
        from .library import _check_holds

        path = "/".join(address_parts(previous.definition))
        _check_holds(store, previous.field.ref.source, 0, {path: previous.revision})
    if expected != previous.expected:
        raise ResponseLengthError("The response preferences changed since they were opened.")
    patch, basis = _changed(store, owner, scope, edits)
    after = {**previous.edits, **patch}
    return {"scope": str(scope), "expected": expected, "before": previous.edits, "after": after,
            "digest": digest([str(scope), expected, after, basis])}


def apply(store, owner: str, handle, scope: ChatRef | ScopeRef | str, edits: Mapping, expected: str,
          reviewed: str) -> ScopeSettings:
    with store.lock:
        plan = preview(store, owner, scope, edits, expected)
        if plan["digest"] != reviewed:
            raise ResponseLengthError("Open a new review before saving these response preferences.")
        previous = read_scope(store, owner, scope)
        txn = store.transaction()
        if stage(store, txn, previous.field, owner, plan["after"], previous.revision):
            txn.commit(handle)
        return read_scope(store, owner, scope)
