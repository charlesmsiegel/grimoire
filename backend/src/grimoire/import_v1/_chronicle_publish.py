"""Publish the native director chronicle only after reviewed provenance has settled."""
from grimoire.core.identity import LegacyId, ScopeRef, SourceRef
from grimoire.store import InvalidEnvelope, SourceManifest, StoreError
from grimoire.store.jsonfmt import DocumentTooLarge, etag
from grimoire.store.layout import address_parts, manifest_parts

from ._instruction_sources import CHRONICLE_FILES, partial_campaign
from .chronicle_records import (
    ADMISSION,
    ADMISSION_RECEIPT,
    RECAP,
    admission_receipt,
    campaign_index,
    custody,
    manifest,
    read_recaps,
    read_timeline,
    recap_address,
    revision,
    timeline_records,
)
from .chronicle_view import held, read_admission


def publish_chronicle(plan, mapper, campaign):
    with plan.store.read_pass():
        _publish_chronicle(plan, mapper, campaign)


def _publish_chronicle(plan, mapper, campaign):
    scope = ScopeRef(campaign.campaign_id)
    selected = {item["ref"]: item for item in plan.instruction_mapping if item["scope"] == str(scope)
                and item["family"] in CHRONICLE_FILES}
    files = {source.family: (source, raw) for source, raw, _ in plan.desired.instruction_files
             if str(source.pin) in selected}
    coordinate = campaign_index(plan.archive_id, scope)
    admission_path = "/".join(manifest_parts(coordinate.source))
    if not selected and plan.store.read_exact(admission_path) is None:
        return
    legacy = str(LegacyId(plan.archive_id, f"campaigns/{campaign.v1_id}/campaign.md"))
    if held(plan.store, admission_path):
        plan._unresolve(legacy, "chronicle_conflict", admission_path)
        return
    try:
        previous = read_admission(plan.store, plan.owner, plan.archive_id, scope, campaign.v1_id)
    except (KeyError, TypeError, ValueError, StoreError):
        plan._unresolve(legacy, "chronicle_admission_unavailable")
        return
    initial_puts = len(plan.puts)
    previous_heads = set(plan.chronicle_heads)
    base = previous or {}
    if previous and not partial_campaign(mapper, campaign.v1_id):
        observed = {path.casefold() for path in mapper.entries}
        for field in ("chronicle_source", "timeline_source"):
            prior = base.get(field)
            if prior:
                path = prior["path"]
                key = str(LegacyId(plan.archive_id, path))
                if path.casefold() not in observed and not mapper.skipped(key):
                    plan._unresolve(key, "chronicle_source_removed")
    if not selected:
        return
    observed_paths = {path for path in mapper.entries
                      if path.startswith(f"campaigns/{campaign.v1_id}/") and path.count("/") == 2}
    for family, (source, _) in tuple(files.items()):
        variants = sorted(path for path in observed_paths if path.casefold() == source.path.casefold())
        if len(variants) > 1:
            plan._unresolve(str(LegacyId(plan.archive_id, source.path)), "chronicle_path_ambiguous", ", ".join(variants))
            del files[family]
    if not files:
        return
    required = _timeline_heads(plan.store, coordinate) if previous else ()
    data = {"archive": plan.archive_id, "campaign": campaign.v1_id, "scope": str(scope),
            "recaps": dict(base.get("recaps", {})), "chronicle_source": base.get("chronicle_source"),
            "timeline": base.get("timeline"), "timeline_source": base.get("timeline_source")}
    if "chronicle_source" in files:
        source, raw = files["chronicle_source"]
        if _publish_recaps(plan, campaign, scope, data, source, raw):
            selected[str(source.pin)]["native_projection"] = True
    if "search_timeline_source" in files:
        source, raw = files["search_timeline_source"]
        legacy = str(LegacyId(plan.archive_id, source.path))
        try:
            edition, pages = timeline_records(coordinate, source, plan.owner, read_timeline(raw))
        except DocumentTooLarge:
            plan._unresolve(legacy, "timeline_record_too_large")
        except (InvalidEnvelope, ValueError):
            plan._unresolve(legacy, "timeline_unreadable")
        else:
            if _stage_group(plan, legacy, [*pages, edition]):
                data["timeline"] = str(edition.address)
                data["timeline_source"] = custody(source)
                selected[str(source.pin)]["native_projection"] = True
                required = (edition.address, *(page.address for page in pages))
    if data != previous and not _select_admission(plan, coordinate, data, required):
        for record in plan.puts[initial_puts:]:
            path = _path(record)
            plan.targets.pop(path)
            plan.digests.pop(path, None)
            plan.source_expected.pop(path, None)
        del plan.puts[initial_puts:]
        plan.chronicle_heads.intersection_update(previous_heads)
        for row in selected.values():
            row.pop("native_projection", None)
    if previous:
        plan.chronicle_admission_etags[admission_path] = etag(plan.store.read_exact(admission_path))
        plan.chronicle_heads.add(admission_path)
    for source, _ in files.values():
        legacy = str(LegacyId(plan.archive_id, source.path))
        consumers = ["recap", "archive recall", "briefing", "visibility", "undo"] if source.family == "chronicle_source" else ["global search"]
        plan.desired.not_imported.append({"legacy_id": legacy, "family": source.family,
                                          "reason": "chronicle_consumers_pending", "consumers": consumers})


