"""Read only the three kinds of V1 provider input, with directory and file identity checks."""

from __future__ import annotations

import hashlib
import ntpath
import os
import stat
import unicodedata
from contextlib import ExitStack, contextmanager
from pathlib import Path, PureWindowsPath

from grimoire.library import paths as library_paths
from grimoire.migrate_v1._text import safe_id
from grimoire.store.diskops import is_link

from ._map import ImportRefused

_FD_WALK = os.scandir in os.supports_fd and os.open in os.supports_dir_fd and hasattr(os, "O_NOFOLLOW")
_FILE_FLAGS = (os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
               | getattr(os, "O_NOFOLLOW", 0))
_REPARSE = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
_MAX_ENTRIES = 4096
_MAX_FILES = 128
_MAX_FILE_BYTES = 256 * 1024
_MAX_TOTAL_BYTES = 4 * 1024 * 1024


def _refused():
    return ImportRefused("The provider source has an unsafe path, unreadable file or exceeds the review limits.",
                         "provider_source")


def changed():
    return ImportRefused("The registered provider source changed. Open a fresh review.", "provider_source_changed")


def _identity(info):
    return info.st_dev, info.st_ino


def _stamp(info):
    return _identity(info), info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _check_kind(info, *, directory):
    if (not info.st_ino or getattr(info, "st_file_attributes", 0) & _REPARSE
            or not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1)):
        raise _refused()


@contextmanager
def _directory(path: Path, directory_fd=None):
    # When supported, pin each directory and open its direct children relative to that descriptor.
    target = path if directory_fd is None else path.name
    prior = os.stat(target, dir_fd=directory_fd, follow_symlinks=False)
    _check_kind(prior, directory=True)
    fd = None
    try:
        if _FD_WALK:
            fd = os.open(target, _FILE_FLAGS | os.O_DIRECTORY, dir_fd=directory_fd)
            if not os.path.samestat(prior, os.fstat(fd)):
                raise changed()
        yield fd, _identity(prior)
        current = path.lstat()
        _check_kind(current, directory=True)
        if not os.path.samestat(prior, current):
            raise changed()
    finally:
        if fd is not None:
            os.close(fd)


def _alias(name):
    return unicodedata.normalize("NFC", name.rstrip(" .")).casefold()


def _windows_reserved(name):
    if hasattr(ntpath, "isreserved"):
        return ntpath.isreserved(name)
    return PureWindowsPath(name).is_reserved()


def _names(directory, fd, *, root):
    found = {}
    with os.scandir(directory if fd is None else fd) as entries:
        for count, entry in enumerate(entries, 1):
            if count > _MAX_ENTRIES:
                raise _refused()
            name, folded = entry.name, _alias(entry.name)
            if root:
                if folded not in ("config.md", "llm_connections"):
                    continue
                if name != folded:
                    raise _refused()
            elif folded == ".migrated":
                if name != ".migrated":
                    raise _refused()
            elif folded.endswith(".md"):
                if (not name.endswith(".md") or not safe_id(name.removesuffix(".md")) or _windows_reserved(name)
                        or not name.isprintable() or any(c in '<>"|?*' for c in name)):
                    raise _refused()
            else:
                continue
            if folded in found or len(found) >= _MAX_FILES + 1:
                raise _refused()
            found[folded] = name
    return sorted(found.values())


