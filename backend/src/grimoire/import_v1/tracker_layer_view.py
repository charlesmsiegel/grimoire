"""Scope-qualified views of tracker directives and reviewed original files."""

from collections.abc import Mapping
from hashlib import sha256

from grimoire.core.identity import ChatRef, LegacyId, ScopeRef, SourceRef
from grimoire.history_original import OriginalUnavailable, _load
from grimoire.migrate_v1._layout import TRACKER_FIELD_LAYER
from grimoire.scene_material import FILE_SCHEMA, SourceFile, file_descriptors, file_page, read_file
from grimoire.store import RecordEnvelope, RecordNotFound, StoreError
from grimoire.store.jsonfmt import etag, render, thaw
from grimoire.store.layout import address_parts, manifest_parts
from grimoire.store.replica import parse_exact
from grimoire.textapi.recovered import find_history

from ._map import MARKER as IMPORT_MARKER, ImportRefused
from ._receipts import reviewed_head
from .chronicle_records import revision
from .chronicle_view import _document, _scope
from .tracker_fields import builtins, project
from .tracker_layer_records import EDIT_SCHEMA, LAYER_SCHEMA, MARKER, address, head_path, held, record_path, source_approval


MISSING = (ImportRefused, StoreError, KeyError, OSError, ValueError, TypeError)


def _exact(store, path, additional=()):
    if held(store, path, additional):
        raise OriginalUnavailable(f"Tracker evidence is held for device review ({path}).")


def _check_paths(store, path, watch):
    _exact(store, path)
    current = store.read_exact(path)
    watch[path] = etag(current) if current is not None else None


def _authorize(store, owner, archive, level, target, watch):
    receipt, proof = reviewed_head(store, archive, owner)
    if level == "library" and archive == target:
        return receipt, proof, None
    if level == "world" and target.startswith("world:"):
        _check_paths(store, "/".join(manifest_parts(target)), watch)
        current = store.read_source(target)
        origin = current.manifest.extra.get(IMPORT_MARKER, {})
        if (current.manifest.owner == owner and isinstance(origin, Mapping) and origin.get("archive_id") == archive
                and any((row["source"], row["legacy_id"]) == (target, origin.get("legacy_id"))
                        for row in receipt["mapping"]["sources"])):
            return receipt, proof, None
    if level == "campaign":
        ref = ScopeRef.parse(target)
        _check_paths(store, "/".join(address_parts(ref)), watch)
        origin = _scope(store, owner, ref)
        if (origin is not None and origin[0] == archive
                and any((row["campaign_id"], row["legacy_id"]) == (ref.campaign_id, str(LegacyId(archive, f"campaigns/{origin[1]}/campaign.md")))
                        for row in receipt["mapping"]["campaigns"])):
            return receipt, proof, None
    if level == "scene":
        chat = ChatRef.parse(target)
        _check_paths(store, "/".join(address_parts(chat)), watch)
        _check_paths(store, "/".join(address_parts(chat.scope)), watch)
        scope = _scope(store, owner, chat.scope)
        found = find_history(store, chat)
        if found is not None and scope is not None and scope[0] == archive:
            history, current = found
            if current.record.owner == owner and history.source.archive_id == archive and history.source.campaign == scope[1]:
                identity = receipt.get("scene_identities", {}).get(target, {})
                if identity.get("unique") is True and identity.get("identity") == history.source.scene_id:
                    return receipt, proof, {"original": str(history.source.original_ref(chat)),
                                            "lifetime": f"{chat.scope}/tracker/{history.source.scene_id}"}
    raise OriginalUnavailable("The tracker layer is outside this reviewed archive or scope.")


def layer_document(store, pin, owner):
    if pin.entity_id == "current":
        try:
            return _document(store, pin, EDIT_SCHEMA, owner)
        except MISSING:
            data = _document(store, pin, LAYER_SCHEMA, owner)
            data.pop("field_lineage", None)
            return data
    return _document(store, pin, LAYER_SCHEMA, owner)


def _selected(store, owner, ref, coordinate, watch):
    path = head_path(ref)
    _check_paths(store, path, watch)
    try:
        manifest = store.read_source(ref.source)
    except RecordNotFound:
        return None, None
    if manifest.manifest.owner != owner or manifest.manifest.extra.get(MARKER) != coordinate:
        raise OriginalUnavailable("The tracker layer belongs to another owner or scope.")
    version = manifest.manifest.heads[f"{ref.kind}/{ref.entity_id}"]
    pin = ref.at(version)
    _check_paths(store, record_path(pin), watch)
    data = layer_document(store, pin, owner)
    if any(data.get(name) != value for name, value in coordinate.items()):
        raise OriginalUnavailable("The tracker revision belongs to another owner or scope.")
    return data, pin


