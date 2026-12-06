"""Recovery and completion evidence for whole, approved V1 publications."""

from __future__ import annotations

import hashlib
import re
import threading
from collections.abc import Mapping
from typing import TYPE_CHECKING

from grimoire.core.identity import SourceRef, validate_segment

from . import engine
from .diskops import lstat_or_none
from .errors import PendingRecovery, RecoveryFailed, StaleWrite
from .journal import Journal
from .jsonfmt import JsonError, etag, parse_strict, render
from .layout import TXN, definition_parts
from .media import MAX_BLOB_BYTES

if TYPE_CHECKING:
    from .import_publication import ImportOperation

GENERATION = "import-generation.json"


def _metadata(access: engine.Access, name: str) -> dict | None:
    access.guard.check_root()
    access.check_staging()
    found = access.presence((TXN, name))
    if found == "absent":
        return None
    if found != "present":
        raise RecoveryFailed("an import status file has a conflicting spelling")
    access.check_staged_file(name)
    path = access.path((TXN, name))
    size = lstat_or_none(path)
    if size is None or size.st_size > 16384:
        raise RecoveryFailed("invalid import status file size")
    try:
        return dict(parse_strict(access.ops.read_bytes(path)))
    except JsonError as error:
        raise RecoveryFailed("a durable import status file cannot be read") from error


def _check_destination(access: engine.Access, name: str) -> None:
    access.guard.check_session()
    access.check_staging()
    access.guard.check_write((TXN, name), staging_device=access.guard.identity.device)
    if access.presence((TXN, name)) == "mismatch":
        raise RecoveryFailed("an import status file has a conflicting spelling")
    access.check_staged_file(name)


def _atomic(access: engine.Access, name: str, value: Mapping) -> None:
    _check_destination(access, name)
    temp = access.ops.make_temp(access.path((TXN,)), prefix="import-status-", suffix=".new")
    access.ops.write_bytes(temp, render(value))
    access.ops.replace(temp, access.path((TXN, name)))


def generation(access: engine.Access) -> str | None:
    result = _metadata(access, GENERATION)
    if result is None:
        return None
    value = result.get("generation")
    if type(value) is not str or not re.fullmatch("[a-zA-Z0-9_-]{1,128}", value):
        raise RecoveryFailed("invalid import publication generation")
    return value


def latest_for_archive(access: engine.Access, archive: str) -> dict | None:
    validate_segment(archive, "archive_id")
    pointer = _metadata(access, _archive_pointer(archive))
    if pointer is None:
        return None
    result = outcome(access, pointer.get("operation_id"))
    if result is None or result["archive_id"] != archive:
        raise RecoveryFailed("the archive's durable import outcome is missing or inconsistent")
    return result


def _archive_pointer(archive: str) -> str:
    return "import-archive-" + hashlib.sha256(archive.encode("utf-8")).hexdigest() + ".json"


def advance(access: engine.Access, value: str) -> None:
    _atomic(access, GENERATION, {"generation": value})


def discarded(access: engine.Access, folder: str) -> None:
    # A human can move an old discarded folder aside, allowing its number to be reused.
    previous = generation(access) or ""
    advance(access, "discarded-" + hashlib.sha256((previous + "/" + folder).encode()).hexdigest())


def latest(access: engine.Access) -> dict | None:
    pointer = _metadata(access, "last-import.json")
    if pointer is None:
        return None
    result = outcome(access, pointer.get("operation_id"))
    if result is None:
        raise RecoveryFailed("the latest durable import outcome is missing")
    return result


def outcome(access: engine.Access, operation_id: str) -> dict | None:
    if type(operation_id) is not str or not re.fullmatch("[a-zA-Z0-9_-]{1,128}", operation_id):
        raise ValueError("invalid import operation identifier")
    result = _metadata(access, f"import-outcome-{operation_id}.json")
    if result is not None:
        from .import_publication import ImportOperation
        if (result.get("operation_id") != operation_id or result.get("state") != "applied"
                or type(result.get("written")) is not int or result["written"] < 1):
            raise RecoveryFailed("invalid durable import outcome")
        ImportOperation.parse({k: result[k] for k in ("operation_id", "digest", "archive_id", "receipt") if k in result})
    return result


