"""A protected response scene retains its underlying chat type while released writers refuse it."""
from __future__ import annotations

NORMAL = "grimoire.chat/1"
RECOVERED = "grimoire.v1-recovered-chat/1"
PLAYABLE_CHOICES = "grimoire.v1-response-chat/1"
RECOVERED_CHOICES = "grimoire.v1-response-recovered/1"
PLAYABLE_KNOWLEDGE = "grimoire.v1-knowledge-chat/1"
RECOVERED_KNOWLEDGE = "grimoire.v1-knowledge-recovered/1"
PLAYABLE_REPLAY = "grimoire.v1-replay-chat/1"
RECOVERED_REPLAY = "grimoire.v1-replay-recovered/1"
PLAYABLE_REPLAY_KNOWLEDGE = "grimoire.v1-replay-knowledge-chat/1"
RECOVERED_REPLAY_KNOWLEDGE = "grimoire.v1-replay-knowledge-recovered/1"
KNOWLEDGE_BINDING = "v1_knowledge"


def base_schema(schema):
    if schema in (PLAYABLE_CHOICES, PLAYABLE_KNOWLEDGE, PLAYABLE_REPLAY, PLAYABLE_REPLAY_KNOWLEDGE):
        return NORMAL
    if schema in (RECOVERED_CHOICES, RECOVERED_KNOWLEDGE, RECOVERED_REPLAY, RECOVERED_REPLAY_KNOWLEDGE):
        return RECOVERED
    return schema


def protected_schema(schema):
    if schema == NORMAL:
        return PLAYABLE_CHOICES
    if schema == RECOVERED:
        return RECOVERED_CHOICES
    return schema


def knowledge_protected(schema):
    return schema in (PLAYABLE_KNOWLEDGE, RECOVERED_KNOWLEDGE, PLAYABLE_REPLAY_KNOWLEDGE, RECOVERED_REPLAY_KNOWLEDGE)


def replay_protected(schema):
    return schema in (PLAYABLE_REPLAY, RECOVERED_REPLAY, PLAYABLE_REPLAY_KNOWLEDGE, RECOVERED_REPLAY_KNOWLEDGE)


def replay_schema(schema):
    base = base_schema(schema)
    if base == NORMAL:
        return PLAYABLE_REPLAY_KNOWLEDGE if knowledge_protected(schema) else PLAYABLE_REPLAY
    if base == RECOVERED:
        return RECOVERED_REPLAY_KNOWLEDGE if knowledge_protected(schema) else RECOVERED_REPLAY
    raise ValueError("Only an imported scene can carry V1 replay protection.")


def knowledge_schema(schema):
    if base_schema(schema) == NORMAL:
        return PLAYABLE_REPLAY_KNOWLEDGE if replay_protected(schema) else PLAYABLE_KNOWLEDGE
    if base_schema(schema) == RECOVERED:
        return RECOVERED_REPLAY_KNOWLEDGE if replay_protected(schema) else RECOVERED_KNOWLEDGE
    raise ValueError("Only an imported scene can carry V1 knowledge protection.")


def carry_protection(schema, wanted):
    if knowledge_protected(schema):
        wanted = knowledge_schema(wanted)
    if replay_protected(schema):
        return replay_schema(wanted)
    if schema != base_schema(schema):
        return protected_schema(wanted)
    return wanted