def _pinned(store, owner, archive, campaign, parent, receipt, watch, *, for_play=False):
    pin = SourceRef.parse(parent["ref"])
    ref = address(archive, "world-dependency", campaign)
    if pin.unpinned() != ref or not any(row["ref"] == str(pin) for row in receipt["mapping"].get("tracker_layers", ())):
        raise OriginalUnavailable("The inherited tracker layer has no exact approved edition.")
    if for_play and not receipt.get("tracker_play_layers", {}).get(ref.source, {}).get("approval"):
        raise OriginalUnavailable("The current review could not qualify the inherited Tracker layer.")
    _check_paths(store, head_path(ref), watch)
    _check_paths(store, record_path(pin), watch)
    data = _document(store, pin, LAYER_SCHEMA, owner)
    if (data["archive"], data["target"], data["world"]) != (archive, campaign, parent["target"]):
        raise OriginalUnavailable("The pinned tracker layer belongs to another campaign.")
    return data


def _project(inherited, source, directives):
    if source["status"] not in ("available", "malformed", "absent"):
        raise OriginalUnavailable(f"The selected tracker source is unavailable ({source['path']}).")
    if directives is None:
        return inherited, {}
    return project(inherited, directives)


def _source_layer(store, owner, archive, level, target, watch, *, for_play=False):
    receipt, receipt_proof, scene = _authorize(store, owner, archive, level, target, watch)
    layer_target = scene["lifetime"] if scene is not None else target
    coordinate = {"archive": archive, "level": level, "target": layer_target}
    ref = address(**coordinate)
    source, pin = _selected(store, owner, ref, coordinate, watch)
    approved = receipt["mapping"].get("tracker_layers", ())
    matching = [item for item in approved if item["level"] == level and item.get("lifetime", item["target"]) == layer_target]
    if source is None and matching and not any(item["ref"] is not None for item in matching):
        source = matching[-1].get("absence")
    if source is None or pin is not None and not any(item["ref"] == str(pin) for item in matching):
        raise OriginalUnavailable("Review the V1 tracker layer before opening these settings.")
    if for_play and receipt.get("tracker_play_layers", {}).get(ref.source, {}).get("approval") != source_approval(pin, source):
        raise OriginalUnavailable("The current review could not qualify this Tracker layer for play.")
    if scene is not None and not any(item["target"] == target and item.get("scene_original") == scene["original"]
                                     and item.get("lifetime") == layer_target for item in approved):
        raise OriginalUnavailable("The tracked scene has a different historical lifetime.")
    return receipt, receipt_proof, coordinate, source, pin


def _inherited(store, owner, archive, level, target, source, receipt, watch, identities, for_play):
    fields = builtins()
    if level == "scene":
        return _view(store, owner, archive, "campaign", source["parent"], watch, identities,
                     for_play=for_play)["effective"], None
    if level != "campaign":
        return fields, None
    parent = source["parent"]
    if parent["mode"] == "live":
        world = _view(store, owner, archive, "world", parent["target"], watch, identities, for_play=for_play)
        return world["effective"], world["revision"]
    if parent["mode"] == "pinned":
        pinned = _pinned(store, owner, archive, target, parent, receipt, watch, for_play=for_play)
        effective, _ = _project(fields, pinned, pinned.get("directives"))
        if identities is not None:
            _annotate_identities(identities, fields, effective, pinned)
        return effective, parent["ref"]
    if parent["mode"] == "builtins":
        return fields, None
    return None, None


def _settings(store, owner, archive, level, source, native, watch, for_play):
    if level == "library":
        setting = native.get("setting", source["value"])
        findings = {"setting": f"tracker_setting_{source['status']}"} if source["status"] in ("invalid", "unavailable") else {}
        return setting, None if setting is None else setting == "on", None, findings
    if level != "campaign":
        return None, None, None, {}
    original = source["setting"]
    setting = native.get("setting", original["value"])
    findings = {"setting": f"tracker_setting_{original['status']}"} if original["status"] in ("invalid", "unavailable") else {}
    default_mode = native.get("default_mode", source["default"]["mode"])
    if setting in ("on", "off"):
        return setting, setting == "on", default_mode, findings
    if setting != "inherit":
        return setting, None, default_mode, findings
    if default_mode == "live":
        try:
            library = _view(store, owner, archive, "library", archive, watch, for_play=for_play)
        except MISSING:
            return setting, None, default_mode, {**findings, "archive_default": "tracker_setting_unavailable"}
        if "setting" in library["findings"]:
            findings["archive_default"] = library["findings"]["setting"]
        return setting, library["enabled"], default_mode, findings
    default = source["default"].get("setting", {})
    inherited = default.get("value")
    if default.get("status") in ("invalid", "unavailable"):
        findings["archive_default"] = f"tracker_setting_{default['status']}"
    return setting, None if inherited is None else inherited == "on", default_mode, findings


