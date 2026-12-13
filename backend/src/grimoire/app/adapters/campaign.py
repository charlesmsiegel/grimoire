"""Sprint 113's adapter ops: campaign situation, authority and canon. Called as ``campaign.<op>``.

Only Sprint 113 edits this module (or a ``campaign`` subpackage that replaces it, keeping ``ADAPTER``). Each op is
``handler(ctx, args) -> dict`` over an existing domain service; see ``grimoire.app.adapter`` and docs/APP_SHELL.md.

Every op but ``chats`` is ``grimoire.campaignapi.CampaignApi``'s op of the same name (docs/CAMPAIGN_HUB.md),
over the app's open library, acting as its owner with the app's own trusted handle (``ctx.handle``). The hub
keeps no record: it saves pacing in the native campaign scope and sends play writes through 035's runner to 029,
040 and 021. 029 and 040 record their adjudication
under the app's own adjudication key (``app:adjudicator``, never the owner's), which the hub's 029/040 libraries
take from the library's authority as 035 requires; that key never writes anything but adjudication and obstacles.

``chats`` lists the library's chats by campaign (every chat, as the core ``chats`` op lists it, and nothing that op
does not answer: each campaign's title and world, each chat's label, last activity and bound characters), so the page
can list the campaigns and reach a hub from a campaign id (the ``campaign`` route, ``/<campaign id>``).
"""

from __future__ import annotations

from collections.abc import Mapping

from grimoire.app.adapter import Adapter, AdapterContext
from grimoire.campaignapi import CampaignApi
from grimoire.campaignapi import parse
from grimoire.core.identity import ChatRef, ScopeRef, validate_segment
from grimoire.textapi import ApiRefused
from grimoire.textapi.workspace import basis_of

#: The hub's ops, served as ``campaign.<op>`` and passed on unchanged.
HUB_OPS = ("hub", "knowledge", "label", "confirm", "decide", "propose_effect", "endorse_effect", "approve_effect",
           "withdraw_effect", "decline_effect", "recover_effects", "pacing")
#: The bindings of a chat that the list names as its cast.
CAST_ROLES = ("character", "persona")

_ATTRIBUTE = "_campaign_hub"


def hub_of(ctx: AdapterContext) -> CampaignApi:
    """The one campaign hub over this app's open library (built on first use, then kept with its text API)."""
    hub = getattr(ctx.api, _ATTRIBUTE, None)
    if hub is None:
        hub = CampaignApi(ctx.store, ctx.authority, owner=ctx.owner, handle=ctx.handle, lock=ctx.api.lock)
        setattr(ctx.api, _ATTRIBUTE, hub)
    return hub


def _op(name: str):  # type: ignore[no-untyped-def]
    def handler(ctx: AdapterContext, args: Mapping[str, object]) -> dict:
        hub = hub_of(ctx)
        # The page's authority is on what it actually reviewed, never whichever turn another tab
        # made latest. The app writer lock surrounds this adapter; store.lock also excludes a local
        # domain writer between this comparison and the domain's own compare-and-swap.
        if name in ("label", "confirm", "decide"):
            with ctx.store.lock:
                if name == "label" and not hub.labelling:
                    raise ApiRefused("no_labeller", "no labelling model is configured for this app")
                chat = parse.chat_of(args)
                scene = hub.runner.open(chat)
                pending = scene.pending
                if pending is None:
                    raise ApiRefused("not_an_action", "no open action is waiting for review")
                if not isinstance(args.get("turn"), str) or not isinstance(args.get("expected"), str):
                    raise ApiRefused("review_required", "reload the action and review it before continuing")
                if args["turn"] != pending.turn_id or args["expected"] != scene.turns.etags().get(pending.turn_id):
                    raise ApiRefused("changed", "the action changed; reload and review it again")
                if name == "decide" and not isinstance(args.get("fingerprint"), str):
                    raise ApiRefused("review_required", "review the current frame before deciding")
                return hub.call(name, args)
        return hub.call(name, args)

    handler.__name__ = f"campaign_{name}"
    return handler


def _campaign_id(value: object) -> str | None:
    if value is None:
        return None
    if type(value) is not str:
        raise ApiRefused("invalid_field", "campaign must be a campaign id")
    try:
        validate_segment(value, "campaign")
    except ValueError:
        raise ApiRefused("invalid_field", "campaign is not a valid campaign id") from None
    return value


