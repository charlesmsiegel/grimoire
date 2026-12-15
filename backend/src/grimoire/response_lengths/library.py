"""Owner-qualified reads of the approved response settings in a native library."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from grimoire.core.identity import ChatRef, LegacyId, ScopeRef, SourceRef
from grimoire.import_v1 import ImportRefused, read_receipts
from grimoire.import_v1._map import MARKER
from grimoire.import_v1._plan import receipt_source
from grimoire.import_v1._receipts import archived_receipts
from grimoire.scene_instructions.records import Field, InstructionRefused, current, digest
from grimoire.store import RecordNotFound, StoreError, StoredDefinition, StoredSource
from grimoire.store.jsonfmt import thaw
from grimoire.store.layout import address_parts, classify, manifest_parts
from grimoire.sync.turns import open_conflicts

from .editing import read_scope
from .records import KIND, SCHEMA, library_scope, revision
from .values import BUILTIN_PRESETS, LEGACY_FIELDS, Preset, ResponseLengthError, Targets, resolve


class ResponseLengthsUnavailable(ResponseLengthError):
    """An approved response preference cannot currently be verified."""

    def __init__(self, reason: str = "response_lengths_unavailable") -> None:
        super().__init__("The approved response lengths are unavailable. Open their review before generating again.")
        self.reason = reason


@dataclass(frozen=True, slots=True)
class ApprovedLengths:
    targets: Targets
    show_budget: bool
    evidence: tuple[tuple[str, str], ...]


def _path(ref) -> str:
    return "/".join(address_parts(ref))


def _head(rows: dict, scope: str, legacy: str) -> str | None:
    if scope not in rows:
        return None
    row = rows[scope]
    if row["legacy_id"] != legacy or row["status"] != "approved" or not isinstance(row["ref"], str):
        raise ResponseLengthsUnavailable()
    return row["ref"]


def _read_record(store, archive: str, scope: str, raw: str, owner: str, evidence: dict) -> dict:
    ref = SourceRef.parse(raw)
    if ref.source != receipt_source(archive) or ref.kind != KIND or not ref.pinned:
        raise ResponseLengthsUnavailable()
    item = store.check_definition(ref)
    if (not isinstance(item, StoredDefinition) or item.envelope.owner != owner or
            item.envelope.extra.get("schema") != SCHEMA):
        raise ResponseLengthsUnavailable()
    body = thaw(item.envelope.payload)
    if (body["archive"] != archive or body["scope"] != scope or revision(archive, scope, owner, body).address != ref):
        raise ResponseLengthsUnavailable()
    evidence[_path(ref)] = item.etag
    return body


def _values(body: Mapping) -> dict:
    header = body["header"]
    if header["status"] not in ("readable", "absent", "invalid_selector") or not isinstance(header["values"], dict):
        raise ResponseLengthsUnavailable()
    return header["values"]


def _native_values(saved, base: Mapping, evidence: dict) -> tuple[dict, bool | None]:
    evidence["/".join(manifest_parts(saved.field.ref.source))] = saved.revision
    if saved.definition is not None:
        evidence[_path(saved.definition)] = saved.revision
    values = dict(base)
    for name, value in saved.edits.items():
        if name.startswith(("response_", "length_")):
            if value is None:
                values.pop(name, None)
            else:
                values[name] = value
    visibility = saved.edits.get("budget_enabled")
    if visibility is not None and type(visibility) is not bool:
        raise ResponseLengthsUnavailable()
    return values, visibility


def _receipt_path(path: str, source: str, run: int) -> bool:
    found = classify(tuple(path.split("/")))
    if found is None or found[0] != "definition":
        return False
    ref = found[1]
    return ref.source == source and ((ref.kind, ref.entity_id, ref.revision) == ("receipt", "runs", f"r{run}") or
                                     ref.kind == "receipt-page" and ref.entity_id.startswith(f"run-{run}-page-"))


def _check_holds(store, source: str, run: int, evidence: dict) -> None:
    from grimoire.peersync.pairing import pairing_ended

    folder = "/".join(manifest_parts(source)[:-1])
    holds, available = open_conflicts(store, folder, additional_paths=evidence,
                                      ended=lambda peer: pairing_ended(store, peer))
    if not available or any(path in evidence or _receipt_path(path, source, run) for path in holds):
        raise ResponseLengthsUnavailable("response_lengths_conflict")


def preset_record(store, archive, owner, choice, evidence):
    path = choice.get("path")
    if not choice.get("ref"):
        raise ResponseLengthsUnavailable()
    body = _read_record(store, archive, f"preset:{path}", choice["ref"], owner, evidence)
    if (body["source"]["path"] != path or body["status"] != choice["status"] or
            body["status"] not in ("readable", "invalid_named_length", "unreadable")):
        raise ResponseLengthsUnavailable()
    return body


def preset_field(archive, path, owner):
    return Field("native", library_scope(archive), "response-preset", path, digest([owner, archive, path]), None)


def preset_content(body):
    if body["status"] == "unreadable":
        return None
    return {key: body[key] for key in ("name", "description", "named_length", "explicit")}


def native_preset(store, archive, path, owner, evidence):
    field = preset_field(archive, path, owner)
    edited, version, found = current(store, field, owner)
    evidence["/".join(manifest_parts(field.ref.source))] = version
    if found is not None:
        evidence[_path(field.ref.at(found.manifest.heads["direction/value"]))] = version
    return edited, version


def _validate_preset_edit(store, archive, owner, path, value, baseline, evidence):
    if (not isinstance(value, dict) or set(value) != {"name", "description", "named_length", "explicit"}
            or any(not isinstance(value[key], str) for key in ("name", "description", "named_length"))
            or not isinstance(value["explicit"], dict) or value["explicit"].keys() - set(LEGACY_FIELDS)):
        raise ResponseLengthsUnavailable()
    retained = set()
    named = value["named_length"]
    if not Preset(value["name"], value["description"], named, ()).valid:
        retained.add(("named_length", named))
    for key, count in value["explicit"].items():
        if isinstance(count, str):
            retained.add((key, count))
        elif type(count) is not int or count <= 0:
            raise ResponseLengthsUnavailable()
    if not retained:
        return

    def stored_text(content):
        if content is None:
            return set()
        return {("named_length", content["named_length"]),
                *((key, count) for key, count in content["explicit"].items() if isinstance(count, str))}

    remaining = retained - stored_text(baseline)
    if not remaining:
        return
    # A name or description edit may have retained malformed strings from a prior approved V1 edition.
    for receipt, _ in archived_receipts(store, archive, owner):
        for previous, approved in _archived_preset_inputs(store, archive, owner, path, receipt):
            covered = remaining & stored_text(preset_content(previous))
            if not covered:
                continue
            evidence.update(approved)
            remaining -= covered
            if not remaining:
                return
    raise ResponseLengthsUnavailable()


def _archived_preset_inputs(store, archive, owner, path, receipt):
    scope = library_scope(archive)
    mapping = receipt["mapping"]
    campaigns = {str(ScopeRef(row["campaign_id"])): row["legacy_id"] for row in mapping.get("campaigns", ())}
    library_legacy = str(LegacyId(archive, "config.md"))
    seen = set()
    for row in mapping.get("response_length_heads", ()):
        name = row["scope"]
        legacy = library_legacy if name == scope else campaigns.get(name)
        if row["status"] != "approved" or legacy is None or row["legacy_id"] != legacy:
            continue
        approval = {}
        try:
            library_ref = row["ref"]
            if name != scope:
                layer = _read_record(store, archive, name, library_ref, owner, approval)
                library_ref = layer["library"]
            if library_ref in seen:
                continue
            catalog = _read_record(store, archive, scope, library_ref, owner, approval)
            previous = preset_record(store, archive, owner, _catalog_choice(catalog, path), approval)
            if any(receipt["written"].get(key) != version for key, version in approval.items()):
                continue
            _check_holds(store, receipt_source(archive), receipt["run"], approval)
        except (ImportRefused, KeyError, OSError, StoreError, TypeError, ValueError):
            continue
        seen.add(library_ref)
        yield previous, approval


def _preset(store, archive, owner, choice, evidence):
    body = preset_record(store, archive, owner, choice, evidence)
    edited, _ = native_preset(store, archive, choice["path"], owner, evidence)
    baseline = preset_content(body)
    if edited is not None:
        _validate_preset_edit(store, archive, owner, choice["path"], edited, baseline, evidence)
    value = edited if edited is not None else baseline
    if value is None:
        return None
    return Preset(value["name"], value["description"], value["named_length"], tuple(value["explicit"].items()))


def _catalog_choice(library, key):
    matching = [entry for entry in (*library["presets"], *library.get("retained_presets", ())) if entry["path"] == key]
    if len(matching) != 1:
        raise ResponseLengthsUnavailable()
    return matching[0]


def _presets(store, archive, owner, library, scopes, evidence):
    presets = dict(BUILTIN_PRESETS)
    selected = {value["response_preset"] for value in scopes.values() if value.get("response_preset")}
    for selector in selected:
        choice = library["choices"][selector]
        earlier = library.get("retained_choices", {}).get(selector)
        if earlier and choice["status"] in ("absent", "built_in", "wrong_kind"):
            edited, _ = native_preset(store, archive, earlier["path"], owner, evidence)
            if edited is not None:
                presets[selector] = _preset(store, archive, owner, earlier, evidence)
                continue
        if choice["status"] == "built_in":
            presets[selector] = BUILTIN_PRESETS[choice["id"]]
            continue
        if choice["status"] == "absent":
            continue
        if choice["status"] == "wrong_kind":
            presets[selector] = None
            continue
        presets[selector] = _preset(store, archive, owner, choice, evidence)
    return presets


def imported_preferences(store, chat: ChatRef, owner: str, *, turn: Mapping[str, int] | None = None
                         ) -> ApprovedLengths | None:
    """Resolve the current admitted V1 settings independently from original downloads."""
    return scope_preferences(store, chat, owner, turn=turn)


def scope_preferences(store, scope, owner, *, turn=None):
    try:
        with store.read_pass():
            return _scope_preferences(store, scope, owner, turn or {})
    except ResponseLengthsUnavailable:
        raise
    except InstructionRefused as error:
        reason = "response_lengths_conflict" if error.reason == "instruction_conflict" else "response_lengths_unavailable"
        raise ResponseLengthsUnavailable(reason) from error
    except (ImportRefused, KeyError, OSError, StoreError, TypeError, ValueError) as error:
        raise ResponseLengthsUnavailable() from error


def archive_source(store, archive, owner, evidence):
    source = receipt_source(archive)
    approved = store.check_source(source)
    if (not isinstance(approved, StoredSource) or approved.manifest.owner != owner
            or approved.manifest.extra.get(MARKER) != {"archive_id": archive, "receipts": True}):
        raise ResponseLengthsUnavailable()
    evidence["/".join(manifest_parts(source))] = approved.etag
    return approved


def _archive(store, archive, owner, evidence):
    archive_source(store, archive, owner, evidence)
    receipt = read_receipts(store, archive)
    listed = receipt.mapping.get("response_length_heads", ())
    heads = {row["scope"]: row for row in listed}
    if len(heads) != len(listed):
        raise ResponseLengthsUnavailable()
    return receipt, heads


def _library_record(store, archive, heads, owner, evidence):
    scope = library_scope(archive)
    ref = _head(heads, scope, str(LegacyId(archive, "config.md")))
    if ref is None:
        raise ResponseLengthsUnavailable()
    return _read_record(store, archive, scope, ref, owner, evidence)


def adoption_basis(store, archive, owner):
    """An unrelated scope can adopt a complete archive's reviewed library opinion."""
    evidence = {}
    receipt, heads = _archive(store, archive, owner, evidence)
    library = _library_record(store, archive, heads, owner, evidence)
    _values(library)
    _check_holds(store, receipt_source(archive), receipt.run, evidence)
    return sorted(evidence.items())


