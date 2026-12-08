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
    return not isinstance(found, str) and found.manifest.extra.get(MARKER) == {
        "archive_id": owner.archive_id, "legacy_id": str(owner)}


def _overlay(store, receipts, source, owner):
    if not _owned_source(store, receipts, source, owner):
        return None
    source_manifest = store.check_source(source).manifest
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


def _records(store, receipts, source, root):
    prefix = str(root) + "/"
    ids = {}
    for mapping in receipts.mapping.get("records", ()):
        if mapping["legacy_id"].startswith(prefix):
            original = SourceRef.parse(mapping["ref"]).unpinned()
            if original.source == source:
                ids[original] = mapping["legacy_id"]
    for head in store.current_definitions(source, tuple(ids)):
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
        roots = [(source, owner, False)] if _owned_source(store, receipts, source, owner) else []
        if overlay["verified"] and overlay["parent"]:
            parent = LegacyId(archive, f"worlds/{overlay['v1_parent']}")
            if _owned_source(store, receipts, overlay["parent"], LegacyId(archive, parent.path + "/world.md")):
                roots.append((overlay["parent"], parent, True))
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
                if not _owned_source(store, receipts, ref.source, owner):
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
            if not overlay["verified"] or (plot and not _clear(overlay, gid)):
                return False
            key = f"{p['family']}/{gid}"
            if p["scope"] == "campaign":
                owner = LegacyId(archive, f"campaigns/{p['scope_id']}")
                return (ref.source == source and key in overlay["local"]
                        and _owned_source(store, receipts, source, owner))
            return (overlay["parent"] == ref.source and key not in overlay["local"]
                    and key not in overlay["deleted"] and key not in overlay["detached"])
    except (KeyError, TypeError, ValueError, StoreError, OSError, ImportRefused):
        return False
