"""Owner projections and plot evidence for native V1 authored sources with V1 offline."""
from collections.abc import Mapping
from functools import cache

from grimoire.chats import scope_from_payload
from grimoire.core.identity import LegacyId, ScopeRef, SourceRef
from grimoire.migrate_v1._group_identity import actor_tokens
from grimoire.store import StoredDefinition, StoreError

from ._authored_overlay import ENTITY, KIND, SCHEMA, plot_gate
from ._authored_records import KINDS, record_origin
from ._map import MARKER, ImportRefused, revision_of
from ._plan import _path_of, read_receipts
from .authored_refs import observed_refs


def _scope(store, cid):
    ref = ScopeRef(cid)
    record = store.read(ref).record
    return scope_from_payload(ref, record.schema, record.payload)


def _owned_source(store, receipts, source, owner):
    if not any(row.get("source") == source and row.get("legacy_id") == str(owner)
               for row in receipts.mapping.get("sources", ())):
        return False
    found = store.check_source(source)
    if not isinstance(found, str) and found.manifest.extra.get(MARKER) == {
            "archive_id": owner.archive_id, "legacy_id": str(owner)}:
        return found.manifest
    return None


def _overlay(store, receipts, source, owner):
    source_manifest = _owned_source(store, receipts, source, owner)
    if not source_manifest:
        return None
    revision = source_manifest.heads.get(f"{KIND}/{ENTITY}")
    if revision is None:
        return None
    ref = SourceRef(source, KIND, ENTITY, revision)
    review = receipts.report.get("source_components", {}).get(source, {}).get("overlay_review")
    if not isinstance(review, Mapping) or review.get("admitted") is not True or review.get("ref") != str(ref):
        return None
    found = store.check_definition(ref)
    if not isinstance(found, StoredDefinition) or found.envelope.extra.get("schema") != SCHEMA:
        return None
    data = found.envelope.payload
    if (receipts.written.get(_path_of(found.ref)) != found.etag or data.get("owner") != str(owner)
            or data.get("archive") != owner.archive_id):
        return None
    return data


def _campaign(store, scope, receipts, archive):
    marker = scope.extras.get(MARKER)
    if not isinstance(marker, Mapping) or marker.get("archive_id") != archive:
        return None
    legacy = LegacyId.parse(marker.get("legacy_id"))
    cid = scope.ref.campaign_id
    if not any(r["campaign_id"] == cid and r["legacy_id"] == str(legacy)
               for r in receipts.mapping.get("campaigns", ())):
        return None
    source = f"cast:{archive}:{cid}"
    data = _overlay(store, receipts, f"overlay:{archive}:{cid}", legacy)
    if data is None or data["parent"] != (scope.world.source if scope.world else None):
        return None
    return source, data


def _removed_heads(receipts, manifest):
    tracked = receipts.report.get("source_components", {}).get(manifest.source, {}).get("heads", {})
    return tracked.keys() - manifest.heads.keys()


def _records(store, receipts, manifest, root):
    prefix = str(root) + "/"
    ids = {}
    removed = _removed_heads(receipts, manifest)
    for mapping in receipts.mapping.get("records", ()):
        if mapping["legacy_id"].startswith(prefix):
            original = SourceRef.parse(mapping["ref"]).unpinned()
            if original.source == manifest.source and f"{original.kind}/{original.entity_id}" not in removed:
                ids[original] = mapping["legacy_id"]
    for head in store.current_definitions(manifest.source, tuple(ids)):
        provenance = record_origin(head.envelope.payload, ids[head.ref.unpinned()], head.ref.kind)
        if provenance is not None:
            yield head, provenance


def campaign_authored_records(store, campaign_id):
    """Return current owner-visible local records followed by eligible world fallbacks."""
    try:
        return _campaign_records(store, campaign_id)
    except ImportRefused:
        raise
    except (KeyError, ValueError, TypeError, StoreError, OSError) as error:
        raise ImportRefused("The campaign scope or its import evidence is unreadable.", "campaign_unavailable") from error