def _campaign_layers(store, scope, owner, marker, evidence):
    legacy = LegacyId.parse(marker["legacy_id"])
    archive = legacy.archive_id
    if marker["archive_id"] != archive:
        raise ResponseLengthsUnavailable()
    receipt, heads = _archive(store, archive, owner, evidence)
    campaign_ref = _head(heads, str(scope), str(legacy))
    if campaign_ref is None:
        return None
    if not any(row["campaign_id"] == scope.campaign_id and row["legacy_id"] == str(legacy)
               for row in receipt.mapping["campaigns"]):
        raise ResponseLengthsUnavailable()
    campaign = _read_record(store, archive, str(scope), campaign_ref, owner, evidence)
    library = _read_record(store, archive, library_scope(archive), campaign["library"], owner, evidence)
    return archive, receipt.run, heads, library, campaign


def _imported_layers(store, chat, scope, stored_chat, owner, marker, evidence):
    layers = _campaign_layers(store, scope, owner, marker, evidence)
    if layers is None:
        return None
    archive, run, heads, library, campaign = layers
    scene_values = {}
    if str(chat) in heads:
        from grimoire.play.historical_pages import history_record

        history = history_record(stored_chat.record, chat)
        if history is None or history.source.archive_id != archive:
            raise ResponseLengthsUnavailable()
        scene_source = history.source
        scene_ref = _head(heads, str(chat), str(LegacyId(archive, scene_source.path)))
        scene = _read_record(store, archive, str(chat), scene_ref, owner, evidence)
        if (scene["campaign"] != str(scope) or scene["identity"] != scene_source.scene_id or
                scene["origin_path"] != scene_source.path or scene["origin_sha256"] != scene_source.sha256):
            raise ResponseLengthsUnavailable()
        scene_values = _values(scene)
    return archive, run, library, _values(campaign), scene_values


