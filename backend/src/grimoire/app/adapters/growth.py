"""089's explicitly authorized fictional ability learning commands."""

from collections.abc import Mapping

from grimoire.app.adapter import Adapter, AdapterContext
from grimoire.campaignapi import parse
from grimoire.character_growth import GrowthLibrary, GrowthRefused
from grimoire.core.entity import EntityError
from grimoire.core.entity_codec import ability_from_payload
from grimoire.core.identity import ChatRef, InstanceRef
from grimoire.textapi import ApiRefused


def _selection(args: Mapping[str, object]) -> tuple[ChatRef, InstanceRef, str]:
    chat = parse.chat_of(args)
    return chat, parse.actor_of(args.get("actor"), "actor", chat.campaign_id), parse.field(args, "audience", str)


def _inspect(ctx: AdapterContext, args: Mapping[str, object]) -> dict:
    try:
        return GrowthLibrary(ctx.runner, ctx.handle).inspect(*_selection(args))
    except GrowthRefused as error:
        raise ApiRefused(error.reason, str(error)) from None


def _learn(ctx: AdapterContext, args: Mapping[str, object]) -> dict:
    selection = _selection(args)
    ability = parse._build(lambda: ability_from_payload(args.get("ability")), "ability")
    history = parse.field(args, "history", str)
    expected = parse.field(args, "expected", str)
    basis = parse.field(args, "basis", str)
    try:
        return GrowthLibrary(ctx.runner, ctx.handle).learn(*selection, ability=ability, history=history,
                                                          expected=expected, basis=basis)
    except (GrowthRefused, EntityError) as error:
        raise ApiRefused(error.reason, str(error)) from None


ADAPTER = Adapter("growth", owner="089", ops={"inspect": _inspect, "learn": _learn})