def _authored_records(ctx: AdapterContext, args: Mapping[str, object]) -> dict:
    """Owner's effective V1 records, including campaign overrides and filtered group membership."""
    if args.get("audience") != "director":
        raise ApiRefused("director_required", "Open the director view to browse authored campaign records.")
    campaign = _campaign_id(args.get("campaign"))
    limit, offset, query = args.get("limit", 50), args.get("offset", 0), args.get("q", "")
    if campaign is None or type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
        raise ApiRefused("invalid_field", "Choose a campaign, a page size of 1 to 100, and a nonnegative offset.")
    if type(query) is not str or len(query) > 512:
        raise ApiRefused("invalid_field", "Search text may contain up to 512 characters.")
    from grimoire.import_v1 import ImportRefused
    from grimoire.import_v1.authored_scope import campaign_authored_records

    try:
        rows = campaign_authored_records(ctx.store, campaign)
    except ImportRefused as error:
        raise ApiRefused(error.reason, str(error)) from None
    needle = query.strip().casefold()
    if needle:
        rows = [row for row in rows if any(needle in row[key].casefold() for key in ("name", "family", "id"))]
    return {"total": len(rows), "records": rows[offset:offset + limit]}


def _chats(ctx: AdapterContext, args: Mapping[str, object]) -> dict:
    """The library's recent chats grouped by campaign, each campaign's newest first; with ``campaign``, that
    campaign's alone."""
    wanted = _campaign_id(args.get("campaign"))
    # the whole library, not its most recent page (065): a campaign whose chats are all old is still listed, and
    # its hub still finds them
    campaigns: dict[str, dict] = {}
    basis = basis_of(ctx.api)
    for chat in ctx.api.listed_chats(wanted, basis=basis):  # newest activity first, so a campaign's first chat is the one played last
        try:
            campaign = ChatRef.parse(chat["chat"]).campaign_id
        except (ValueError, TypeError, KeyError):
            continue
        if wanted is not None and campaign != wanted:
            continue
        scope = chat.get("scope") or {}
        found = campaigns.setdefault(campaign, {"campaign": campaign, "title": scope.get("title"),
                                                "world": scope.get("world"), "chats": []})
        found["chats"].append({"chat": chat["chat"], "label": chat.get("label"),
                               "name": (chat.get("launch") or {}).get("name"),
                               "problem": chat.get("problem"), "last_activity": chat.get("last_activity"),
                               "cast": [{"role": source["role"], "ref": source["ref"], "name": source.get("name")}
                                        for source in chat.get("sources") or ()
                                        if source.get("role") in CAST_ROLES]})
    if args.get("include_empty") is True:
        index = basis.index
        for ref in index.campaigns():
            cid = ref.campaign_id
            if cid not in campaigns and (wanted is None or wanted == cid):
                scope = index.scope(cid)
                campaigns[cid] = {"campaign": cid, "title": scope.title, "world": scope.world, "chats": []}
    return {"campaigns": [campaigns[name] for name in sorted(campaigns)], "complete": True}


def _relationship_scope(args):
    if args.get("audience") != "director":
        raise ApiRefused("director_only", "Imported relationships are available to the campaign Director.")
    campaign = _campaign_id(args.get("campaign"))
    if campaign is None:
        raise ApiRefused("invalid_field", "Choose an imported campaign.")
    return ScopeRef(campaign)


def _imported_relationships(ctx, args):
    from grimoire.import_v1.relationship_records import actor_token
    from grimoire.import_v1.relationship_view import view
    from grimoire.store import StoreError

    scope = _relationship_scope(args)
    a, b = args.get("a"), args.get("b")
    pair = None
    if a is not None or b is not None:
        if not actor_token(a) or not actor_token(b) or a == b:
            raise ApiRefused("invalid_field", "A history filter needs two distinct V1 actor coordinates.")
        pair = frozenset((a, b))
    try:
        return view(ctx.store, ctx.owner, scope, pair, authority=ctx.authority)
    except (KeyError, OSError, StoreError, TypeError, ValueError) as error:
        raise ApiRefused("relationships_unavailable", "The reviewed relationships are unavailable.") from error


def _imported_relationship_original(ctx, args):
    import base64

    from grimoire.import_v1.relationship_view import original
    from grimoire.store import StoreError
    from grimoire.store.jsonfmt import is_etag

    scope = _relationship_scope(args)
    path, digest = args.get("path"), args.get("sha256")
    if not isinstance(path, str) or not isinstance(digest, str) or not is_etag("sha256:" + digest):
        raise ApiRefused("invalid_field", "Choose a reviewed relationship source edition.")
    try:
        data = original(ctx.store, ctx.owner, scope, path, digest)
        return {"path": path, "sha256": digest, "original": base64.b64encode(data).decode("ascii")}
    except (KeyError, OSError, StoreError, TypeError, ValueError) as error:
        raise ApiRefused("relationship_original_unavailable", "This reviewed original is unavailable.") from error


