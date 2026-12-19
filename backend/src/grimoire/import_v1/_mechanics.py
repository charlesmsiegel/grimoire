"""Plan immutable rules members and admit a current pack head only after its complete tree is usable."""
from __future__ import annotations

from dataclasses import replace

from grimoire.core.identity import ScopeRef, SourceRef
from grimoire.mechanicsstore.v1_pack import _digest, _head_ref, _member_records, _record, make_records, pack_ref
from grimoire.mechanicsstore.v1_sheets import binding_ref, sheet_ref
from grimoire.store import SourceManifest, StoredDefinition
from grimoire.store.jsonfmt import etag
from grimoire.store.layout import address_parts, manifest_parts


def plan_packs(plan, manifest, read):
    from .source_editions import declined, declined_paths, native_safe
    if not (plan.selection.packs or manifest.get("mechanics_sheets") or
            any(c.get("meta", {}).get("module") for c in manifest["campaigns"]) or
            any(w.get("module") for w in manifest["worlds"])):
        return
    archive = plan.archive_id
    skipped = declined_paths(plan.selection, archive) if manifest.get("preserve_sources") else set()
    source = f"import:{archive}:mechanics"
    path = "/".join(manifest_parts(source))
    legacy = f"v1:{archive}:modules"
    expected = None
    base = SourceManifest(source, plan.owner, "Imported rules packs", extra={"rules_archive": archive})
    current = plan.store.check_source(source)
    if current == "missing_source":
        if path in plan.receipts.written or source in plan.store.source_facts().prints:
            plan._unresolve(legacy, "rules_source_removed_or_occupied")
            return
    elif (isinstance(current, str) or current.manifest.owner != plan.owner
            or current.manifest.extra.get("rules_archive") != archive or path not in plan.receipts.written):
        plan._unresolve(legacy, "rules_source_unavailable")
        return
    else:
        expected = current.etag
        base = current.manifest
    heads = dict(base.heads)
    originals = dict(base.extra.get("original_packs", {}))
    prior = {row["legacy_id"]: row for row in plan.receipts.mapping.get("rules_packs", ())}
    for pack in manifest.get("mechanics_packs", ()):
        if pack["id"] not in plan.selection.packs:
            continue
        source_kind = pack.get("origin", "user")
        origin = f"v1:{archive}:{pack['path']}/module.md"
        key = pack_ref(archive, pack["id"], source_kind)
        head_key = f"{key.kind}/{key.entity_id}"
        claimed = prior.get(origin)
        if manifest.get("preserve_sources"):
            inputs = [*pack.get("climates", ()), *(pack["members"] if source_kind == "user" else ())]
            if (any(declined(row["path"], skipped) for row in inputs)
                    or any(not native_safe(row["path"], read(row["path"])) for row in inputs)):
                plan._unresolve(origin, "native_original_withheld")
                continue
        candidates = _prepare(plan, origin, make_records(key, pack, read, plan.owner))
        if not candidates:
            continue
        root = candidates[-1].envelope.address
        if claimed and claimed["ref"] != str(root):
            plan._unresolve(origin, "v1_changed", pack["path"])
        elif claimed and not heads.get(head_key):
            plan._unresolve(origin, "rules_pack_removed", str(key))
        elif not claimed and head_key in heads:
            plan._unresolve(origin, "rules_pack_exists", str(key))
        else:
            for target in candidates:
                plan._put(target)
            heads.setdefault(head_key, root.revision)
            originals.setdefault(head_key, root.revision)
            climates = [{"path": row["path"], "sha256": row["sha256"]} for row in pack.get("climates", ())]
            plan.pack_mapping.append({"legacy_id": origin, "ref": str(root), "origin": source_kind,
                                      "files": len(pack["members"]), **({"climates": climates} if climates else {})})
            continue
        _discard(plan, candidates)
    _plan_scope_records(plan, manifest, read, heads)
    if not (plan.pack_mapping or plan.sheet_mapping or plan.binding_mapping):
        return
    updated = replace(base, heads=heads, extra={**base.extra, "original_packs": originals})
    data = plan._rendered(path, "source", legacy, updated)
    if data is None:
        raise ValueError("rules archive exceeds the native manifest limit")
    target = plan._decide(path, "source", legacy, data, updated)
    if updated != base or expected is None:
        target.outcome = "write"
        plan.source_expected[path] = expected
        plan.digests[path] = etag(data)
        plan._put(target)

