"""Sprint 093's director-only inspection of this session's actual NPC requests."""

from collections.abc import Mapping

from grimoire.app.adapter import Adapter, AdapterContext
from grimoire.campaignapi import parse
from grimoire.core.identity import ChatRef, TurnRef
from grimoire.ledgers import DurableAuthority
from grimoire.prompthistory import (
    CaptureRef, HistoryRefused, PromptHistory, current_history, native_chat_creation, native_turns,
)
from grimoire.scene.model import MAX_TAKES
from grimoire.textapi import ApiRefused

_BASE = {"chat", "audience"}


def _selected(args: Mapping[str, object], extra: set[str]) -> tuple[PromptHistory, ChatRef]:
    if args.get("audience") != "director":
        raise ApiRefused("not_authorized", "Historical prompts are available to the admitted director.")
    if args.keys() != _BASE | extra:
        raise ApiRefused("invalid_field", "Supply the fields for this history operation.")
    session = current_history()
    if session is None:
        raise ApiRefused("history_unavailable", "This app session has no prompt history.")
    return session, parse.chat_of(args)


def _native_owner(ctx: AdapterContext) -> None:
    authority, handle = ctx.authority, ctx.handle
    if (not isinstance(authority, DurableAuthority) or not authority.usable or not authority.issued(handle)
            or not handle.trusted or handle.principal not in authority.owners):
        raise ApiRefused("not_authorized", "Historical prompts are available to the admitted director.")


def _admit(ctx: AdapterContext, args: Mapping[str, object]) -> dict:
    session, chat = _selected(args, set())
    with ctx.store.lock:
        _native_owner(ctx)
        creation = native_chat_creation(ctx.store, chat)
        return {"chat": str(chat), "enabled": session.admit(chat, creation)}


def _configure(_ctx: AdapterContext, args: Mapping[str, object]) -> dict:
    session, chat = _selected(args, {"enabled"})
    return {"chat": str(chat), "enabled": session.configure(chat, parse.field(args, "enabled", bool))}


def _view(ctx: AdapterContext, session: PromptHistory, chat: ChatRef, ref: CaptureRef | None = None) -> dict:
    with ctx.store.lock:
        _native_owner(ctx)
        creation = native_chat_creation(ctx.store, chat)
        ticket = session.ticket(chat, creation)
        turns = native_turns(ctx.runner.scenes, chat) if ticket is not None else {}
        return session.project(chat, creation, ticket, turns, ref)


def _list(ctx: AdapterContext, args: Mapping[str, object]) -> dict:
    session, chat = _selected(args, set())
    return _view(ctx, session, chat)


def _read(ctx: AdapterContext, args: Mapping[str, object]) -> dict:
    session, chat = _selected(args, {"turn", "take", "actor", "call"})
    turn = parse.parsed(TurnRef.parse, args.get("turn"), "turn")
    actor = parse.actor_of(args.get("actor"), "actor", chat.campaign_id)
    take = parse.field(args, "take", int)
    call = parse.field(args, "call", str)
    if not 1 <= take <= MAX_TAKES or not 1 <= len(call) <= 512 or turn.campaign_id != chat.campaign_id:
        raise ApiRefused("invalid_field", "Choose the exact historical NPC call reference.")
    return _view(ctx, session, chat, CaptureRef(turn, take, actor, call))


def _handler(call):
    def run(ctx: AdapterContext, args: Mapping[str, object]) -> dict:
        try:
            return call(ctx, args)
        except HistoryRefused as error:
            raise ApiRefused(error.reason, str(error)) from None
    return run


ADAPTER = Adapter("prompt_history", owner="093", ops={"admit": _handler(_admit), "configure": _handler(_configure),
                                                    "list": _handler(_list), "read": _handler(_read)},
                  unlocked=frozenset({"configure"}))