def catalog_origin(store, owner, scope, pending=None):
    """Find the source authorized for this scope without reading its current catalog."""
    if isinstance(scope, str):
        return scope.removeprefix("library:"), None
    campaign_ref = ScopeRef(scope.campaign_id)
    campaign = store.read(campaign_ref)
    if campaign.record.owner != owner or store.read(scope).record.owner != owner:
        raise ResponseLengthsUnavailable()
    marker = campaign.record.payload.get(MARKER)
    if marker is not None:
        legacy = LegacyId.parse(marker["legacy_id"])
        if marker["archive_id"] != legacy.archive_id:
            raise ResponseLengthsUnavailable()
        return legacy.archive_id, marker
    campaign_edits = read_scope(store, owner, campaign_ref).edits
    scope_edits = read_scope(store, owner, scope).edits if scope != campaign_ref else campaign_edits
    archive = {**scope_edits, **(pending or {})}.get("adopt_archive")
    if not archive and scope != campaign_ref:
        archive = campaign_edits.get("adopt_archive")
    return archive, None


def scope_catalog(store, owner, scope, evidence, pending=None):
    """The catalog can come from a whole archive, an imported campaign, or an explicit adoption."""
    archive, marker = catalog_origin(store, owner, scope, pending)
    if marker is not None:
        layers = _campaign_layers(store, ScopeRef(scope.campaign_id), owner, marker, evidence)
        return (None, None, None) if layers is None else (layers[0], layers[1], layers[3])
    if not archive:
        return None, None, None
    receipt, heads = _archive(store, archive, owner, evidence)
    return archive, receipt.run, _library_record(store, archive, heads, owner, evidence)


