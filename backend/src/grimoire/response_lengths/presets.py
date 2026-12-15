"""Owner editing and exact original downloads from an approved preset edition."""

from __future__ import annotations

from collections.abc import Mapping

from grimoire.core.identity import LegacyId, ScopeRef, SourceRef
from grimoire.import_v1._plan import receipt_source
from grimoire.import_v1._receipts import _identity as receipt_identity, resolved_payload
from grimoire.scene_instructions.records import digest, stage
from grimoire.scene_material import file_descriptors, read_file
from grimoire.store import StoreError, StoredDefinition
from grimoire.store.envelope import parse_record
from grimoire.store.jsonfmt import etag, parse_strict, thaw
from grimoire.store.layout import address_parts

from .library import (
    _catalog_choice, _check_holds, _head, _library_record, _read_record, _validate_preset_edit,
    archive_source, catalog_origin, native_preset, preset_content, preset_field, preset_record, scope_catalog,
)
from .records import library_scope, original_file
from .values import BUILTIN_PRESETS, LEGACY_FIELDS, Preset, ResponseLengthError, stored_count


def _snapshot(store, scope, owner):
    evidence = {}
    archive, run, library = scope_catalog(store, owner, scope, evidence)
    if archive is not None:
        _check_holds(store, receipt_source(archive), run, evidence)
    return archive, run, library, evidence


def list_presets(store, scope, owner):
    archive, run, library, _ = _snapshot(store, scope, owner)
    rows = [{"archive": None, "key": key, "status": "built_in", "name": preset.name}
            for key, preset in BUILTIN_PRESETS.items()]
    if library is not None:
        rows.extend({"archive": archive, "key": choice["path"], "status": choice["status"]}
                    for choice in library["presets"])
        rows.extend({"archive": archive, "key": choice["path"], "status": choice["status"], "retained": True}
                    for choice in library.get("retained_presets", ()))
    return {"archive": archive, "run": run, "presets": rows}


def _state(store, scope, owner, key, original_archive):
    if original_archive is None and key in BUILTIN_PRESETS:
        preset = BUILTIN_PRESETS[key]
        data = {"name": preset.name, "description": preset.description, "named_length": preset.named_length,
                "explicit": dict(preset.explicit)}
        return {"key": key, "archive": None, "status": "built_in", "current": data, "expected": None}
    archive, run, library, evidence = _snapshot(store, scope, owner)
    if archive is None or archive != original_archive:
        raise ResponseLengthError("This preset does not belong to the scope's approved catalog.")
    choice = _catalog_choice(library, key)
    body = preset_record(store, archive, owner, choice, evidence)
    value, version = native_preset(store, archive, key, owner, evidence)
    baseline = preset_content(body)
    if value is not None:
        _validate_preset_edit(store, archive, owner, key, value, baseline, evidence)
    _check_holds(store, receipt_source(archive), run, evidence)
    return {"key": key, "archive": archive, "run": run, "status": body["status"],
            "current": value if value is not None else baseline, "source": baseline,
            "source_sha256": body["source"]["sha256"], "style": body.get("style_id"),
            "version": version, "expected": digest([str(scope), key, sorted(evidence.items())])}


def read_preset(store, scope, owner, locator):
    return _state(store, scope, owner, locator["key"], locator["archive"])


def _new_values(values, current):
    if not isinstance(values, Mapping) or set(values) != {"name", "description", "named_length", "explicit"}:
        raise ResponseLengthError("Supply a preset name, description, named length and individual length fields.")
    name, description, named, explicit = (values[key] for key in ("name", "description", "named_length", "explicit"))
    if (not isinstance(name, str) or (name != current.get("name") and (not name.strip() or len(name) > 250)) or
            not isinstance(description, str) or (description != current.get("description") and len(description) > 4000) or
            not isinstance(named, str) or
            not isinstance(explicit, Mapping) or set(explicit) - set(LEGACY_FIELDS)):
        raise ResponseLengthError("Use a known length shape and recognized length fields in a custom preset.")
    counts = {}
    for key, value in explicit.items():
        count = stored_count(value)
        if count is not None and type(value) in (int, str):
            counts[key] = count
        elif isinstance(value, str) and value == current.get("explicit", {}).get(key):
            counts[key] = value
        else:
            raise ResponseLengthError("Each individual response length must be a positive whole number.")
    if named != current.get("named_length") and not Preset(name, description, named, tuple(counts.items())).valid:
        raise ResponseLengthError("Choose a known named response length.")
    return {"name": name, "description": description, "named_length": named, "explicit": counts}


def preview(store, scope, owner, locator, edits, expected):
    previous = read_preset(store, scope, owner, locator)
    if previous["status"] == "built_in":
        raise ResponseLengthError("Shipped response presets are immutable.")
    if previous["expected"] != expected:
        raise ResponseLengthError("The response preset changed since it was opened.")
    after = _new_values(edits, previous["current"] or {})
    return {"expected": expected, "before": previous["current"], "after": after, "version": previous["version"],
            "digest": digest([str(scope), locator, expected, after])}


