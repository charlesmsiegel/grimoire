"""Owner operations for the imported schedule and its originals."""

from base64 import b64encode

from grimoire.calendars import CalendarError
from grimoire.calendarstore import CalendarLibrary
from grimoire.import_v1 import scheduled_event_edit, scheduled_event_view
from grimoire.reviewapi import ReviewRefused
from grimoire.store import StaleWrite
from grimoire.store.layout import address_parts
from grimoire.textapi import ApiRefused

from ..imports import review_api
from . import common


def _scope(ctx, args):
    common.director(args, "imported scheduled events")
    if ctx.api.player != ctx.owner:
        raise ApiRefused("not_authorized", "The campaign owner reviews imported scheduled events.")
    return common.campaign(args)


def _list(ctx, args):
    scope = _scope(ctx, args)
    edition = args.get("edition")
    if edition is not None and (not isinstance(edition, str) or len(edition) > 256):
        raise ApiRefused("invalid_field", "Choose an approved scheduled-event edition.")
    with ctx.store.read_pass():
        try:
            clock = CalendarLibrary(ctx.store, ctx.handle).read(scope)
        except CalendarError:
            clock = None
        try:
            return scheduled_event_view.view(ctx.store, scope, ctx.owner, edition=edition, clock=clock)
        except scheduled_event_view.FAILURES as error:
            raise ApiRefused("scheduled_events_unavailable", "The approved scheduled events could not be verified.") from error


def _original(ctx, args):
    scope = _scope(ctx, args)
    try:
        if all(field not in args for field in ("path", "sha256", "page")):
            return {"files": scheduled_event_view.original_versions(ctx.store, scope, ctx.owner)}
        path, digest, page = args.get("path"), args.get("sha256"), args.get("page", 1)
        if not isinstance(path, str) or not isinstance(digest, str) or type(page) is not int or page < 1:
            raise ApiRefused("invalid_field", "Choose the reviewed original schedule and page.")
        chunk, pages, source = scheduled_event_view.original(ctx.store, scope, ctx.owner, path, digest, page)
        return {"page": page, "pages": pages, "size": source.size, "sha256": digest, "data": b64encode(chunk).decode("ascii")}
    except scheduled_event_view.FAILURES as error:
        raise ApiRefused("scheduled_event_original_unavailable", "The exact scheduled-event original could not be verified.") from error


def _edit(ctx, args, *, commit):
    scope = _scope(ctx, args)
    event, lifetime, action = (args.get(key) for key in ("event", "lifetime", "action"))
    corrections = args.get("corrections", {})
    limits = {"name": 500, "date": 128, "note": 8000}
    if (not isinstance(event, str) or not isinstance(lifetime, str) or action not in ("correct", "new_lifetime")
            or not isinstance(corrections, dict) or action == "correct" and not corrections
            or action == "new_lifetime" and corrections or any(
                key not in limits or not isinstance(value, str) or len(value) > limits[key]
                or key != "note" and not value.strip() for key, value in corrections.items())):
        raise ApiRefused("invalid_field", "Choose an event lifetime and the information to update.")
    try:
        with ctx.store.lock:
            def fresh():
                return scheduled_event_edit.plan(ctx.store, scope, ctx.owner, event, lifetime, action, corrections)

            change = fresh()
            files = change.transaction.preview()
            answer = {"review": change.review, "before": change.before, "after": change.after, "files": sorted(files)}
            if commit:
                if args.get("review") != change.review:
                    raise ApiRefused("changed", "The event schedule changed after review. Preview the update again.")
                change.transaction.commit(ctx.handle)
                return answer

            def recheck():
                try:
                    candidate = fresh()
                    if candidate.review == change.review:
                        return candidate
                except scheduled_event_view.FAILURES:
                    pass
                raise StaleWrite([("/".join(address_parts(scope)), "The approved event schedule changed.")])

            def preview():
                with ctx.store.lock:
                    return recheck().transaction.preview()

            def apply():
                with ctx.store.lock:
                    recheck().transaction.commit(ctx.handle)
                    return answer

            service = review_api(ctx)
            proposal = None

            def authorize():
                try:
                    _scope(ctx, args)
                except ApiRefused as error:
                    raise ReviewRefused("denied", str(error)) from error
                with ctx.store.lock:
                    try:
                        recheck()
                    except StaleWrite as error:
                        if proposal is not None:
                            service.proposals.drop(proposal["proposal"])
                        raise ReviewRefused("stale_approval", "The approved event schedule changed after review.") from error

            proposal = service._propose("scheduled_event_edit", preview, apply, answer, authorize=authorize)
            return {**answer, "proposal": proposal}
    except CalendarError:
        raise
    except scheduled_event_view.FAILURES as error:
        raise ApiRefused("scheduled_events_unavailable", "The selected event update could not be verified.") from error


OPS = {"imported_events": _list, "imported_event_original": _original,
       "imported_event_plan": lambda ctx, args: _edit(ctx, args, commit=False),
       "imported_event_commit": lambda ctx, args: _edit(ctx, args, commit=True)}