def _save_imported_relationship(ctx, args):
    from grimoire.import_v1.relationship_view import save
    from grimoire.store import StoreError
    from grimoire.store.jsonfmt import is_etag

    scope = _relationship_scope(args)
    key, expected, a, b, fields = (args.get(field) for field in ("key", "expected", "a_ref", "b_ref", "fields"))
    if (not all(type(value) is str for value in (key, expected, a, b)) or not is_etag(expected)
            or not isinstance(fields, Mapping)):
        raise ApiRefused("invalid_field", "Choose a standing and its two reviewed actor instances before saving.")
    try:
        save(ctx.store, ctx.authority, ctx.handle, ctx.owner, scope, key, expected, a, b, fields)
        return {"saved": True}
    except ApiRefused:
        raise
    except (KeyError, OSError, StoreError, TypeError, ValueError) as error:
        raise ApiRefused("relationships_unavailable", "The reviewed standing could not be saved.") from error


def _fact_scope(args: Mapping[str, object]) -> ScopeRef:
    if args.get("audience") != "director":
        raise ApiRefused("director_required", "Open the Director view to browse imported facts.")
    campaign = _campaign_id(args.get("campaign"))
    if campaign is None:
        raise ApiRefused("invalid_field", "Choose a campaign.")
    return ScopeRef(campaign)


def _facts(ctx: AdapterContext, args: Mapping[str, object]) -> dict:
    from grimoire.import_v1.fact_view import FAILURES, view

    scope = _fact_scope(args)
    limit, offset, query = args.get("limit", 100), args.get("offset", 0), args.get("q", "")
    if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
        raise ApiRefused("invalid_field", "Choose a page size of 1 to 100 and a nonnegative offset.")
    if type(query) is not str or len(query) > 512:
        raise ApiRefused("invalid_field", "Search text may contain up to 512 characters.")
    edition = args.get("edition")
    focus = args.get("focus")
    if edition is not None and (type(edition) is not dict or set(edition) != {"path", "sha256", "revision"}
                                or any(type(value) is not str for value in edition.values())):
        raise ApiRefused("invalid_field", "Choose an approved edition.")
    if focus is not None and (type(focus) is not str or len(focus) != 26):
        raise ApiRefused("invalid_field", "Choose an approved fact.")
    try:
        return view(ctx.store, ctx.owner, scope, query=query, archived=edition, focus=focus, offset=offset, limit=limit)
    except FAILURES as error:
        raise ApiRefused("facts_unavailable", "The campaign's approved facts could not be opened.") from error


def _correct_fact(ctx: AdapterContext, args: Mapping[str, object]) -> dict:
    from grimoire.import_v1.fact_edit import correct
    from grimoire.import_v1.fact_view import FAILURES

    scope = _fact_scope(args)
    try:
        return correct(ctx.store, ctx.handle, ctx.owner, scope, args)
    except ApiRefused:
        raise
    except FAILURES as error:
        raise ApiRefused("facts_unavailable", "The reviewed fact could not be saved.") from error


def _fact_originals(ctx: AdapterContext, args: Mapping[str, object]) -> dict:
    from base64 import b64encode

    from grimoire.import_v1.fact_view import FAILURES, original, originals
    from grimoire.store.jsonfmt import is_etag

    scope = _fact_scope(args)
    path, sha = args.get("path"), args.get("sha256")
    try:
        if path is None and sha is None:
            return {"originals": originals(ctx.store, ctx.owner, scope)}
        if not isinstance(path, str) or not isinstance(sha, str) or not is_etag("sha256:" + sha):
            raise ApiRefused("invalid_field", "Choose an approved original.")
        data = original(ctx.store, ctx.owner, scope, path, sha)
        return {"path": path, "sha256": sha, "original": b64encode(data).decode("ascii")}
    except ApiRefused:
        raise
    except FAILURES as error:
        raise ApiRefused("facts_unavailable", "The exact fact source is unavailable for this campaign.") from error


ADAPTER = Adapter("campaign", owner="113", ops={
    "chats": _chats, "authored_records": _authored_records, "imported_facts": _facts,
    "correct_imported_fact": _correct_fact, "imported_fact_originals": _fact_originals,
    "imported_relationships": _imported_relationships, "imported_relationship_original": _imported_relationship_original,
    "save_imported_relationship": _save_imported_relationship,
    **{name: _op(name) for name in HUB_OPS},
})

__all__ = ["ADAPTER", "HUB_OPS", "hub_of"]
