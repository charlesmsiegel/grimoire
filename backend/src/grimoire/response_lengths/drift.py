"""Measure the recent eligible contributions to one response voice."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from hashlib import sha256

from grimoire.core.inference import InferenceStage

from .values import PhaseTargets


KEPT_ORIGINS = "response_length_kept_origins"
WINDOW = 3
_ROLL = re.compile(r"```[ \t]*roll\b.*?(?:```|\Z)", re.IGNORECASE | re.DOTALL)
_IMAGE = re.compile(r'!\[[^\]]*\]\([^)\s]+(?:\s+"[^"]*")?\)')


@dataclass(frozen=True, slots=True)
class Observation:
    identity: str
    sha256: str
    words: int
    paragraphs: int


def observe(identity: str, text: str) -> Observation:
    prose = _IMAGE.sub("", _ROLL.sub(" ", text))
    return Observation(identity, sha256(text.encode("utf-8")).hexdigest(), len(prose.split()),
                       max(1, sum(bool(paragraph.strip()) for paragraph in prose.split("\n\n"))))


def correction(window: tuple[Observation, ...], target: PhaseTargets) -> str:
    if not window:
        return ""
    limit = target.words.count
    paragraphs = target.paragraphs.count
    counts = tuple(item.words for item in window)
    peak = max(counts)
    lines = []
    if 4 * peak >= 5 * limit:
        amounts = ", ".join(str(value) for value in counts)
        direction = "Cut back substantially." if 4 * peak >= 7 * limit else "Stay within the limit. Shorter is welcome."
        lines.append(f"Your recent contributions have run long. They used {amounts} words against a configured "
                     f"{limit}-word upper limit. {direction}")
    if any(item.paragraphs > paragraphs for item in window):
        unit = "paragraph" if paragraphs == 1 else "paragraphs"
        lines.append(f"Recent contributions used more than {paragraphs} {unit}. Use at most that many.")
    return "\n".join(lines)


def _generated(take, line) -> bool:
    actor = line.actor
    stage = InferenceStage.DIRECTOR_GENERATION if actor is None else InferenceStage.NPC_GENERATION
    return take.origin == "generated" and any(call.stage is stage and call.status == "accepted" and
                                                call.actor_id == (actor.instance_id if actor else None) for call in take.calls)


def _line_key(line) -> tuple:
    return line.actor, line.speaker, line.text, line.audience, line.actor_revision, line.voice_profile


def _kept_origin(turn, take, line) -> str | None:
    if _generated(take, line):
        return line.line_id
    if take.origin != "generated" or take.calls:
        return None
    witnessed = turn.extras.get(KEPT_ORIGINS)
    if witnessed is not None and (not isinstance(witnessed, Mapping) or not isinstance(witnessed.get(line.line_id), str)):
        return None
    source_id = witnessed[line.line_id] if witnessed is not None else None
    matches = [candidate.line_id for source in turn.takes if source.take < take.take and source.state == "proposed"
               for candidate in source.shown() if (source_id is None or candidate.line_id == source_id)
               and _line_key(candidate) == _line_key(line) and _generated(source, candidate)]
    return matches[0] if len(matches) == 1 else None


def native_window(turns, actor) -> tuple[Observation, ...]:
    newest = []
    for turn in reversed(turns):
        take = turn.kept
        if take is None:
            continue
        for line in reversed(turn.visible(actor)):
            if line.actor != actor:
                continue
            if actor is None and take.on_stage is not None and not set(take.players or ()).intersection(line.audience):
                continue
            origin = _kept_origin(turn, take, line)
            if origin is not None:
                newest.append(observe(origin, line.text))
                if len(newest) == WINDOW:
                    return tuple(reversed(newest))
    return tuple(reversed(newest))
