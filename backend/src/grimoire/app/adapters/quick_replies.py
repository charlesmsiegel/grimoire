"""Director editing and exact downloads for a reviewed quick-reply set."""
import base64

from grimoire.app.adapter import Adapter
from grimoire.history_original import OriginalUnavailable
from grimoire.import_v1 import quick_reply_view
from grimoire.store import StoreError
from grimoire.textapi import ApiRefused


def _scope(args):
    if args.get("audience") != "director":
        raise ApiRefused("not_authorized", "Only the Director can open the authored quick replies.")
    ref = args.get("scope")
    if not isinstance(ref, str) or not ref.startswith(("campaign:", "world:")):
        raise ApiRefused("invalid_field", "Choose a world or campaign.")
    return ref


def _read(ctx, args):
    ref = _scope(args)
    try:
        return quick_reply_view.owner_view(ctx.store, ctx.owner, ref)
    except (KeyError, OSError, TypeError, ValueError, StoreError) as error:
        raise ApiRefused("quick_replies_unavailable", "These quick replies are unavailable.") from error


def _save(ctx, args):
    ref = _scope(args)
    expected, replies = args.get("expected"), args.get("replies")
    if not isinstance(expected, str) or type(replies) is not list:
        raise ApiRefused("invalid_field", "Supply the reviewed quick-reply revision and its ordered entries.")
    try:
        return quick_reply_view.save(ctx.store, ctx.api.owner_handle, ctx.owner, ref, expected, replies)
    except (KeyError, OSError, TypeError, ValueError, StoreError) as error:
        raise ApiRefused("quick_replies_edit_refused", str(error)) from error


def _original(ctx, args):
    ref = _scope(args)
    path, digest = args.get("path"), args.get("sha256")
    if not isinstance(path, str) or not isinstance(digest, str):
        raise ApiRefused("invalid_field", "Choose a reviewed original quick-reply file.")
    try:
        raw = quick_reply_view.original(ctx.store, ctx.owner, ref, path, digest)
    except (KeyError, OSError, TypeError, ValueError, StoreError, OriginalUnavailable) as error:
        raise ApiRefused("quick_replies_original_unavailable", "These original quick replies are unavailable.") from error
    return {"path": path, "original": base64.b64encode(raw).decode("ascii")}


ADAPTER = Adapter("quick_replies", owner="111", ops={"read": _read, "save": _save, "original": _original})
