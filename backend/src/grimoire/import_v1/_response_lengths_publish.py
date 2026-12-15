"""Publish typed response preferences with the archive's reviewed import receipt."""

from __future__ import annotations

from grimoire.core.identity import ChatRef, ScopeRef
from grimoire.response_lengths.library import _head as approved_head, _read_record
from grimoire.response_lengths.records import library_scope, original_file, revision
from grimoire.response_lengths.values import BUILTIN_PRESETS
from grimoire.store import StoreError
from grimoire.store.jsonfmt import etag

from ._history_publish import _historical
from ._plan import PRESENT, WRITE, _path_of


def _stage(plan, records, legacy: str, kind: str) -> bool:
    targets = []
    for record in records:
        path = _path_of(record.address)
        data = plan._rendered(path, kind, legacy, record)
        if data is None:
            break
        target = plan._decide(path, kind, legacy, data, record, etag(data))
        targets.append(target)
        if target.outcome not in (PRESENT, WRITE) or target.v1_changed or target.etag != etag(data):
            break
    else:
        for target in targets:
            plan._put(target)
        return True
    for target in targets:
        if target.outcome == WRITE:
            plan.targets.pop(target.path, None)
            plan.digests.pop(target.path, None)
    plan._unresolve(legacy, f"{kind}_unavailable")
    return False


def _preset(plan, path: str, preset: dict) -> dict:
    legacy = f"v1:{plan.archive_id}:{path}"
    data = {name: value for name, value in preset.items() if name != "raw"}
    source = data["source"]
    raw = preset["raw"]
    original_kept = False
    if raw is not None:
        original = original_file(plan.archive_id, source)
        original_kept = _stage(plan, original.records(raw, plan.owner), legacy, "response_preset_original")
    record = revision(plan.archive_id, f"preset:{path}", plan.owner, data)
    approved = _stage(plan, (record,), legacy, "response_preset")
    if data["status"] != "readable":
        plan._unresolve(legacy, "response_preset_" + data["status"])
    reference = str(record.address) if approved else None
    uses = [
        _use("edit_response_preset", legacy, record.payload["scope"],
             reference if data["status"] != "unrepresentable_path" else None),
        _use("use_response_preset", legacy, record.payload["scope"], reference,
             None if data["status"] == "readable" else "response_preset_" + data["status"]),
        _use("read_response_preset_original", legacy, record.payload["scope"], reference if original_kept else None,
             None if original_kept else "response_preset_original_unavailable"),
    ]
    for field in ("blocks", "speakers", "blocks_per_speaker"):
        if field in data.get("explicit", {}) or data.get("named_length"):
            uses.append(_use("retain_response_length_field", legacy, record.payload["scope"], reference, field=field))
    if data.get("style_id"):
        uses.append(_use("use_response_style", legacy, record.payload["scope"], None, "response_style_pending"))
    _coverage(plan, path, source["sha256"], uses)
    return {"path": path, "status": data["status"] if approved else "pending",
            **({"ref": str(record.address)} if approved else {})}


def _head(plan, scope: str, legacy: str, payload: dict, *, available=True) -> str | None:
    record = revision(plan.archive_id, scope, plan.owner, {"legacy_id": legacy, **payload})
    approved = available and _stage(plan, (record,), legacy, "response_lengths")
    ref = str(record.address) if approved else None
    head = {"scope": scope, "legacy_id": legacy, "ref": ref, "status": "approved" if approved else "pending"}
    if not approved:
        prior = next((row for row in plan.receipts.mapping.get("response_length_heads", ())
                      if row["scope"] == scope and row["legacy_id"] == legacy), None)
        if prior:
            saved = prior.get("ref") or prior.get("previous_ref")
            if saved is not None:
                head["previous_ref"] = saved
    plan.response_length_heads.append(head)
    return ref


def _use(operation, legacy, scope, ref, reason=None, **detail):
    if ref is None or reason is not None:
        return {"operation": operation, "status": "pending", "reason": reason or "response_length_approval_unavailable",
                **detail}
    return {"operation": operation, "status": "planned", "legacy_id": legacy, "record_scope": scope,
            "ref": ref, **detail}


def _coverage(plan, path, checksum, uses):
    if path and checksum:
        row = plan.response_length_coverage.setdefault(path, {"sha256": checksum, "uses": []})
        row["uses"].extend(uses)


