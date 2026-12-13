"""Publish each reviewed relationship family with an independently verified active head."""
from __future__ import annotations

from collections import Counter

from grimoire.core.identity import ScopeRef, SourceRef
from grimoire.migrate_v1._layout import REFUSED, UNREADABLE, effective_file_spelling
from grimoire.store import InvalidEnvelope, SourceManifest, StoreError
from grimoire.store.jsonfmt import etag
from grimoire.store.layout import address_parts, manifest_parts

from .relationship_records import (
    ADMISSION, FILES, HISTORY, PROOF, ROW, STANDING,
    family_ref, manifest, pages, proof_ref, read_history, read_standing, revision, source_coordinates, standing_ref,
)
from .relationship_view import admission, held, identity


def publish_relationships(plan, mapper, campaign):
    scope = ScopeRef(campaign.campaign_id)
    mapping = {row["ref"]: row for row in plan.instruction_mapping
               if row["scope"] == str(scope) and row["family"] in FILES.values()}
    sources = {source.family: (source, raw, mapping[str(source.pin)])
               for source, raw, _ in plan.desired.instruction_files if str(source.pin) in mapping}
    actors = _actors(plan, campaign)
    root = f"campaigns/{campaign.v1_id}/"
    partial = any(cid == campaign.v1_id for cid, _ in mapper.declined_appearances) or any(
        skip.startswith(f"v1:{plan.archive_id}:{root}scenes/") and skip.endswith(".md") for skip in mapper.sel.skip)
    with plan.store.read_pass():
        for name, family in FILES.items():
            previous = _previous(plan, campaign, scope, family)
            if previous is False:
                continue
            if family in sources:
                source, raw, report = sources[family]
                if _publish_family(plan, mapper, campaign, scope, source, raw, previous or {}, actors):
                    report["native_projection"] = True
            elif previous and not partial:
                path = root + name
                observed = any(
                    item.startswith(root) and item[len(root):].casefold() == name
                    and (effective_file_spelling(item[len(root):], name, row.get("flat_lower_alias"))
                         or row.get("disposition") in (REFUSED, UNREADABLE))
                    for item, row in mapper.entries.items()
                )
                if not observed and not mapper.skipped(mapper.legacy(path)):
                    _removed_family(plan, mapper, scope, campaign, family, path, previous)


def _actors(plan, campaign):
    evidence = {}
    for actor in campaign.actors:
        if plan._usable("/".join(address_parts(actor.ref))):
            origin = actor.extras["v1"]
            token = origin["ref"].replace("/", ":", 1)
            evidence[token] = {"ref": str(actor.ref), "token": token, "base_sha256": origin.get("base_sha256")}
    return evidence


def _previous(plan, campaign, scope, family):
    ref = family_ref(plan.archive_id, scope, family)
    path = "/".join(manifest_parts(ref.source))
    if held(plan.store, ref.source):
        plan._unresolve(campaign.legacy_id, "relationship_admission_conflict", family)
        return False
    try:
        resolved = admission(plan.store, plan.owner, plan.archive_id, scope, campaign.v1_id, family)
    except (KeyError, TypeError, ValueError, OSError, StoreError):
        plan._unresolve(campaign.legacy_id, "relationship_admission_unavailable", family)
        return False
    if resolved:
        current, source = resolved
        plan.relationship_heads[path] = (ref.source, source.etag)
        return current
    if path in plan.receipts.written:
        plan._unresolve(campaign.legacy_id, "relationship_admission_unavailable", family)
        return False
    return None


def _publish_family(plan, mapper, campaign, scope, source, raw, previous, actors):
    family = source.family
    legacy = mapper.legacy(source.path)
    ref = family_ref(plan.archive_id, scope, family)
    coordinate = identity(plan.archive_id, scope, campaign.v1_id, family)
    file = source_coordinates(source)
    checkpoint = len(plan.puts)
    prior_heads = dict(plan.relationship_heads)
    try:
        if family == STANDING:
            data, pending = _standings(plan, scope, legacy, coordinate, previous, raw, actors)
            required = ()
        else:
            data, pending, required = _history(plan, campaign, legacy, ref, raw, file, actors)
        for key, reason in pending.items():
            plan._unresolve(legacy, reason, key)
        admitted = revision(ref, ADMISSION, plan.owner, {**coordinate, **data, "source": file, "unresolved": pending})
        proof = revision(proof_ref(ref), PROOF, plan.owner,
                         {**coordinate, "admission": str(admitted.address), "source": file})
        if not _publish_head(plan, legacy, admitted, coordinate, (*required, proof.address), companion=proof):
            _unstage(plan, checkpoint, prior_heads)
            return False
    except (InvalidEnvelope, ValueError, TypeError):
        _unstage(plan, checkpoint, prior_heads)
        plan._unresolve(legacy, "relationship_document_unavailable")
        return False
    return True