def validate(journal: Journal) -> ImportOperation:
    from .import_publication import ImportOperation, review_digest
    op = ImportOperation.parse(journal.operation.document())  # type: ignore[union-attr]
    paths = {"/".join(entry.target): entry.new for entry in journal.entries}
    receipt_path = "/".join(definition_parts(SourceRef.parse(op.receipt)))
    if receipt_path not in paths or review_digest(paths) != op.digest or len(paths) != len(journal.entries):
        raise RecoveryFailed("the staged import files do not match the approved receipt and digest")
    return op


def staged_digest(access: engine.Access, name: str) -> str | None:
    access.check_staged_file(name)
    path = access.path((TXN, name))
    info = lstat_or_none(path)
    if (info is None or info.st_size > MAX_BLOB_BYTES or info.st_nlink > 1
            or info.st_dev != access.guard.identity.device):
        return None
    return etag(access.ops.read_bytes(path))


def check_approval(access: engine.Access, journal: Journal) -> None:
    """Hash the final staging files before accepting the user's exact-byte decision."""
    op = validate(journal)
    for name in (f"import-outcome-{op.operation_id}.json", _archive_pointer(op.archive_id),
                 "last-import.json", GENERATION):
        _check_destination(access, name)
    if outcome(access, op.operation_id) is not None:
        raise StaleWrite([("import", "this operation already has a durable outcome")])
    for entry in journal.entries:
        if staged_digest(access, entry.temp) != entry.new:
            raise StaleWrite([("/".join(entry.target), "staged file changed before approval")])


def settle(access: engine.Access, journal: Journal, *, recovering: bool = False) -> engine.Settlement:
    op = validate(journal)
    receipt = {**op.document(), "written": len(journal.entries), "state": "applied"}
    prior = outcome(access, op.operation_id)
    if prior is not None and prior != receipt:
        raise RecoveryFailed("the import operation ID already has a different outcome")
    settlement = engine.Settlement()
    staged = set(access.ops.list_dir(access.path((TXN,))))
    progress = access.import_progress
    phase = "recovering" if recovering else "publishing"
    if progress is not None:
        progress(phase, 0, len(journal.entries))

    def inspect(entry):
        current = access.etag_of(entry.target)
        present = entry.temp in staged
        if present:
            if staged_digest(access, entry.temp) != entry.new:
                raise RecoveryFailed("a staged import file changed; publication requires repair")
        if current != entry.new and (not present or current != entry.old):
            raise RecoveryFailed("an import file is missing or conflicts with a destination edit; publication requires repair")
        return current, present

    with access.cached_listings():
        for entry in journal.entries:
            inspect(entry)
    ordered = sorted(journal.entries, key=lambda e: engine._manifest_source(e.target) is not None)
    for done, entry in enumerate(ordered, start=1):
        engine._prepare(access, entry)
        current, present = inspect(entry)
        if current != entry.new:
            engine._publish(access, entry, settlement)
        elif present:
            access.ops.remove(access.path((TXN, entry.temp)))
        if progress is not None:
            progress(phase, done, len(ordered))
    with access.cached_listings():
        if any(access.etag_of(entry.target) != entry.new for entry in journal.entries):
            raise RecoveryFailed("import publication changed during verification; the operation requires repair")
    if prior is None:
        _atomic(access, f"import-outcome-{op.operation_id}.json", receipt)
    _atomic(access, _archive_pointer(op.archive_id), {"operation_id": op.operation_id})
    _atomic(access, "last-import.json", {"operation_id": op.operation_id})
    advance(access, op.operation_id)
    access.ops.remove(access.journal, durable=True)
    engine.clean_staging(access)
    return settlement


class ReaderLock:
    """Bind an outer read (including a multi-record read pass) to one published generation."""

    def __init__(self, access: engine.Access):
        self._access = access
        self._lock = threading.RLock()
        self._local = threading.local()

    def acquire(self, *args, **kwargs):
        if not self._lock.acquire(*args, **kwargs):
            return False
        try:
            depth = getattr(self._local, "depth", 0)
            if not depth:
                self._local.before = generation(self._access)
                self._clear()
            self._local.depth = depth + 1
            return True
        except BaseException:
            self._lock.release()
            raise

    def _clear(self):
        if self._access.journal_exists() or self._access.discard_pending():
            raise PendingRecovery("a publication awaits recovery; reopen the library writable")

    def release(self):
        try:
            self._local.depth -= 1
            if not self._local.depth:
                self._clear()
                if self._local.before != generation(self._access):
                    raise PendingRecovery("an import completed during this read; retry it")
        finally:
            self._lock.release()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, kind, value, traceback):
        self.release()
