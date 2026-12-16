"""Device-local imported connection definitions and endpoint-bound credential lookup."""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from grimoire.library import LibraryPathError, check_migration_paths, check_report_destination, check_write_destination
from grimoire.library.paths import _aliases, _key, _mounts
from grimoire.providers import ProviderEndpoint, RouteChoice, StaticCredentials
from grimoire.store import OsLocker
from grimoire.store.diskops import DiskOps, is_link, lstat_or_none
from grimoire.store.jsonfmt import etag, parse_strict, thaw
from grimoire.textapi import ApiRefused

from .config import PROFILE_ID, ConfigError
from .device_vault import NativeVault

if TYPE_CHECKING:
    from .config import ModelConfig
    from .inference import SettingsFile

MAX_BYTES = 4 * 1024 * 1024
MAX_PROFILES = 1024
MAX_SOURCE_ALIASES = 4096
PROTOCOL = {"openrouter": "openai_chat", "openai_compatible": "openai_chat", "anthropic": "anthropic_messages"}
ENVIRONMENT = {
    ("openrouter", "https://openrouter.ai/api/v1"): "OPENROUTER_API_KEY",
    ("anthropic", "https://api.anthropic.com/v1"): "ANTHROPIC_API_KEY",
}
FIELDS = {"id", "name", "kind", "base_url", "protocol", "models", "primary", "auth", "had_key"}