def _has_preferences(header):
    return bool(header["values"] or header["invalid"] or header["status"] == "unreadable")


def _typed_header(header):
    # A change to unrelated Markdown must preserve the identity of an empty opinion.
    if header["status"] == "readable" and not _has_preferences(header):
        return {**header, "status": "absent", "path": None, "sha256": None}
    return header


def _report_header(plan, path: str, header: dict, scope: str, ref: str | None) -> None:
    path = header["path"] or path
    if not _has_preferences(header) and header["status"] != "excluded":
        prior = plan.receipts.report.get("file_coverage", {}).get(path, {})
        had_opinion = any(use["operation"] == "read_response_lengths" for use in prior.get("uses", ()))
        if header["status"] == "readable" and had_opinion:
            _coverage(plan, header["path"], header["sha256"], [
                {"operation": "read_response_lengths", "status": "excluded", "reason": "response_length_no_opinion"},
            ])
        return
    legacy = f"v1:{plan.archive_id}:{path}"
    if header["status"] == "unreadable":
        plan._unresolve(legacy, "response_lengths_unreadable")
    if header["status"] == "excluded":
        _coverage(plan, header["path"], header["sha256"], [
            {"operation": "read_response_lengths", "status": "excluded", "reason": "response_lengths_excluded"},
        ])
        return
    reason = "response_lengths_unreadable" if header["status"] == "unreadable" else None
    uses = [_use("read_response_lengths", legacy, scope, ref, reason)]
    for field in header["invalid"]:
        plan._unresolve(legacy, "response_length_invalid_field", field)
        uses.append(_use("read_response_length_field", legacy, scope, None, "response_length_invalid_field", field=field))
    for field in header["values"]:
        if field in ("length_blocks", "length_speakers", "length_blocks_per_speaker"):
            uses.append(_use("retain_response_length_field", legacy, scope, ref, field=field))
    _coverage(plan, header["path"], header["sha256"], uses)


def _prior_scene(plan, scene):
    """Locate an earlier admission independently of the newly reviewed transcript bytes."""
    by_file = plan.scene_claims.by_file.get(scene.legacy_id, ())
    addresses = {row["chat"] for row in by_file}
    if len(addresses) != 1:
        return scene.ref, None
    ref = ChatRef.parse(addresses.pop())
    source = scene.history.source
    proof = plan.receipts.report.get("scene_identities", {}).get(str(ref), {})
    if (not source.scene_id or scene.history.status == "scene_identity_duplicate" or not proof.get("unique") or
            proof.get("identity") != source.scene_id or proof.get("campaign") != source.campaign or
            proof.get("legacy_id") != scene.legacy_id):
        return ref, None
    try:
        found = plan.store.read(ref)
        history = _historical(found.record)
    except (KeyError, OSError, StoreError, TypeError, ValueError):
        return ref, None
    if history is None or found.record.owner != plan.owner:
        return ref, None
    origin = history.source
    if (origin.archive_id != plan.archive_id or origin.campaign != source.campaign or origin.path != source.path or
            origin.scene_id != source.scene_id or origin.sha256 != proof.get("sha256") or
            not any(row.get("original") == str(origin.original_ref(ref)) and row.get("sha256") == origin.sha256
                    for row in by_file)):
        return ref, None
    path = _path_of(ref)
    if path not in plan.targets:
        plan._decide(path, "chat", scene.legacy_id, None)
    target = plan.targets[path]
    return (ref, origin) if target.etag == found.etag else (ref, None)


def _scenes(plan, candidates, headers, previous):
    for scene in candidates:
        source = scene.history.source
        if not _has_preferences(headers[source.path]) and str(scene.ref) not in previous:
            continue
        mapping = plan.scene_mapping.get(scene.ref, {})
        if mapping.get("original") == str(source.original_ref(scene.ref)) and "transcript_unavailable" not in mapping:
            yield scene, scene.ref, source
            continue
        ref, origin = _prior_scene(plan, scene)
        if origin is None:
            plan._unresolve(scene.legacy_id, "response_length_scene_basis_unavailable")
        if origin is not None or str(ref) in previous:
            yield scene, ref, origin