def _annotate_identities(identities, inherited, effective, layer):
    owned = layer.get("field_lineage", {}).get("owned", {})
    inherited_keys = {row["key"] for row in inherited}
    for row in effective:
        key = row["key"]
        if key not in inherited_keys:
            identities[key] = owned.get(key)


def _view(store, owner, archive, level, target, watch, identities=None, *, for_play=False):
    receipt, receipt_proof, coordinate, source, pin = _source_layer(store, owner, archive, level, target, watch,
                                                                  for_play=for_play)
    native, edit_pin = _selected(store, owner, address(**coordinate, edited=True), coordinate, watch)
    native = native or {}
    directives = native.get("directives", source.get("directives"))
    setting, enabled, default_mode, settings_findings = _settings(store, owner, archive, level, source, native, watch,
                                                                  for_play)
    try:
        inherited, inherited_revision = _inherited(store, owner, archive, level, target, source, receipt, watch,
                                                   identities, for_play)
    except MISSING:
        inherited, inherited_revision = None, None
    if level == "library":
        effective, applicability = [], {}
    elif inherited is None:
        effective, applicability = None, {"inherited_fields": "tracker_inherited_fields_unavailable"}
    elif source["status"] not in ("available", "malformed", "absent"):
        effective, applicability = None, {"fields": "tracker_source_fields_unavailable"}
    else:
        effective, applicability = _project(inherited, source, directives)
        if identities is not None:
            _annotate_identities(identities, inherited, effective, native if "directives" in native else source)
    approved = receipt["mapping"].get("tracker_layers", ())
    unassigned = _unassigned(store, owner, archive, target, approved) if level == "campaign" else []
    fingerprint = sha256(render({"receipt": receipt_proof, "paths": watch})).hexdigest()
    return {"revision": str(pin) if pin is not None else None, "inherited_revision": inherited_revision,
            "layer_target": coordinate["target"],
            "edit": str(edit_pin) if edit_pin else None, "expected": fingerprint,
            "source": source["status"], "layer": directives, "inherited": inherited, "effective": effective,
            "setting": setting, "enabled": enabled, "default_mode": default_mode,
            "findings": {**source.get("findings", {}), **settings_findings, **applicability}, "unassigned": unassigned,
            "originals": _original_locations(receipt, level, target)}


def view(store, owner, archive, level, target):
    with store.read_pass():
        return _view(store, owner, archive, level, target, {})


def play_settings(store, owner, archive, chat):
    """Effective native fields with incarnation evidence for the live Tracker consumer."""
    identities = {row["key"]: f"builtin:{row['key']}" for row in builtins()}
    watch = {}
    with store.read_pass():
        campaign = _view(store, owner, archive, "campaign", str(chat.scope), watch, for_play=True)
        scene = _view(store, owner, archive, "scene", str(chat), watch, identities, for_play=True)
    if campaign["enabled"] is not True or scene["effective"] is None:
        return (), watch
    return tuple({**row, "identity": identities.get(row["key"])} for row in scene["effective"]), watch


def originals(store, owner, archive, level, target):
    with store.read_pass():
        receipt, _, _ = _authorize(store, owner, archive, level, target, {})
        return _original_locations(receipt, level, target)


def _edition_scope(store, owner, archive, level, target):
    receipt, _, scene = _authorize(store, owner, archive, "campaign" if level == "world-dependency" else level, target, {})
    coordinate = {"archive": archive, "level": level, "target": scene["lifetime"] if scene else target}
    rows = [row for row in receipt["mapping"].get("tracker_layers", ())
            if row["level"] == level and row["target"] == target and row["ref"] is not None
            and (scene is None or row.get("lifetime") == scene["lifetime"])]
    return receipt, coordinate, rows


