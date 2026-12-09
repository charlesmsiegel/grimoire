"""Preview and record an imported pack check for the current controller and scene actor."""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import replace
import secrets

from grimoire.adjudication.model import PROSE_MAX
from grimoire.campaignapi import parse
from grimoire.chats.codec import scope_from_payload
from grimoire.core import DIRECTOR
from grimoire.core.identity import SourceRef
from grimoire.mechanics.v1 import dice, outcomes
from grimoire.mechanicsstore.v1_pack import _hash_json, _read, _record, stage_revision
from grimoire.mechanicsstore.v1_rules import check_inputs
from grimoire.mechanicsstore.v1_scene import eligible_checks
from grimoire.mechanicsstore.v1_sheets import authorize_actor_sheet, binding_ref, compiled_rules, resolve_binding, sheet_ref
from grimoire.store import StoreError
from grimoire.store.jsonfmt import thaw
from grimoire.textapi import ApiRefused

from ..campaign import hub_of
from ..prep.common import audience_of, campaign_of, chat_of, segment

_KEYS = {"campaign", "chat", "audience", "actor", "check", "sheet", "request_id", "modifier", "difficulty", "text", "turn"}
_MAX_REVIEWS = 256


def campaign_checks(ctx, campaign, scene, audience):
    """List only the sheeted actors eligible to roll in this view, plus results its reader owns."""
    answer = {"named_checks": [], "named_rolls": [], "rules_problems": [], "campaign_mechanics": None}
    try:
        record = ctx.store.read(campaign).record
        marker = scope_from_payload(campaign, record.schema, record.payload).extras.get("v1_import")
        if not marker or record.owner != ctx.owner:
            return answer
        answer["campaign_mechanics"] = {"setting": "unavailable", "pack": None}
        archive = marker["archive_id"]
        stored = ctx.store.check_source(f"import:{archive}:mechanics")
        if isinstance(stored, str):
            return answer
        manifest = stored.manifest
        if manifest.owner != ctx.owner or manifest.extra.get("rules_archive") != archive:
            raise ValueError("the rules archive owner differs")
        for base, revision in manifest.head_refs().items():
            if base.kind != "rules-roll":
                continue
            data = _read(ctx.store, base.at(revision), base, ctx.owner)
            roll = data["roll"]
            if roll["chat"].split("#")[0] != str(campaign):
                continue
            if audience == "director" or roll["backing"] and roll["backing"]["by"] == ctx.owner:
                answer["named_rolls"].append(thaw(roll))
        binding = binding_ref(archive, str(campaign))
        if f"{binding.kind}/{binding.entity_id}" not in manifest.heads:
            return answer
        cache = {}
        current = resolve_binding(ctx.store, archive, str(campaign), owner=ctx.owner, cache=cache)
        answer["campaign_mechanics"] = {"setting": current["setting"], "pack": current["pack"]}
        if scene is None:
            return answer
        if not current["pack"]:
            answer["rules_problems"].extend(current.get("errors", ()))
            return answer
        rules = compiled_rules(ctx.store, current["pack"], ctx.owner, cache)
        for actor in scene.on_stage:
            controller = scene.controller(actor)
            if controller != ctx.owner and not (controller == DIRECTOR and audience == "director"):
                continue
            entity = ctx.store.read(actor).envelope
            coordinates = entity.payload.get("v1", {}).get("ref")
            if not isinstance(coordinates, str) or coordinates.count("/") != 1:
                continue
            kind, holder = coordinates.split("/")
            base = sheet_ref(archive, str(campaign), kind, holder, None)
            head = manifest.heads.get(f"{base.kind}/{base.entity_id}")
            if head is None:
                continue
            pin = base.at(head)
            try:
                sheet = authorize_actor_sheet(ctx.store, pin, actor, owner=ctx.owner, cache=cache)["sheet"]
            except (ValueError, KeyError, StoreError) as error:
                answer["rules_problems"].append(str(error))
                continue
            checks = eligible_checks(rules, sheet)
            if checks:
                answer["named_checks"].append({"actor": str(actor), "name": scene.names.get(actor) or holder,
                                               "sheet": str(pin), "yours": controller == ctx.owner, "checks": checks})
    except (ValueError, KeyError, StoreError) as error:
        answer["rules_problems"].append(str(error))
    return answer


def _coordinates(ctx, args):
    campaign = campaign_of(args)
    chat = chat_of(args, campaign)
    actor = parse.actor_of(args.get("actor"), "actor", campaign.campaign_id)
    pin = SourceRef.parse(args.get("sheet"))
    source = ctx.store.read(campaign).record
    marker = scope_from_payload(campaign, source.schema, source.payload).extras.get("v1_import")
    if not marker or source.owner != ctx.owner or pin.source != f"import:{marker['archive_id']}:mechanics":
        raise ValueError("choose a sheet from this campaign's original archive")
    if not pin.pinned or pin.kind != "rules-sheet":
        raise ValueError("choose the exact reviewed sheet revision")
    request = segment(args, "request_id")
    return chat, actor, pin, SourceRef(pin.source, "rules-roll", "r-" + _hash_json([str(campaign), request])[:24])


