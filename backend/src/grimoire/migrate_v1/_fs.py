"""A read-only snapshot of a frozen V0.2.1 library.

Nothing here writes, creates, renames or follows a link. On POSIX the walk and
every later read go through directory descriptors opened ``O_NOFOLLOW`` from a
root descriptor held for the whole scan, and each directory and file is checked
by ``(st_dev, st_ino)`` against what the walk recorded, so an entry swapped for
a link after it was listed is never followed. Windows has no descriptor-relative
walk, so there each step is a path ``lstat`` before and an ``fstat`` identity
check after; the quiescence pass is the backstop there.

Every regular file that is not excluded or ignored OS litter is hashed during
the walk. An
interpreter that wants the bytes calls `Snapshot.read`, which re-opens the
file, and the bytes it returns must hash to the walk's digest: what is parsed
is what is reported.
"""

from __future__ import annotations

import errno
import hashlib
import os
import stat
from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from functools import cached_property

from .. import progress
from . import _layout
from ._layout import Layout
from ._text import HEX32

#: Largest file an interpreter reads into memory; larger ones are only hashed.
READ_CAP = 16 << 20
_CHUNK = 1 << 20

_FLAG = lambda name: getattr(os, name, 0)  # noqa: E731
_FILE_FLAGS = (os.O_RDONLY | _FLAG("O_NOFOLLOW") | _FLAG("O_NONBLOCK") | _FLAG("O_NOCTTY")
               | _FLAG("O_CLOEXEC") | _FLAG("O_BINARY") | _FLAG("O_NOINHERIT"))
_DIR_FLAGS = os.O_RDONLY | _FLAG("O_DIRECTORY") | _FLAG("O_NOFOLLOW") | _FLAG("O_CLOEXEC")
#: Descriptor-relative traversal: every POSIX platform CPython supports here.
FD_WALK = (os.scandir in os.supports_fd and os.open in os.supports_dir_fd
           and os.stat in os.supports_dir_fd and hasattr(os, "O_DIRECTORY")
           and hasattr(os, "O_NOFOLLOW"))
_REPARSE = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


def calendar_plugin_lookup(parts: Sequence[str]) -> bool:
    """Match the released calendar glob using this filesystem's filename rules."""
    return (parts[0].casefold() == "calendars" and
            (len(parts) == 1 or len(parts) == 2 and not parts[1].startswith("_")
             and os.path.normcase(parts[1]).endswith(".py")))


class SourceChanged(RuntimeError):
    """The library changed while it was being read; the inventory would be untrue."""

    def __init__(self, message: str, diagnostic: str = "source changed while reading the V1 snapshot") -> None:
        super().__init__(message)
        self.diagnostic = diagnostic

    @classmethod
    def during_read(cls, path: str, observation: str, message: str | None = None) -> SourceChanged:
        subject = _display_path(path) if path else "source root"
        message = message or f"{path or 'the source root'} changed during the scan"
        return cls(message, f"V1 snapshot read: {subject} ({observation})")


def _display_path(path: str) -> str:
    # ascii() quotes the name and escapes terminal controls, bidi controls and unencodable surrogates.
    quoted = ascii(path)
    return quoted if len(quoted) <= 160 else quoted[:76] + " ... " + quoted[-76:]


def difference_diagnostic(before, after, changed, *, stage: str, root_changed: bool) -> str:
    """Render bounded observations from two already-read sets of source entries."""
    examples = []
    total = 0
    for path in sorted(before.keys() | after.keys()):
        if path not in before:
            changes = ["added"]
        elif path not in after:
            changes = ["removed"]
        else:
            changes = changed(before[path], after[path])
        if changes:
            total += 1
            if len(examples) < 8:
                examples.append(f"{_display_path(path)} ({', '.join(changes)})")
    if not total and not root_changed:
        return ""
    summary = [f"{stage}: {total} differing {'entry' if total == 1 else 'entries'}"]
    if root_changed:
        summary.append("source root identity changed")
    summary.extend(examples)
    if total > len(examples):
        summary.append(f"{total - len(examples)} more")
    return "; ".join(summary)


