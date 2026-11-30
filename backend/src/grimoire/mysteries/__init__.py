"""Bounded authored clues and fixed-answer deductions, independent of storage and models."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from grimoire.core.identity import ChatRef, InstanceRef, KnowledgeRef, validate_segment

KEY = "sealed_mystery"
SCHEMA = "grimoire.mystery/0"
METHODS = frozenset({"ask", "inspect", "compare"})
Selector = tuple[str, InstanceRef]
Pair = tuple[InstanceRef, str]


class MysteryRefused(ValueError):
    def __init__(self, reason: str, message: str) -> None:
        self.reason = reason
        super().__init__(message)


def _invalid() -> MysteryRefused:
    return MysteryRefused("invalid_case", "The case does not have a valid bounded authoring shape.")


def _object(value: object, fields: str) -> Mapping:
    if not isinstance(value, Mapping) or value.keys() != set(fields.split()):
        raise _invalid()
    return value


def _items(value: object, minimum: int, maximum: int) -> list:
    if type(value) is not list or not minimum <= len(value) <= maximum:
        raise _invalid()
    return value


def _text(value: object, maximum: int) -> str:
    if type(value) is not str or not value.strip() or len(value) > maximum:
        raise _invalid()
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise _invalid() from None
    return value


def _window(value: object) -> str:
    name = _text(value, 48)
    try:
        validate_segment(name, "window")
    except ValueError:
        raise _invalid() from None
    return name


def _ref(value: object, kind, chat: ChatRef):
    if type(value) is not str:
        raise _invalid()
    try:
        ref = kind.parse(value)
    except ValueError:
        raise _invalid() from None
    if ref.campaign_id != chat.campaign_id or str(ref) != value:
        raise _invalid()
    return ref


def _selector(value: object, chat: ChatRef) -> Selector:
    data = _object(value, "method subject")
    method = _text(data["method"], 8)
    if method not in METHODS:
        raise _invalid()
    return method, _ref(data["subject"], InstanceRef, chat)


@dataclass(frozen=True, slots=True)
class Pin:
    event: KnowledgeRef
    etag: str


def _pin(value: object, chat: ChatRef) -> Pin:
    data = _object(value, "event etag")
    ref = _ref(data["event"], KnowledgeRef, chat)
    if ref.family != "event":
        raise _invalid()
    return Pin(ref, _text(data["etag"], 71))


@dataclass(frozen=True, slots=True)
class Clue:
    selector: Selector
    source: Pin
    observation: str
    possible: frozenset[Pair]


def _clue(value: object, chat: ChatRef) -> Clue:
    data = _object(value, "selector source observation possible")
    possible = []
    for raw in _items(data["possible"], 1, 36):
        pair = _object(raw, "suspect window")
        possible.append((_ref(pair["suspect"], InstanceRef, chat), _window(pair["window"])))
    if len(set(possible)) != len(possible):
        raise _invalid()
    return Clue(_selector(data["selector"], chat), _pin(data["source"], chat),
                _text(data["observation"], 1000), frozenset(possible))


@dataclass(frozen=True, slots=True)
class Case:
    title: str
    suspects: tuple[InstanceRef, ...]
    windows: tuple[tuple[str, int], ...]
    incident: Pin
    clues: tuple[Clue, ...]
    approaches: tuple[tuple[str, tuple[Selector, ...]], ...]

    @property
    def pairs(self) -> tuple[Pair, ...]:
        return tuple((suspect, name) for suspect in self.suspects for name, _ in self.windows)

    @property
    def sources(self) -> tuple[Pin, ...]:
        return (self.incident, *(clue.source for clue in self.clues))

    def validate_answer(self, answer: Pair) -> None:
        universe = set(self.pairs)
        if answer not in universe or any(answer not in clue.possible for clue in self.clues):
            raise MysteryRefused("unfair_case", "Every clue must be consistent with the fixed incident.")
        choices = {clue.selector: clue.possible for clue in self.clues}
        for _, (first, second) in self.approaches:
            if min(len(choices[first]), len(choices[second])) < 2 or choices[first] & choices[second] != {answer}:
                raise MysteryRefused("unfair_case", "Each suggested approach needs two partial clues that prove the incident.")

    def briefing(self) -> dict:
        return {"title": self.title, "suspects": [str(suspect) for suspect in self.suspects],
                "windows": [name for name, _ in self.windows],
                "approaches": [{"label": label, "selectors": [{"method": method, "subject": str(subject)}
                                                               for method, subject in selectors]}
                               for label, selectors in self.approaches]}

    def observation(self, clue: Clue, receipt: str) -> dict:
        return {"id": receipt, "content": clue.observation,
                "possible": [{"suspect": str(suspect), "window": window}
                             for suspect, window in self.pairs if (suspect, window) in clue.possible]}

    def verdict(self, proposed: Pair, clues: tuple[Clue, ...]) -> str:
        remaining = set(self.pairs)
        for clue in clues:
            remaining.intersection_update(clue.possible)
        if len(remaining) != 1:
            return "inconclusive"
        return "supported" if proposed in remaining else "contradicted"


def parse_case(value: object, chat: ChatRef) -> Case:
    data = _object(value, "title suspects windows incident clues approaches")
    suspects = tuple(_ref(item, InstanceRef, chat) for item in _items(data["suspects"], 2, 6))
    windows = []
    for item in _items(data["windows"], 2, 6):
        raw = _object(item, "id sequence")
        sequence = raw["sequence"]
        if type(sequence) is not int or not 0 <= sequence < 2**53:
            raise _invalid()
        windows.append((_window(raw["id"]), sequence))
    sequences = [sequence for _, sequence in windows]
    if (len(set(suspects)) != len(suspects) or len({name for name, _ in windows}) != len(windows)
            or sequences != sorted(set(sequences))):
        raise _invalid()
    clues = tuple(_clue(raw, chat) for raw in _items(data["clues"], 6, len(suspects) * len(METHODS)))
    approaches = []
    for item in _items(data["approaches"], 3, 3):
        raw = _object(item, "label selectors")
        selectors = tuple(_selector(query, chat) for query in _items(raw["selectors"], 2, 2))
        approaches.append((_text(raw["label"], 100), selectors))
    case = Case(_text(data["title"], 160), suspects, tuple(windows), _pin(data["incident"], chat), clues,
                tuple(approaches))
    keys = {clue.selector for clue in clues}
    suggested = tuple(selector for _, selectors in approaches for selector in selectors)
    if (len(keys) != len(clues) or len({pin.event for pin in case.sources}) != len(case.sources)
            or len({label.casefold() for label, _ in approaches}) != 3
            or len(set(suggested)) != 6 or not set(suggested) <= keys):
        raise _invalid()
    universe = set(case.pairs)
    if any(clue.selector[1] not in suspects or not clue.possible < universe for clue in clues):
        raise _invalid()
    return case