def _removed_family(plan, mapper, scope, campaign, family, path, previous):
    legacy = mapper.legacy(path)
    plan._unresolve(legacy, "relationship_source_removed")
    if previous.get("upstream_removed"):
        return
    ref = family_ref(plan.archive_id, scope, family)
    coordinate = identity(plan.archive_id, scope, campaign.v1_id, family)
    required = tuple(SourceRef.parse(page["ref"]) for page in previous.get("pages", ()))
    admitted = revision(ref, ADMISSION, plan.owner, {**previous, "upstream_removed": True})
    proof = revision(proof_ref(ref), PROOF, plan.owner,
                     {**coordinate, "admission": str(admitted.address), "source": previous["source"]})
    _publish_head(plan, legacy, admitted, coordinate, (*required, proof.address), companion=proof)


def _standings(plan, scope, legacy, coordinate, previous, raw, actors):
    values, pending = read_standing(raw)
    rows = dict(previous.get("rows", {}))
    removed = sorted(rows.keys() - values.keys())
    for key in removed:
        pending.setdefault(key, "relationship_standing_removed")
    for key, row in values.items():
        location = standing_ref(plan.archive_id, scope, key)
        if held(plan.store, location.source):
            pending[key] = "relationship_standing_conflict"
            continue
        evidence = {actor: actors[actor] for actor in (row["a"], row["b"]) if actor in actors}
        keys = {**coordinate, "key": key}
        try:
            record = revision(location, ROW, plan.owner, {**keys, "standing": row, "actors": evidence})
        except (InvalidEnvelope, ValueError):
            pending[key] = "relationship_standing_unrepresentable"
            continue
        if _publish_head(plan, legacy, record, keys, allow_kept=key in rows):
            rows[key] = str(location)
    return {"rows": rows, "removed": removed}, pending


def _history(plan, campaign, legacy, ref, raw, file, actors):
    rows, pending, physical_count = read_history(raw)
    retained = Counter(scene.history.source.scene_id for scene in campaign.scenes)
    links = {}
    for scene in campaign.scenes:
        source = scene.history.source
        if (scene.history.status != "scene_identity_duplicate"
                and source.scene_id and retained[source.scene_id] == 1 and
                plan.scene_mapping.get(scene.ref, {}).get("original") == str(source.original_ref(scene.ref))):
            links[source.path] = {"chat": str(scene.ref), "sha256": source.sha256, "scene_id": source.scene_id}
    for row in rows:
        row["actors"] = {actor: actors[actor] for actor in (row["a"], row["b"]) if actor in actors}
        if not row["scene_gone"] and not row["repeated_id"]:
            row["link"] = links.get(f"campaigns/{campaign.v1_id}/scenes/{row['scene']}.md")
    revisions, descriptions = pages(ref, file, plan.owner, rows, pending)
    if not all(_immutable(plan, legacy, item) for item in revisions):
        raise ValueError("A required history page conflicted.")
    return {"pages": descriptions, "entry_count": sum(page["count"] for page in descriptions),
            "physical_count": physical_count}, pending, tuple(item.address for item in revisions)


def _publish_head(plan, legacy, record, coordinate, required=(), *, companion=None, allow_kept=False):
    from ._plan import KEPT, PRESENT, WRITE

    header = manifest(record, coordinate, required)
    path = _path(header)
    try:
        actual = plan.store.read_exact(path)
    except (StoreError, ValueError, OSError):
        plan._unresolve(legacy, "relationship_head_unavailable", path)
        return False
    current = etag(actual) if actual is not None else None
    if held(plan.store, record.address.source):
        plan._unresolve(legacy, "relationship_conflict", path)
        return False
    data = plan._rendered(path, "relationship_head", legacy, header)
    if data is None:
        return False
    write = plan._decide(path, "relationship_head", legacy, data, header, etag(data), changed=lambda _: (WRITE, ""))
    plan.relationship_heads[path] = (record.address.source, current)
    if write.outcome == KEPT:
        return allow_kept
    if write.outcome not in (PRESENT, WRITE):
        return False
    checkpoint = len(plan.puts)
    if not _immutable(plan, legacy, record) or (companion is not None and not _immutable(plan, legacy, companion)):
        _unstage(plan, checkpoint, plan.relationship_heads)
        if write.outcome == WRITE:
            plan.targets.pop(path)
            plan.digests.pop(path, None)
        return False
    if write.outcome == WRITE:
        plan.source_expected[path] = current
    plan._put(write)
    return True


def _immutable(plan, legacy, record):
    from ._plan import PRESENT, WRITE

    path = _path(record)
    data = plan._rendered(path, "relationship_revision", legacy, record)
    if data is None:
        return False
    stored = plan._decide(path, "relationship_revision", legacy, data, record, etag(data))
    if stored.outcome not in (PRESENT, WRITE) or stored.etag != etag(data):
        return False
    plan._put(stored)
    return True


def _unstage(plan, checkpoint, heads):
    for record in plan.puts[checkpoint:]:
        path = _path(record)
        plan.targets.pop(path, None)
        plan.digests.pop(path, None)
        plan.source_expected.pop(path, None)
    del plan.puts[checkpoint:]
    plan.relationship_heads = dict(heads)


def _path(record):
    return "/".join(manifest_parts(record.source) if isinstance(record, SourceManifest) else address_parts(record.address))