def _encoded(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii")


def _digest(value):
    return hashlib.sha256(_encoded(value)).hexdigest()


def imported_profile_id(origin, source_id):
    return "v1-" + _digest([origin, source_id])[:32]


def _default_auth(kind, base_url, had_key):
    if had_key:
        return "missing"
    if kind == "openai_compatible":
        return "none"
    return "environment" if (kind, base_url) in ENVIRONMENT else "missing"


def _valid_row(pid, row):
    if not isinstance(row, dict) or set(row) - {"vision"} != FIELDS or row.get("vision", "auto") not in ("auto", "on", "off") or row["id"] != pid or not PROFILE_ID.fullmatch(pid):
        return False
    kind, url, name, models = row["kind"], row["base_url"], row["name"], row["models"]
    if (kind not in PROTOCOL or PROTOCOL[kind] != row["protocol"] or type(name) is not str or not name.strip()
            or len(name) > 1024 or not name.isprintable() or type(url) is not str or len(url) > 8192
            or type(row["primary"]) is not bool or type(row["had_key"]) is not bool
            or not isinstance(models, list) or len(models) > 1024):
        return False
    endpoint = ProviderEndpoint(pid, url, protocol=row["protocol"])
    if endpoint.base_url != url or (kind == "openrouter" and (kind, url) not in ENVIRONMENT):
        return False
    if any(len(RouteChoice(pid, model).model) > 4096 for model in models) or len(set(models)) != len(models):
        return False
    return (row["auth"] == _default_auth(kind, url, row["had_key"])
            or (row["had_key"] and row["auth"] == "device"))


def _validate(doc):
    try:
        profiles, sources = doc["profiles"], doc["sources"]
        if (set(doc) != {"version", "sources", "profiles"} or type(doc["version"]) is not int or doc["version"] != 1
                or not isinstance(profiles, dict) or len(profiles) > MAX_PROFILES
                or not isinstance(sources, list) or len(sources) > MAX_SOURCE_ALIASES
                or (profiles and not sources)
                or not all(isinstance(s, list) and len(s) == 3 and type(s[0]) is str
                           and re.fullmatch("[a-f0-9]{64}", s[0]) and type(s[1]) is int
                           and type(s[2]) is int and s[2] > 0 for s in sources)
                or not all(_valid_row(pid, row) for pid, row in profiles.items())):
            raise ValueError()
    except (KeyError, TypeError, ValueError, AttributeError):
        raise ApiRefused("profiles_invalid", "The device provider registry is invalid.") from None


def _load(path):
    info = lstat_or_none(path)
    if info is None:
        return {"version": 1, "sources": [], "profiles": {}}, None
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or is_link(path):
        raise ApiRefused("profiles_path", "The device provider registry must be a regular file.")
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    with os.fdopen(descriptor, "rb") as stream:
        before = os.fstat(stream.fileno())
        if not os.path.samestat(info, before) or before.st_nlink != 1:
            raise ApiRefused("changed", "The device provider registry changed. Review it again.")
        data = stream.read(MAX_BYTES + 1)
        after = os.fstat(stream.fileno())
        if before.st_mtime_ns != after.st_mtime_ns or after.st_size != len(data) or len(data) > MAX_BYTES:
            raise ApiRefused("profiles_invalid", "The device provider registry changed or exceeds its size limit.")
    try:
        doc = thaw(parse_strict(data))
    except ValueError:
        raise ApiRefused("profiles_invalid", "The device provider registry is invalid.") from None
    _validate(doc)
    return doc, etag(data)


class ProfileStore:
    def __init__(self, settings: SettingsFile, vault=None):
        self.settings = settings
        self.path = None if settings.path is None else settings.path.with_name(settings.path.name + ".profiles.json")
        self.vault = NativeVault() if vault is None else vault

    def _guard(self, sources):
        """Validate every regular target and their common staging directory before any write or lookup."""
        if self.path is None:
            raise ApiRefused("read_only", "This app has no device settings file for provider profiles.")
        model = self.settings.path
        roots = [("selected V1 backup", Path(p)) for p in sources]
        if self.settings.protected is not None:
            roots.append(("V2 library", self.settings.protected))
        try:
            if any(is_link(parent) for parent in self.path.parents):
                raise LibraryPathError("linked parent")
            if not self.path.parent.exists():
                check_write_destination(self.path.parent)
                for _, root in roots:
                    check_migration_paths(root, self.path.parent)
                return
            for path in (model, model.with_name(model.name + ".lock"), self.path):
                check_report_destination(path, protected=roots, overwrite=True)
                info = lstat_or_none(path)
                if info is not None and (is_link(path) or info.st_nlink != 1):
                    raise LibraryPathError("aliased file")
        except (LibraryPathError, OSError, RuntimeError):
            raise ApiRefused("profiles_path", "Choose device settings outside the library and frozen V1 backups, "
                             "using regular files and directories.") from None

    def _read(self, source=None):
        extra = () if source is None else (str(source),)
        self._guard(extra)
        try:
            doc, revision = _load(self.path)
        except OSError:
            raise ApiRefused("profiles_unreadable", "The device provider registry cannot be read.") from None
        if doc["sources"]:
            self._guard_remembered(doc["sources"])
        return doc, revision

    def _guard_remembered(self, sources):
        # Offline switching must never stat private backup paths. Check the destination's ancestors for
        # the original directory identity and hashes of the archive's normalized filesystem aliases.
        frozen_ids = {(device, inode) for _, device, inode in sources}
        frozen_names = {digest for digest, _, _ in sources}
        try:
            for parent in self.path.parents:
                info = lstat_or_none(parent)
                if info is not None and (info.st_dev, info.st_ino) in frozen_ids:
                    raise LibraryPathError("inside frozen directory")
            for destination in _aliases(self.path.parent, _mounts()):
                if any(_digest(_key(p)) in frozen_names for p in (destination, *destination.parents)):
                    raise LibraryPathError("overlaps frozen directory")
        except (LibraryPathError, OSError, RuntimeError):
            raise ApiRefused("profiles_path", "Device provider settings must be outside frozen V1 backups.") from None

    def check_paths(self, source=None):
        self._read(source)

    def destination_key(self):
        """Pin the nearest existing settings directory before approval, including on first use."""
        for parent in self.path.absolute().parents:
            info = lstat_or_none(parent)
            if info is not None:
                if not stat.S_ISDIR(info.st_mode) or is_link(parent) or not info.st_ino:
                    break
                return parent, info.st_dev, info.st_ino
        raise ApiRefused("profiles_path", "The provider settings destination needs a stable directory.")

    def _ensure_destination(self, expected):
        anchor, device, inode = self.destination_key()
        if expected is not None and (anchor, device, inode) != expected:
            raise ApiRefused("changed", "The provider settings destination changed. Review the connections again.")
        parent = anchor
        for part in self.path.parent.absolute().relative_to(anchor).parts:
            parent = parent / part
            try:
                parent.mkdir(mode=0o700)
            except FileExistsError:
                raise ApiRefused("changed", "The provider settings destination changed. Review again.") from None
        info = anchor.lstat()
        if is_link(anchor) or (info.st_dev, info.st_ino) != (device, inode):
            raise ApiRefused("changed", "The provider settings destination moved. Review again.")

    def snapshot(self):
        if self.path is None:
            return {}, None
        doc, revision = self._read()
        return {pid: {k: v for k, v in p.items() if k != "had_key"}
                for pid, p in doc["profiles"].items()}, revision

    def _slot(self, row):
        destination = os.path.normcase(str(self.settings.path.resolve()))
        return "GrimoireV2/provider/" + _digest([destination, row["id"], row["protocol"], row["base_url"]])

    def credentials(self, config: ModelConfig, environ):
        pid = config.endpoint.provider_id
        try:
            profiles, _ = self.snapshot()
        except ApiRefused as error:
            raise ConfigError(str(error)) from None
        row = profiles.get(config.profile_id)
        if (row is None or pid != row["id"] or config.key_env is not None
                or config.endpoint.base_url != row["base_url"] or config.endpoint.protocol != row["protocol"]
                or config.endpoint.needs_key != (row["auth"] != "none")):
            raise ConfigError("The settings do not match the imported provider connection.")
        if row["auth"] == "device":
            try:
                key = self.vault.get(self._slot(row))
            except Exception:
                raise ConfigError("The device credential store is locked or unavailable.") from None
        elif row["auth"] == "environment":
            key = environ.get(ENVIRONMENT[row["kind"], row["base_url"]])
        else:
            key = None
        if row["auth"] != "none" and not key:
            raise ConfigError("This device has no available key for this provider connection.")
        try:
            return StaticCredentials({pid: key} if key is not None else {})
        except ValueError:
            raise ConfigError("The provider credential cannot be used.") from None

    def import_connections(self, origin_id, connections, include_keys, expected, source, *, expected_destination=None):
        self.check_paths(source)
        try:
            self._ensure_destination(expected_destination)
            self.check_paths(source)
            parent = self.path.parent.stat()
            locked = self.settings._hold()  # Shared with active-settings writes, including other V2 processes.
            try:
                return self._import_locked(origin_id, connections, include_keys, expected, source, parent)
            finally:
                OsLocker().release(locked)
        except OSError:
            raise ApiRefused("profiles_unwritable", "The device provider registry could not be saved.") from None

    def _import_locked(self, origin, connections, include_keys, expected, source, parent):
        doc, revision = self._read(source)
        if revision != expected:
            raise ApiRefused("changed", "The device provider registry changed. Review it again.")
        rows = doc["profiles"]
        added, existing = 0, 0
        pending = []
        seen = set()
        for conn in connections:
            pid = imported_profile_id(origin, conn.source_id)
            had_key = conn.key is not None
            row = {"id": pid, "name": conn.name, "kind": conn.kind, "base_url": conn.base_url,
                   "protocol": conn.protocol, "models": list(conn.models), "primary": conn.primary,
                   "had_key": had_key, "auth": _default_auth(conn.kind, conn.base_url, had_key)}
            if getattr(conn, "vision", "auto") != "auto":
                row["vision"] = conn.vision
            if include_keys and had_key:
                row["auth"] = "device"
                pending.append((row, conn.key))
            prior = rows.get(pid)
            if prior is not None and prior["auth"] == "device" and had_key:
                row["auth"] = "device"
            if (pid in seen or (prior is not None and
                    (prior | {"auth": row["auth"]}) != row)):
                raise ApiRefused("profile_conflict", "A previously imported connection changed. "
                                 "Its saved profile was retained.")
            seen.add(pid)
            added += prior is None
            existing += prior is not None
            rows[pid] = row
        if seen:
            source_info = source.stat()
            for alias in sorted(_aliases(source.resolve(), _mounts())):
                protected = [_digest(_key(alias)), source_info.st_dev, source_info.st_ino]
                if protected not in doc["sources"]:
                    doc["sources"].append(protected)
        _validate(doc)
        data = _encoded(doc)
        if len(data) > MAX_BYTES:
            raise ApiRefused("profiles_invalid", "The device provider registry exceeds its size limit.")
        writes = []
        try:
            for row, secret in pending:
                slot = self._slot(row)
                old = self.vault.get(slot)
                if old is None:
                    writes.append((slot, secret))
                elif old != secret.reveal():
                    raise ApiRefused("profile_conflict", "The saved credential for this connection differs. "
                                     "Its existing key was retained.")
            if not os.path.samestat(parent, self.path.parent.stat()):
                raise ApiRefused("changed", "The provider settings destination moved. Review again.")
            for slot, secret in writes:
                self.vault.put(slot, secret.reveal())
                if self.vault.get(slot) != secret.reveal():
                    raise RuntimeError("write failed")
        except ApiRefused:
            raise
        except Exception:
            raise ApiRefused("vault_unavailable", "Unlock the device credential store and retry, "
                             "or review the connections with saved keys excluded.") from None
        if seen and etag(data) != revision:
            self._publish(data, revision, source, parent)
        return {"added": added, "existing": existing, "keys_saved": len(writes)}

    def _publish(self, data, revision, source, parent):
        self._guard((source,))
        if not os.path.samestat(parent, self.path.parent.stat()):
            raise ApiRefused("changed", "The device settings directory changed. Review again.")
        fd, temporary = tempfile.mkstemp(dir=self.path.parent, prefix=".providers-", suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as out:
                out.write(data)
                out.flush()
                os.fsync(out.fileno())
            _, found = self._read(source)
            if found != revision or not os.path.samestat(parent, self.path.parent.stat()):
                raise ApiRefused("changed", "The device provider registry changed. Review it again.")
            DiskOps().replace(temporary, self.path)
        finally:
            if os.path.samestat(parent, self.path.parent.stat()):
                Path(temporary).unlink(missing_ok=True)
