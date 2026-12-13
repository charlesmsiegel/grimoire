"""The scoped, admitted quick-reply layer used by the owner and player."""
from __future__ import annotations

from collections.abc import Mapping

from grimoire.chats import scope_from_payload
from grimoire.core.identity import LegacyId, ScopeRef
from grimoire.scene_material import SourceFile, read_file
from grimoire.store import StoredDefinition, StoredSource, StoreError
from grimoire.store.jsonfmt import etag, render, thaw
from grimoire.store.layout import manifest_parts

from .quick_reply_records import FAMILY, KNOWN, MARKER, SCHEMA, address, layer, manifest, normalize, revision


class QuickRepliesUnavailable(ValueError):
    pass


def held(store, path):
    from grimoire.peersync.pairing import pairing_ended
    from grimoire.sync.turns import open_conflicts

    conflicts, complete = open_conflicts(store, path, (path,), ended=lambda peer: pairing_ended(store, peer))
    return not complete or bool(conflicts)


def open_layer(store, owner, archive, scope):
    ref = address(archive, scope)
    path = "/".join(manifest_parts(ref.source))
    if store.read_exact(path) is None:
        return None, None, False
    loaded = store.check_source(ref.source)
    identity = {"archive": archive, "scope": str(scope)}
    if not isinstance(loaded, StoredSource) or loaded.manifest.owner != owner or loaded.manifest.extra.get(MARKER) != identity:
        raise QuickRepliesUnavailable("The quick-reply layer has different ownership or scope.")
    head = loaded.manifest.heads.get(f"{ref.kind}/{ref.entity_id}")
    if head is None:
        raise QuickRepliesUnavailable("The quick-reply layer has no admitted revision.")
    pin = ref.at(head)
    definition = store.check_definition(pin)
    if (not isinstance(definition, StoredDefinition) or definition.envelope.owner != owner
            or definition.envelope.extra.get("schema") != SCHEMA):
        raise QuickRepliesUnavailable("The admitted quick-reply revision is unavailable.")
    body = thaw(definition.envelope.payload)
    if (not isinstance(body, dict) or {name: body.get(name) for name in identity} != identity
            or body.get("state") not in ("empty", "admitted", "unavailable")
            or not isinstance(body.get("replies"), list) or revision(ref, body, owner).address != pin):
        raise QuickRepliesUnavailable("The admitted quick-reply layer could not be read.")
    return body, loaded.etag, held(store, path)


def _origin(marker, prefix, file):
    if marker is None:
        return None
    if not isinstance(marker, Mapping):
        raise QuickRepliesUnavailable("The V1 scope origin is unreadable.")
    legacy = LegacyId.parse(marker["legacy_id"])
    parts = legacy.path.split("/")
    if legacy.archive_id != marker["archive_id"] or len(parts) != 3 or (parts[0], parts[2]) != (prefix, file):
        raise QuickRepliesUnavailable("The quick-reply scope has different archival provenance.")
    return legacy.archive_id


def _available(store, owner, scope, archive):
    if archive is None:
        return [], None, None
    try:
        body, current, conflict = open_layer(store, owner, archive, scope)
    except (KeyError, OSError, ValueError, TypeError, StoreError):
        return [], None, "unavailable"
    if conflict:
        return [], current, "conflicted"
    if body is None:
        from ._plan import read_receipts

        path = "/".join(manifest_parts(address(archive, scope).source))
        try:
            if path in read_receipts(store, archive).written:
                return [], None, "unavailable"
        except (KeyError, OSError, ValueError, TypeError, StoreError):
            return [], None, "unavailable"
        return [], None, "unreviewed"
    if body["state"] == "unavailable":
        return [], current, "unavailable"
    masks = [{"id": name, "hidden": True} for name in body.get("masks", ())]
    return body["replies"] + masks, current, None


def effective(store, owner, chat):
    with store.read_pass():
        stored = store.read(chat.scope)
        opened = store.read(chat)
        if stored.record.owner != owner or opened.record.owner != owner:
            raise QuickRepliesUnavailable("The chat belongs to a different campaign owner.")
        record = scope_from_payload(chat.scope, stored.record.schema, stored.record.payload)
        archive = _origin(record.extras.get("v1_import"), "campaigns", "campaign.md")
        own, own_etag, own_problem = _available(store, owner, chat.scope, archive)
        world = record.world.source if record.world else None
        parent, parent_etag, parent_problem = _world(store, owner, world)
        entries = [] if own_problem else [row for row in layer(parent, own) if row["kind"] == "send"]
        proof = {"chat": str(chat), "scope": stored.etag, "own": own_etag, "own_problem": own_problem,
                 "world": world, "parent": parent_etag, "parent_problem": parent_problem}
        return {"replies": entries, "revision": etag(render(proof)), "campaign_status": own_problem,
                "world_status": parent_problem}


def _world(store, owner, source):
    if source is None:
        return [], None, None
    try:
        shown = store.read_source(source)
        if shown.manifest.owner != owner:
            return [], None, "unavailable"
        archive = _origin(shown.manifest.extra.get("v1_import"), "worlds", "world.md")
        return _available(store, owner, source, archive)
    except (KeyError, OSError, ValueError, TypeError, StoreError):
        return [], None, "unavailable"


