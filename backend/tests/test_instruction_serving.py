"""The serving adapter preserves inline system roles and charges only eligible authorized attempts."""
import json
import pytest
from grimoire.providers import ChatMessage, ModelRequest, ProviderEndpoint, ProviderRegistry
from test_providers_adapter import World, PRIMARY, BACKUP, reply


@pytest.mark.parametrize("routes, expected", [((PRIMARY,), "refused"), ((PRIMARY, BACKUP), "accepted")])
def test_inline_note_requires_a_capable_serving_route(monkeypatch, routes, expected):
    import test_providers_adapter as original
    registry = ProviderRegistry([ProviderEndpoint("primary", "https://one.example/v1", protocol="anthropic_messages"),
                                ProviderEndpoint("backup", "https://two.example/v1")])
    monkeypatch.setattr(original, "registry", lambda: registry)
    world = World([reply()], attempts=len(routes))
    messages = tuple(ChatMessage(*m) for m in (("system", "Facts"), ("user", "Player."),
                                                ("system", "An author note."), ("user", "Reply.")))
    result = world.adapter.execute(world.meter, world.call, ModelRequest(messages, 64), routes, world.handle)
    assert result.status == expected
    if expected == "refused":
        assert result.refusal_reason == "unsupported_instruction_placement"
        assert not world.transport.sends and not world.meter.ledger.attempts
    else:
        assert len(world.transport.sends) == len(world.meter.ledger.attempts) == 1
        sent = world.transport.sends[0]
        assert sent.url.startswith("https://two.example/")
        assert json.loads(sent.body)["messages"] == [{"role":m.role,"content":m.content} for m in messages]
