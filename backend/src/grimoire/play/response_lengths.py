"""Prepare and recheck response ceilings for ordinary scene requests."""

from contextlib import contextmanager
from dataclasses import replace

from grimoire.context.model import estimate_tokens
from grimoire.generation import GenerationError, NpcBrief
from grimoire.response_lengths.drift import WINDOW, correction, native_window
from grimoire.response_lengths.library import ResponseLengthsUnavailable, imported_preferences

from .imported_response_drift import imported_windows
from .scene import _refuse


def _windows(store, chat, owner, turns, speakers):
    recent = {actor: native_window(turns, actor) for actor in speakers}
    older = imported_windows(store, chat, owner,
                             {actor: WINDOW - len(items) for actor, items in recent.items() if len(items) < WINDOW})
    return {actor: (*older.get(actor, ()), *items) for actor, items in recent.items()}


class ResponseGuidance:
    def __init__(self, approved, windows, opening, budget):
        self.approved = approved
        self.windows = windows
        self.opening = opening
        self.budget = budget

    def _text(self, actor):
        active = self.approved
        phase = active.targets.opening if self.opening and actor is None else active.targets.continuation
        rules = []
        if active.show_budget:
            unit = "paragraph" if phase.paragraphs.count == 1 else "paragraphs"
            rules.append(f"At most {phase.words.count} words and {phase.paragraphs.count} {unit}.")
        reminder = correction(self.windows.get(actor, ()), active.targets.continuation)
        if reminder:
            rules.append(reminder)
        return "\n\n" + "\n\n".join(rules) if rules else ""

    def reserve(self, budget, actor):
        tokens = estimate_tokens(self._text(actor))
        remaining = budget.max_tokens - tokens
        if remaining < 1:
            raise GenerationError("budget_too_small", "The approved prompt budget cannot hold the response ceiling.")
        if not tokens:
            return budget
        lanes = tuple((lane, min(cap, remaining)) for lane, cap in budget.lane_caps)
        return replace(budget, max_tokens=remaining, lane_caps=lanes)

    def __call__(self, messages, brief):
        actor = brief.actor if isinstance(brief, NpcBrief) else None
        extra = self._text(actor)
        if not extra:
            return messages
        role, system = messages[0]
        actual = ((role, system + extra), *messages[1:])
        full_budget = brief.standing.budget if brief.standing is not None else None
        if full_budget is None:
            full_budget = self.budget
        if full_budget is not None and sum(estimate_tokens(value) + 4 for _, value in actual) > full_budget:
            raise GenerationError("budget_too_small", "The approved prompt budget cannot hold the response ceiling.")
        return actual


def generation_options(store, chat, owner, turn, *, opening, speakers, turns, current_turns, budget):
    try:
        prepared = imported_preferences(store, chat, owner, turn=turn)
    except ResponseLengthsUnavailable as error:
        raise _refuse(error.reason, str(error)) from error
    windows = {} if opening or prepared is None else _windows(store, chat, owner, turns, speakers)

    @contextmanager
    def guard(actor):
        with store.read_pass():
            try:
                latest = imported_preferences(store, chat, owner, turn=turn)
            except ResponseLengthsUnavailable as error:
                raise _refuse(error.reason, str(error)) from error
            if latest != prepared:
                raise _refuse("response_lengths_changed", "The response preferences changed before sending.")
            if actor in windows:
                before = windows[actor]
                current = _windows(store, chat, owner, current_turns(), (actor,))[actor]
                target = prepared.targets.continuation
                if before != current and (correction(before, target) or correction(current, target)):
                    raise _refuse("response_lengths_changed", "The response length evidence changed before sending.")
            yield

    guidance = ResponseGuidance(prepared, windows, opening, budget) if prepared is not None else None
    return {"response_guidance": guidance, "ordinary_send_guard": guard}