def source_settings(store, scope, owner):
    """Show the original allowed fields even when a selected preset is held."""
    evidence = {}
    if isinstance(scope, str):
        archive, run, library = scope_catalog(store, owner, scope, evidence)
        _check_holds(store, receipt_source(archive), run, evidence)
        return _values(library)
    campaign_ref = ScopeRef(scope.campaign_id)
    campaign = store.read(campaign_ref)
    if campaign.record.owner != owner or store.read(scope).record.owner != owner:
        raise ResponseLengthsUnavailable()
    marker = campaign.record.payload.get(MARKER)
    if marker is None:
        return {}
    if isinstance(scope, ChatRef):
        layers = _imported_layers(store, scope, campaign_ref, store.read(scope), owner, marker, evidence)
        values = layers[-1] if layers else {}
    else:
        layers = _campaign_layers(store, campaign_ref, owner, marker, evidence)
        values = _values(layers[-1]) if layers else {}
    if layers:
        _check_holds(store, receipt_source(layers[0]), layers[1], evidence)
    return values


def choice_basis(store, owner, scope, locator, pending):
    key = locator["key"]
    if locator["archive"] is None and key in BUILTIN_PRESETS:
        return key
    evidence = {}
    archive, run, library = scope_catalog(store, owner, scope, evidence, pending)
    if archive is None or archive != locator["archive"]:
        raise ResponseLengthError("Choose a preset from this scope's reviewed catalog.")
    _preset(store, archive, owner, _catalog_choice(library, key), evidence)
    _check_holds(store, receipt_source(archive), run, evidence)
    return sorted(evidence.items())


def _apply_choices(store, archive, owner, library, scopes, edits_by_scope, presets, evidence):
    for level, saved in edits_by_scope.items():
        locator = saved.edits.get("preset_choice")
        if locator is None:
            continue
        if not isinstance(locator, dict) or set(locator) != {"key", "archive"}:
            raise ResponseLengthsUnavailable()
        key = locator["key"]
        if locator["archive"] is None and isinstance(key, str) and key in BUILTIN_PRESETS:
            preset = BUILTIN_PRESETS[key]
        elif archive is not None and archive == locator["archive"] and isinstance(key, str):
            if level == "global":
                _, heads = _archive(store, archive, owner, evidence)
                qualified_catalog = _library_record(store, archive, heads, owner, evidence)
            else:
                qualified_catalog = library
            preset = _preset(store, archive, owner, _catalog_choice(qualified_catalog, key), evidence)
        else:
            raise ResponseLengthsUnavailable()
        selector = f"native/{level}"
        scopes[level]["response_preset"] = selector
        presets[selector] = preset