def _inherited_group_refs(refs, detached_kinds, severed, group_actors, pending):
    """Choose the V1 display slots before removing detached actor identities."""
    seen = set()
    for ref in refs:
        field = ref["field"]
        if field not in ("members", "leader"):
            yield ref
            continue
        for token in actor_tokens(ref["target"]):
            kind, _, aid = token.partition(":")
            # V1 keeps members in first-seen order and has a single active Leader slot.
            slot = (field, token if field == "members" else None)
            if slot in seen:
                continue
            seen.add(slot)
            if f"{kind}/{aid}" in severed or group_actors.get(token) == "detached":
                continue
            if kind in detached_kinds and group_actors.get(token) != "distinct":
                pending.append({"field": field, "target": token, "status": "pending actor identity"})
                continue
            # An older inventory may attest only the original comma-separated Leader line.
            yield ref if token == ref["target"] else {**ref, "target": token, "status": "unverified"}


def _sample_rows(store, manifest, scope, *, inherited):
    samples = manifest.extra.get("rules_samples", {})
    aliases = manifest.extra.get("sample_aliases", {})
    if not isinstance(samples, Mapping) or not isinstance(aliases, Mapping):
        return
    for key, target in samples.items():
        if target != scope or key not in manifest.heads:
            continue
        kind, _, holder = key.partition("/")
        ref = SourceRef(manifest.source, kind, holder, manifest.heads[key])
        found = store.check_definition(ref)
        if not isinstance(found, StoredDefinition) or found.envelope.owner != manifest.owner:
            continue
        origin = found.envelope.payload.get("rules_sample")
        if (isinstance(origin, Mapping) and origin.get("scope") == scope and isinstance(origin.get("family"), str)
                and KINDS.get(origin.get("family")) == kind):
            logical_id = origin.get("id", holder)
            if logical_id != holder and aliases.get(f"{kind}/{logical_id}") != holder:
                continue
            yield {"family": origin["family"], "id": logical_id, "name": found.name, "ref": str(ref),
                   "inherited": inherited, "refs": []}


def _campaign_records(store, campaign_id):
    with store.read_pass():
        scope = _scope(store, campaign_id)
        marker = scope.extras.get(MARKER)
        if not isinstance(marker, Mapping):
            if scope.world:
                world = store.check_source(scope.world.source)
                if (not isinstance(world, str) and world.manifest.owner == store.read(scope.ref).record.owner
                        and world.manifest.extra.get(MARKER)):
                    return list(_sample_rows(store, world.manifest, world.manifest.source, inherited=True))
            return []
        archive = marker["archive_id"]
        receipts = read_receipts(store, archive)
        if not any(row.get("campaign_id") == campaign_id and row.get("legacy_id") == marker.get("legacy_id")
                   for row in receipts.mapping.get("campaigns", ())):
            return []
        rows = []
        # Native copies from a pack have their own scoped creation record and survive independently of V1.
        local_source = store.check_source(f"samples:{archive}:{campaign_id}")
        if (not isinstance(local_source, str) and local_source.manifest.extra.get("rules_samples")
                and local_source.manifest.extra.get("sample_scope") == str(scope.ref)
                and local_source.manifest.owner == store.read(scope.ref).record.owner):
            rows.extend(_sample_rows(store, local_source.manifest, str(scope.ref), inherited=False))
        campaign = _campaign(store, scope, receipts, archive)
        if campaign is None:
            return rows
        source, overlay = campaign
        marker = LegacyId.parse(overlay["owner"])
        owner = LegacyId(archive, marker.path.removesuffix("/campaign.md"))
        cast = _owned_source(store, receipts, source, owner)
        roots = [(cast, owner, False)] if cast else []
        if overlay["verified"] and overlay["parent"]:
            parent = LegacyId(archive, f"worlds/{overlay['v1_parent']}")
            world = _owned_source(store, receipts, overlay["parent"], LegacyId(archive, parent.path + "/world.md"))
            if world:
                roots.append((world, parent, True))
        local = set(overlay["local"])
        hidden = local | set(overlay["detached"]) | set(overlay["deleted"])
        hidden.update(f"{row['family']}/{row['id']}" for row in rows)
        severed = set(overlay["detached"])
        detached_kinds = {coord.partition("/")[0] for coord in severed}
        group_actors = overlay.get("group_actors", {})
        for target, root, inherited in roots:
            if inherited and target.owner == store.read(scope.ref).record.owner:
                rows.extend(row for row in _sample_rows(store, target, target.source, inherited=True)
                            if f"{row['family']}/{row['id']}" not in hidden)
            for head, record in _records(store, receipts, target, root):
                family, rid = record["family"], record["id"]
                coord = f"{family}/{rid}"
                if (inherited and coord in hidden) or (not inherited and coord not in local):
                    continue
                refs = observed_refs(record, head.ref, receipts)
                pending = []
                if inherited and family == "groups":
                    refs = list(_inherited_group_refs(refs, detached_kinds, severed, group_actors, pending))
                rows.append({"family": family, "id": rid, "name": head.name, "ref": str(head.ref),
                             "inherited": inherited, "refs": refs, **({"pending_refs": pending} if pending else {})})
        return sorted(rows, key=lambda r: (r["inherited"], r["family"], r["id"]))


