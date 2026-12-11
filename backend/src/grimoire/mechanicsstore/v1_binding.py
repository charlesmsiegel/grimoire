"""Preview and apply one owner-selected module, including the campaigns inheriting a world default."""
from dataclasses import replace

from grimoire.chats.codec import scope_from_payload
from grimoire.core.identity import ScopeRef, SourceRef

from .v1_pack import _hash_json, _read, _record, current_revision, open_pack, publish_head, stage_immutable
from .v1_sheets import _check_scope, _manifest, _scope_marker, binding_ref, compiled_rules, resolve_binding, sheet_ref


def _parent_world(store, campaign):
    ref = ScopeRef.parse(campaign)
    record = store.read(ref).record
    parent = scope_from_payload(ref, record.schema, record.payload).world
    return parent.source if parent else None


def _selection(store, owner, archive, scope, setting, pin, cache):
    if setting == "none" and pin is None:
        return "none", None
    if setting == "inherit" and pin is None and scope.startswith("campaign:"):
        parent = _parent_world(store, scope)
        if parent is None:
            return "", None
        parent_ref = binding_ref(archive, parent)
        manifest = _manifest(store, parent_ref.source, owner)
        if parent_ref not in manifest.head_refs():
            return "", None
        return "", resolve_binding(store, archive, parent, owner=owner, cache=cache)["pack"]
    if setting != "explicit" or not isinstance(pin, str):
        raise ValueError("Select a specific revision, disable mechanics, or inherit the campaign's world default.")
    ref = SourceRef.parse(pin)
    if not ref.pinned or ref.source != binding_ref(archive, scope).source:
        raise ValueError("Choose a pinned rules pack from this import.")
    pack = open_pack(store, ref, owner=owner)
    errors = compiled_rules(store, pin, owner, cache)["errors"]
    if errors:
        raise ValueError("The selected pack is invalid: " + "; ".join(errors))
    return pack.id, pin


def change_binding(store, handle, scope, setting, pin, *, owner, commit=False, review=None):
    with store.read_pass():
        found_owner, marker = _scope_marker(store, scope)
        if found_owner != owner or not marker or not marker.get("archive_id"):
            raise ValueError("Open a scope belonging to this import.")
        archive = marker["archive_id"]
        base = binding_ref(archive, scope)
        manifest = _manifest(store, base.source, owner)
        source = store.read_source(base.source)
        requested, effective = _selection(store, owner, archive, scope, setting, pin, {})
        desired = {scope: (base, {"scope": scope, "legacy_scope": marker["legacy_id"], "setting": setting,
                                  "requested": requested, "pack": effective})}
        existing = {ref: current_revision(store, manifest, ref, owner) for ref in manifest.head_refs()
                    if ref.kind in ("rules-sheet", "rules-binding")}
        if scope.startswith("world:"):
            for ref, head in existing.items():
                if ref.kind != "rules-binding":
                    continue
                data = _read(store, ref.at(head), ref, owner)
                child = data["scope"]
                if not child.startswith("campaign:") or data["setting"] != "inherit":
                    continue
                if _parent_world(store, child) == scope:
                    _check_scope(store, data, archive, owner)
                    if binding_ref(archive, child) != ref:
                        raise ValueError("The campaign binding belongs to a different scope.")
                    desired[child] = ref, {**data, "pack": effective}
        changes = []
        for ref, data in desired.values():
            data.pop("pending_module", None)
            _check_scope(store, data, archive, owner)
            if ref in existing:
                current = _read(store, ref.at(existing[ref]), ref, owner)
                if current["scope"] != data["scope"] or current["legacy_scope"] != data["legacy_scope"]:
                    raise ValueError("The current binding belongs to a different scope.")
            changes.append(_record(ref, data, owner))
        sheets = []
        for ref, head in existing.items():
            if ref.kind != "rules-sheet":
                continue
            data = _read(store, ref.at(head), ref, owner)
            if data["scope"] not in desired:
                continue
            # The world's directory holds a separate sheet per module. Inactive modules keep their own pin.
            if data["module_scope"] is not None and (not effective or data["module_scope"] != requested):
                continue
            if ref != sheet_ref(archive, data["scope"], data["kind"], data["holder"], data["module_scope"]):
                raise ValueError("The current sheet belongs to a different holder.")
            _check_scope(store, data, archive, owner)
            if data["pack"] != effective:
                body = dict(data)
                body.pop("pending_module", None)
                changes.append(_record(ref, {**body, "pack": effective}, owner))
                sheets.append(data["path"])
        token = _hash_json([(str(r.address), existing.get(r.address.unpinned())) for r in changes])
        proposal = {"scope": scope, "scopes": sorted(desired), "sheets": sorted(sheets), "setting": setting,
                    "pack": effective, "review": token}
        if commit:
            if review != token:
                raise ValueError("The binding or one of its sheets changed. Review the selection again.")
            heads = dict(manifest.heads)
            txn = store.transaction()
            updated = False
            for record in changes:
                ref = record.address.unpinned()
                if existing.get(ref) == record.address.revision:
                    continue
                updated = True
                stage_immutable(store, txn, record, owner)
                if ref in existing:
                    publish_head(store, txn, record.address, owner)
                else:
                    heads[f"{ref.kind}/{ref.entity_id}"] = record.address.revision
            if heads != manifest.heads:
                txn.put(replace(manifest, heads=heads), source.etag)
            if updated:
                txn.commit(handle)
        return proposal
