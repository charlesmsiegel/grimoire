"""Bounded journal metadata behind the store's single atomic commit point."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import replace
from typing import TYPE_CHECKING
from uuid import uuid4

from .diskops import lstat_or_none
from .errors import InvalidEnvelope, RecoveryFailed
from .journal import JOURNAL_FORMAT, Entry, Journal, check_unique, parse, parse_entries
from .jsonfmt import MAX_FILE_BYTES, JsonError, etag, is_etag, parse_strict, render
from .layout import JOURNAL, TXN

if TYPE_CHECKING:
    from .engine import Access

FORMAT = "grimoire.journal/2"
PAGE_FORMAT = "grimoire.journal-page/1"
JOURNAL_LIMIT = MAX_FILE_BYTES
PAGE_BYTES = 1024 * 1024


def _row_size(entry: Entry) -> int:
    # A two-space-indented native JSON object, nested inside the journal's entry array.
    row = render(entry.document())
    return len(row) - 1 + 4 * row.count(b"\n")


def _fits(journal: Journal) -> bool:
    # Most commits have just a few short paths. Avoid a second serialization for those.
    upper = 160
    for entry in journal.entries:
        upper += 256 + 6 * (sum(map(len, entry.target)) + len(entry.target) + len(entry.temp)
                            + len(entry.old or "") + len(entry.new))
        if upper > JOURNAL_LIMIT:
            break
    else:
        return True
    size = len(render({"format": JOURNAL_FORMAT, "state": journal.state, "entries": []})) + 4
    for index, entry in enumerate(journal.entries):
        size += _row_size(entry) + (2 if index else 0)
        if size > JOURNAL_LIMIT:
            return False
    return True


def encode(access: Access, journal: Journal, created: list[str]) -> tuple[bytes, Journal]:
    """Write all immutable pages first. The caller owns their cleanup until the root is installed."""
    if journal.header is not None or (journal.operation is None and _fits(journal)):
        return journal.render(), journal
    limit = min(PAGE_BYTES, JOURNAL_LIMIT)
    generation = uuid4().hex
    operation = journal.operation.document() if journal.operation else None
    approval = etag(render(operation)) if operation is not None else None
    next_page = None
    pages = 0
    end = len(journal.entries)
    while end:
        page = {"format": PAGE_FORMAT, "generation": generation, "approval": approval,
                "start": end, "next": next_page, "entries": []}
        size = len(render(page)) + 4
        start = end
        while start:
            candidate = size + _row_size(journal.entries[start - 1]) + (2 if start != end else 0)
            if candidate > limit and start < end:
                break
            size = candidate
            start -= 1
            if size > limit:
                break
        page.update(start=start, entries=[entry.document() for entry in journal.entries[start:end]])
        data = render(page)
        if len(data) > limit:
            raise InvalidEnvelope("a single transaction entry is too large to journal")
        path = access.ops.make_temp(access.path((TXN,)), prefix=f"jpage-{generation}-", suffix=".new")
        created.append(path)
        access.ops.write_bytes(path, data)
        next_page = {"name": os.path.basename(path), "etag": etag(data)}
        pages += 1
        end = start
    header = {"format": FORMAT, "generation": generation, "count": len(journal.entries),
              "pages": pages, "first": next_page, "operation": operation}
    prepared = replace(journal, header=header)
    root = prepared.render()
    if len(root) > JOURNAL_LIMIT:
        raise InvalidEnvelope("the transaction header would exceed the journal limit")
    return root, prepared


def _bytes(access: Access, name: str) -> bytes:
    access.check_staged_file(name)
    path = access.path((TXN, name))
    info = lstat_or_none(path)
    if info is None or info.st_size > MAX_FILE_BYTES:
        raise RecoveryFailed("journal metadata is missing or exceeds the native reader limit")
    if info.st_nlink > 1 or info.st_dev != access.guard.identity.device:
        raise RecoveryFailed("journal metadata must be an unaliased file on the library device")
    return access.ops.read_bytes(path)


def _document(data: bytes) -> Mapping:
    try:
        return parse_strict(data)
    except JsonError as error:
        raise RecoveryFailed(f"the journal is not valid JSON: {error}") from None


def pending_operation(access: Access):
    root = _document(_bytes(access, JOURNAL))
    if root.get("format") != FORMAT or root.get("operation") is None:
        return None
    return _operation(root["operation"])


def _operation(raw):
    from .import_publication import ImportOperation
    try:
        return ImportOperation.parse(dict(raw) if isinstance(raw, Mapping) else raw)
    except (TypeError, ValueError) as error:
        raise RecoveryFailed("invalid import publication header") from error


def read(access: Access, root_name: str = JOURNAL) -> Journal:
    names = set(access.ops.list_dir(access.path((TXN,))))
    if root_name not in names:
        raise RecoveryFailed("the journal does not have its exact native name")
    raw = _bytes(access, root_name)
    root = _document(raw)
    if root.get("format") != FORMAT:
        return parse(raw)
    generation, pointer = root.get("generation"), root.get("first")
    count, pages, state = root.get("count"), root.get("pages"), root.get("state")
    if (set(root) != {"format", "generation", "count", "pages", "first", "operation", "state"}
            or type(generation) is not str or not re.fullmatch("[0-9a-f]{32}", generation)
            or type(count) is not int or type(pages) is not int or not 0 < pages <= count
            or pages > len(names) or state not in ("commit", "abort")):
        raise RecoveryFailed("the paged transaction journal has an invalid header")
    operation = None
    if root["operation"] is not None:
        operation = _operation(root["operation"])
        if state != "commit":
            raise RecoveryFailed("invalid import publication decision")
    approval = etag(render(operation.document())) if operation is not None else None
    entries: list[Entry] = []
    seen: set[str] = set()
    for _ in range(pages):
        if not isinstance(pointer, Mapping) or set(pointer) != {"name", "etag"} or not is_etag(pointer["etag"]):
            raise RecoveryFailed("invalid journal page reference")
        name = pointer["name"]
        if (type(name) is not str or not re.fullmatch(f"jpage-{generation}-[a-zA-Z0-9_~-]+\\.new", name)
                or name not in names or name in seen):
            raise RecoveryFailed("journal page is missing, repeated or from another transaction")
        seen.add(name)
        data = _bytes(access, name)
        if etag(data) != pointer["etag"]:
            raise RecoveryFailed("transaction journal page digest differs")
        page = _document(data)
        rows = page.get("entries")
        if (set(page) != {"format", "generation", "approval", "start", "next", "entries"}
                or page["approval"] != approval
                or page.get("format") != PAGE_FORMAT or page.get("generation") != generation
                or type(page.get("start")) is not int or page["start"] != len(entries)
                or not isinstance(rows, tuple) or not rows or len(entries) + len(rows) > count):
            raise RecoveryFailed("invalid or out-of-order transaction journal page")
        entries.extend(parse_entries(rows, strict_import=operation is not None))
        pointer = page["next"]
    if pointer is not None or len(entries) != count:
        raise RecoveryFailed("the transaction journal page chain is incomplete")
    check_unique(entries)
    return Journal(state, tuple(entries), operation, root)