class TooLarge(ValueError):
    """A file over the read cap: hashed, but not parsed."""


class NotADirectory(ValueError):
    """The chosen source is not a directory."""


@dataclass
class Entry:
    path: str
    kind: str                  # "dir", "file", "link", "fifo", "socket", "device", "other"
    layout: Layout
    disposition: str
    identity: tuple[int, int]  # (st_dev, st_ino)
    stamp: tuple               # what the quiescence pass compares
    size: int | None = None
    sha256: str | None = None
    reason: str | None = None  # why refused, unreadable or excluded
    flat_lower_alias: bool = False

    def changes_from(self, before: Entry) -> list[str]:
        changes = []
        if self.kind != before.kind:
            changes.append("type")
        if self.disposition != before.disposition:
            changes.append("disposition")
        if self.size != before.size:
            changes.append("size")
        if self.sha256 != before.sha256:
            changes.append("digest availability" if None in (self.sha256, before.sha256) else "content")
        if self.flat_lower_alias != before.flat_lower_alias:
            changes.append("flat record spelling")
        if self.stamp != before.stamp:
            # A failed lstat has no stamp. A refused file can retain its observed size only in the stamp.
            if not self.stamp or not before.stamp:
                changes.append("stat availability")
            else:
                if self.stamp[0] != before.stamp[0] and "type" not in changes:
                    changes.append("type")
                if self.stamp[1] != before.stamp[1] and "size" not in changes:
                    changes.append("size")
                if self.stamp[2:4] != before.stamp[2:4]:
                    changes.append("timestamps")
                if self.stamp[4:] != before.stamp[4:]:
                    changes.append("identity")
        return changes


@dataclass
class WalkNote:
    """Something the walk itself has to report (a finding, in report terms)."""
    code: str
    severity: str
    path: str
    detail: str = ""


@dataclass
class Options:
    #: The device an entry lives on (a seam: tests fake a mount point).
    device_of: Callable[[str, os.stat_result], int] | None = None
    read_cap: int = READ_CAP
    #: ``(path, operation) -> errno or None``: inject an I/O failure (a seam).
    fail: Callable[[str, str], int | None] | None = None
    #: Called between the first walk and the quiescence walk (a seam).
    after_first_pass: Callable[[], None] | None = None
    #: Force the path-based walk even where descriptors are available (a seam).
    path_walk: bool = False
    #: Catalog verification visits only live names that can participate in this scope.
    includes: Callable[[tuple[str, ...]], bool] | None = None
    cache_reads: bool = False


def _kind(mode: int) -> str:
    if stat.S_ISLNK(mode):
        return "link"
    if stat.S_ISDIR(mode):
        return "dir"
    if stat.S_ISREG(mode):
        return "file"
    if stat.S_ISFIFO(mode):
        return "fifo"
    if stat.S_ISSOCK(mode):
        return "socket"
    if stat.S_ISCHR(mode) or stat.S_ISBLK(mode):
        return "device"
    return "other"


def _is_reparse(info: os.stat_result) -> bool:
    return bool(getattr(info, "st_file_attributes", 0) & _REPARSE)


def errno_name(error: OSError) -> str:
    return errno.errorcode.get(error.errno or 0, "EIO")


def _tracker_coordinate(parts, info, layout):
    """Tracker keys and fixed filenames are looked up by their ASCII spellings."""
    final = parts[-1].casefold()
    if stat.S_ISDIR(info.st_mode) and parts[0] == "campaigns":
        return (len(parts) == 3 and final == "tracker"
                or len(parts) == 4 and parts[2].casefold() == "tracker" and bool(HEX32.fullmatch(final))
                or (len(parts) == 5
                    and _layout.classify(parts, False).family in (_layout.TRACKER_INDEX, _layout.TRACKER_SNAPSHOT)))
    return stat.S_ISREG(info.st_mode) and (len(parts) == 1 and final == "config.md"
                                          or layout.family in (_layout.TRACKER_FIELD_LAYER, _layout.TRACKER_INDEX,
                                                               _layout.TRACKER_SNAPSHOT))