def _clear(overlay, gid):
    return overlay is not None and plot_gate(overlay, gid) is None


def _current_map(store, receipts, overlay):
    if not overlay.get("inherited_map"):
        return True
    source = overlay["parent"]
    owner = LegacyId(overlay["archive"], f"worlds/{overlay['v1_parent']}/world.md")
    if not _owned_source(store, receipts, source, owner):
        return False
    components = receipts.report.get("source_components", {}).get(source, {})
    if "plot_sha256" in components and components["plot_sha256"] != overlay["plot"]["sha256"]:
        return False
    if "overlay_review" in components or f"{KIND}/{ENTITY}" in components.get("heads", {}):
        world = _overlay(store, receipts, source, owner)
        return world is not None and world["plot"] == overlay["plot"]
    # A campaign-only review may have witnessed a parent map without importing its world overlay.
    return components.get("plot_sha256") is None


def authored_evidence(store, ref: SourceRef, campaign_id: str | None) -> bool:
    """Whether a verified native record is effective in this authored play scope."""
    return _eligible(store, ref, campaign_id, plot=False)


def greeting_evidence(store, ref: SourceRef, campaign_id: str | None) -> bool:
    """Check the exact imported scenario and applicable owner-level plot evidence."""
    return _eligible(store, ref, campaign_id, plot=True)


def _eligible(store, ref, campaign_id, *, plot):
    with store.read_pass():
        return _evidence_reader(store, store.check_definition)(ref, campaign_id, plot=plot)


def batch_authored_evidence(store, view, refs, campaign_id):
    """Validate exact played pins and their original bytes together for this one context."""
    by_source = {}
    expected = {}
    samples = {}
    for ref in refs:
        if ref is None or not ref.pinned or ref.kind != "lorebook" or view.index.check(ref):
            continue
        played = view.index.resolve(ref)
        payload = played.envelope.payload
        if isinstance(payload, Mapping) and "rules_sample" in payload:
            samples[ref] = played.etag
            continue
        origin = payload.get("v1_record") if isinstance(payload, Mapping) else None
        if not isinstance(origin, Mapping) or not isinstance(origin.get("sha256"), str):
            continue
        try:
            original = ref.unpinned().at(revision_of(origin["sha256"]))
        except ValueError:
            continue
        by_source.setdefault(ref.source, set()).update((ref, original))
        expected[ref] = played.etag
    with store.read_pass():
        definitions = {}
        for source, pins in by_source.items():
            try:
                verified = {found.ref: found for found in store.resolve_definitions(source, tuple(pins))}
            except (StoreError, OSError, ValueError):
                continue
            definitions.update(verified)
        allows = _evidence_reader(store, definitions.get)
        allowed = {ref for ref, etag in expected.items() if ref in definitions
                   and definitions[ref].etag == etag and allows(ref, campaign_id, plot=False)}
        if samples and campaign_id:
            visible = {row["ref"] for row in campaign_authored_records(store, campaign_id) if row["family"] == "lore"}
            for ref, etag in samples.items():
                found = store.check_definition(ref)
                if str(ref) in visible and isinstance(found, StoredDefinition) and found.etag == etag:
                    allowed.add(ref)
        return frozenset(allowed)


