"""Read the distinct world/module and campaign/holder mechanics records from the replicated library."""
from collections.abc import Mapping
import json
import uuid

from grimoire.chats.codec import scope_from_payload
from grimoire.core.entity_codec import instance_from_payload
from grimoire.core.identity import InstanceRef, ScopeRef, SourceRef, validate_segment
from grimoire.mechanics.v1 import economy
from grimoire.mechanics.v1.display import sheet_presentation
from grimoire.mechanics.v1.fields import assembled_fields
from grimoire.mechanics.v1.sheet import default_fields
from .v1_pack import _hash_json, _member_records, _read, _record, current_revision, member_bytes, open_pack, publish_head, stage_immutable
from .v1_receipts import read_receipt, stage_receipt
from .v1_rules import compile_pack, effective_sheet


def binding_ref(archive, scope):
    return SourceRef(f"import:{archive}:mechanics", "rules-binding", "b-" + _hash_json(scope)[:24])


def sheet_ref(archive, scope, kind, holder, module):
    return SourceRef(f"import:{archive}:mechanics", "rules-sheet", "s-" + _hash_json([scope, kind, holder, module])[:24])


def _manifest(store, source, owner):
    manifest = store.read_source(source).manifest
    parts = source.split(":")
    if (len(parts) != 3 or parts[0] != "import" or parts[-1] != "mechanics" or manifest.owner != owner
            or manifest.extra.get("rules_archive") != parts[1]):
        raise ValueError("rules archive owner or provenance differs")
    return manifest


def _scope_marker(store, scope):
    if scope.startswith("campaign:"):
        ref = ScopeRef.parse(scope)
        record = store.read(ref).record
        marker = scope_from_payload(ref, record.schema, record.payload).extras.get("v1_import")
        found_owner = record.owner
    else:
        source = store.read_source(scope).manifest
        marker = source.extra.get("v1_import")
        found_owner = source.owner
    return found_owner, marker


def _check_scope(store, data, archive, owner):
    found_owner, marker = _scope_marker(store, data["scope"])
    if found_owner != owner or not isinstance(marker, Mapping) or marker != {
        "archive_id": archive, "legacy_id": data["legacy_scope"]
    }:
        raise ValueError("the original scope of this rules record is unavailable")


def compiled_rules(store, pin, owner, cache):
    """Reuse a verified pack only within this operation's locked read pass."""
    if pin not in cache:
        pack = open_pack(store, SourceRef.parse(pin), owner=owner)
        cache[pin] = compile_pack(store, pack, owner=owner)
    return cache[pin]


def scope_sheets(store, scope, *, owner):
    cache = {}
    with store.read_pass():
        found_owner, marker = _scope_marker(store, scope)
        if found_owner != owner:
            raise ValueError("scope belongs to another owner")
        if not isinstance(marker, Mapping) or not marker.get("archive_id"):
            return {"binding": None, "sheets": []}
        archive = marker["archive_id"]
        binding = binding_ref(archive, scope)
        if store.check_source(binding.source) == "missing_source":
            return {"binding": None, "sheets": []}
        manifest = _manifest(store, binding.source, owner)
        active = None
        if f"{binding.kind}/{binding.entity_id}" in manifest.heads:
            active = resolve_binding(store, archive, scope, owner=owner, cache=cache)
        actors = {}
        if scope.startswith("campaign:"):
            from grimoire.import_v1 import read_receipts
            ledger = marker["legacy_id"].removesuffix("/campaign.md") + "/appearances.json"
            for row in read_receipts(store, archive).mapping.get("actors", ()):
                if row["legacy_id"] == ledger:
                    actors.setdefault(row["v1_ref"], set()).add(row["ref"])
        rows = []
        for base in manifest.head_refs():
            if base.kind != "rules-sheet":
                continue
            ref = base.at(current_revision(store, manifest, base, owner))
            data = _read(store, ref, base, owner)
            if data["scope"] == scope:
                _check_scope(store, data, archive, owner)
                if base != sheet_ref(archive, scope, data["kind"], data["holder"], data["module_scope"]):
                    raise ValueError("rules sheet identity differs")
                holders = actors.get(f"{data['kind']}/{data['holder']}", ())
                rows.append({"ref": str(ref), "kind": data["kind"], "holder": data["holder"],
                             "actor": next(iter(holders)) if len(holders) == 1 else None,
                             "module": data["module_scope"], "path": data["path"]})
        return {"binding": active, "sheets": rows, "can_bind": True}


