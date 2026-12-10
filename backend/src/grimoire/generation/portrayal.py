"""The tagged scene's per-speaker prose sections, separate from the reusable voice profile."""
from dataclasses import dataclass
import re

from grimoire.context import estimate_tokens
from grimoire.core.identity import InstanceRef, SourceRef
from .portrayal_macros import expand


@dataclass(frozen=True)
class PortrayalPolicy:
    offscene_known_limit: int = 40
    anchor_enabled: bool = True
    anchor_pinned: bool = False
    examples_enabled: bool = True
    examples_pinned: bool = False

    def __post_init__(self):
        if type(self.offscene_known_limit) is not int or self.offscene_known_limit < 0:
            raise ValueError("offscene_known_limit must be a nonnegative integer")
        if not all(type(v) is bool for v in (self.anchor_enabled, self.anchor_pinned,
                                             self.examples_enabled, self.examples_pinned)):
            raise ValueError("Voice section choices must be boolean")


def clipped_anchor(text):
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(text) <= 1200:
        return text
    prefix = text[:1200]
    cut = max(prefix.rfind("<START>"), prefix.rfind("\n\n"))
    return prefix[:cut].rstrip() if cut >= 600 else prefix


def examples(text, recent):
    marked = "<START>" in text
    units = [s.strip() for s in text.strip().split("<START>") if s.strip()]
    words = set(re.findall(r"\w{4,}", recent.casefold()))
    ranked = sorted(enumerate(units), key=lambda pair: -len(words.intersection(re.findall(r"\w{4,}", pair[1].casefold()))))
    selected = []
    used = 0
    for index, unit in ranked:
        block = ("<START>\n" if marked else "") + unit
        cost = len(block) + (2 if selected else 0)
        if used + cost <= 3000:
            selected.append((index, block))
            used += cost
        if len(selected) == 3:
            break
    return "\n\n".join(block for _, block in sorted(selected))


@dataclass(frozen=True)
class SpeakerGuidance:
    actor: InstanceRef
    portrayal: SourceRef
    sections: tuple[str, ...]
    correction: str = ""
    private_text: tuple[str, ...] = ()
    card_examples: bool = False


def speaker_guidance(actor, ref, name, players, anchor, dialogue, recent, remaining, *,
                     correction="", note="", policy=PortrayalPolicy(), datetime_values=None):
    dates = datetime_values or {}
    blocks = [(f"# Voice — {heading}\n\n## {name}\n{text}", pinned, text)
              for heading, text, enabled, pinned in (
                  ("how they sound", clipped_anchor(expand(anchor, players, dates)), policy.anchor_enabled, policy.anchor_pinned),
                  ("example dialogue", examples(expand(dialogue, players, dates), recent), policy.examples_enabled, policy.examples_pinned))
              if enabled and text]
    remaining -= estimate_tokens(correction) if correction else 0
    remaining -= sum(estimate_tokens(block) for block, pinned, _ in blocks if pinned)
    selected = []
    protected = [note] if correction and note else []
    for block, pinned, text in blocks:
        cost = estimate_tokens(block)
        if pinned or cost <= remaining:
            selected.append(block)
            protected.append(text)
            if not pinned:
                remaining -= cost
    return SpeakerGuidance(actor, ref, tuple(selected), correction, tuple(protected), bool(dialogue.strip()))
