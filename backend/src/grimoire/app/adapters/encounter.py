"""Sprint 090's admitted tactical encounter operations."""

from collections.abc import Mapping

from grimoire.app.adapter import Adapter, AdapterContext
from grimoire.campaignapi import parse
from grimoire.core.identity import ChatRef
from grimoire.encounters import MAX_SEATS, MIN_SEATS, operation_id
from grimoire.encounterstore import EncounterLibrary
from grimoire.store.jsonfmt import is_etag
from grimoire.textapi import ApiRefused

_INSPECT = {"chat", "audience"}
_MUTATION = _INSPECT | {"operation", "expected"}


def _selection(args: Mapping[str, object], allowed: set[str]) -> tuple[ChatRef, str]:
    if args.keys() - allowed:
        raise ApiRefused("invalid_field", "This encounter command contains an unexpected field.")
    return parse.chat_of(args), parse.field(args, "audience", str)


def _mutation(args: Mapping[str, object]) -> dict:
    operation = parse.field(args, "operation", str)
    parse._build(lambda: operation_id(operation), "operation")
    expected = parse.field(args, "expected", str)
    if not is_etag(expected):
        raise ApiRefused("invalid_field", "A decision needs the reviewed native chat revision.")
    return {"operation": operation, "expected": expected}


def _inspect(ctx: AdapterContext, args: Mapping[str, object]) -> dict:
    selection = _selection(args, _INSPECT)
    return parse._build(lambda: EncounterLibrary(ctx.runner, ctx.handle).inspect(*selection), "encounter")


def _start(ctx: AdapterContext, args: Mapping[str, object]) -> dict:
    chat, audience = _selection(args, _MUTATION | {"module", "participants"})
    fields = _mutation(args)
    module = parse.field(args, "module", str)
    items = parse.field(args, "participants", list)
    if not MIN_SEATS <= len(items) <= MAX_SEATS:
        raise ApiRefused("invalid_field", "Choose two to four participants.")
    participants = tuple(parse.actor_of(item, "participant", chat.campaign_id) for item in items)
    library = EncounterLibrary(ctx.runner, ctx.handle)
    return parse._build(lambda: library.start(chat, audience, module=module, participants=participants, **fields),
                        "encounter")


def _act(ctx: AdapterContext, args: Mapping[str, object]) -> dict:
    chat, audience = _selection(args, _MUTATION | {"kind", "actor", "target"})
    fields = _mutation(args)
    kind = parse.field(args, "kind", str)
    actor = parse.actor_of(args.get("actor"), "actor", chat.campaign_id)
    target = args.get("target")
    target = None if target is None else parse.actor_of(target, "target", chat.campaign_id)
    library = EncounterLibrary(ctx.runner, ctx.handle)
    return parse._build(lambda: library.act(chat, audience, kind=kind, actor=actor, target=target, **fields),
                        "encounter")


def _abort(ctx: AdapterContext, args: Mapping[str, object]) -> dict:
    selection = _selection(args, _MUTATION)
    fields = _mutation(args)
    return parse._build(lambda: EncounterLibrary(ctx.runner, ctx.handle).abort(*selection, **fields), "encounter")


ADAPTER = Adapter("encounter", owner="090", ops={"inspect": _inspect, "start": _start, "act": _act, "abort": _abort})