def resolve_binding(store, archive, scope, *, owner, cache=None):
    cache = {} if cache is None else cache
    with store.read_pass():
        base = binding_ref(archive, scope)
        manifest = _manifest(store, base.source, owner)
        head = current_revision(store, manifest, base, owner)
        if head is None:
            raise ValueError("no imported rules binding for this scope")
        data = _read(store, base.at(head), base, owner)
        _check_scope(store, data, archive, owner)
        if data["scope"] != scope:
            raise ValueError("rules binding belongs to another scope")
        if scope.startswith("campaign:") and data["setting"] == "inherit":
            campaign = ScopeRef.parse(scope)
            record = store.read(campaign).record
            world = scope_from_payload(campaign, record.schema, record.payload).world
            if world and binding_ref(archive, world.source) in manifest.head_refs():
                parent = resolve_binding(store, archive, world.source, owner=owner, cache=cache)
                if parent.get("requested_pack", parent["pack"]) != data["pack"]:
                    return {**data, "pack": None, "requested_pack": data["pack"],
                            "errors": ["The world default and campaign inheritance changed independently. "
                                       "Review the inherited binding to reconcile the campaign and its sheets."]}
        if data["pack"]:
            ref = SourceRef.parse(data["pack"])
            if ref.source != base.source or not ref.pinned:
                raise ValueError("bound pack belongs to another archive")
            errors = compiled_rules(store, str(ref), owner, cache)["errors"]
            if errors:
                return {**data, "requested_pack": str(ref), "pack": None, "errors": errors}
        return dict(data)


def read_sheet(store, ref, *, owner, cache=None):
    cache = {} if cache is None else cache
    with store.read_pass():
        manifest = _manifest(store, ref.source, owner)
        archive = manifest.extra["rules_archive"]
        base = ref.unpinned()
        if not ref.pinned:
            revision = current_revision(store, manifest, base, owner)
            if not revision:
                raise ValueError("The sheet has no current revision.")
            ref = base.at(revision)
        data = _read(store, ref, base, owner)
        _check_scope(store, data, archive, owner)
        if base != sheet_ref(archive, data["scope"], data["kind"], data["holder"], data["module_scope"]):
            raise ValueError("rules sheet has another holder or scope")
        path = data["path"]
        original = member_bytes(store, base, path, "sheet_original", SourceRef.parse(data["original"]), owner)
        current = member_bytes(store, base, path, data["role"], SourceRef.parse(data["current"]), owner)
        try:
            raw = json.loads(current)
        except (UnicodeError, ValueError, RecursionError):
            raw = None
        if data["pack"]:
            pin = SourceRef.parse(data["pack"])
            if not pin.pinned or pin.source != ref.source:
                raise ValueError("referenced pack does not belong to this sheet's archive")
            rules = compiled_rules(store, str(pin), owner, cache)
        else:
            rules = {"sheets": {}, "errors": ["the sheet has no available imported rules pack"]}
        effective = effective_sheet(rules, data["kind"], raw)
        tid = effective["sheet_type"]
        fields = assembled_fields(rules["sheets"], tid) if isinstance(tid, str) else []
        defaults = default_fields(rules["sheets"], tid) if isinstance(tid, str) else {}
        schema = rules["sheets"].get("sheet_types", {}).get(tid, {}) if isinstance(tid, str) else {}
        return {"presentation": sheet_presentation(rules, tid), "creation_rules": schema.get("creation") or {}, "advancement": schema.get("advancement") or {},
                "field_definitions": fields, "defaults": defaults, "ref": str(ref), "path": path, "scope": data["scope"], "kind": data["kind"], "holder": data["holder"],
                "pack": data["pack"], "sheet": effective, "current": raw, "original": original}

def authorize_actor_sheet(store, pin, actor, *, owner, cache=None, allow_invalid=False):
    """A matching name is insufficient. Verify the campaign's source, actual instance and original receipt."""
    from grimoire.import_v1 import read_receipts

    cache = {} if cache is None else cache
    with store.read_pass():
        detail = read_sheet(store, pin.unpinned(), owner=owner, cache=cache)
        if detail["ref"] != str(pin):
            raise ValueError("the sheet changed; review the current revision")
        if not isinstance(actor, InstanceRef) or detail["scope"] != str(ScopeRef(actor.campaign_id)):
            raise ValueError("the sheet holder belongs to a different campaign")
        archive = pin.source.split(":")[1]
        data = _read(store, pin, pin.unpinned(), owner)
        qualified_holder = f"{data['kind']}/{data['holder']}"
        ledger = data["legacy_scope"].removesuffix("/campaign.md") + "/appearances.json"
        rows = read_receipts(store, archive).mapping.get("actors", ())
        mapped = {(row["ref"], row["derives_from"]) for row in rows
                  if row["legacy_id"] == ledger and row["v1_ref"] == qualified_holder}
        record = store.read(actor).envelope
        if record.owner != owner or (str(actor), record.base) not in mapped:
            raise ValueError("this actor is not the reviewed sheet holder")
        instance = instance_from_payload(actor, record.extra.get("schema"), record.payload)
        source = instance.extras.get("v1")
        if not isinstance(source, Mapping) or source.get("ref") != qualified_holder or source.get("legacy_id") != ledger:
            raise ValueError("this actor has a different V1 sheet holder")
        found = store.check_definition(SourceRef.parse(record.base))
        if isinstance(found, str) or found.envelope.owner != owner:
            raise ValueError("the verified holder definition is unavailable")
        bind = resolve_binding(store, archive, data["scope"], owner=owner, cache=cache)
        if not detail["pack"] or bind["pack"] != detail["pack"] or (detail["sheet"]["errors"] and not allow_invalid):
            raise ValueError("no valid sheet and bound pack for this holder")
        return detail


