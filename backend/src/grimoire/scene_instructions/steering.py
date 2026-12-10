"""Scene-owned reroll and continuation guidance in its original order."""
from __future__ import annotations

import json

from grimoire.scene_material import read_file
from grimoire.scene_responses.library import source_files
from .records import Field, InstructionRefused


def steering_field(store, history, owner):
    path = history.source.path[:-3] + ".steering.json"
    pin = source_files(store, history, owner).get(path)
    entries = []
    if pin is not None:
        try:
            raw = json.loads(read_file(store, pin, owner))
            if not isinstance(raw, dict) or not isinstance(raw.get("entries"), list):
                raise ValueError
        except (UnicodeError, ValueError, RecursionError) as error:
            raise InstructionRefused("unreadable_steering", "The reviewed original has an unreadable steering log.") from error
        entries = [e for e in raw["entries"] if isinstance(e, dict) and isinstance(e.get("text"), str) and e["text"]]
    return Field(history.source.archive_id, str(history.ref), "steering", history.source.scene_id or history.source.path,
                 str(pin) if pin else str(history.source.original_ref(history.ref)), entries)


def validate_entries(entries):
    if not isinstance(entries, list) or not all(isinstance(e, dict) and isinstance(e.get("text"), str)
                                                and e["text"].strip() for e in entries):
        raise InstructionRefused("invalid_field", "Each steering entry needs text.")
    return entries


def appended(entries, text, created):
    hint = text.strip()[:500] if isinstance(text, str) else ""
    if not hint or (entries and entries[-1]["text"] == hint):
        return entries
    return [*entries, {"text": hint, "created": created}][-100:]
