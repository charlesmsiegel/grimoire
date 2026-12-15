"""Private response-preset lookups bound to a verified V1 inventory."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import PurePath

from grimoire.core.identity import LegacyId
from grimoire.migrate_v1 import TooLarge, decode_v1_text, parse_frontmatter
from grimoire.migrate_v1._text import safe_id
from grimoire.response_lengths.values import BUILTIN_PRESETS, LEGACY_FIELDS, TARGET_FIELDS, Preset, budget_enabled, stored_count


PRESETS = "response_presets"
EVIDENCE = "response_length_evidence"
_CONFIG = "config.md"
_LAYOUT = "prompt_layout.json"
_LEGACY_OPTIONS = frozenset(f"length_{key}" for key in LEGACY_FIELDS)


def _headers(manifest: Mapping, campaigns: set[str]) -> set[str]:
    return {_CONFIG, *(row["path"] + "/campaign.md" for row in manifest["campaigns"]
                           if row["id"] in campaigns),
            *(row["path"] for row in manifest["scenes"] if row["campaign"] in campaigns)}


def _selector(snapshot, path: str) -> dict:
    if path == _CONFIG:
        status, observed = snapshot.native_child((), _CONFIG)
        if status != "present":
            return {"status": "absent" if status == "absent" else "unreadable"}
        path = observed
    entry = snapshot.entries.get(path)
    if entry is None:
        return {"status": "absent"}
    if not snapshot.is_file(path):
        return {"status": "unreadable", "path": path}
    try:
        meta, _ = parse_frontmatter(decode_v1_text(snapshot.read(path)))
    except (TooLarge, ValueError):
        return {"status": "unreadable", "path": path, "sha256": entry.sha256}
    selector = meta.get("response_preset", "").strip()
    if selector and (not safe_id(selector) or "\0" in selector or len(selector.encode("utf-8")) > 1024):
        return {"status": "invalid_selector", "path": path, "sha256": entry.sha256}
    row = {"status": "readable", "path": path, "sha256": entry.sha256}
    if selector:
        row["selector"] = selector
    return row


def _lookup(snapshot, selector: str) -> list:
    state, directory = snapshot.native_child((), PRESETS)
    if state == "present" and snapshot.is_file(directory):
        return ["root_wrong_kind", directory]
    if state != "present" or not snapshot.is_dir(directory):
        return ["absent" if state == "absent" else "pending", directory]
    status, path = snapshot.native_child((directory,), selector + ".md")
    if status == "present" and snapshot.is_dir(path):
        return ["wrong_kind", path]
    return ["pending" if status == "present" and not snapshot.is_file(path) else status, path]


def _layout_lookup(snapshot) -> list:
    status, path = snapshot.native_child((), _LAYOUT)
    return ["wrong_kind" if status == "present" and snapshot.is_dir(path) else status, path]


def _catalog_paths(snapshot) -> list[str]:
    state, root = snapshot.native_child((), PRESETS)
    if state != "present" or not snapshot.is_dir(root):
        return []
    paths = []
    for path in snapshot.entries:
        parent, _, name = path.rpartition("/")
        if parent == root and PurePath(name).match("*.md") and safe_id(PurePath(name).stem):
            paths.append(path)
    return sorted(paths)


def _builtins(lookups: Mapping) -> dict[str, str]:
    # The installed V1 templates can live on a different filesystem.
    return {selector: selector for selector, (status, _) in lookups.items()
            if status in ("absent", "root_wrong_kind") and selector in BUILTIN_PRESETS}


def capture_catalog(snapshot, manifest: Mapping) -> dict:
    """Capture only selectors and their native lookup evidence while the catalog scan is open."""
    paths = _headers(manifest, {row["id"] for row in manifest["campaigns"]})
    headers = {path: _selector(snapshot, path) for path in sorted(paths)}
    selectors = {row["selector"] for row in headers.values() if "selector" in row}
    lookups = {selector: _lookup(snapshot, selector) for selector in sorted(selectors)}
    return {"headers": headers, "lookups": lookups, "builtins": _builtins(lookups),
            "catalog_paths": _catalog_paths(snapshot), "layout": _layout_lookup(snapshot)}


def selected_catalog(manifest: Mapping, campaigns: set[str], whole: bool) -> dict:
    if not campaigns and not whole:
        return {"headers": {}, "lookups": {}, "builtins": {}, "catalog_paths": [], "layout": None, "whole": False}
    private = manifest[EVIDENCE]
    headers = {path: private["headers"][path] for path in sorted(_headers(manifest, campaigns))}
    selectors = {row["selector"] for row in headers.values() if "selector" in row}
    paths = private["catalog_paths"] if whole else []
    return {"headers": headers, "lookups": {selector: private["lookups"][selector] for selector in sorted(selectors)},
            "builtins": {selector: name for selector, name in private["builtins"].items() if selector in selectors},
            "catalog_paths": paths, "layout": private["layout"], "whole": whole}


def matches_catalog(snapshot, evidence: Mapping) -> bool:
    """Recheck selected headers and native lookups against the private saved inventory."""
    return (evidence["headers"] == {path: _selector(snapshot, path) for path in evidence["headers"]} and
            evidence["lookups"] == {selector: _lookup(snapshot, selector) for selector in evidence["lookups"]} and
            evidence["builtins"] == _builtins(evidence["lookups"]) and
            (evidence["layout"] is None or evidence["layout"] == _layout_lookup(snapshot)) and
            (not evidence["whole"] or evidence["catalog_paths"] == _catalog_paths(snapshot)))


def _source_row(path: str, entry) -> dict:
    return {"path": path, "sha256": entry.sha256, "size": entry.size}


def _values(snapshot, evidence: Mapping) -> dict:
    scopes = {}
    for path, proof in evidence["headers"].items():
        status = proof["status"]
        if status in ("readable", "invalid_selector"):
            meta, _ = parse_frontmatter(decode_v1_text(snapshot.read(proof["path"])))
        else:
            meta = {}
        values, invalid = {}, []
        for name in sorted(meta.keys() & (TARGET_FIELDS | _LEGACY_OPTIONS)):
            value = stored_count(meta[name])
            if value is not None:
                values[name] = value
            elif meta[name]:
                invalid.append(name)
        if "selector" in proof:
            values["response_preset"] = proof["selector"]
        elif status == "invalid_selector":
            invalid.append("response_preset")
        scopes[path] = {"status": status, "path": proof.get("path"), "sha256": proof.get("sha256"),
                        "values": values, "invalid": invalid}
    return scopes


def review_inputs(snapshot, evidence: Mapping) -> dict:
    """Materialize the typed portable inputs using only the selected verified snapshot."""
    paths = set(evidence["catalog_paths"])
    paths.update(path for status, path in evidence["lookups"].values()
                 if status == "present" and path and snapshot.is_file(path))
    wrong_kind = {path for path in paths if snapshot.is_dir(path)}
    wrong_kind.update(path for status, path in evidence["lookups"].values() if status == "wrong_kind")
    presets = {}
    for path in sorted(paths - wrong_kind):
        entry = snapshot.entries[path]
        row = _source_row(path, entry)
        try:
            LegacyId("response-lengths", path)
        except ValueError:
            presets[path] = {"source": row, "status": "unrepresentable_path", "raw": None}
            continue
        raw = None
        try:
            raw = snapshot.read(path)
            meta, _ = parse_frontmatter(decode_v1_text(raw))
        except (TooLarge, ValueError):
            presets[path] = {"source": row, "status": "unreadable", "raw": raw}
            continue
        identifier = PurePath(path).stem
        preset = Preset.from_metadata(identifier, meta)
        presets[path] = {"source": row, "status": "readable" if preset.valid else "invalid_named_length",
                         "raw": raw, "name": preset.name, "description": preset.description,
                         "named_length": preset.named_length, "explicit": dict(preset.explicit),
                         "style_id": meta.get("style_id", "")}
    layout = None
    layout_on = False
    config_proof = evidence["headers"].get(_CONFIG, {})
    if config_proof.get("status") in ("readable", "invalid_selector"):
        config, _ = parse_frontmatter(decode_v1_text(snapshot.read(config_proof["path"])))
        layout_on = config.get("prompt_layout_enabled") == "on"
    layout_status, layout_path = evidence["layout"] or ("absent", None)
    if layout_status == "present" and layout_path and snapshot.is_file(layout_path):
        try:
            layout = json.loads(decode_v1_text(snapshot.read(layout_path)))
        except (TooLarge, ValueError, RecursionError):
            layout_status = "malformed"
    elif layout_status == "present":
        layout_status = "pending"
    shown = None if layout_on and layout_status == "pending" else budget_enabled(layout_on, layout)
    return {"headers": _values(snapshot, evidence), "lookups": evidence["lookups"], "presets": presets, "wrong_kind": wrong_kind,
            "builtins": evidence["builtins"], "catalog_paths": evidence["catalog_paths"],
            "whole": evidence["whole"],
            "budget": {"enabled": shown, "layout_on": layout_on, "layout_status": layout_status,
                       "layout_path": layout_path,
                       "layout_sha256": snapshot.entries[layout_path].sha256 if layout_path in snapshot.entries else None}}
