"""Review persistent response preferences and validate one-turn request overrides."""

import base64
from collections.abc import Mapping
from dataclasses import asdict
from functools import partial

from grimoire.core.identity import ChatRef, ScopeRef, validate_segment
from grimoire.import_v1 import ImportRefused
from grimoire.import_v1._map import MARKER
from grimoire.response_lengths import editing, presets
from grimoire.response_lengths.library import (
    ResponseLengthsUnavailable, adoption_basis, preset_field, scope_preferences, source_settings,
)
from grimoire.response_lengths.values import ResponseLengthError, parse_turn
from grimoire.scene_instructions import conflicts
from grimoire.scene_instructions.records import InstructionRefused
from grimoire.store import StoreError

from .errors import ApiRefused


def response_override(args):
    try:
        return parse_turn(args.get("response"))
    except ResponseLengthError as error:
        raise ApiRefused("invalid_field", str(error)) from error


def _scope(args):
    scope = args.get("scope")
    if not isinstance(scope, str):
        raise ApiRefused("invalid_field", "Choose an archive, campaign or chat.")
    if scope.startswith("library:"):
        validate_segment(scope.removeprefix("library:"), "archive_id")
        return scope
    return ChatRef.parse(scope) if "#chat/" in scope else ScopeRef.parse(scope)


def _locator(args):
    locator = args.get("preset")
    if (not isinstance(locator, dict) or set(locator) != {"archive", "key"}
            or not isinstance(locator["key"], str) or not locator["key"]):
        raise ApiRefused("invalid_field", "Choose a preset from the reviewed catalog.")
    if locator["archive"] is not None:
        validate_segment(locator["archive"], "archive_id")
    return locator


def _archives(api, *, include_earlier=False):
    found = []
    for stored in api.store.load().sources.values():
        marker = stored.manifest.extra.get(MARKER, {})
        if not isinstance(marker, Mapping):
            continue
        if stored.manifest.owner != api.owner or marker.get("receipts") is not True:
            continue
        archive = marker.get("archive_id")
        try:
            validate_segment(archive, "archive_id")
            if not include_earlier:
                adoption_basis(api.store, archive, api.owner)
        except (ImportRefused, StoreError, ValueError, KeyError, TypeError):
            continue
        found.append(archive)
    return {"archives": sorted(found)}


def _read(api, scope, args):
    if args.get("preset") is not None:
        try:
            return presets.read_preset(api.store, scope, api.owner, _locator(args))
        except InstructionRefused as error:
            if error.reason != "instruction_conflict":
                raise
            field = _conflict_field(api, scope, args)
            return {"conflict": conflicts.inspect(api.store, field, api.owner), "peers": list(api.peers)}
    try:
        local = editing.read_scope(api.store, api.owner, scope)
    except InstructionRefused as error:
        if error.reason != "instruction_conflict":
            raise
        field, _ = editing.scope_field(api.store, api.owner, scope)
        return {"conflict": conflicts.inspect(api.store, field, api.owner), "peers": list(api.peers)}
    try:
        active = scope_preferences(api.store, scope, api.owner)
        issue = None
    except ResponseLengthsUnavailable as error:
        active, issue = None, error.reason
    try:
        catalog = presets.list_presets(api.store, scope, api.owner)
    except ResponseLengthsUnavailable as error:
        catalog, issue = None, error.reason
    try:
        source = source_settings(api.store, scope, api.owner)
    except ResponseLengthsUnavailable as error:
        source, issue = {}, error.reason
    campaign = api.store.read(ScopeRef(scope.campaign_id)) if not isinstance(scope, str) else None
    return {"scope": str(scope), "edits": local.edits, "expected": local.expected, "catalog": catalog, "issue": issue,
            "source": source,
            "can_adopt": campaign is not None and campaign.record.payload.get(MARKER) is None,
            "targets": asdict(active.targets) if active else None, "show_budget": active.show_budget if active else None}


def _conflict_field(api, scope, args):
    if args.get("preset") is None:
        return editing.scope_field(api.store, api.owner, scope)[0]
    locator = _locator(args)
    view = presets.list_presets(api.store, scope, api.owner)
    if locator["archive"] is None or not any(all(row[key] == value for key, value in locator.items())
                                             for row in view["presets"]):
        raise ApiRefused("invalid_field", "Choose a custom preset from this scope's reviewed catalog.")
    return preset_field(locator["archive"], locator["key"], api.owner)


def operation(action, api, args):
    if api.player != api.owner:
        raise ApiRefused("not_owner", "Only the owner may open these response preferences.")
    try:
        if action == "resolve":
            with api.store.read_pass():
                field = _conflict_field(api, _scope(args), args)
            return conflicts.resolve(api, field, args)
        if action == "apply":
            with api.store.lock:
                scope = _scope(args)
                expected, reviewed, edits = (args.get(key) for key in ("expected", "digest", "edits"))
                if args.get("preset") is not None:
                    return presets.apply(api.store, scope, api.owner, api.owner_handle, _locator(args),
                                         edits, expected, reviewed)
                editing.apply(api.store, api.owner, api.owner_handle, scope, edits, expected, reviewed)
                return _read(api, scope, args)
        with api.store.read_pass():
            if action == "archives":
                return _archives(api, include_earlier=args.get("include_earlier") is True)
            scope = _scope(args)
            if action == "read":
                return _read(api, scope, args)
            if action == "originals":
                return presets.originals(api.store, scope, api.owner, args.get("run"))
            if action == "original":
                path, checksum, data = presets.original(api.store, scope, api.owner, _locator(args), args.get("run"))
                return {"path": path, "sha256": checksum, "data": base64.b64encode(data).decode("ascii")}
            if args.get("preset") is not None:
                return presets.preview(api.store, scope, api.owner, _locator(args), args.get("edits"), args.get("expected"))
            return editing.preview(api.store, api.owner, scope, args.get("edits"), args.get("expected"))
    except ApiRefused:
        raise
    except (InstructionRefused, ImportRefused, ResponseLengthsUnavailable) as error:
        raise ApiRefused(error.reason, str(error)) from error
    except ResponseLengthError as error:
        raise ApiRefused("response_lengths_review", str(error)) from error
    except (StoreError, OSError, KeyError, TypeError, ValueError) as error:
        raise ApiRefused("response_lengths_unavailable", "The selected response preferences are unavailable.") from error


OPS = {f"response_lengths.{action}": partial(operation, action)
       for action in ("archives", "read", "preview", "apply", "originals", "original", "resolve")}