def _evidence_reader(store, definition):
    """Caches live only within the caller's coherent store read pass."""
    @cache
    def archive_index(archive):
        try:
            receipts = read_receipts(store, archive)
            records = {(r["legacy_id"], r["ref"]) for r in receipts.mapping.get("records", ())}
            campaigns = {r["campaign_id"] for r in receipts.mapping.get("campaigns", ())}
            return receipts, records, campaigns
        except (KeyError, TypeError, ValueError, StoreError, OSError, ImportRefused):
            return None, (), ()

    @cache
    def removed_heads(archive, source, owner):
        receipts = archive_index(archive)[0]
        manifest = _owned_source(store, receipts, source, owner)
        return _removed_heads(receipts, manifest) if manifest else None

    @cache
    def current_scope(cid):
        return _scope(store, cid)

    @cache
    def current_campaign(archive, cid):
        found = _campaign(store, current_scope(cid), archive_index(archive)[0], archive)
        if found is None:
            return None
        source, overlay = found
        return source, {**overlay, **{k: frozenset(overlay[k]) for k in ("local", "deleted", "detached")}}

    def allows(ref, campaign_id, *, plot):
        try:
            if not ref.pinned:
                return False
            found = definition(ref)
            if not isinstance(found, StoredDefinition):
                return False
            p = found.envelope.payload["v1_record"]
            legacy = LegacyId.parse(p["legacy_id"])
            archive = legacy.archive_id
            receipts, records, campaigns = archive_index(archive)
            pinned = ref.unpinned().at(revision_of(p["sha256"]))
            if (str(legacy), str(pinned)) not in records:
                return False
            original = definition(pinned)
            if (not isinstance(original, StoredDefinition) or original.etag != receipts.written.get(_path_of(pinned))
                    or original.envelope.payload.get("v1_record") != p):
                return False
            gid = p["id"]
            if plot and p["family"] != "greetings":
                return False
            if p["scope"] == "world":
                owner = LegacyId(archive, f"worlds/{p['scope_id']}/world.md")
                removed = removed_heads(archive, ref.source, owner)
                if removed is None or f"{ref.kind}/{ref.entity_id}" in removed:
                    return False
                if plot and not _clear(_overlay(store, receipts, ref.source, owner), gid):
                    return False
            elif p["scope"] != "campaign":
                return False
            if campaign_id is None:
                return p["scope"] == "world"
            scope = current_scope(campaign_id)
            if MARKER not in scope.extras:
                return (p["scope"] == "world" and scope.world is None and
                        campaign_id not in campaigns)
            active = current_campaign(archive, campaign_id)
            if not active:
                return False
            source, overlay = active
            if not overlay["verified"] or (plot and (not _clear(overlay, gid) or not _current_map(store, receipts, overlay))):
                return False
            key = f"{p['family']}/{gid}"
            if p["scope"] == "campaign":
                owner = LegacyId(archive, f"campaigns/{p['scope_id']}")
                removed = removed_heads(archive, source, owner)
                return (ref.source == source and key in overlay["local"] and removed is not None
                        and f"{ref.kind}/{ref.entity_id}" not in removed)
            return (overlay["parent"] == ref.source and key not in overlay["local"]
                    and key not in overlay["deleted"] and key not in overlay["detached"])
        except (KeyError, TypeError, ValueError, StoreError, OSError, ImportRefused):
            return False
    return allows
