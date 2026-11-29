"""Sprint 092's fixed-answer investigation operations for an admitted library."""

from collections.abc import Mapping

from grimoire.app.adapter import Adapter, AdapterContext
from grimoire.campaignapi import parse
from grimoire.core.identity import ChatRef, InstanceRef
from grimoire.mysteries import METHODS, MysteryRefused
from grimoire.mysterystore import RECEIPT, MysteryLibrary
from grimoire.textapi import ApiRefused

_BASE = {"chat", "audience"}
_TABLE = _BASE | {"actor"}


def _fields(args: Mapping[str, object], expected: set[str]) -> None:
    if args.keys() != expected:
        raise ApiRefused("invalid_field", "Supply the fields for this mystery operation.")


def _actor(args: Mapping[str, object], chat: ChatRef, field: str) -> InstanceRef:
    return parse.actor_of(args.get(field), field, chat.campaign_id)


def _selection(args: Mapping[str, object], fields: set[str]) -> tuple[ChatRef, InstanceRef]:
    _fields(args, _TABLE | fields)
    if args["audience"] != "table":
        raise ApiRefused("not_authorized", "Choose your current on-stage table actor.")
    chat = parse.chat_of(args)
    return chat, _actor(args, chat, "actor")


def _inspect(ctx: AdapterContext, args: Mapping[str, object]) -> dict:
    audience = parse.field(args, "audience", str)
    _fields(args, _TABLE if audience == "table" else _BASE)
    chat = parse.chat_of(args)
    actor = _actor(args, chat, "actor") if audience == "table" else None
    return MysteryLibrary(ctx.runner, ctx.handle).inspect(chat, audience, actor)


def _seal(ctx: AdapterContext, args: Mapping[str, object]) -> dict:
    _fields(args, _BASE | {"expected", "case"})
    return MysteryLibrary(ctx.runner, ctx.handle).seal(
        parse.chat_of(args), parse.field(args, "audience", str), parse.field(args, "expected", str),
        parse.field(args, "case", dict))


def _investigate(ctx: AdapterContext, args: Mapping[str, object]) -> dict:
    chat, actor = _selection(args, {"method", "subject"})
    method = parse.field(args, "method", str)
    if method not in METHODS:
        raise ApiRefused("invalid_field", "Choose a supported investigative method.")
    subject = _actor(args, chat, "subject")
    return MysteryLibrary(ctx.runner, ctx.handle).investigate(chat, actor, (method, subject))


def _deduce(ctx: AdapterContext, args: Mapping[str, object]) -> dict:
    chat, actor = _selection(args, {"suspect", "window", "receipts"})
    suspect = _actor(args, chat, "suspect")
    window = parse.field(args, "window", str)
    receipts = parse.field(args, "receipts", list)
    if len(receipts) > 18:
        raise ApiRefused("invalid_field", "Submit at most eighteen distinct clue receipts.")
    if any(type(receipt) is not str or RECEIPT.fullmatch(receipt) is None for receipt in receipts):
        raise ApiRefused("unheld_clue", "Use only clues this actor has observed in this case.")
    if len(set(receipts)) != len(receipts):
        raise ApiRefused("invalid_field", "Submit distinct clue receipts.")
    return MysteryLibrary(ctx.runner, ctx.handle).deduce(chat, actor, (suspect, window), tuple(receipts))


def _handler(call):
    def run(ctx: AdapterContext, args: Mapping[str, object]) -> dict:
        try:
            return call(ctx, args)
        except MysteryRefused as error:
            raise ApiRefused(error.reason, str(error)) from None
    return run


ADAPTER = Adapter("mystery", owner="092", ops={"inspect": _handler(_inspect), "seal": _handler(_seal),
                                              "investigate": _handler(_investigate), "deduce": _handler(_deduce)})