def _receipt(ctx, base):
    source = ctx.store.read_source(base.source)
    head = source.manifest.heads.get(f"{base.kind}/{base.entity_id}")
    if head is not None:
        return source, _read(ctx.store, base.at(head), base, ctx.owner)
    if ctx.store.check_definition(base) != "missing_entity":
        raise ValueError("the recorded check has no current head")
    return source, None


def _intent(ctx, args, chat, actor, pin):
    scene = hub_of(ctx).runner.open(chat)
    if actor not in scene.on_stage:
        raise ValueError("the requested actor is outside this scene")
    controller = scene.controller(actor)
    audience = audience_of(args)
    if controller == DIRECTOR and audience == "director":
        if args.get("text") is not None or args.get("turn") is not None:
            raise ValueError("a director's check cannot claim a player's action")
        backing = None
    elif controller == ctx.owner:
        text = args.get("text")
        if not isinstance(text, str) or not text.strip() or len(text) > PROSE_MAX:
            raise ValueError("provide the player's action for this check")
        turn = args.get("turn") or (scene.records[-1].turn_id if scene.records else None)
        if turn is None or not any(row.turn_id == turn for row in scene.records):
            raise ValueError("the player's action needs a turn in this chat")
        backing = {"turn": turn, "text": text, "by": ctx.owner}
    else:
        raise ValueError("this view does not control the requested actor")
    name = args.get("check")
    modifier = args.get("modifier", 0)
    difficulty = args.get("difficulty")
    if not isinstance(name, str) or type(modifier) is not int or difficulty is not None and type(difficulty) is not int:
        raise ValueError("provide a check id and whole-number modifier and difficulty")
    cache = {}
    detail = authorize_actor_sheet(ctx.store, pin, actor, owner=ctx.owner, cache=cache)
    rules = compiled_rules(ctx.store, detail["pack"], ctx.owner, cache)
    notation, dc, mod = check_inputs(rules, name, detail["sheet"], modifier=modifier, difficulty=difficulty)
    return {"chat": str(chat), "actor": str(actor), "controller": controller, "backing": backing,
            "pack": detail["pack"], "sheet": str(pin), "check": name, "modifier": mod, "difficulty": dc,
            "notation": notation}, rules


def _pending(ctx):
    held = getattr(ctx.api, "_imported_check_reviews", None)
    if held is None:
        ctx.api._imported_check_reviews = held = OrderedDict()
    return held


def named_roll(ctx, args, draw=None):
    try:
        allowed = _KEYS if draw is None else _KEYS | {"review"}
        if args.keys() - allowed:
            raise ValueError("unrecognized named check fields")
        chat, actor, pin, address = _coordinates(ctx, args)
        requested = _hash_json({key: value for key, value in args.items() if key != "review"})
        token = args.get("review")
        with ctx.store.read_pass():
            source, previous = _receipt(ctx, address)
            if previous is not None:
                if previous["requested"] != requested or draw is not None and previous["review"] != token:
                    raise ValueError("this request id already belongs to another reviewed check")
                result = thaw(previous["roll"])
                if draw is None:
                    return {"plan": {**result, "review": previous["review"], "recorded": True}}
                return {"roll": result, "done": {"drawn": False}}
            intent, rules = _intent(ctx, args, chat, actor, pin)
            digest = _hash_json([requested, intent])
            held = _pending(ctx)
            if draw is None:
                token = secrets.token_urlsafe(24)
                held[token] = digest
                if len(held) > _MAX_REVIEWS:
                    held.popitem(last=False)
                return {"plan": {**intent, "review": token, "recorded": False}}
            if not isinstance(token, str) or held.get(token) != digest:
                raise ValueError("the named check has no matching current review")
            result = dice.resolve(intent["notation"], draw)
            tier, warnings = outcomes.evaluate_tier(rules["checks"][intent["check"]], rules["checks"].get("_defaults", {}),
                                                    outcomes.roll_scope(result))
            roll = {**intent, "request_id": args["request_id"], "result": result, "outcome": tier or result["outcome"],
                    "tier": tier, "warnings": warnings}
            record = _record(address, {"requested": requested, "review": token, "roll": roll}, ctx.owner)
            txn = ctx.store.transaction()
            heads = dict(source.manifest.heads)
            stage_revision(ctx.store, txn, heads, record, ctx.owner)
            txn.put(replace(source.manifest, heads=heads), source.etag)
            txn.commit(ctx.handle)
            held.pop(token, None)
            return {"roll": roll, "done": {"drawn": True}}
    except (KeyError, TypeError, ValueError, StoreError) as error:
        raise ApiRefused("named_check_unavailable", str(error)) from error
