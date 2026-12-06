"""The commit journal: which staged files a transaction publishes, and whether it aborted.

Replacing ``.txn/journal.json`` is the commit point. Recovery trusts nothing in
it: targets must be canonical record or manifest paths (or, by entry kind, a
kept-version slot or a ``.sync`` state file), temps bare staging
names in ``.txn/``. Entries are typed so later record families can commit
other kinds atomically with publication.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Literal

from .errors import RecoveryFailed
from .jsonfmt import JsonError, is_etag, parse_strict, render
from .layout import Parts, classify, is_kept_target, is_secret_state, is_sync_state

if TYPE_CHECKING:
    from .import_publication import ImportOperation

JOURNAL_FORMAT = "grimoire.journal/1"
STAGING_SUFFIX = ".new"
_TEMP = re.compile(r"[A-Za-z0-9][A-Za-z0-9_~-]*\.new")

State = Literal["commit", "abort"]
#: ``publish`` a canonical record; ``replica`` a canonical record holding another library's exact
#: bytes; ``keep`` a kept copy of another library's version under ``.conflicts``; ``hold`` a kept
#: version whose bytes exist nowhere else; ``state`` a device-local ``.sync`` file or 028 pairing record;
#: ``remove`` (028) deletes a canonical record that still holds ``old`` (its temp is the deletion document,
#: ``new`` that document's etag; the removed bytes are a ``hold`` of the same journal). Replica, keep,
#: state and remove entries are never preserved: dropped instead (their bytes are regenerable, or,
#: for a removal, still at the target or in its hold).
Kind = Literal["publish", "replica", "keep", "hold", "state", "remove"]
KINDS = ("publish", "replica", "keep", "hold", "state", "remove")
#: Entries whose bytes exist elsewhere: dropped, never preserved, when they cannot publish.
REGENERABLE_KINDS = frozenset({"replica", "keep", "state", "remove"})
#: The record kinds a ``remove`` entry may delete (028): the families sync propagates a deletion of.
#: 020 knowledge records, 036 transcript pages and 018 image objects are create-only and blobs are
#: content-addressed: none of them is ever deleted, so a journal that would is refused.
DELETABLE_KINDS = frozenset({"definition", "manifest", "instance", "scope", "chat", "relation", "placement"})

IMPORT_KINDS = frozenset({"manifest", "definition", "instance", "scope", "chat", "transcript", "blob", "image", "placement"})


def journalable_import(parts: Parts) -> bool:
    found = classify(parts)
    return found is not None and found[0] in IMPORT_KINDS


def valid_target(kind: str, target: Parts) -> bool:
    if kind in ("publish", "replica"):
        return classify(target) is not None
    if kind == "remove":
        found = classify(target)
        return found is not None and found[0] in DELETABLE_KINDS
    if kind in ("keep", "hold"):
        return is_kept_target(target)
    return kind == "state" and (is_sync_state(target) or is_secret_state(target))


@dataclass(frozen=True)
class Entry:
    target: Parts
    temp: str
    old: str | None
    new: str
    kind: Kind = "publish"

    def document(self) -> dict:
        return {"kind": self.kind, "target": "/".join(self.target), "temp": self.temp, "old": self.old,
                "new": self.new}


@dataclass(frozen=True)
class Journal:
    state: State
    entries: tuple[Entry, ...]
    operation: ImportOperation | None = None
    header: Mapping | None = None

    def render(self) -> bytes:
        if self.header is not None:
            return render({**self.header, "state": self.state})
        return render({
            "format": JOURNAL_FORMAT,
            "state": self.state,
            "entries": [entry.document() for entry in self.entries],
        })

    def aborted(self) -> Journal:
        return replace(self, state="abort")


def is_staging_name(name: str) -> bool:
    return _TEMP.fullmatch(name) is not None


def parse(data: bytes) -> Journal:
    """A journal whose every path the store itself could have written, or ``RecoveryFailed``."""
    try:
        document = parse_strict(data)
    except JsonError as error:
        raise RecoveryFailed(f"the journal is not valid JSON: {error}") from None
    if document.get("format") != JOURNAL_FORMAT:
        raise RecoveryFailed(f"unknown journal format {document.get('format')!r}")
    state = document.get("state")
    if state not in ("commit", "abort"):
        raise RecoveryFailed(f"unknown journal state {state!r}")
    raw_entries = document.get("entries")
    if not isinstance(raw_entries, tuple) or not raw_entries:
        raise RecoveryFailed("the journal lists no entries")
    entries = parse_entries(raw_entries)
    check_unique(entries)
    return Journal(state, tuple(entries))  # type: ignore[arg-type]


def parse_entries(raw_entries: tuple, *, strict_import: bool = False) -> list[Entry]:
    entries: list[Entry] = []
    for raw in raw_entries:
        if not isinstance(raw, Mapping) or set(raw) != {"kind", "target", "temp", "old", "new"}:
            raise RecoveryFailed("a journal entry has unexpected fields")
        kind = raw["kind"]
        if kind not in KINDS:
            raise RecoveryFailed(f"unknown journal entry kind {kind!r}")
        target, temp = raw["target"], raw["temp"]
        if type(target) is not str or not valid_target(kind, tuple(target.split("/"))):
            raise RecoveryFailed(f"journal target is not a {kind} path: {target!r}")
        found = classify(tuple(target.split("/")))
        if found is not None and found[0] in ("knowledge", "transcript") and raw["old"] is not None:  # create-only
            raise RecoveryFailed(f"journal would replace a create-only {found[0]} record: {target!r}")
        if kind == "remove" and raw["old"] is None:  # a removal names the bytes it may remove
            raise RecoveryFailed(f"journal removal names no current version: {target!r}")
        if kind in ("keep", "hold") and raw["old"] not in (None, raw["new"]):  # created, or re-verified unchanged
            raise RecoveryFailed(f"journal would replace an existing kept version: {target!r}")
        if type(temp) is not str or temp.casefold().startswith("jpage-") or not is_staging_name(temp):
            raise RecoveryFailed(f"journal temp is not a staging name: {temp!r}")
        if not (raw["old"] is None or is_etag(raw["old"])) or not is_etag(raw["new"]):
            raise RecoveryFailed("journal etags are malformed")
        if strict_import and (kind != "publish" or found is None or found[0] not in IMPORT_KINDS):
            raise RecoveryFailed("an import journal names a target the V1 importer cannot publish")
        entries.append(Entry(tuple(target.split("/")), temp, raw["old"], raw["new"], kind))
    return entries


def check_unique(entries: list[Entry]) -> None:
    if len({entry.target for entry in entries}) != len(entries) or len({e.temp.casefold() for e in entries}) != len(entries):
        raise RecoveryFailed("the journal names a target or temp twice")