def _discard(plan, targets):
    for target in targets:
        if target.outcome == "write":
            plan.targets.pop(target.path, None)
            plan.digests.pop(target.path, None)


def _prepare(plan, origin, records):
    candidates = []
    for record in records:
        path = "/".join(address_parts(record.address))
        rendered = plan._rendered(path, "rules_member", origin, record)
        if rendered is None:
            break
        digest = etag(rendered)
        chunk = record.address.kind == "rules-chunk"
        header = replace(record, payload=None) if chunk else record
        target = plan._decide(path, "rules_member", origin, rendered, header, digest)
        if (target.outcome not in ("write", "present") or
                target.outcome == "present" and (path not in plan.receipts.written or target.etag != digest)):
            plan._unresolve(origin, "rules_member_unavailable", path)
            break
        if chunk and target.outcome == "write":
            target.captured = plan._capture_file(record)
        candidates.append(target)
    else:
        return candidates
    _discard(plan, candidates)
    return []


def _returns_to_pending_pack(plan, head, claimed, record, module):
    """The only automatic binding change fills the exact dependency missing on the last review."""
    if not claimed or not module or not record.payload.get("pack"):
        return False
    base = record.address.unpinned()
    if plan.store.check_source(_head_ref(base).source) != "missing_source":
        return False
    if not head or str(base.at(head)) != claimed:
        return False
    previous = plan.store.check_definition(base.at(head))
    if not isinstance(previous, StoredDefinition) or previous.envelope.owner != plan.owner:
        return False
    path = "/".join(address_parts(previous.envelope.address))
    if plan.receipts.written.get(path) != previous.etag:
        return False
    pending = {**record.payload, "pack": None}
    # New receipts retain the effective V1 choice even on an inherited campaign or an unscoped sheet.
    if previous.envelope.payload.get("pending_module") == module:
        pending["pending_module"] = module
    elif module not in (pending.get("requested"), pending.get("module_scope")):
        return False
    return previous.envelope == _record(base, pending, plan.owner)


def _admit_scope_record(plan, heads, prior, origin, records, module):
    candidates = _prepare(plan, origin, records)
    if not candidates:
        return None
    ref = candidates[-1].envelope.address
    key = f"{ref.kind}/{ref.entity_id}"
    claimed = prior.get((origin, ref.kind))
    fill_pending = _returns_to_pending_pack(plan, heads.get(key), claimed, candidates[-1].envelope, module) if claimed != str(ref) else False
    if (claimed and (key not in heads or claimed != str(ref)) and not fill_pending) or (not claimed and key in heads):
        _discard(plan, candidates)
        plan._unresolve(origin, "rules_record_changed_or_removed", str(ref))
        return None
    for target in candidates:
        plan._put(target)
    if fill_pending or key not in heads:
        heads[key] = ref.revision
    return ref