def _previous_library(plan, prior, scope, legacy):
    archive = plan.archive_id
    row = prior.get(scope)
    try:
        if row is not None and row["legacy_id"] == legacy and row["status"] == "pending":
            ref = row.get("previous_ref")
        else:
            ref = approved_head(prior, scope, legacy)
        if ref is None:
            return {}
        previous = _read_record(plan.store, archive, scope, ref, plan.owner, {})
        if scope != library_scope(archive):
            previous = _read_record(plan.store, archive, library_scope(archive), previous["library"], plan.owner, {})
        return previous
    except (KeyError, OSError, StoreError, TypeError, ValueError):
        plan._unresolve(legacy, "previous_response_catalog_unavailable")
        return None


def _retain(current, previous):
    present = {row["path"] for row in current["presets"]}
    once_approved = [*current.get("retained_presets", ()), *previous.get("retained_presets", ()),
                     *previous.get("presets", ())]
    retained = {row["path"]: row for row in once_approved if row.get("ref") and row["path"] not in present}
    if not retained:
        return current
    prior_selected = {selector: row for selector, row in previous.get("choices", {}).items() if row.get("ref")}
    choices = {**current.get("retained_choices", {}), **previous.get("retained_choices", {}), **prior_selected}
    archived_choices = {selector: row for selector, row in choices.items()
                        if row.get("ref") and row.get("path") in retained}
    return {**current, "retained_presets": [retained[path] for path in sorted(retained)],
            "retained_choices": archived_choices}


def _selectors(headers, paths):
    return {headers[path]["values"]["response_preset"] for path in paths if "response_preset" in headers[path]["values"]}


