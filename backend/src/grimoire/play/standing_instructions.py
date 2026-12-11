"""Resolve standing direction for one actual call, from the canonical scene before the hearing filter."""
from __future__ import annotations

import re
from dataclasses import replace
from collections.abc import Mapping

from grimoire.context.model import estimate_tokens
from grimoire.history_original import OriginalUnavailable
from grimoire.scene import SceneRefused
from grimoire.scene_instructions.composition import instructions, note_turn
from grimoire.scene_instructions.layout import describe
from grimoire.scene_instructions.records import InstructionRefused
from grimoire.scene_instructions.standing import cadence_basis, resolved
from grimoire.store import RecordNotFound
from .historical_pages import history_record


def fresh_instructions(runner, scene, turns, actor=None, *, opener=False):
    current = runner.store.read(scene.chat)
    history = history_record(current.record, scene.chat)
    if history is None and not current.record.extra.get("scope_instructions"):
        return None
    actor_ref = None
    if actor is not None and history is not None:
        try:
            meta = runner.store.read(actor).envelope.payload.get("v1", {})
        except RecordNotFound:
            meta = {}
        if isinstance(meta, Mapping) and any(a.ref == meta.get("ref") and a.member and a.availability == "available"
                                            for a in history.appearances):
            actor_ref = meta["ref"]
    try:
        if history is None:
            from grimoire.scene_instructions.scoped import scope_defaults
            values = scope_defaults(runner.store, current.record.owner, scene.chat.campaign_id, actor)
        else:
            values = resolved(runner.store, history, current.record, current.record.owner, actor_ref)
        if not any(values.values()):
            return None
        players = [scene.names.get(a, a.instance_id) for a in scene.cast if scene.controller(a)
                   and scene.controller(a).startswith("human:")]
        name = scene.names.get(actor, "") if actor else ""
        macros = {"char": name, "user": ", ".join(players)}
        def expand(text):
            return re.sub(r"\{\{(char|user)\}\}", lambda m: macros[m[1].lower()] or m[0], text, flags=re.IGNORECASE)
        values = {k: ({**v, "text": expand(v["text"])} if isinstance(v, dict) else expand(v) if isinstance(v, str)
                      else v) for k, v in values.items()}
        count = 0
        if not opener and any(isinstance(v, dict) and v.get("every", 1) > 1 for v in values.values()):
            posts, omissions = cadence_basis(runner.store, history, current.record, current.record.owner, values)
            values = {k:v for k,v in values.items() if k not in omissions}
            count = note_turn(posts) + sum(len(t.posts) for t in turns)
        order = ("world_default", "campaign_default", "focus")
        if history is not None:
            layout = describe(runner.store, history, current.record, current.record.owner)
            order = tuple(row["level"] for row in layout["sections"] if row["enabled"])
        result = instructions(values, name, count, order=order)
        if runner.budget is not None and estimate_tokens("\n".join((*result.sections, *(s for _, s in result.notes)))) > runner.budget.max_tokens:
            raise InstructionRefused("budget_too_small", "The approved input budget cannot hold the standing instructions.")
        return replace(result, budget=runner.budget.max_tokens) if runner.budget is not None else result
    except (InstructionRefused, OriginalUnavailable) as error:
        raise SceneRefused(getattr(error, "reason", "instruction_unavailable"), str(error)) from error
