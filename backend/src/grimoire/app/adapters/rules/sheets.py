"""Owner-accessible native sheet operations over the open library, also usable on a paired device."""
import base64

from grimoire.core.identity import InstanceRef, SourceRef
from grimoire.mechanicsstore.v1_binding import change_binding
from grimoire.mechanicsstore.v1_pack import current_revision
from grimoire.mechanicsstore.v1_sheets import _scope_marker, binding_ref, change_sheet, edit_sheet, read_sheet, scope_sheets
from grimoire.store import StoreError
from grimoire.textapi import ApiRefused
from .packs import available


def scoped_sheet(ctx, args, operation):
    scope = args.get("scope")
    if not isinstance(scope, str) or args.get("audience") != "director":
        raise ApiRefused("sheet_unavailable", "Open the director's sheet editor for this scope.")
    try:
        if operation == "binding_options":
            with ctx.store.read_pass():
                owner, marker = _scope_marker(ctx.store, scope)
                if owner != ctx.owner or not marker or not marker.get("archive_id"):
                    raise ValueError("Open a scope belonging to this import.")
                source = binding_ref(marker["archive_id"], scope).source
                return {"packs": available(ctx, source_id=source)}
        if operation in ("binding_plan", "set_binding"):
            return change_binding(ctx.store, ctx.handle, scope, args.get("setting"), args.get("pack"),
                                  owner=ctx.owner, commit=operation == "set_binding", review=args.get("review"))
        if operation == "list":
            return scope_sheets(ctx.store, scope, owner=ctx.owner)
        ref = SourceRef.parse(args.get("ref"))
        if not ref.pinned or ref.kind != "rules-sheet":
            raise ValueError("choose a pinned rules sheet")
        with ctx.store.read_pass():
            cache = {}
            detail = read_sheet(ctx.store, ref, owner=ctx.owner, cache=cache)
            if detail["scope"] != scope:
                raise ValueError("the sheet belongs to another scope")
            if operation in ("change", "change_plan"):
                action = args.get("operation")
                field = "spends" if action == "creation" else "field"
                allowed = {"operation", "actor", "ref", "request_id", "scope", "audience", field}
                if operation == "change":
                    allowed.add("review")
                if set(args) != allowed:
                    raise ValueError("choose the action and its exact reviewed inputs")
                return change_sheet(ctx.store, ctx.handle, ref, InstanceRef.parse(args["actor"]), args["request_id"],
                                    action, args[field], owner=ctx.owner, commit=operation == "change", review=args.get("review"), cache=cache)
            if operation == "original":
                return {"path": detail["path"], "base64": base64.b64encode(detail["original"]).decode("ascii")}
            if operation == "save":
                ref = edit_sheet(ctx.store, ctx.handle, ref, args.get("type"), args.get("fields"), owner=ctx.owner, cache=cache)
                detail = read_sheet(ctx.store, ref, owner=ctx.owner, cache=cache)
            manifest = ctx.store.read_source(ref.source).manifest
            return {"ref": str(ref), "is_current": current_revision(ctx.store, manifest, ref.unpinned(), ctx.owner) == ref.revision,
                    **{key: detail[key] for key in ("path", "scope", "kind", "holder", "pack", "sheet", "field_definitions", "defaults", "creation_rules", "advancement", "presentation")}}
    except (TypeError, ValueError, KeyError, StoreError) as error:
        raise ApiRefused("sheet_unavailable", str(error)) from error