def _read_file(path, fd, device, remaining, *, optional=False):
    target = path if fd is None else path.name
    try:
        prior = os.stat(target, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        if optional:
            return None
        raise
    _check_kind(prior, directory=False)
    limit = min(_MAX_FILE_BYTES, remaining)
    if prior.st_dev != device or prior.st_size > limit:
        raise _refused()
    handle = os.open(target, _FILE_FLAGS, dir_fd=fd)
    with os.fdopen(handle, "rb") as stream:
        opened = os.fstat(handle)
        _check_kind(opened, directory=False)
        # Win32 path stat and handle stat may report different ctimes for the same file.
        if not os.path.samestat(prior, opened) or prior.st_size != opened.st_size:
            raise changed()
        data = stream.read(limit + 1)
        if len(data) != prior.st_size or _stamp(opened) != _stamp(os.fstat(handle)):
            raise changed()
    current = path.lstat()
    _check_kind(current, directory=False)
    if _stamp(prior) != _stamp(current):
        raise changed()
    return data, _identity(prior)


def _capture(source, source_key, campaign=None, models_for=None):
    if not source.is_absolute() or ".." in source.parts or any(is_link(p) for p in (*source.parents, source)):
        raise _refused()
    files = {}
    fingerprint = hashlib.sha256()
    remaining = _MAX_TOTAL_BYTES
    # st_dev cannot distinguish a bind mount from its enclosing filesystem. Only the
    # provider inputs below this registered source are in scope; mounted story trees are irrelevant.
    mountpoints = {mount.point for mount in library_paths._mounts()}
    inspected = set()
    with ExitStack() as stack:
        root_fd, key = stack.enter_context(_directory(source))
        if key != tuple(source_key):
            raise changed()
        root_names = _names(source, root_fd, root=True)
        inputs = []
        provider_directory = None
        if "config.md" in root_names:
            inputs.append(("config.md", root_fd))
        if campaign is not None:
            parent = source / "campaigns"
            folder = parent / campaign
            if any(path in mountpoints for path in (parent, folder)):
                raise _refused()
            inspected.update((parent, folder))
            parent_fd, parent_key = stack.enter_context(_directory(parent, root_fd))
            campaign_fd, campaign_key = stack.enter_context(_directory(folder, parent_fd))
            if parent_key[0] != key[0] or campaign_key[0] != key[0]:
                raise _refused()
            fingerprint.update(repr((parent_key, campaign_key)).encode("ascii"))
            inputs.append((f"campaigns/{campaign}/campaign.md", campaign_fd))
        if "llm_connections" in root_names:
            folder = source / "llm_connections"
            if folder in mountpoints:
                raise _refused()
            inspected.add(folder)
            directory_fd, identity = stack.enter_context(_directory(folder, root_fd))
            if identity[0] != key[0]:
                raise _refused()
            fingerprint.update(repr(identity).encode("ascii"))
            provider_directory = folder, directory_fd
            names = _names(folder, directory_fd, root=False)
            if len(names) - (".migrated" in names) > _MAX_FILES:
                raise _refused()
            inputs.extend((f"llm_connections/{name}", directory_fd) for name in names)
        def capture(paths, *, optional=False):
            nonlocal remaining
            for rel, parent_fd in paths:
                path = source / rel
                if path in mountpoints:
                    raise _refused()
                inspected.add(path)
                found = _read_file(path, parent_fd, key[0], remaining, optional=optional)
                if found is None:
                    continue
                data, identity = found
                files[rel] = data
                remaining -= len(data)
                # Names cannot contain NUL. The digest has a fixed width, and identity also binds replacements.
                fingerprint.update(os.fsencode(rel) + b"\0" + repr(identity).encode("ascii") + hashlib.sha256(data).digest())
        capture(inputs)
        if provider_directory is not None and models_for is not None:
            _, directory_fd = provider_directory
            # V1 opens the literal profile coordinate on the source filesystem. Use that lookup
            # rather than treating an equal folded spelling as either a match or a missing file.
            profiles = sorted(models_for(files))
            if any(not safe_id(profile) or _windows_reserved(profile) for profile in profiles):
                raise _refused()
            capture(((f"llm_connections/{profile}{suffix}", directory_fd)
                     for profile in profiles for suffix in (".models.json", ".facts.json")), optional=True)
        if any(mount.point in inspected for mount in library_paths._mounts()):
            raise changed()
    return files, fingerprint.hexdigest()


def read_provider_files(source: Path, source_key: tuple, *, campaign=None, models_for=None):
    """A second bounded pass checks that filenames, file identities and bytes stayed fixed."""
    try:
        if campaign is not None and (not safe_id(campaign) or not campaign.isprintable() or _windows_reserved(campaign)):
            raise _refused()
        selection = {"campaign": campaign, "models_for": models_for} if campaign is not None else {}
        files, fingerprint = _capture(source, source_key, **selection)
        if _capture(source, source_key, **selection)[1] != fingerprint:
            raise changed()
        return files, fingerprint
    except (OSError, library_paths.LibraryPathError):
        # A path can contain pasted credentials. Never return the OS error or its input.
        raise _refused() from None
