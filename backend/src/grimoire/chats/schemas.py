"""A protected response scene retains its underlying chat type while released writers refuse it."""
from __future__ import annotations

NORMAL = "grimoire.chat/1"
RECOVERED = "grimoire.v1-recovered-chat/1"
PLAYABLE_CHOICES = "grimoire.v1-response-chat/1"
RECOVERED_CHOICES = "grimoire.v1-response-recovered/1"
PLAYABLE_KNOWLEDGE = "grimoire.v1-knowledge-chat/1"
RECOVERED_KNOWLEDGE = "grimoire.v1-knowledge-recovered/1"
KNOWLEDGE_BINDING = "v1_knowledge"


def base_schema(schema):
    if schema in (PLAYABLE_CHOICES, PLAYABLE_KNOWLEDGE):
        return NORMAL
    if schema in (RECOVERED_CHOICES, RECOVERED_KNOWLEDGE):
        return RECOVERED
    return schema


def protected_schema(schema):
    if schema == NORMAL:
        return PLAYABLE_CHOICES
    if schema == RECOVERED:
        return RECOVERED_CHOICES
    return schema


def knowledge_protected(schema):
    return schema in (PLAYABLE_KNOWLEDGE, RECOVERED_KNOWLEDGE)


def knowledge_schema(schema):
    if base_schema(schema) == NORMAL:
        return PLAYABLE_KNOWLEDGE
    if base_schema(schema) == RECOVERED:
        return RECOVERED_KNOWLEDGE
    raise ValueError("Only an imported scene can carry V1 knowledge protection.")


def carry_protection(schema, wanted):
    if knowledge_protected(schema):
        return knowledge_schema(wanted)
    if schema != base_schema(schema):
        return protected_schema(wanted)
    return wanted
