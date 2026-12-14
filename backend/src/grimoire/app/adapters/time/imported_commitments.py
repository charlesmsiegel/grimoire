"""The Director's independent reader and correction controls for imported commitments."""
from __future__ import annotations

from base64 import b64encode
from collections.abc import Mapping

from grimoire.import_v1 import commitment_view
from grimoire.import_v1.commitment_archive import FAILURES, originals, read_original, scope_coordinates
from grimoire.reviewapi import ReviewRefused
from grimoire.store import StaleWrite
from grimoire.textapi import ApiRefused

from . import common
from ..imports import review_api


_PROPOSAL_KIND = "v1_commitment"


def _owner_scope(ctx, args):
    common.director(args, "imported commitments")
    scope = common.campaign(args)
    if ctx.api.player != ctx.owner:
        raise ApiRefused("not_authorized", "The owner reviews imported commitments.")
    return scope


def _coordinates(ctx, args):
    scope = _owner_scope(ctx, args)
    with ctx.store.read_pass():
        return scope_coordinates(ctx.store, scope.campaign_id, ctx.owner)


def _edition(args):
    return common.text(args, "edition", maximum=256) if args.get("edition") is not None else None


def _identity(args):
    value = args.get("id")
    if not isinstance(value, str) or len(value) > 128 * 1024:
        raise ApiRefused("invalid_field", "Choose the exact imported commitment ID.")
    return value


def _list(ctx, args):
    coords = _coordinates(ctx, args)
    if coords is None:
        return {"available": False, "rows": [], "editions": []}
    include = args.get("include_resolved", False)
    if type(include) is not bool:
        raise ApiRefused("invalid_field", "Choose whether resolved commitments appear.")
    offset = common.whole(args, "offset", 0, 1_000_000, default=0)
    return commitment_view.view(ctx.store, coords, ctx.owner, include_resolved=include, offset=offset, edition=_edition(args))


def _beats(ctx, args):
    coords = _required(ctx, args)
    page = common.whole(args, "page", 1, 1_000_000, default=1)
    return commitment_view.beats(ctx.store, coords, ctx.owner, _identity(args), page, _edition(args))


def _findings(ctx, args):
    coords = _required(ctx, args)
    page = common.whole(args, "page", 1, 1_000_000, default=1)
    return commitment_view.findings(ctx.store, coords, ctx.owner, _edition(args), page)


def _required(ctx, args):
    coords = _coordinates(ctx, args)
    if coords is None:
        raise ApiRefused("commitments_unavailable", "This campaign has no verified imported commitments.")
    return coords


def _review(ctx, args):
    return commitment_view.review(ctx.store, _required(ctx, args), ctx.owner, _identity(args))


def _plan(ctx, args):
    coords = _required(ctx, args)
    expected = args.get("expected")
    operation = args.get("operation")
    if not isinstance(expected, Mapping) or operation not in ("correct", "continue_lifetime", "start_new_lifetime"):
        raise ApiRefused("invalid_field", "Choose a reviewed commitment operation and its source revisions.")
    changes = args.get("fields", {})
    if (not isinstance(changes, Mapping) or set(changes) - {"title", "due"}
            or (bool(changes) != (operation == "correct"))):
        raise ApiRefused("invalid_field", "Choose a title or due correction, or an identity review without edits.")
    fields = {key: common.text(changes, key, maximum=2048, empty=True).strip() for key in changes}
    identity = _identity(args)
    chosen = dict(expected)
    store, handle, owner = ctx.store, ctx.handle, ctx.owner
    snapshot = commitment_view.change(store, handle, coords, owner, identity, chosen,
                                      operation=operation, fields=fields)
    preview = snapshot.pop("preview")
    report = {**snapshot, "coordinates": coords, "id": identity, "owner": owner}

    def commit():
        return commitment_view.change(store, handle, coords, owner, identity, chosen,
                                      operation=operation, fields=fields, apply=True)

    proposals = review_api(ctx).proposals

    def authorize():
        if ctx.api.player != owner:
            raise ReviewRefused("denied", "The owner reviews imported commitments.")
        with store.read_pass():
            try:
                commitment_view.require_current_origin(store, coords, owner, expected_revision=chosen["campaign_revision"])
            except FAILURES as error:
                proposals.drop(proposal.proposal_id)
                raise ReviewRefused("denied", "The imported commitment campaign origin changed after review.") from error

    proposal = proposals.add(_PROPOSAL_KIND, preview=lambda: preview, commit=commit, view=report,
                             files=[{"path": path} for path in sorted(preview)], authorize=authorize)
    return {**snapshot, "files": sorted(preview), "proposal": proposal.proposal_id, "digest": proposal.digest}


def _apply(ctx, args):
    scope = _owner_scope(ctx, args)
    if set(args) != {"campaign", "audience", "id", "proposal", "digest"}:
        raise ApiRefused("invalid_field", "Approve the exact reviewed commitment proposal.")
    registry = review_api(ctx)
    identity = _identity(args)
    proposal_id = common.text(args, "proposal", maximum=128)
    proposal = registry.proposals.get(proposal_id)
    if (proposal is None or proposal.kind != _PROPOSAL_KIND or proposal.view["coordinates"]["scope"] != str(scope)
            or proposal.view["id"] != identity or proposal.view["owner"] != ctx.owner):
        raise ApiRefused("no_proposal", "Choose a reviewed commitment proposal for this campaign and row.")
    try:
        return registry.call("proposal.apply", {"proposal": proposal_id, "digest": args.get("digest")})["result"]
    except ReviewRefused as error:
        raise ApiRefused(error.reason, str(error)) from None


def _original(ctx, args):
    coords = _required(ctx, args)
    if not ({"path", "sha256", "page"} & args.keys()):
        return {"files": originals(ctx.store, coords, ctx.owner)}
    path = common.text(args, "path", maximum=4096)
    digest = common.text(args, "sha256", maximum=64)
    page = common.whole(args, "page", 1, 1_000_000, default=1)
    data, pages, size = read_original(ctx.store, coords, ctx.owner, path, digest, page)
    return {"page": page, "pages": pages, "size": size, "sha256": digest, "data": b64encode(data).decode("ascii")}


def _guard(handler, *, read=False):
    def run(ctx, args):
        try:
            if read:
                with ctx.store.read_pass():
                    return handler(ctx, args)
            return handler(ctx, args)
        except (ApiRefused, StaleWrite):
            raise
        except (*FAILURES, IndexError, StopIteration) as error:
            raise ApiRefused("commitments_unavailable", "The selected imported commitment evidence could not be verified.") from error
    return run


OPS = {name: _guard(op, read=True) for name, op in {
    "imported_commitments": _list, "imported_commitment_beats": _beats, "imported_commitment_review": _review,
    "imported_commitment_findings": _findings, "imported_commitment_original": _original,
}.items()}
OPS.update(imported_commitment_plan=_guard(_plan), imported_commitment_apply=_guard(_apply))