@dataclass
class Snapshot:
    root: str
    options: Options = field(default_factory=Options)
    entries: dict[str, Entry] = field(default_factory=dict)
    notes: list[WalkNote] = field(default_factory=list)
    read_paths: set[str] = field(default_factory=set)
    _root_fd: int | None = None
    _root_identity: tuple[int, int] = (0, 0)
    _root_device: int = 0
    _bytes: OrderedDict[str, bytes] = field(default_factory=OrderedDict, repr=False)
    _cached_bytes: int = 0
    _actor_directories: dict = field(default_factory=dict, repr=False)
    _native_children: dict = field(default_factory=dict, repr=False)
    _sampler_paths: dict = field(default_factory=dict, repr=False)

    # ---- lifecycle ----------------------------------------------------------------

    @classmethod
    def take(cls, root: str, options: Options | None = None, *,
             phase_label: str = "reading and hashing V1 snapshot") -> Snapshot:
        snapshot = cls(root, options or Options())
        progress.phase(phase_label, 0, "entries")
        snapshot._open_root()
        try:
            snapshot._walk()
            progress.phase(phase_label, len(snapshot.entries), "entries")
        except BaseException:
            snapshot.close()
            raise
        return snapshot

    def close(self) -> None:
        self._bytes.clear()
        self._cached_bytes = 0
        if self._root_fd is not None:
            os.close(self._root_fd)
            self._root_fd = None

    @property
    def descriptor_walk(self) -> bool:
        return FD_WALK and not self.options.path_walk

    def _open_root(self) -> None:
        info = os.lstat(self.root)
        if not stat.S_ISDIR(info.st_mode) or _is_reparse(info):
            raise NotADirectory(self.root)
        self._root_identity = (info.st_dev, info.st_ino)
        self._root_device = info.st_dev
        if self.descriptor_walk:
            fd = os.open(self.root, _DIR_FLAGS)
            opened = os.fstat(fd)
            if (opened.st_dev, opened.st_ino) != self._root_identity:
                os.close(fd)
                raise SourceChanged.during_read("", "root identity changed", "the source root changed while it was opened")
            self._root_fd = fd

    def verify_unchanged(self) -> None:
        """Walk again; any difference in what was seen means the source was live."""
        if self.options.after_first_pass is not None:
            self.options.after_first_pass()
        again = Snapshot.take(self.root, Options(device_of=self.options.device_of,
                                                 read_cap=self.options.read_cap,
                                                 fail=self.options.fail,
                                                 path_walk=self.options.path_walk, includes=self.options.includes),
                              phase_label="verifying V1 snapshot")
        try:
            evidence = self._differences(again)
            if evidence:
                raise SourceChanged("the source changed during the scan", evidence)
            for (parent, aid), result in self._actor_directories.items():
                if again.actor_directory(parent, aid) != result:
                    raise SourceChanged.during_read("/".join((*parent, aid)), "native actor directory lookup changed")
            for (parent, name), result in self._native_children.items():
                if again.native_child(parent, name) != result:
                    raise SourceChanged.during_read("/".join((*parent, name)), "native lookup changed")
            for requested, result in self._sampler_paths.items():
                if again.sampler_path(requested) != result:
                    raise SourceChanged.during_read(requested, "sampler preset lookup changed")
        finally:
            again.close()

    def _differences(self, again: Snapshot) -> str:
        return difference_diagnostic(self.entries, again.entries, lambda before, after: after.changes_from(before),
                                     stage="V1 snapshot verification",
                                     root_changed=self._root_identity != again._root_identity)

    # ---- walking --------------------------------------------------------------------

    def _fail(self, path: str, operation: str) -> None:
        hook = self.options.fail
        code = hook(path, operation) if hook is not None else None
        if code is not None:
            raise OSError(code, os.strerror(code))

    def _walk(self) -> None:
        stack: list[tuple[str, ...]] = [()]
        while stack:
            parts = stack.pop()
            for child in reversed(self._list(parts)):
                stack.append(child)

    def _list(self, parts: tuple[str, ...]) -> list[tuple[str, ...]]:
        """Record the children of the directory at `parts`; return the subdirectories to walk."""
        rel = "/".join(parts)
        dfd = None
        try:
            self._fail(rel, "list")
            if self.descriptor_walk:
                dfd = self._open_dir(parts)
                with os.scandir(dfd) as listing:
                    names = sorted(item.name for item in listing)
            else:
                self._same_directory(parts)
                with os.scandir(self._path(parts)) as listing:
                    names = sorted(item.name for item in listing)
                self._same_directory(parts)
        except SourceChanged:
            if dfd is not None:
                os.close(dfd)
            raise
        except OSError as error:
            if dfd is not None and dfd != self._root_fd:
                os.close(dfd)
            if not parts:
                raise
            self._unreadable(self.entries[rel], error)
            return []
        try:
            children = []
            for name in names:
                # Git can replace its directory or worktree pointer between either walk.
                if not parts and name.casefold() == ".git":
                    continue
                if self.options.includes is not None and not self.options.includes(parts + (name,)):
                    continue
                child = self._visit(parts + (name,), dfd)
                if child is not None:
                    children.append(child)
                progress.count(len(self.entries), "entries")
            return children
        finally:
            if dfd is not None and dfd != self._root_fd:
                os.close(dfd)

    def _same_directory(self, parts: tuple[str, ...]) -> None:
        """Path walk only: the directory is still the one recorded (not swapped for a junction)."""
        info = os.lstat(self._path(parts))
        expected = self._root_identity if not parts else self.entries["/".join(parts)].identity
        if _is_reparse(info) or not stat.S_ISDIR(info.st_mode) or (info.st_dev, info.st_ino) != expected:
            raise SourceChanged.during_read("/".join(parts), "directory type or identity changed")

    def _path(self, parts: tuple[str, ...]) -> str:
        return os.path.join(self.root, *parts)

    def _lstat(self, parts: tuple[str, ...], dfd: int | None) -> os.stat_result:
        self._fail("/".join(parts), "stat")
        if dfd is not None:
            return os.stat(parts[-1], dir_fd=dfd, follow_symlinks=False)
        return os.lstat(self._path(parts))

    def _flat_lower_alias(self, parts: tuple[str, ...], dfd: int | None, info: os.stat_result, layout: Layout) -> bool:
        """Observe whether the tagged lowercase coordinate reaches this exact file or directory."""
        from ._sampling import DIRECTORY

        actual = parts[-1]
        reference = (len(parts) == 1 and actual.lower() in ("pricing.json", "chores.json", "styles", "config.md")
                     or len(parts) == 3 and parts[0] == "campaigns" and actual.lower() == "prompts"
                     or len(parts) == 4 and parts[0] == "campaigns" and parts[2].lower() == "prompts"
                     or len(parts) == 3 and parts[0] == "worlds" and actual.lower() in ("tags.md", "calendar.json"))
        style = len(parts) == 2 and parts[0].lower() == "styles" and actual.lower().endswith(".md")
        flat = len(parts) == 4 and parts[0] in ("worlds", "campaigns") and parts[2] in _layout.FLAT_KINDS
        plugin_directory = len(parts) == 1 and actual.casefold() == "calendars" and stat.S_ISDIR(info.st_mode)
        clock_path = len(parts) == 3 and parts[0] == "campaigns" and actual.casefold() in _layout.CAMPAIGN_CLOCK_FILES
        journal = (len(parts) == 3 and parts[0] == "campaigns" and actual.casefold() == "journal.json"
                   and stat.S_ISREG(info.st_mode))
        standing = (len(parts) == 3 and parts[0] == "campaigns" and stat.S_ISREG(info.st_mode)
                    and actual.casefold() in ("facts.json", "events.json", *_layout.RELATIONSHIP_FILES))
        quick_replies = (len(parts) == 3 and parts[0] in ("worlds", "campaigns")
                         and actual.lower() == "quick_replies.json" and stat.S_ISREG(info.st_mode))
        tracker = _tracker_coordinate(parts, info, layout)
        ledger = len(parts) == 3 and parts[0] == "campaigns" and actual.lower() in (
            "replay.json", *_layout.STORY_FILES, *_layout.ROLL_FILES)
        commitments = len(parts) == 3 and parts[0] == "campaigns" and actual.lower() == "commitments.json"
        sampler_dir = len(parts) == 1 and actual.casefold() == DIRECTORY and stat.S_ISDIR(info.st_mode)
        sampler_file = (len(parts) == 2 and parts[0].casefold() == DIRECTORY and actual.casefold().endswith(".json")
                        and stat.S_ISREG(info.st_mode))
        name = actual.casefold() if plugin_directory or clock_path or journal or standing or tracker else actual.lower()
        if sampler_file and name == actual:
            name = actual.upper()
        if style:
            name = actual[:-3] + ".md"
        if (not (flat or plugin_directory or clock_path or journal or standing or quick_replies or tracker or commitments or ledger
                 or sampler_dir or sampler_file or reference or style) or name == actual
                or not (sampler_dir or sampler_file or style) and not name.isascii()):
            return False
        try:
            alias = self._lstat((*parts[:-1], name), dfd)
        except FileNotFoundError:
            return False
        if dfd is None:
            self._same_directory(parts[:-1])
        return (alias.st_dev, alias.st_ino) == (info.st_dev, info.st_ino)

    def _visit(self, parts: tuple[str, ...], dfd: int | None) -> tuple[str, ...] | None:
        rel = "/".join(parts)
        try:
            info = self._lstat(parts, dfd)
        except FileNotFoundError:
            raise SourceChanged.during_read(rel, "entry vanished", f"{rel} vanished during the scan") from None
        except OSError as error:
            entry = Entry(rel, "other", _layout.classify(parts, False), _layout.UNREADABLE, (0, 0), ())
            self.entries[rel] = entry
            self._unreadable(entry, error)
            return None
        kind = "link" if _is_reparse(info) else _kind(info.st_mode)
        layout = _layout.classify(parts, kind == "dir")
        entry = Entry(rel, kind, layout, layout.disposition, (info.st_dev, info.st_ino),
                      (kind, info.st_size if kind == "file" else None, info.st_mtime_ns,
                       info.st_ctime_ns, info.st_ino, info.st_dev),
                      size=info.st_size if kind == "file" else None)
        self.entries[rel] = entry
        if layout.disposition == _layout.EXCLUDED:
            if kind == "link":
                self.notes.append(WalkNote("excluded_link", "info", rel))
            entry.reason = "excluded"
            return None
        if kind == "link":
            return self._refuse(entry, "link")
        if kind in ("fifo", "socket", "device", "other"):
            return self._refuse(entry, kind)
        device = self.options.device_of(rel, info) if self.options.device_of else info.st_dev
        if device != self._root_device:
            return self._refuse(entry, "mount_point")
        try:
            entry.flat_lower_alias = self._flat_lower_alias(parts, dfd, info, layout)
        except OSError as error:
            self._unreadable(entry, error)
            return None
        if kind == "dir":
            return parts
        if layout.disposition == _layout.IGNORED:
            return None
        if info.st_nlink > 1:
            self.notes.append(WalkNote("hard_link", "info", rel, str(info.st_nlink)))
        try:
            entry.sha256 = self._hash(parts, dfd, entry)
        except OSError as error:
            if error.errno in (errno.ELOOP, errno.ENOENT, errno.ENOTDIR):
                raise SourceChanged.during_read(rel, f"file open failed: {errno_name(error)}") from None
            self._unreadable(entry, error)
        return None

    def _refuse(self, entry: Entry, reason: str) -> None:
        entry.disposition = _layout.REFUSED
        entry.reason = reason
        entry.size = None
        if calendar_plugin_lookup(entry.path.split("/")):
            self.notes.append(WalkNote("calendar_lookup_unavailable", "warning", entry.path, reason))
        else:
            code = "mount_point" if reason == "mount_point" else "refused_entry"
            self.notes.append(WalkNote(code, "blocking", entry.path, reason))
        return None

    def _unreadable(self, entry: Entry, error: OSError) -> None:
        entry.disposition = _layout.UNREADABLE
        entry.reason = errno_name(error)
        entry.sha256 = None
        if calendar_plugin_lookup(entry.path.split("/")):
            self.notes.append(WalkNote("calendar_lookup_unavailable", "warning", entry.path, entry.reason))
        else:
            self.notes.append(WalkNote("unreadable", "blocking", entry.path, entry.reason))

    # ---- descriptor helpers ---------------------------------------------------------

    def _open_dir(self, parts: tuple[str, ...]) -> int:
        """The directory at `parts`, reached one verified component at a time."""
        assert self._root_fd is not None
        current = self._root_fd
        try:
            for depth in range(len(parts)):
                fd = os.open(parts[depth], _DIR_FLAGS, dir_fd=current)
                if current != self._root_fd:
                    os.close(current)
                current = fd
                expected = self.entries.get("/".join(parts[:depth + 1]))
                opened = os.fstat(fd)
                if expected is None or (opened.st_dev, opened.st_ino) != expected.identity:
                    raise SourceChanged.during_read("/".join(parts[:depth + 1]), "directory identity changed")
        except OSError as error:
            if current != self._root_fd:
                os.close(current)
            if error.errno in (errno.ELOOP, errno.ENOENT, errno.ENOTDIR):
                raise SourceChanged.during_read("/".join(parts[:depth + 1]), f"directory open failed: {errno_name(error)}",
                                                f"{'/'.join(parts)} changed during the scan") from None
            raise
        except SourceChanged:
            if current != self._root_fd:
                os.close(current)
            raise
        return current

    def _open_file(self, parts: tuple[str, ...], dfd: int | None, entry: Entry) -> int:
        self._fail(entry.path, "open")
        if dfd is not None:
            fd = os.open(parts[-1], _FILE_FLAGS, dir_fd=dfd)
        else:
            fd = os.open(self._path(parts), _FILE_FLAGS)
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != entry.identity:
            os.close(fd)
            raise SourceChanged.during_read(entry.path, "file type or identity changed")
        return fd

    def _hash(self, parts: tuple[str, ...], dfd: int | None, entry: Entry) -> str:
        fd = self._open_file(parts, dfd, entry)
        digest = hashlib.sha256()
        # Catalog interpretation revisits small text records. Binary originals go directly
        # to the importer's private capture when a reviewed use requests their contents.
        cache_limit = min(self.options.read_cap, _CHUNK)
        retain = (self.options.cache_reads and entry.size is not None and entry.size <= cache_limit
                  and parts[-1].lower().endswith((".json", ".md", ".txt")))
        chunks = []
        retained = 0
        try:
            while chunk := os.read(fd, _CHUNK):
                digest.update(chunk)
                if retain:
                    retained += len(chunk)
                    if retained <= self.options.read_cap:
                        chunks.append(chunk)
                    else:
                        retain = False
                        chunks.clear()
        finally:
            os.close(fd)
        if retain:
            data = b"".join(chunks)
            while self._bytes and self._cached_bytes + len(data) > cache_limit:
                self._cached_bytes -= len(self._bytes.popitem(last=False)[1])
            self._bytes[entry.path] = data
            self._cached_bytes += len(data)
        return digest.hexdigest()

    # ---- interpreter reads ------------------------------------------------------------

    def read(self, path: str) -> bytes:
        """The bytes of a hashed file, verified to be the ones the walk hashed."""
        entry = self.entries[path]
        if entry.kind != "file" or entry.sha256 is None:
            raise ValueError(f"{path} was not hashed by the walk")
        self.read_paths.add(path)
        if path in self._bytes:
            self._bytes.move_to_end(path)
            return self._bytes[path]
        if entry.size is not None and entry.size > self.options.read_cap:
            raise TooLarge(path)
        parts = tuple(path.split("/"))
        dfd = self._open_dir(parts[:-1]) if self.descriptor_walk else None
        try:
            fd = self._open_file(parts, dfd, entry)
        except OSError as error:
            raise SourceChanged.during_read(path, f"file open failed: {errno_name(error)}") from None
        finally:
            if dfd is not None and dfd != self._root_fd:
                os.close(dfd)
        chunks = []
        try:
            remaining = self.options.read_cap + 1
            while remaining > 0 and (chunk := os.read(fd, min(_CHUNK, remaining))):
                chunks.append(chunk)
                remaining -= len(chunk)
        finally:
            os.close(fd)
        data = b"".join(chunks)
        if hashlib.sha256(data).hexdigest() != entry.sha256:
            raise SourceChanged.during_read(path, "content differs from the initial hash")
        return data

    def files(self, family: str) -> list[Entry]:
        """Readable entries of one layout family, in path order."""
        return sorted((e for e in self.entries.values()
                       if e.layout.family == family and e.disposition not in
                       (_layout.REFUSED, _layout.UNREADABLE, _layout.EXCLUDED)),
                      key=lambda e: e.path)

    @cached_property
    def _directory_names(self):
        # Resolve a native directory identity to the spelling enumerated in that namespace.
        return {(e.path.rpartition("/")[0], e.identity): e.path for e in self.entries.values()
                if e.kind == "dir" and e.disposition == _layout.DIRECTORY and e.identity[1]}

    def actor_directory(self, parent: tuple[str, str, str], aid: str) -> tuple[str, str | None]:
        """Probe one native actor spelling without following links or reading actor content."""
        from ._text import safe_id
        if (len(parent) != 3 or parent[0] not in ("campaigns", "worlds") or not safe_id(parent[1])
                or parent[2] not in ("characters", "pcs") or not safe_id(aid)):
            raise ValueError("invalid actor-directory coordinate")
        key = parent, aid
        if key not in self._actor_directories:
            self._actor_directories[key] = self._actor_directory(parent, aid)
        return self._actor_directories[key]

    def _actor_directory(self, parent, aid):
        root = "/".join(parent)
        if root not in self.entries:
            return "absent", None
        if not self.is_dir(root):
            return "pending", None
        fd = None
        try:
            if self.descriptor_walk:
                fd = self._open_dir(parent)
            else:
                for depth in range(len(parent) + 1):
                    self._same_directory(parent[:depth])
            info = self._lstat((*parent, aid), fd)
            if _is_reparse(info) or not stat.S_ISDIR(info.st_mode) or not info.st_ino:
                return "pending", None
            path = self._directory_names.get((root, (info.st_dev, info.st_ino)))
            return ("present", path) if path else ("pending", None)
        except FileNotFoundError:
            return "absent", None
        except (OSError, ValueError):
            return "pending", None
        finally:
            if fd is not None:
                os.close(fd)
            elif not self.descriptor_walk:
                for depth in range(len(parent) + 1):
                    self._same_directory(parent[:depth])

    def native_child(self, parent: tuple[str, ...], name: str) -> tuple[str, str | None]:
        """Prove the enumerated child selected by an exact native lookup without following links."""
        if any(not part or part in (".", "..") or any(c in part for c in "/\\:\0")
               for part in (*parent, name)):
            raise ValueError("invalid native child coordinate")
        key = parent, name
        if key not in self._native_children:
            self._native_children[key] = self._native_child(parent, name)
        return self._native_children[key]

    @cached_property
    def _children_by_identity(self):
        children = {}
        for entry in self.entries.values():
            if entry.identity[1]:
                key = entry.path.rpartition("/")[0], entry.identity
                children.setdefault(key, []).append(entry)
        return children

    def _native_child(self, parent: tuple[str, ...], name: str) -> tuple[str, str | None]:
        directory = "/".join(parent)
        if parent and not self.is_dir(directory):
            return "pending", None
        path = "/".join((*parent, name))
        fd = None
        try:
            if self.descriptor_walk:
                fd = self._open_dir(parent)
            else:
                for depth in range(len(parent) + 1):
                    self._same_directory(parent[:depth])
            info = self._lstat((*parent, name), fd)
            identity = info.st_dev, info.st_ino
            entry = self.entries.get(path)
            if entry is None or entry.identity != identity:
                candidates = self._children_by_identity.get((directory, identity), ())
                entry = candidates[0] if len(candidates) == 1 else None
            if (entry is not None and not _is_reparse(info) and _kind(info.st_mode) == entry.kind and
                    (self.is_dir(entry.path) or self.is_file(entry.path))):
                return "present", entry.path
            return "pending", entry.path if entry else None
        except FileNotFoundError:
            return "absent", None
        except (OSError, ValueError):
            return "pending", None
        finally:
            if fd is not None and fd != self._root_fd:
                os.close(fd)
            elif not self.descriptor_walk:
                for depth in range(len(parent) + 1):
                    self._same_directory(parent[:depth])

    def is_dir(self, path: str) -> bool:
        entry = self.entries.get(path)
        return entry is not None and entry.kind == "dir" and entry.disposition == _layout.DIRECTORY

    def sampler_path(self, requested):
        """Observe the requested preset spelling directly within the pinned source."""
        from ._sampling import DIRECTORY
        from ._text import safe_id

        parent, separator, name = requested.partition("/")
        if parent != DIRECTORY or not separator or not name.endswith(".json") or not safe_id(name[:-5]):
            raise ValueError("invalid sampler filename coordinate")
        if requested not in self._sampler_paths:
            self._sampler_paths[requested] = self._sampler_file(parent, name)
        return self._sampler_paths[requested]

    def _sampler_file(self, directory, name):
        fd = None
        parent = ()
        try:
            if not self.descriptor_walk:
                self._same_directory(())
            root = self._lstat((directory,), self._root_fd)
            if _is_reparse(root) or not stat.S_ISDIR(root.st_mode):
                return {"status": "unavailable"}
            key = root.st_dev, root.st_ino
            actual = self._directory_names.get(("", key))
            if actual is None or actual.casefold() != directory:
                return {"status": "unavailable"}
            parent = (actual,)
            if self.descriptor_walk:
                fd = self._open_dir(parent)
            else:
                self._same_directory(parent)
            info = self._lstat((*parent, name), fd)
            if _is_reparse(info) or not stat.S_ISREG(info.st_mode):
                return {"status": "unavailable"}
            identity = info.st_dev, info.st_ino
            exact = f"{actual}/{name}"
            if self.is_file(exact) and self.entries[exact].identity == identity:
                return {"status": "present", "path": exact}
            matches = [path for path, entry in self.entries.items() if path.rpartition("/")[0] == actual
                       and entry.identity == identity and self.is_file(path)]
            if len(matches) > 1:
                matches = [path for path in matches if path.rsplit("/", 1)[-1].casefold() == name.casefold()]
            return {"status": "present", "path": matches[0]} if len(matches) == 1 else {"status": "unavailable"}
        except FileNotFoundError:
            return {"status": "absent"}
        except (OSError, ValueError):
            return {"status": "unavailable"}
        finally:
            if fd is not None:
                os.close(fd)
            elif not self.descriptor_walk:
                self._same_directory(())
                if parent:
                    self._same_directory(parent)

    def is_file(self, path: str) -> bool:
        entry = self.entries.get(path)
        return entry is not None and entry.kind == "file" and entry.sha256 is not None