def _scope_preferences(store, target, owner, turn):
    if isinstance(target, str):
        evidence = {}
        archive, run, library = scope_catalog(store, owner, target, evidence)
        return _resolve(store, owner, turn, (archive, run, library, {}, {}), {}, evidence)
    chat = target if isinstance(target, ChatRef) else None
    scope = chat.scope if chat else target
    stored_chat = store.read(chat) if chat else None
    try:
        stored_scope = store.read(scope)
    except RecordNotFound:
        if (stored_chat is None or stored_chat.record.owner != owner or MARKER in stored_chat.record.payload
                or "v1_history" in stored_chat.record.payload):
            raise
        if not turn:
            return None
        # A native pre-scope chat has no persistent response preferences. Its ordinary one-turn
        # override can still use the locked, owner-qualified chat and the standard length defaults.
        return ApprovedLengths(resolve({"turn": turn}, {}), True, ((_path(chat), stored_chat.etag),))
    if stored_scope.record.owner != owner or stored_chat is not None and stored_chat.record.owner != owner:
        raise ResponseLengthsUnavailable()
    evidence = {_path(scope): stored_scope.etag}
    edits_by_scope = {"campaign": read_scope(store, owner, scope)}
    if chat:
        evidence[_path(chat)] = stored_chat.etag
        edits_by_scope["scene"] = read_scope(store, owner, chat)
    marker = stored_scope.record.payload.get(MARKER)
    adopted = next((saved.edits["adopt_archive"] for saved in reversed(edits_by_scope.values())
                    if saved.edits.get("adopt_archive")), None)
    layers = None
    if marker is not None:
        if chat:
            layers = _imported_layers(store, chat, scope, stored_chat, owner, marker, evidence)
        else:
            campaign = _campaign_layers(store, scope, owner, marker, evidence)
            if campaign is not None:
                archive, run, _, library, body = campaign
                layers = archive, run, library, _values(body), {}
    elif adopted:
        receipt, heads = _archive(store, adopted, owner, evidence)
        layers = adopted, receipt.run, _library_record(store, adopted, heads, owner, evidence), {}, {}
    return _resolve(store, owner, turn, layers, edits_by_scope, evidence)


def _resolve(store, owner, turn, layers, edits_by_scope, evidence):
    scopes = {"turn": turn, "global": {}, "campaign": {}, "scene": {}}
    visibility = {}
    archive = None
    visible_default = True
    library = None
    if layers is not None:
        archive, run, library, scopes["campaign"], scopes["scene"] = layers
        edits_by_scope["global"] = read_scope(store, owner, library_scope(archive))
        scopes["global"] = _values(library)
        visible_default = library["budget"]["enabled"]
    for level, saved in edits_by_scope.items():
        scopes[level], visibility[level] = _native_values(saved, scopes[level], evidence)
    has_selection = any(saved.edits.get("preset_choice") is not None for saved in edits_by_scope.values())
    if layers is None and not (any(scopes.values()) or has_selection or any(v is not None for v in visibility.values())):
        return None
    # A local selection supersedes its original selector at this level. A previously
    # verified missing original matters only if another active layer still selects it.
    inherited = {level: values for level, values in scopes.items()
                 if level not in edits_by_scope or edits_by_scope[level].edits.get("preset_choice") is None}
    presets = _presets(store, archive, owner, library, inherited, evidence) if archive else dict(BUILTIN_PRESETS)
    _apply_choices(store, archive, owner, library, scopes, edits_by_scope, presets, evidence)
    if archive is not None:
        _check_holds(store, receipt_source(archive), run, evidence)
    else:
        _check_holds(store, edits_by_scope["campaign"].field.ref.source, 0, evidence)
    visible = next((visibility[level] for level in ("scene", "campaign", "global")
                    if visibility.get(level) is not None), visible_default)
    if type(visible) is not bool:
        raise ResponseLengthsUnavailable()
    return ApprovedLengths(resolve(scopes, presets), visible, tuple(sorted(evidence.items())))