def apply(store, scope, owner, handle, locator, edits, expected, reviewed):
    with store.lock:
        plan = preview(store, scope, owner, locator, edits, expected)
        if reviewed != plan["digest"]:
            raise ResponseLengthError("Open a new review before saving this response preset.")
        field = preset_field(locator["archive"], locator["key"], owner)
        txn = store.transaction()
        if stage(store, txn, field, owner, plan["after"], plan["version"]):
            txn.commit(handle)
        return read_preset(store, scope, owner, locator)


def _archived_catalog(store, scope, owner, archive, marker, receipt, evidence):
    listed = receipt["mapping"].get("response_length_heads", ())
    heads = {row["scope"]: row for row in listed}
    if len(heads) != len(listed):
        raise ResponseLengthError("The selected archived edition is unavailable.")
    if isinstance(scope, str):
        return _library_record(store, archive, heads, owner, evidence)
    campaign = ScopeRef(scope.campaign_id)
    scope_name = str(campaign)
    if marker is None or scope_name not in heads:
        raise ResponseLengthError("This campaign did not approve a preset catalog in the selected edition.")
    legacy = LegacyId.parse(marker["legacy_id"])
    if not any(item["campaign_id"] == campaign.campaign_id and item["legacy_id"] == str(legacy)
               for item in receipt["mapping"]["campaigns"]):
        raise ResponseLengthError("The selected archived edition does not belong to this campaign.")
    for ref in {scope, campaign}:
        evidence["/".join(address_parts(ref))] = store.read(ref).etag
    ref = _head(heads, scope_name, str(legacy))
    body = _read_record(store, archive, scope_name, ref, owner, evidence)
    return _read_record(store, archive, library_scope(archive), body["library"], owner, evidence)


def _archived_receipt_record(store, pin):
    # The live index drops the entire receipt entity if its current head is missing.
    data = store.read_exact("/".join(address_parts(pin)))
    if data is None:
        raise ResponseLengthError("The selected archived receipt is unavailable.")
    envelope, _ = parse_record(parse_strict(data))
    if envelope.address != pin:
        raise ResponseLengthError("The selected archived receipt has different source coordinates.")
    return StoredDefinition(pin, envelope.name, envelope, etag(data))


def _original_catalog(store, scope, owner, run, *, earlier=False):
    if run is not None or earlier:
        archive, marker = catalog_origin(store, owner, scope)
        if archive is None:
            return None, None, None, None, {}
        evidence = {}
        approved = archive_source(store, archive, owner, evidence)
        head = SourceRef(approved.manifest.source, "receipt", "runs", approved.manifest.heads["receipt/runs"])
        _, latest_run = receipt_identity(head)
        if run is None:
            run = max(1, latest_run - 1)
        if type(run) is not int or not 1 <= run <= latest_run:
            raise ResponseLengthError("Choose a reviewed import edition.")
        if run < latest_run:
            pin = head.unpinned().at(f"r{run}")
            stored = _archived_receipt_record(store, pin)
            if stored.envelope.owner != owner:
                raise ResponseLengthError("The selected archived receipt is unavailable.")
            receipt = resolved_payload(lambda ref: _archived_receipt_record(store, ref), stored)
            library = _archived_catalog(store, scope, owner, archive, marker, thaw(receipt), evidence)
            return archive, run, latest_run, library, evidence
    archive, head, library, evidence = _snapshot(store, scope, owner)
    return archive, head, head, library, evidence


def originals(store, scope, owner, run):
    archive, selected, latest, library, evidence = _original_catalog(store, scope, owner, run, earlier=True)
    found = []
    if library is not None:
        _check_holds(store, receipt_source(archive), selected, evidence)
        for choice in (*library["presets"], *library.get("retained_presets", ())):
            basis = dict(evidence)
            try:
                preset = preset_record(store, archive, owner, choice, basis)
                _check_holds(store, receipt_source(archive), selected, basis)
                found.append({"archive": archive, "key": choice["path"], "sha256": preset["source"]["sha256"]})
            except (KeyError, OSError, StoreError, TypeError, ValueError):
                continue
    return {"run": selected, "latest_run": latest, "presets": found}


def original(store, scope, owner, locator, run):
    archive, selected, _, library, evidence = _original_catalog(store, scope, owner, run)
    if archive is None or archive != locator["archive"]:
        raise ResponseLengthError("This original does not belong to the scope's approved catalog.")
    choice = _catalog_choice(library, locator["key"])
    preset = preset_record(store, archive, owner, choice, evidence)
    return read_original(store, archive, owner, selected, preset["source"], evidence)


def read_original(store, archive, owner, run, origin, evidence):
    original_ref = original_file(archive, origin)
    index = store.check_definition(original_ref.pin)
    if not isinstance(index, StoredDefinition) or index.envelope.owner != owner:
        raise ResponseLengthError("The exact preset original is unavailable.")
    for item in (str(original_ref.pin), *(chunk["ref"] for chunk in file_descriptors(original_ref.pin, index.envelope))):
        evidence["/".join(address_parts(SourceRef.parse(item)))] = original_ref.sha256
    _check_holds(store, receipt_source(archive), run, evidence)
    data = read_file(store, original_ref.pin, owner)
    return original_ref.path, original_ref.sha256, data