def editions(store, owner, archive, level, target):
    with store.read_pass():
        levels = (level, "world-dependency") if level == "campaign" else (level,)
        editions = {}
        for kind in levels:
            _, _, rows = _edition_scope(store, owner, archive, kind, target)
            for row in rows:
                editions[row["ref"]] = {name: row[name] for name in ("path", "ref", "level")}
        return list(editions.values())


def edition(store, owner, archive, level, target, requested, *, source_file=None):
    with store.read_pass():
        receipt, coordinate, rows = _edition_scope(store, owner, archive, level, target)
        row = next((row for row in rows if row["ref"] == requested), None)
        pin = SourceRef.parse(requested)
        if row is None or not pin.pinned or pin.unpinned() != address(**coordinate):
            raise OriginalUnavailable("The tracker edition has no approval for this scope.")
        path = record_path(pin)
        _exact(store, path)
        raw = store.read_exact(path)
        stored = parse_exact(tuple(path.split("/")), raw) if raw is not None else None
        if not isinstance(stored, RecordEnvelope) or stored.owner != owner or stored.extra.get("schema") != LAYER_SCHEMA:
            raise OriginalUnavailable("The reviewed tracker edition is unavailable.")
        data = thaw(stored.payload)
        if (any(data.get(key) != value for key, value in coordinate.items())
                or data.get("path") != row["path"] or data.get("original") != row["original"]
                or revision(pin.unpinned(), LAYER_SCHEMA, owner, data).address != pin):
            raise OriginalUnavailable("The tracker edition differs from its approval.")
        if source_file is not None and (data["path"], data.get("sha256")) != source_file:
            if "sha256" in data or not any(
                item["ref"] == row["original"] and (item["path"], item["sha256"]) == source_file
                for item in receipt["mapping"].get("instruction_sources", ())
            ):
                raise OriginalUnavailable("The tracker edition describes a different source file.")
        setting = data.get("setting", data.get("value"))
        return {"path": row["path"], "status": data["status"], "layer": data.get("directives"),
                "setting": setting.get("value") if isinstance(setting, dict) else setting, "findings": data.get("findings", {})}


def _unassigned(store, owner, archive, campaign, approved):
    bound = {row.get("lifetime") for row in approved if row["level"] == "scene"}
    choices = {row["target"]: row for row in approved if row["level"] == "unassigned-scene"
               and row["target"].startswith(campaign + "/tracker/") and row["target"] not in bound}
    found = []
    for target, row in choices.items():
        coordinate = {"archive": archive, "level": "unassigned-scene", "target": target}
        try:
            source, version = _selected(store, owner, address(**coordinate), coordinate, {})
            if source is None or str(version) != row["ref"] or source["parent"] != campaign:
                raise OriginalUnavailable("The pending tracker layer is unavailable.")
            found.append({"path": row["path"], "state": "assignment_pending", "layer": source.get("directives")})
        except (StoreError, KeyError, ValueError, OSError):
            found.append({"path": row["path"], "state": "unavailable"})
    return found


def _original_locations(receipt, level, target):
    rows = receipt["mapping"]
    levels = ("campaign", "world-dependency") if level == "campaign" else (level,)
    locations = {row["ref"] for row in rows.get("tracker_originals", ())
                 if row["level"] in levels and row["target"] == target}
    return [{key: row[key] for key in ("path", "sha256", "size", "ref", "scope", "family")}
            for row in rows.get("instruction_sources", ()) if row["ref"] in locations and row["family"] == TRACKER_FIELD_LAYER]


def original(store, owner, archive, level, target, path, digest, page):
    with store.read_pass():
        receipt, _, lifetime = _authorize(store, owner, archive, level, target, {})
        original = next((row for row in _original_locations(receipt, level, target)
                         if (row["path"], row["sha256"]) == (path, digest)), None)
        if original is None or level == "scene" and lifetime is None:
            raise OriginalUnavailable("The tracker original has no approval for this scope.")
        source = SourceFile(archive, **{name: original[name] for name in ("scope", "path", "family", "sha256", "size")})
        if original["ref"] != str(source.pin):
            raise OriginalUnavailable("The tracker original differs from the approved file.")
        stored = _load(store, source.pin, owner, FILE_SCHEMA)
        parts = tuple(record_path(SourceRef.parse(row["ref"])) for row in file_descriptors(source.pin, stored.envelope))
        _exact(store, record_path(source.pin), parts)
        read_file(store, source.pin, owner)
        data, pages = file_page(store, source.pin, owner, page)
        return data, pages, source.size
