"""Additional portable editions approved only by a whole-library transfer."""
from __future__ import annotations

import hashlib
from collections import defaultdict

from grimoire.core.identity import ScopeRef
from grimoire.migrate_v1 import TooLarge
from grimoire.migrate_v1._fs import calendar_plugin_lookup
from grimoire.scene_material import SourceFile

from . import prompt_archive as prompts
from . import source_editions
from .portable_settings import PORTABLE, sensitive, settings

CONFIG, PLUGIN, INDEX, CAPTURE = "library_preferences", "calendar_source", "prompt_index", "frozen_prompt"
PENDING = {**dict.fromkeys(source_editions.FAMILIES, "source_edition_only"),
           CONFIG: "adopt_preferences", PLUGIN: "replace_calendar_provider",
           INDEX: "inspect_historical_context", CAPTURE: "inspect_historical_context"}
CAMPAIGN = {INDEX, CAPTURE, source_editions.CAMPAIGN}


def coordinate(parts):
    if len(parts) == 1 and parts[0].lower() == "config.md":
        return CONFIG
    if (len(parts) == 2 and parts[0].lower() == "calendars" and parts[1].lower().endswith(".py")
            and not parts[1].startswith("_")):
        return PLUGIN
    if len(parts) == 4 and parts[0] == "campaigns" and parts[2].lower() == "prompts":
        name = parts[3].lower()
        if name == "index.json":
            return INDEX
        if name.endswith(".json") and prompts.ID.fullmatch(name[:-5]):
            return CAPTURE
    return None


def _witnessed(entries, parts, family):
    if family == PLUGIN and not calendar_plugin_lookup(parts):
        return False
    for depth in (range(2, 4) if family in CAMPAIGN else [0]):
        component = parts[depth]
        if component == component.lower():
            continue
        path = "/".join(parts[:depth + 1])
        canonical = "/".join([*parts[:depth], component.lower()])
        if canonical in entries or not entries.get(path, {}).get("flat_lower_alias"):
            return False
    return True


def _source_text(raw):
    text = raw.decode("utf-8")
    if "\x00" in text or sensitive(text):
        raise ValueError
    return text


def capture(mapper, library_scope, members):
    if not mapper.m.get("artwork_whole_library"):
        return
    campaigns = {c.v1_id: c.campaign_id for c in mapper.out.campaigns}
    declined = {name.casefold() for name in mapper.sel.skip}
    groups = defaultdict(dict)

    def read(path):
        row = mapper.entries[path]
        raw = mapper.read(path)
        if len(raw) != row["size"] or hashlib.sha256(raw).hexdigest() != row["sha256"]:
            raise ValueError
        return raw

    def save(path, family, data, scope, subset):
        parent = mapper.entries[path]["sha256"] if subset else None
        source = SourceFile(mapper.archive, scope, path, family, hashlib.sha256(data).hexdigest(), len(data),
                            parent, members if parent else ())
        mapper.out.instruction_files.append((source, data, "selected_members" if parent else "verified_original"))

    for path, row in mapper.entries.items():
        parts = path.split("/")
        family = coordinate(parts)
        if not family or row["kind"] != "file":
            continue
        legacy = mapper.guarded(mapper.legacy_of, row)
        if not legacy or mapper.skipped(legacy):
            continue
        if any(f"v1:{mapper.archive}:{'/'.join(parts[:i])}".casefold() in declined
               for i in range(1, len(parts) + 1)):
            mapper.out.local_files.add(path)
            continue
        if not row.get("sha256") or not _witnessed(mapper.entries, parts, family):
            mapper.unresolved(legacy, "preservation_source_unverified")
            continue
        if family in CAMPAIGN:
            if (parts[1] not in campaigns or mapper.sel.skip or mapper.declined_appearances
                    or mapper.sel.unproposed):
                mapper.unresolved(legacy, "whole_file_excluded_by_selection")
                continue
            groups[parts[1]][parts[3].lower()[:-5]] = path
            continue
        try:
            raw = read(path)
            if family == CONFIG:
                values, partial = settings(raw)
                if not values:
                    if partial:
                        mapper.unresolved(legacy, "preferences_need_review")
                    else:
                        mapper.out.local_files.add(path)
                    continue
                save(path, family, prompts.encode({"settings": values, "partial": partial}), library_scope, True)
            else:
                _source_text(raw)
                save(path, PLUGIN, raw, library_scope, False)
        except (ValueError, TooLarge, RecursionError):
            mapper.unresolved(legacy, "preservation_source_unreadable")

    for cid, files in groups.items():
        scope = str(ScopeRef(campaigns[cid]))
        path = files.pop("index", None)
        if not path:
            mapper.unresolved(mapper.legacy(f"campaigns/{cid}/prompts/index.json"), "prompt_index_missing")
            continue
        try:
            raw = read(path)
            index, rows, partial = prompts.listing(raw)
            data = prompts.encode(index) if partial else raw
            save(path, INDEX, data, scope, partial)
        except (ValueError, TooLarge, RecursionError):
            mapper.unresolved(mapper.legacy(path), "prompt_index_unreadable")
            continue
        if files.keys() != rows.keys():
            mapper.unresolved(mapper.legacy(path), "prompt_inventory_mismatch")
        for ident, entry in rows.items():
            payload = files.get(ident)
            if not payload:
                mapper.unresolved(mapper.legacy(f"campaigns/{cid}/prompts/{ident}.json"), "prompt_missing")
                continue
            try:
                saved = prompts.pack(read(payload), entry, mapper.entries[path]["sha256"])
                save(payload, CAPTURE, saved, scope, True)
            except (ValueError, TooLarge, RecursionError):
                mapper.unresolved(mapper.legacy(payload), "prompt_unreadable")


def inspect(family, path, data, parent):
    """Return portable content, review flag and any exact original."""
    if family in source_editions.FAMILIES:
        if source_editions.project(path, data) != data:
            raise ValueError
        return {"text": data.decode("utf-8")}, bool(parent), None if parent else data
    if family == CONFIG:
        doc = prompts.parse(data)
        values = doc["settings"]
        if (not parent or not isinstance(values, dict) or not values or values.keys() - PORTABLE
                or any(not isinstance(v, str) or sensitive(v) for v in values.values())
                or type(doc["partial"]) is not bool):
            raise ValueError
        return {"settings": values}, doc["partial"], None
    if family == PLUGIN:
        if parent:
            raise ValueError
        return {"source": _source_text(data)}, False, data
    if family == INDEX:
        index, _, partial = prompts.listing(data)
        return index, bool(parent) or partial, None if parent else data
    if family == CAPTURE and parent:
        return prompts.unpack(data, path.split("/")[-1][:-5], parent)
    raise ValueError
