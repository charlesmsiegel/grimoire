"""Owner projections and plot evidence for native V1 authored sources with V1 offline."""
from collections.abc import Mapping

from grimoire.chats import scope_from_payload
from grimoire.core.identity import LegacyId, ScopeRef, SourceRef
from grimoire.store import StoredDefinition, StoreError
from grimoire.store.jsonfmt import thaw

from ._authored_overlay import ENTITY, KIND, SCHEMA, plot_gate
from ._map import ImportRefused, MARKER, revision_of
from ._plan import _path_of, read_receipts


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
    found = store.check_definition(SourceRef(source, KIND, ENTITY, revision))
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
        provenance = head.envelope.payload.get("v1_record", {})
        if provenance.get("legacy_id") == ids[head.ref.unpinned()]:
            yield head, provenance


def campaign_authored_records(store, campaign_id):
    """Return current owner-visible local records followed by eligible world fallbacks."""
    try:
        return _campaign_records(store, campaign_id)
    except ImportRefused:
        raise
    except (KeyError, ValueError, TypeError, StoreError, OSError) as error:
        raise ImportRefused("The campaign scope or its import evidence is unreadable.", "campaign_unavailable") from error


def _campaign_records(store, campaign_id):
    with store.read_pass():
        scope = _scope(store, campaign_id)
        marker = scope.extras.get(MARKER)
        if not isinstance(marker, Mapping):
            return []
        archive = marker["archive_id"]
        receipts = read_receipts(store, archive)
        campaign = _campaign(store, scope, receipts, archive)
        if campaign is None:
            return []
        source, overlay = campaign
        marker = LegacyId.parse(overlay["owner"])
        owner = LegacyId(archive, marker.path.removesuffix("/campaign.md"))
        rows = []
        cast = _owned_source(store, receipts, source, owner)
        roots = [(cast, owner, False)] if cast else []
        if overlay["verified"] and overlay["parent"]:
            parent = LegacyId(archive, f"worlds/{overlay['v1_parent']}")
            world = _owned_source(store, receipts, overlay["parent"], LegacyId(archive, parent.path + "/world.md"))
            if world:
                roots.append((world, parent, True))
        local = set(overlay["local"])
        hidden = local | set(overlay["detached"]) | set(overlay["deleted"])
        severed = set(overlay["detached"])
        for target, root, inherited in roots:
            for head, record in _records(store, receipts, target, root):
                family, rid = record["family"], record["id"]
                coord = f"{family}/{rid}"
                if (inherited and coord in hidden) or (not inherited and coord not in local):
                    continue
                refs = thaw(record.get("refs", ()))
                if inherited and family == "groups":
                    refs = [r for r in refs if r["field"] not in ("members", "leader")
                            or r["target"].replace(":", "/", 1) not in severed]
                rows.append({"family": family, "id": rid, "name": head.name, "ref": str(head.ref),
                             "inherited": inherited, "refs": refs})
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
    if f"{KIND}/{ENTITY}" in components.get("heads", {}):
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
    try:
        with store.read_pass():
            if not ref.pinned:
                return False
            found = store.check_definition(ref)
            if not isinstance(found, StoredDefinition):
                return False
            p = found.envelope.payload["v1_record"]
            legacy = LegacyId.parse(p["legacy_id"])
            archive = legacy.archive_id
            receipts = read_receipts(store, archive)
            pinned = ref.unpinned().at(revision_of(p["sha256"]))
            if not any(r["legacy_id"] == str(legacy) and r["ref"] == str(pinned)
                       for r in receipts.mapping.get("records", ())):
                return False
            original = store.check_definition(pinned)
            if (not isinstance(original, StoredDefinition) or original.etag != receipts.written.get(_path_of(pinned))
                    or original.envelope.payload.get("v1_record") != p):
                return False
            gid = p["id"]
            if plot and p["family"] != "greetings":
                return False
            if p["scope"] == "world":
                owner = LegacyId(archive, f"worlds/{p['scope_id']}/world.md")
                world = _owned_source(store, receipts, ref.source, owner)
                if not world or f"{ref.kind}/{ref.entity_id}" in _removed_heads(receipts, world):
                    return False
                if plot and not _clear(_overlay(store, receipts, ref.source, owner), gid):
                    return False
            elif p["scope"] != "campaign":
                return False
            if campaign_id is None:
                return p["scope"] == "world"
            scope = _scope(store, campaign_id)
            if MARKER not in scope.extras:
                return (p["scope"] == "world" and scope.world is None and
                        not any(r["campaign_id"] == campaign_id for r in receipts.mapping.get("campaigns", ())))
            active = _campaign(store, scope, receipts, archive)
            if not active:
                return False
            source, overlay = active
            if not overlay["verified"] or (plot and (not _clear(overlay, gid) or not _current_map(store, receipts, overlay))):
                return False
            key = f"{p['family']}/{gid}"
            if p["scope"] == "campaign":
                owner = LegacyId(archive, f"campaigns/{p['scope_id']}")
                cast = _owned_source(store, receipts, source, owner)
                return bool(ref.source == source and key in overlay["local"] and cast
                            and f"{ref.kind}/{ref.entity_id}" not in _removed_heads(receipts, cast))
            return (overlay["parent"] == ref.source and key not in overlay["local"]
                    and key not in overlay["deleted"] and key not in overlay["detached"])
    except (KeyError, TypeError, ValueError, StoreError, OSError, ImportRefused):
        return False
