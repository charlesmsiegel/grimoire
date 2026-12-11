"""Place scoped author direction at role boundaries in the audible part of a scene."""
from __future__ import annotations

from dataclasses import dataclass
from itertools import groupby


@dataclass(frozen=True)
class Instructions:
    sections: tuple[str, ...]
    notes: tuple[tuple[int, str], ...]
    budget: int | None = None


def normalized_note(raw):
    if not isinstance(raw, dict) or not isinstance(raw.get("text"), str) or not raw["text"].strip():
        return None
    def number(name, low, default):
        n = raw.get(name)
        return min(max(n, low), 50) if type(n) is int else default
    return {"text": raw["text"][:2000], "depth": number("depth", 0, 4), "every": number("every", 1, 1)}


def note_turn(posts):
    return sum(p.get("role") == "user" or p.get("kind") == "note" for p in posts)


def instructions(values, actor, turn, *, order=("world_default", "campaign_default", "focus")):
    labels = {"world_default":"World default prompt", "campaign_default":"Campaign default prompt", "focus":"Scene focus"}
    # Author direction describes writing intent. Giving it to a writer cannot confer in-world knowledge.
    sections = tuple("# " + labels[k] + "\n" + values[k] for k in order if k in labels and values.get(k))
    notes = []
    for level in ("campaign_note", "scene_note", "character_note"):
        note = normalized_note(values.get(level))
        if not note or (level == "character_note" and not actor):
            continue
        if (turn and turn % note["every"] == 0) or (not turn and note["every"] == 1):
            title = "Author's note for " + actor if level == "character_note" else "Author's note"
            notes.append((note["depth"], "[" + title + ": " + note["text"] + "]"))
    return Instructions(sections, tuple(notes))


def inject(history, notes):
    positions = {}
    for depth, text in notes:
        if depth == 0:
            index = len(history)
        else:
            target = max(0, len(history) - depth)
            index = next((i for i in range(target, -1, -1) if i < len(history) and history[i][0] == "user"
                          and (i == 0 or history[i-1][0] != "user")), 0)
        positions.setdefault(index, []).append(("system", text))
    result = []
    for index, (role, rows) in _runs(history):
        result.extend(positions.get(index, ()))
        result.append((role, "\n".join(text for _, text in rows)))
    result.extend(positions.get(len(history), ()))
    return tuple(result)


def _runs(history):
    start = 0
    for role, rows in groupby(history, key=lambda row: row[0]):
        collected = list(rows)
        yield start, (role, collected)
        start += len(collected)


def compose(values, actor, history, turn):
    applied = instructions(values, actor, turn)
    return "\n\n".join(applied.sections), inject(history, applied.notes)
