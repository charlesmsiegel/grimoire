"""V1 response-length meaning, independent of file access and generation."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType


SCOPES = ("turn", "scene", "campaign", "global")
PHASES = ("opening", "continuation")
UNITS = ("words", "paragraphs")
TARGET_FIELDS = frozenset(f"response_{phase}_{unit}" for phase in PHASES for unit in UNITS)
LEGACY_FIELDS = ("reply_words", "blocks", "paragraphs", "speakers", "blocks_per_speaker")
_NAMED_LENGTHS = {
    "terse": (150, 3, 1, 2, 1),
    "brisk": (300, 4, 2, 3, 1),
    "standard": (550, 5, 2, 4, 2),
    "cinematic": (900, 7, 3, 5, 2),
}
_DEFAULTS = {"opening": {"words": 400, "paragraphs": 3}, "continuation": {"words": 150, "paragraphs": 2}}
_LEGACY_UNITS = {"words": "reply_words", "paragraphs": "paragraphs"}


class ResponseLengthError(ValueError):
    """A response length preference could not be used as submitted."""


def stored_count(value: object) -> int | None:
    """Match the released target and preset readers for on-disk values."""
    try:
        count = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return count if count > 0 else None


def parse_turn(value: object) -> dict[str, int]:
    """Validate one ephemeral request bundle before any play writes."""
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise ResponseLengthError("Response lengths must be supplied as named fields.")
    if set(value) - TARGET_FIELDS:
        raise ResponseLengthError("The response includes an unknown length field.")
    result = {}
    for field, supplied in value.items():
        if supplied is None:
            continue
        text = supplied.strip() if isinstance(supplied, str) else ""
        count = stored_count(text) if text.isascii() and text.isdigit() else None
        if count is None:
            label = field.removeprefix("response_").replace("_", " ").capitalize()
            raise ResponseLengthError(f"{label} must be a positive whole number.")
        result[field] = count
    return result


@dataclass(frozen=True, slots=True)
class Preset:
    name: str
    description: str
    named_length: str
    explicit: tuple[tuple[str, str], ...]

    @classmethod
    def from_metadata(cls, name: str, metadata: Mapping[str, str]) -> Preset:
        explicit = tuple((field, metadata[field]) for field in LEGACY_FIELDS if field in metadata)
        return cls(metadata.get("name", name), metadata.get("description", ""),
                   metadata.get("length_preset", "").strip(), explicit)

    @property
    def valid(self) -> bool:
        return not self.named_length or self.named_length in _NAMED_LENGTHS

    @property
    def supplied(self) -> dict[str, int]:
        if self.named_length:
            return dict(zip(LEGACY_FIELDS, _NAMED_LENGTHS.get(self.named_length, ())))
        result = {}
        for field, stored in self.explicit:
            count = stored_count(stored)
            if count is not None:
                result[field] = count
        return result


# These four definitions are shipped with release 0.2.1. The tagged test checks the catalog and bundles.
BUILTIN_PRESETS = MappingProxyType({
    "terse": Preset("Terse", "Quick exchanges. Two voices, one short block each.", "terse", ()),
    "brisk": Preset("Brisk", "Snappy back-and-forth without feeling clipped.", "brisk", ()),
    "standard": Preset("Standard", "The default shape — room for a scene beat and a few voices.", "standard", ()),
    "cinematic": Preset("Cinematic", "Long, unhurried set pieces with a full cast.", "cinematic", ()),
})


@dataclass(frozen=True, slots=True)
class Target:
    count: int
    scope: str
    source: str


@dataclass(frozen=True, slots=True)
class PhaseTargets:
    words: Target
    paragraphs: Target


@dataclass(frozen=True, slots=True)
class Targets:
    opening: PhaseTargets
    continuation: PhaseTargets


def _target(phase: str, unit: str, scopes: Mapping[str, Mapping[str, object]],
            supplied: Mapping[str, Mapping[str, int]]) -> Target:
    field = f"response_{phase}_{unit}"
    for scope in SCOPES:
        count = stored_count(scopes.get(scope, {}).get(field))
        if count is not None:
            return Target(count, scope, "override")
    if phase == "continuation":
        knob = _LEGACY_UNITS[unit]
        for scope in SCOPES:
            count = stored_count(scopes.get(scope, {}).get(f"length_{knob}"))
            if count is None:
                count = supplied[scope].get(knob)
            if count is not None:
                return Target(count, scope, "legacy")
    return Target(_DEFAULTS[phase][unit], "default", "default")


def resolve(scopes: Mapping[str, Mapping[str, object]], presets: Mapping[str, Preset | None]) -> Targets:
    """Resolve independently over scopes after the caller verifies its catalog and selections."""
    supplied = {}
    for scope in SCOPES:
        field = scopes.get(scope, {}).get("response_preset")
        preset = presets.get(field.strip()) if isinstance(field, str) else None
        supplied[scope] = preset.supplied if preset is not None else {}
    phases = {phase: PhaseTargets(**{unit: _target(phase, unit, scopes, supplied) for unit in UNITS})
              for phase in PHASES}
    return Targets(**phases)


def budget_enabled(layout_on: bool, layout: object) -> bool:
    """Interpret one section of the released prompt layout after source verification."""
    if layout_on and isinstance(layout, Mapping):
        sections = layout.get("sections")
        if isinstance(sections, list):
            for row in sections:
                if isinstance(row, Mapping) and row.get("id") == "response_budget":
                    return row.get("enabled") is not False
    return True