def publish(plan, inputs: dict, candidates: dict) -> None:
    prefix = f"v1:{plan.archive_id}:"
    excluded = {value.removeprefix(prefix) for value in plan.selection.skip if value.startswith(prefix)}
    headers = {path: ({**header, "status": "excluded", "values": {}, "invalid": []}
                      if path in excluded or header["path"] in excluded else header)
               for path, header in inputs["headers"].items()}
    if not headers:
        return
    prior = {row["scope"]: row for row in plan.receipts.mapping.get("response_length_heads", ())}
    admitted = []
    selected = {"config.md"}
    for campaign in plan.desired.campaigns:
        scope = ScopeRef(campaign.campaign_id)
        if plan._usable(_path_of(scope)):
            planned = list(_scenes(plan, candidates[campaign.campaign_id], headers, prior))
            path = f"campaigns/{campaign.v1_id}/campaign.md"
            scope_paths = {"config.md", path, *(scene.history.source.path for scene, _, origin in planned if origin is not None)}
            selected.update(scope_paths)
            admitted.append((campaign, scope, path, planned, _selectors(headers, scope_paths)))
    if not admitted and not inputs["whole"]:
        return
    budget = inputs["budget"]
    if headers["config.md"]["status"] == "excluded":
        budget = {**budget, "enabled": True, "layout_on": False}
    if budget["layout_path"] in excluded:
        budget = {**budget, "enabled": None if budget["layout_on"] else True, "layout_status": "excluded"}
    if budget["layout_on"] and budget["layout_status"] in ("malformed", "pending", "wrong_kind"):
        plan._unresolve(f"v1:{plan.archive_id}:{budget['layout_path'] or 'prompt_layout.json'}",
                        "response_budget_layout_" + budget["layout_status"])
    selectors = _selectors(headers, selected)
    paths = set(inputs["catalog_paths"])
    paths.update(inputs["lookups"][selector][1] for selector in selectors if inputs["lookups"][selector][0] == "present")
    directories = {path for status, path in (inputs["lookups"][selector] for selector in selectors) if status == "wrong_kind"}
    directories.update(paths & inputs["wrong_kind"])
    for path in sorted(directories - excluded):
        plan._unresolve(prefix + path, "response_preset_wrong_kind")
    paths -= directories
    catalog = {path: _preset(plan, path, inputs["presets"][path]) for path in sorted(paths - excluded)}
    for path in sorted(paths & excluded):
        source = inputs["presets"][path]["source"]
        _coverage(plan, path, source["sha256"], [
            {"operation": operation, "status": "excluded", "reason": "response_preset_excluded"}
            for operation in ("use_response_preset", "edit_response_preset", "read_response_preset_original")
        ])
    choices = {}
    for selector in sorted(selectors):
        status, path = inputs["lookups"][selector]
        if status == "root_wrong_kind":
            plan._unresolve(prefix + path, "response_preset_root_wrong_kind")
        if status in ("present", "wrong_kind", "root_wrong_kind") and path in excluded:
            choices[selector] = {"path": path, "status": "pending"}
            plan._unresolve(prefix + path, "response_preset_excluded")
        elif selector in inputs["builtins"]:
            choices[selector] = {"status": "built_in", "id": inputs["builtins"][selector]}
        elif status == "present" and path in catalog:
            choices[selector] = catalog[path]
        else:
            if status == "root_wrong_kind":
                status = "absent"
            if status == "absent" and selector.lower() in BUILTIN_PRESETS:
                status = "pending"
                for header_path in selected:
                    header = headers[header_path]
                    if header["values"].get("response_preset") == selector:
                        plan._unresolve(f"v1:{plan.archive_id}:{header['path'] or header_path}",
                                        "response_builtin_spelling_unverified", "response_preset")
            choices[selector] = {"path": path, "status": status}
            if status == "pending":
                plan._unresolve(f"v1:{plan.archive_id}:{path or 'response_presets'}", "response_preset_lookup_pending")
    library = library_scope(plan.archive_id)
    legacy = f"v1:{plan.archive_id}:config.md"
    def snapshot(selectors, catalog_paths):
        local = {selector: choices[selector] for selector in sorted(selectors)}
        required = {choice.get("path") for choice in local.values()}
        return {"legacy_id": legacy, "header": _typed_header(headers["config.md"]), "budget": budget,
                "presets": [row for path, row in catalog.items() if path in required or path in catalog_paths],
                "choices": local}

    refs = {}

    def reviewed_library(body):
        edition = revision(plan.archive_id, library, plan.owner, body)
        if edition.address not in refs:
            refs[edition.address] = str(edition.address) if _stage(plan, (edition,), legacy, "response_lengths") else None
        return refs[edition.address]

    whole = snapshot(selectors, catalog) if inputs["whole"] else None
    if whole is not None:
        earlier = _previous_library(plan, prior, library, legacy)
        base = _retain(whole, earlier) if earlier is not None else whole
        library_ref = _head(plan, library, legacy, base, available=earlier is not None)
        refs[revision(plan.archive_id, library, plan.owner, base).address] = library_ref
    else:
        library_ref = reviewed_library(snapshot(_selectors(headers, ("config.md",)), ()))
    _report_header(plan, "config.md", headers["config.md"], library, library_ref)
    layout_path = budget["layout_path"]
    if layout_path and budget["layout_sha256"]:
        layout_legacy = f"v1:{plan.archive_id}:{layout_path}"
        uses = [
            _use("read_response_budget_visibility", layout_legacy, library, library_ref,
                 "response_budget_layout_pending" if budget["enabled"] is None else None),
            _use("apply_other_layout_sections", layout_legacy, library, None, "other_layout_sections_pending"),
        ]
        if budget["layout_status"] == "excluded":
            uses = [{"operation": use["operation"], "status": "excluded", "reason": "response_layout_excluded"}
                    for use in uses]
        _coverage(plan, layout_path, budget["layout_sha256"], uses)
    for campaign, scope, path, scenes, scoped_selectors in admitted:
        earlier = _previous_library(plan, prior, str(scope), campaign.legacy_id)
        current = whole if whole is not None else snapshot(scoped_selectors, ())
        scoped_ref = reviewed_library(_retain(current, earlier)) if library_ref is not None and earlier is not None else None
        campaign_ref = _head(plan, str(scope), campaign.legacy_id,
                             {"header": _typed_header(headers[path]), "library": scoped_ref}, available=scoped_ref is not None)
        _report_header(plan, path, headers[path], str(scope), campaign_ref)
        for scene, ref, origin in scenes:
            source = scene.history.source
            scene_ref = _head(plan, str(ref), scene.legacy_id,
                              {"header": _typed_header(headers[source.path]), "campaign": str(scope), "identity": source.scene_id,
                               "origin_path": origin.path if origin else None,
                               "origin_sha256": origin.sha256 if origin else None},
                              available=campaign_ref is not None and origin is not None)
            _report_header(plan, source.path, headers[source.path], str(ref), scene_ref)
