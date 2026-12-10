"""Capture only the named serving connection's rewrite rules alongside a reviewed campaign."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from grimoire.core.identity import ScopeRef
from grimoire.library import paths as library_paths
from grimoire.migrate_v1 import decode_v1_text, parse_frontmatter, parse_posts
from grimoire.migrate_v1._text import safe_id
from grimoire.scene_material import SourceFile
from ._provider_files import _check_kind, _directory, _read_file, _MAX_FILE_BYTES, _windows_reserved, changed


def _connections(desired, campaign):
    names = set()
    def add(value):
        if (isinstance(value, str) and value and safe_id(value) and value.isprintable() and
                not _windows_reserved(value) and not any(c in '<>"|?*' for c in value)):
            names.add(value)
    for scene in campaign.scenes:
        _, body = parse_frontmatter(decode_v1_text(scene.original))
        parsed, _ = parse_posts(body, [])
        for row, post in zip(scene.historical_posts, parsed):
            if row.kind != "comment":
                add(post.response.get("connection"))
    for source, data, _ in desired.instruction_files:
        if source.scope != str(ScopeRef(campaign.campaign_id)) or source.family not in ("alternates", "responses"):
            continue
        try:
            value = json.loads(data)
        except (ValueError, RecursionError):
            continue
        stack = [value]
        while stack:
            value = stack.pop()
            if isinstance(value, list):
                stack.extend(value)
            elif isinstance(value, dict):
                add(value.get("connection"))
                stack.extend(value.values())
    return sorted(names)


def _rules(directory, key, connection):
    """Check the actual connection exists as a regular file without opening the credential document."""
    parent = directory / "llm_connections"
    mounted = {m.point for m in library_paths._mounts()}
    if parent in mounted:
        raise changed()
    with _directory(directory) as (fd, actual):
        if tuple(key) != actual:
            raise changed()
        if not parent.exists():
            return None
        with _directory(parent, fd) as (conn_fd, conn_key):
            if conn_key[0] != actual[0]:
                raise changed()
            descriptor = parent / (connection + ".md")
            rules = parent / (connection + ".regex.json")
            if descriptor in mounted or rules in mounted:
                raise changed()
            try:
                info = os.stat(descriptor if conn_fd is None else descriptor.name, dir_fd=conn_fd, follow_symlinks=False)
                _check_kind(info, directory=False)
                if info.st_dev != actual[0]:
                    raise changed()
                return _read_file(rules, conn_fd, actual[0], _MAX_FILE_BYTES)
            except FileNotFoundError:
                return None


def extend(desired, manifest, read, directory, key):
    rows = {e["path"]: e for e in manifest["entries"]}
    archive = manifest["archive_id"]
    if rows.get("prompt_layout.json", {}).get("sha256") and rows.get("config.md", {}).get("sha256"):
        data = read("config.md")
        header, _ = parse_frontmatter(decode_v1_text(data))
        desired.prompt_layout = {"enabled": header.get("prompt_layout_enabled") == "on",
                                 "config_sha256": hashlib.sha256(data).hexdigest()}
    for campaign in desired.campaigns:
        scope = str(ScopeRef(campaign.campaign_id))
        for path, family in (("regex.json", "global_regex"), ("prompt_layout.json", "prompt_layout")):
            if rows.get(path, {}).get("sha256"):
                data = read(path)
                source = SourceFile(archive, scope, path, family, hashlib.sha256(data).hexdigest(), len(data))
                desired.instruction_files.append((source, data, "verified_original"))
        if directory is None:
            continue
        for connection in _connections(desired, campaign):
            first = _rules(Path(directory), key, connection)
            if _rules(Path(directory), key, connection) != first:
                raise changed()
            if first is None:
                continue
            data, _ = first
            path = "llm_connections/" + connection + ".regex.json"
            source = SourceFile(archive, scope, path, "connection_regex", hashlib.sha256(data).hexdigest(), len(data))
            desired.instruction_files.append((source, data, "verified_original"))
