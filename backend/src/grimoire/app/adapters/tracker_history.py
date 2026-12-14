"""Open reviewed V1 Tracker history under a qualified Director view."""

import base64

from grimoire.app.adapter import Adapter
from grimoire.core.identity import ChatRef, ScopeRef
from grimoire.import_v1 import ImportRefused, tracker_history_view
from grimoire.migrate_v1._layout import TRACKER_IDENTITY, TRACKER_KEY
from grimoire.store import StoreError
from grimoire.textapi import ApiRefused


def _scope(ctx, args):
    if ctx.api.player != ctx.owner or args.get("audience") != "director":
        raise ApiRefused("denied", "Open the imported Tracker history as the library owner in Director view.")
    chat = ChatRef.parse(args["chat"]) if "chat" in args else None
    scope = chat.scope if chat is not None and "scope" not in args else ScopeRef.parse(args.get("scope"))
    if chat is not None and chat.scope != scope:
        raise ApiRefused("invalid_field", "Choose a Tracker chat in the selected campaign.")
    lifetime = args.get("lifetime")
    selected = args.get("edition")
    if lifetime is not None and (not isinstance(lifetime, str) or not TRACKER_IDENTITY.fullmatch(lifetime)):
        raise ApiRefused("invalid_field", "Choose an approved Tracker scene.")
    if selected is not None and not isinstance(selected, str):
        raise ApiRefused("invalid_field", "Choose an approved Tracker edition.")
    return scope, chat, lifetime, selected


def _list(ctx, args):
    scope, chat, lifetime, selected = _scope(ctx, args)
    return tracker_history_view.list_history(ctx.store, ctx.owner, scope, chat, lifetime, selected, page=args.get("page", 1))


def _detail(ctx, args):
    scope, chat, lifetime, selected = _scope(ctx, args)
    key = args.get("key")
    if not isinstance(key, str) or not TRACKER_KEY.fullmatch(key) or lifetime is None:
        raise ApiRefused("invalid_field", "Choose an exact Tracker post or response variant.")
    return tracker_history_view.detail(ctx.store, ctx.owner, scope, chat, lifetime, selected, key)


def _original(ctx, args):
    scope, chat, lifetime, _ = _scope(ctx, args)
    path, digest, page = args.get("path"), args.get("sha256"), args.get("page", 1)
    if lifetime is None or not isinstance(path, str) or not isinstance(digest, str):
        raise ApiRefused("invalid_field", "Choose an exact Tracker original.")
    data, pages, size = tracker_history_view.original(ctx.store, ctx.owner, scope, chat, lifetime, path, digest, page)
    return {"page": page, "pages": pages, "size": size, "data": base64.b64encode(data).decode("ascii")}


ADAPTER = Adapter("tracker_history", owner="import", ops={"list": _list, "detail": _detail, "original": _original},
                  refusals={ImportRefused: "tracker_history_unavailable", StoreError: "tracker_history_unavailable",
                            ValueError: "tracker_history_unavailable"})