def _owned_scope(store, owner, scope):
    if scope.startswith("campaign:"):
        key = ScopeRef.parse(scope)
        record = store.read(key).record
        campaign = scope_from_payload(key, record.schema, record.payload)
        world = campaign.world.source if campaign.world else None
        archive = _origin(campaign.extras.get("v1_import"), "campaigns", "campaign.md")
        actual_owner = record.owner
    elif scope.startswith("world:"):
        current = store.read_source(scope)
        world = None
        archive = _origin(current.manifest.extra.get("v1_import"), "worlds", "world.md")
        actual_owner = current.manifest.owner
    else:
        raise QuickRepliesUnavailable("Choose a world or campaign.")
    if actual_owner != owner:
        raise QuickRepliesUnavailable("The quick-reply set belongs to a different owner.")
    return archive, world


def _editions(store, archive, scope):
    from ._plan import read_receipts

    rows = read_receipts(store, archive).mapping.get("instruction_sources", ())
    editions = {}
    for row in rows:
        if row["scope"] == scope and row["family"] == FAMILY:
            editions[row["path"], row["sha256"]] = {name: row[name] for name in ("path", "family", "sha256", "size")}
    return list(editions.values())


def owner_view(store, owner, scope):
    with store.read_pass():
        archive, world = _owned_scope(store, owner, scope)
        if archive is None:
            return {"available": False}
        try:
            editions = _editions(store, archive, scope)
        except (KeyError, OSError, ValueError, TypeError, StoreError):
            editions = []
        inherited, _, world_status = _world(store, owner, world)
        inherited = [row for row in inherited if row.get("kind") in KNOWN]
        try:
            body, expected, conflict = open_layer(store, owner, archive, scope)
        except (KeyError, OSError, ValueError, TypeError, StoreError):
            body, expected, conflict = None, None, False
        if body is None:
            return {"available": bool(editions), "editable": False, "replies": [], "pending": {},
                    "editions": editions, "inherited": inherited, "world_status": world_status}
        return {"available": True, "editable": not conflict and body["state"] != "unavailable", "conflicted": conflict,
                "replies": body["replies"], "pending": body["pending"], "expected": expected,
                "editions": editions, "inherited": inherited, "world_status": world_status,
                "reserved": body.get("reserved", []), "masks": body.get("masks", [])}


def original(store, owner, scope, path, digest, *, expected_archive=None):
    with store.read_pass():
        archive, _ = _owned_scope(store, owner, scope)
        if archive is not None and (expected_archive is None or archive == expected_archive):
            for item in _editions(store, archive, scope):
                if (item["path"], item["sha256"]) == (path, digest):
                    source = SourceFile(archive, scope, **item)
                    return read_file(store, source.pin, owner)
    raise QuickRepliesUnavailable("These original quick replies are unavailable.")


def save(store, handle, owner, scope, expected, replies):
    with store.lock:
        archive, world = _owned_scope(store, owner, scope)
        if archive is None:
            raise QuickRepliesUnavailable("Review this scope's set before editing.")
        body, actual, conflict = open_layer(store, owner, archive, scope)
        if body is None or actual != expected or conflict or body["state"] == "unavailable":
            raise QuickRepliesUnavailable("The quick replies changed or have a kept conflict. Reopen the set.")
        campaign = scope.startswith("campaign:")
        current = [normalize(item, campaign=campaign) for item in replies]
        if any(item["id"] in body.get("reserved", []) for item in current):
            raise QuickRepliesUnavailable("A saved future action already reserves that shortcut ID.")
        for position, item in enumerate(body["replies"]):
            if not item.get("hidden") and item.get("kind") not in KNOWN:
                current.insert(position, item)
        if len(current) > max(50, len(body["replies"])) or len({item["id"] for item in current}) != len(current):
            raise QuickRepliesUnavailable("Use unique shortcut IDs within the set's supported size.")
        if campaign and world:
            parent_ids = _complete_parent_ids(store, owner, world)
            if parent_ids is not None:
                current = [item for item in current if not item.get("hidden") or item["id"] in parent_ids]
        ids = {item["id"] for item in current}
        masks = [item for item in body.get("masks", ()) if item not in ids]
        payload = {**body, "state": "admitted", "replies": current, "complete": not body["pending"], "masks": masks}
        current_revision = revision(address(archive, scope), payload, owner)
        ref = current_revision.address
        changes = store.transaction()
        if store.check_definition(ref) == "missing_revision":
            changes.put(current_revision, None)
        changes.put(manifest(current_revision), expected)
        changes.commit(handle)
        return owner_view(store, owner, scope)


def _complete_parent_ids(store, owner, world):
    try:
        current = store.read_source(world)
        archive = _origin(current.manifest.extra.get("v1_import"), "worlds", "world.md")
        if archive is not None:
            body, _, conflict = open_layer(store, owner, archive, world)
            if body and not conflict and body["state"] == "admitted" and body["complete"]:
                return {item["id"] for item in body["replies"]}
    except (ValueError, KeyError, TypeError, StoreError, OSError):
        pass
    return None