def _publish_recaps(plan, campaign, scope, data, source, raw):
    legacy = str(LegacyId(plan.archive_id, source.path))
    try:
        recaps, invalid = read_recaps(raw)
    except (TypeError, ValueError):
        plan._unresolve(legacy, "chronicle_unreadable")
        return False
    for sid, reason in invalid.items():
        plan._unresolve(legacy, reason, _readable_coordinate(sid))
    for sid in data["recaps"].keys() - recaps.keys():
        if sid not in invalid:
            plan._unresolve(legacy, "chronicle_source_record_removed", sid)
    chats = {}
    for scene in campaign.scenes:
        row = plan.scene_mapping.get(scene.ref, {})
        scene_source = scene.history.source
        if row.get("original") == str(scene_source.original_ref(scene.ref)):
            chats[scene_source.path] = {"chat": str(scene.ref), "scene_sha256": scene_source.sha256,
                                        "scene_id": scene_source.scene_id}
    for sid, row in recaps.items():
        linked = chats.get(f"campaigns/{campaign.v1_id}/scenes/{sid}.md", {"chat": None})
        evidence = {"archive": plan.archive_id, "campaign": campaign.v1_id, "scope": str(scope), "sid": sid}
        try:
            ref = recap_address(plan.archive_id, scope, sid)
            record = revision(ref, RECAP, plan.owner, {**evidence, "source": custody(source), **linked,
                                                       "original": row, "current": row})
        except DocumentTooLarge:
            plan._unresolve(legacy, "chronicle_record_too_large", sid)
            continue
        except (InvalidEnvelope, ValueError):
            plan._unresolve(legacy, "chronicle_fields_unreadable", _readable_coordinate(sid))
            continue
        if _stage_record(plan, legacy, record, evidence):
            data["recaps"][sid] = str(ref)
    data["chronicle_source"] = custody(source)
    return True


def _readable_coordinate(value):
    return value.encode("utf-8", "backslashreplace").decode("utf-8")


def _timeline_heads(store, coordinate):
    heads = store.read_source(coordinate.source).manifest.heads
    return tuple(SourceRef(coordinate.source, kind, entity, head)
                 for key, head in heads.items() for kind, entity in (key.split("/", 1),)
                 if kind in ("timeline", "timeline-page"))


def _select_admission(plan, address, data, required):
    header = {field: data[field] for field in ("archive", "campaign", "scope")}
    legacy = str(LegacyId(plan.archive_id, f"campaigns/{data['campaign']}/campaign.md"))
    try:
        record = revision(address, ADMISSION, plan.owner, data)
    except (DocumentTooLarge, ValueError):
        plan._unresolve(legacy, "chronicle_admission_too_large")
        return
    proof = revision(admission_receipt(address), ADMISSION_RECEIPT, plan.owner,
                     {**header, "admission": str(record.address)})
    if (_stage_group(plan, legacy, [proof]) and
            _stage_record(plan, legacy, record, header, allow_kept=False, required=(*required, proof.address))):
        plan.chronicle_mapping.append({**header, "ref": str(record.address)})
        return True
    return False


def _stage_record(plan, legacy, record, identity, *, allow_kept=True, required=()):
    from ._plan import KEPT, PRESENT, WRITE

    header = manifest(record, identity, required)
    location = _path(header)
    if held(plan.store, location):
        plan._unresolve(legacy, "chronicle_conflict", location)
        return False
    data = plan._rendered(location, "chronicle_head", legacy, header)
    if data is None:
        return False
    head = plan._decide(location, "chronicle_head", legacy, data, header, etag(data),
                        changed=lambda _: (WRITE, ""))
    if head.outcome == KEPT:
        plan.chronicle_heads.add(location)
        return allow_kept
    if head.outcome not in (PRESENT, WRITE):
        return False
    if not _stage_group(plan, legacy, [record]):
        if head.outcome == WRITE:
            plan.targets.pop(location)
        return False
    plan.chronicle_heads.add(location)
    if head.outcome == WRITE:
        plan.source_expected[location] = plan.receipts.written.get(location)
    plan._put(head)
    return True


def _stage_group(plan, legacy, records):
    from ._plan import PRESENT, WRITE

    targets = []
    for record in records:
        path = _path(record)
        data = plan._rendered(path, "chronicle_revision", legacy, record)
        if data is None:
            break
        target = plan._decide(path, "chronicle_revision", legacy, data, record, etag(data))
        if target.outcome not in (PRESENT, WRITE) or target.etag != etag(data):
            break
        targets.append(target)
    else:
        for target in targets:
            plan._put(target)
        return True
    for target in targets:
        if target.outcome == WRITE:
            plan.targets.pop(target.path)
    return False


def _path(record):
    return "/".join(manifest_parts(record.source) if isinstance(record, SourceManifest) else address_parts(record.address))
