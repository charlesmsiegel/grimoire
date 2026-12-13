"""Owner-only tracker fields and settings for an imported V1 archive."""

import base64
from collections.abc import Mapping

from grimoire.app.adapter import Adapter
from grimoire.core.identity import validate_segment
from grimoire.import_v1 import ImportRefused, tracker_layer_conflicts, tracker_layer_edit, tracker_layer_view
from grimoire.peersync import PairingError
from grimoire.reviewapi import ReviewRefused
from grimoire.store import StaleWrite, StoreError
from grimoire.textapi import ApiRefused

from .imports import review_api


LEVELS = {"library", "world", "campaign", "scene"}
FAILURES = (ImportRefused, StoreError, KeyError, ValueError, TypeError, OSError)


def _owner(ctx):
    if ctx.api.player != ctx.owner:
        raise ApiRefused("denied", "The library owner can review these tracker settings.")


def _scope(ctx, args):
    _owner(ctx)
    level, target = args.get("level"), args.get("target")
    if not isinstance(level, str) or level not in LEVELS or not isinstance(target, str):
        raise ApiRefused("invalid_field", "Choose the tracker settings' scope.")
    if level in ("campaign", "scene") and args.get("audience") != "director":
        raise ApiRefused("denied", "Open the tracker settings in Director view.")
    return level, target


def _coordinate(ctx, args):
    level, target = _scope(ctx, args)
    archive = args.get("archive_id")
    try:
        validate_segment(archive, "archive id")
    except ValueError as error:
        raise ApiRefused("invalid_field", "Choose a reviewed V1 archive.") from error
    return archive, level, target


def _fields(ctx, args):
    coordinate = _coordinate(ctx, args)
    return tracker_layer_view.view(ctx.store, ctx.owner, *coordinate)


def _scopes(ctx, args):
    level, target = _scope(ctx, args)
    archives = set()
    for stored in ctx.store.load().sources.values():
        marker = stored.manifest.extra.get("v1_import")
        if (stored.manifest.owner != ctx.owner or not isinstance(marker, Mapping) or marker.get("receipts") is not True
                or not isinstance(marker.get("archive_id"), str)):
            continue
        archive = marker["archive_id"]
        try:
            receipt, _, scene = tracker_layer_edit.authorize(ctx.store, ctx.owner, archive, level, target)
        except FAILURES:
            continue
        for kind in ("tracker_layers", "tracker_originals"):
            if any((row["level"], row["target"]) == (level, target)
                   and (scene is None or kind == "tracker_originals" or row.get("lifetime") == scene["lifetime"])
                   for row in receipt["mapping"].get(kind, ())):
                archives.add(archive)
                break
    return {"archives": sorted(archives)}


def _original(ctx, args):
    coordinate = _coordinate(ctx, args)
    path, digest = args.get("path"), args.get("sha256")
    if not isinstance(path, str) or not isinstance(digest, str):
        raise ApiRefused("invalid_field", "Choose an exact tracker original to download.")
    raw, pages, size = tracker_layer_view.original(ctx.store, ctx.owner, *coordinate, path, digest, args.get("page", 1))
    return {"page": args.get("page", 1), "pages": pages, "size": size, "data": base64.b64encode(raw).decode("ascii")}


def _originals(ctx, args):
    coordinate = _coordinate(ctx, args)
    return {"originals": tracker_layer_view.originals(ctx.store, ctx.owner, *coordinate)}


def _editions(ctx, args):
    return {"editions": tracker_layer_view.editions(ctx.store, ctx.owner, *_coordinate(ctx, args))}


def _edition(ctx, args):
    archive, level, target = _coordinate(ctx, args)
    ref = args.get("ref")
    if not isinstance(ref, str):
        raise ApiRefused("invalid_field", "Choose an exact reviewed Tracker edition.")
    if level == "campaign" and args.get("inherited_world") is True:
        level = "world-dependency"
    return tracker_layer_view.edition(ctx.store, ctx.owner, archive, level, target, ref)


def _conflicts(ctx, args):
    coordinate = _coordinate(ctx, args)
    return {"conflicts": tracker_layer_conflicts.conflicts(ctx.store, ctx.owner, *coordinate)}


def _resolve(ctx, args):
    coordinate = _coordinate(ctx, args)
    peer = args.get("peer")
    endpoint = ctx.api.peers.get(peer) if isinstance(peer, str) else None
    if endpoint is None:
        raise ApiRefused("unknown_peer", "Connect the paired device before resolving this conflict.")
    return tracker_layer_conflicts.resolve(ctx.store, ctx.authority, ctx.owner, coordinate, endpoint, args)


def _review(ctx, coordinate, expected, changes):
    if not isinstance(expected, str) or not expected:
        raise ApiRefused("invalid_field", "Reopen the tracker settings before changing them.")

    def authority():
        try:
            _owner(ctx)
            tracker_layer_edit.authorize(ctx.store, ctx.owner, *coordinate)
        except (ApiRefused, *FAILURES) as error:
            raise ReviewRefused("denied", "The tracker settings are outside the current authorized scope.") from error

    with ctx.store.lock:
        authority()
        transaction, expected_paths, ref = tracker_layer_edit.plan(ctx.store, ctx.owner, *coordinate, expected, changes)
        preview = dict(transaction.preview())

    def commit():
        with ctx.store.lock:
            authority()
            try:
                fresh, paths, pinned = tracker_layer_edit.plan(ctx.store, ctx.owner, *coordinate, expected, changes)
            except FAILURES as error:
                raise StaleWrite([(coordinate[2], "tracker settings or inheritance changed since review")]) from error
            if paths != expected_paths or pinned != ref or dict(fresh.preview()) != preview:
                raise StaleWrite([(coordinate[2], "tracker settings changed since review")])
            fresh.commit(ctx.handle)
            return {"revision": ref}

    return {"proposal": review_api(ctx)._propose("tracker_edit", lambda: preview, commit, {"revision": ref}, authorize=authority)}


def _layer_plan(ctx, args):
    coordinate = _coordinate(ctx, args)
    layer = args.get("layer")
    if coordinate[1] == "library" or not isinstance(layer, dict):
        raise ApiRefused("invalid_field", "Choose valid world, campaign or scene field directives.")
    return _review(ctx, coordinate, args.get("expected"), {"layer": layer})


def _setting_plan(ctx, args):
    coordinate = _coordinate(ctx, args)
    level, setting = coordinate[1], args.get("setting")
    if (level not in ("campaign", "library") or setting not in ("on", "off", "inherit")
            or level == "library" and setting == "inherit"):
        raise ApiRefused("invalid_field", "Choose On, Off, or the campaign's inherited setting.")
    changes = {"setting": setting}
    if "default_mode" in args:
        if level != "campaign" or args["default_mode"] != "live" or setting != "inherit":
            raise ApiRefused("invalid_field", "Choose an approved live archive default for this inherited setting.")
        changes["default_mode"] = "live"
    return _review(ctx, coordinate, args.get("expected"), changes)


ADAPTER = Adapter("tracker", owner="import", ops={"scopes": _scopes, "fields": _fields, "layer_plan": _layer_plan,
                                               "setting_plan": _setting_plan, "layer_original": _original, "originals": _originals,
                                               "editions": _editions, "edition": _edition,
                                               "conflicts": _conflicts, "resolve": _resolve},
                  refusals={ReviewRefused: "tracker_unavailable", StaleWrite: "tracker_stale", StoreError: "tracker_unavailable",
                            ValueError: "tracker_unavailable", ImportRefused: "tracker_unavailable", PairingError: "tracker_unavailable"})