def edit_sheet(store, handle, expected, sheet_type, fields, *, owner, cache=None):
    """Edit the current sheet after checking its scope, original, pack and expected revision."""
    cache = {} if cache is None else cache
    if not expected.pinned or expected.kind != "rules-sheet" or type(fields) is not dict:
        raise ValueError("choose a sheet revision and supply an object of fields")
    with store.read_pass():
        detail = read_sheet(store, expected.unpinned(), owner=owner, cache=cache)
        if detail["ref"] != str(expected):
            raise ValueError("the sheet changed; reopen it before editing")
        if not detail["pack"]:
            raise ValueError("the sheet has no available rules pack")
        base = expected.unpinned()
        data = _read(store, expected, base, owner)
        if data["module_scope"] is None:
            binding = resolve_binding(store, expected.source.split(":")[1], data["scope"], owner=owner, cache=cache)
            if binding["pack"] != detail["pack"]:
                raise ValueError("the campaign rules binding changed; review the sheet first")
        rules = compiled_rules(store, detail["pack"], owner, cache)
        document = dict(detail["current"] or {})
        same_type = document.get("sheet_type") == sheet_type
        if not same_type:
            document.pop("creation", None)
        if not same_type or not isinstance(document.get("gen"), str) or not document["gen"]:
            document["gen"] = uuid.uuid4().hex
        document.update(sheet_type=sheet_type, fields=fields)
        checked = effective_sheet(rules, data["kind"], document)
        if checked["errors"]:
            raise ValueError("; ".join(checked["errors"]))
        if detail["current"] == document:
            return expected
        return _publish_sheet(store, handle, base, data, document, owner)


def _publish_sheet(store, handle, base, data, document, owner, operation=None):
    raw = json.dumps(document, ensure_ascii=False, allow_nan=False, indent=2).encode("utf-8") + b"\n"
    txn = store.transaction()
    for member in _member_records(base, data["path"], "sheet_current", raw, owner, immutable=True):
        stage_immutable(store, txn, member, owner)
    record = _record(base, {**data, "current": str(member.address), "role": "sheet_current"}, owner)
    stage_immutable(store, txn, record, owner)
    publish_head(store, txn, record.address, owner)
    if operation is not None:
        op_base, requested, review = operation
        stage_receipt(store, txn, op_base, {"input": requested, "review": review, "result": str(record.address)}, owner)
    txn.commit(handle)
    return record.address

def change_sheet(store, handle, pin, actor, request_id, operation, value, *, owner, commit=False, review=None, cache=None):
    """Commit one previewed creation or advancement with the resulting sheet and its request receipt atomically."""
    cache = {} if cache is None else cache
    validate_segment(request_id, "sheet action id")
    if not pin.pinned or pin.kind != "rules-sheet" or operation not in ("creation", "advance"):
        raise ValueError("choose a current sheet and supported action")
    with store.read_pass():
        base = pin.unpinned()
        op = SourceRef(base.source, "sheet-action", "a-" + _hash_json([str(base), request_id])[:24])
        requested = _hash_json([str(pin), str(actor), operation, value])
        manifest = _manifest(store, base.source, owner)
        previous = read_receipt(store, manifest, op, owner)
        if previous is not None:
            if previous["input"] != requested or (commit and previous["review"] != review):
                raise ValueError("this request id has already been used for another sheet action")
            recorded = SourceRef.parse(previous["result"])
            if recorded.unpinned() != base:
                raise ValueError("this action names another sheet")
            detail = read_sheet(store, recorded, owner=owner, cache=cache)
            return {"ref": str(recorded), "sheet": detail["sheet"], "review": previous["review"], "recorded": True}
        detail = authorize_actor_sheet(store, pin, actor, owner=owner, cache=cache)
        rules = compiled_rules(store, detail["pack"], owner, cache)
        before = detail["sheet"]
        document = dict(detail["current"])
        tid = before["sheet_type"]
        if operation == "creation":
            if not rules["sheets"]["sheet_types"][tid].get("creation"):
                raise ValueError("this sheet type has no creation rules")
            fields = economy.creation(rules["sheets"], tid, value)
            document["creation"] = True
            cost = None
        else:
            if not isinstance(value, str):
                raise ValueError("choose a field to raise")
            change = economy.advancement(rules["sheets"], tid, before["fields"], value)
            fields, cost = change["fields"], change["cost"]
        document["fields"] = fields
        if operation == "creation" and not document.get("gen"):
            document["gen"] = _hash_json([str(base), request_id, requested])[:32]
        after = effective_sheet(rules, detail["kind"], document)
        if after["errors"]:
            raise ValueError("; ".join(after["errors"]))
        digest = _hash_json([str(op), requested, detail["pack"], document, cost])
        if not commit:
            return {"before": before, "after": after, "cost": cost, "review": digest, "recorded": False}
        if review != digest:
            raise ValueError("review the current sheet change before applying it")
        data = _read(store, pin, base, owner)
        saved = _publish_sheet(store, handle, base, data, document, owner, (op, requested, review))
        return {"ref": str(saved), "sheet": after, "review": review, "recorded": True}
