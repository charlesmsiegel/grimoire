"""A protected response scene retains its underlying chat type while released writers refuse it."""
from __future__ import annotations

NORMAL = "grimoire.chat/1"
RECOVERED = "grimoire.v1-recovered-chat/1"
PLAYABLE_CHOICES = "grimoire.v1-response-chat/1"
RECOVERED_CHOICES = "grimoire.v1-response-recovered/1"


def base_schema(schema):
    if schema == PLAYABLE_CHOICES:
        return NORMAL
    if schema == RECOVERED_CHOICES:
        return RECOVERED
    return schema


def protected_schema(schema):
    if schema == NORMAL:
        return PLAYABLE_CHOICES
    if schema == RECOVERED:
        return RECOVERED_CHOICES
    return schema