def _plan_scope_records(plan, manifest, read, heads):
    archive = plan.archive_id
    worlds = {w["id"]: w for w in manifest["worlds"]}
    all_sheets = manifest.get("mechanics_sheets", ())
    sheet_scopes = {(s["scope"], s["scope_id"]) for s in all_sheets}
    # Existing bindings keep their reviewed revision even when the owner edits a pack on another device.
    originals = {SourceRef.parse(row["ref"]).unpinned(): row["ref"] for row in plan.pack_mapping}

    origins = {row["id"]: row.get("origin", "user") for row in manifest.get("mechanics_packs", ())}

    def pin(module):
        return originals.get(pack_ref(archive, module, origins.get(module, "user")))


    prior = {(r["legacy_id"], kind): r["ref"] for family, kind in
             (("rules_bindings", "rules-binding"), ("rules_sheets", "rules-sheet"))
             for r in plan.receipts.mapping.get(family, ())}
    bindings = {}
    campaign_origins = {c.campaign_id: c.legacy_id for c in plan.desired.campaigns}
    for family, selected, rows in (("world", plan.selection.worlds, worlds.values()),
                                   ("campaign", plan.selection.campaigns, manifest["campaigns"])):
        for row in rows:
            ident = row["id"]
            if ident not in selected:
                continue
            if family == "campaign":
                parent = campaign_origins.get(selected[ident])
                if parent is None:
                    continue
                scope = str(ScopeRef(selected[ident]))
                usable = plan._usable("/".join(address_parts(ScopeRef(selected[ident]))))
                raw = row["meta"].get("module", "").strip()
                mid = raw or worlds.get(row.get("world"), {}).get("module", "")
                setting = "none" if raw == "none" else "explicit" if raw else "inherit"
                path = row["path"] + "/campaign.md"
            else:
                scope = selected[ident]
                usable = plan._source_usable(scope)
                mid = raw = row.get("module", "").strip()
                setting = "explicit" if mid else "none"
                path = row["path"]
                if scope not in plan.desired.sources:
                    continue
                parent = plan.desired.sources[scope]["legacy_id"]
            if not usable or not mid and (family, ident) not in sheet_scopes:
                continue
            active = pin(mid) if mid and mid != "none" else None
            data = {"scope": scope, "legacy_scope": parent, "setting": setting, "requested": raw, "pack": active}
            origin = f"v1:{archive}:{path}"
            if mid and mid != "none" and not active:
                data["pending_module"] = mid
                plan._unresolve(origin, "rules_pack_unavailable", mid)
            record = _record(binding_ref(archive, scope), data, plan.owner)
            ref = _admit_scope_record(plan, heads, prior, origin, [record], mid)
            if ref:
                bindings[family, ident] = scope, parent, active, mid
                plan.binding_mapping.append({"legacy_id": origin, "ref": str(ref), "scope": scope, "setting": setting})
    for row in all_sheets:
        coordinates = (row["scope"], row["scope_id"])
        if coordinates not in bindings:
            continue
        scope, parent, pack, effective_module = bindings[coordinates]
        module = row["module"]
        if module is not None:
            pack = pin(module)
            effective_module = module
        path = row["path"]
        origin = f"v1:{archive}:{path}"
        if origin in plan.selection.skip:
            continue
        if manifest.get("preserve_sources"):
            from .source_editions import declined, declined_paths
            if declined(path, declined_paths(plan.selection, archive)):
                continue
        raw = read(path)
        if manifest.get("preserve_sources"):
            from .source_editions import native_safe
            if not native_safe(path, raw):
                plan._unresolve(origin, "native_original_withheld")
                continue
        if len(raw) != row["size"] or _digest(raw) != row["sha256"]:
            raise ValueError("sheet differs from its reviewed bytes")
        base = sheet_ref(archive, scope, row["kind"], row["holder"], module)
        records = list(_member_records(base, path, "sheet_original", raw, plan.owner))
        original = str(records[-1].address)
        data = {"scope": scope, "legacy_scope": parent, "kind": row["kind"], "holder": row["holder"],
                "module_scope": module, "path": path, "pack": pack,
                "original": original, "current": original, "role": "sheet_original"}
        if effective_module and effective_module != "none" and not pack:
            data["pending_module"] = effective_module
        records.append(_record(base, data, plan.owner))
        ref = _admit_scope_record(plan, heads, prior, origin, records, effective_module)
        if ref:
            plan.sheet_mapping.append({"legacy_id": origin, "ref": str(ref), "path": path, "scope": scope})
