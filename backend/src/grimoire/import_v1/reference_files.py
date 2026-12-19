"""Capture and open only the library and world resources authorized by V1 review."""
from __future__ import annotations

import base64
import hashlib
import json

from grimoire.core.identity import ScopeRef
from grimoire.history_original import OriginalUnavailable
from grimoire.migrate_v1 import TooLarge
from grimoire.scene_material import SourceFile

from . import preserved_files as extra
from . import reference_data as ref
from . import source_editions
from ._receipts import reviewed_head
from .story_ledgers import read_approved

_MEMBERS = (("recognized_values",),)


def _literal(path):
    parts = path.split("/")
    if len(parts) == 2:
        return "styles/" + parts[-1][:-3] + ".md"
    parts[-1] = parts[-1].lower()
    return "/".join(parts)


def _witnessed(entries, path, canonical):
    if path == canonical:
        return True
    if canonical in entries:
        return False
    parts = path.split("/")
    if len(parts) == 2 and parts[0] != "styles":
        if "styles" in entries or not entries.get(parts[0], {}).get("flat_lower_alias"):
            return False
    return (parts[-1] == canonical.split("/")[-1] or entries[path].get("flat_lower_alias") is True)


def capture(mapper):
    extra.capture(mapper, ref.LIBRARY, _MEMBERS)
    source_editions.capture(mapper, ref.LIBRARY, _MEMBERS)
    whole = mapper.m.get("artwork_whole_library", False)
    worlds = mapper.m.get("reviewed_full_worlds", mapper.sel.worlds)
    candidates = {}
    for path, row in mapper.entries.items():
        family = ref.coordinate(path)
        if not family or family in extra.PENDING or row.get("kind") != "file" or not row.get("sha256"):
            continue
        if family in ref.LIBRARY_KINDS:
            if not whole:
                continue
            scope = ref.LIBRARY
        else:
            world = path.split("/")[1]
            scope = mapper.sel.worlds.get(world)
            if world not in worlds or scope not in mapper.out.sources:
                continue
        canonical = _literal(path)
        legacy = mapper.guarded(mapper.legacy_of, row)
        if not legacy or mapper.skipped(legacy) or mapper.skipped(mapper.legacy(canonical)):
            continue
        if not _witnessed(mapper.entries, path, canonical):
            mapper.unresolved(legacy, "reference_filename_unverified")
            continue
        candidates.setdefault(canonical, []).append((path, family, scope))

    for matches in candidates.values():
        for path, family, scope in matches:
            legacy = mapper.legacy(path)
            if len(matches) != 1:
                mapper.unresolved(legacy, "reference_filename_ambiguous")
                continue
            row = mapper.entries[path]
            try:
                raw = mapper.read(path)
                if len(raw) != row["size"] or hashlib.sha256(raw).hexdigest() != row["sha256"]:
                    raise ValueError
                _, partial, data = ref.project(family, path, raw)
            except (TooLarge, ValueError, RecursionError):
                mapper.unresolved(legacy, "reference_unreadable")
                continue
            subset = partial and family not in (ref.STYLE, ref.TAGS)
            source = SourceFile(mapper.archive, scope, path, family, hashlib.sha256(data).hexdigest(), len(data),
                                row["sha256"] if subset else None, _MEMBERS if subset else ())
            mapper.out.instruction_files.append((source, data, "selected_members" if subset else "verified_original"))


def describe(row, data):
    family = row["family"]
    row["consumers"] = ["imports.v1_reference_files"]
    row["pending_consumers"] = [ref.PENDING[family]]
    if family in source_editions.FAMILIES:
        row.pop("pending_consumers")
        if not row.get("parent_sha256"):
            row["preserved_original"] = True
        else:
            row["limitations"] = {"local_fields_withheld": True}
        return "settings" if family == source_editions.LIBRARY else "campaign_state" if family == source_editions.CAMPAIGN else "world_state"
    if family in extra.PENDING:
        _, partial, original = extra.inspect(family, row["path"], data, row.get("parent_sha256"))
        if original is not None:
            row["preserved_original"] = True
        if partial:
            row["limitations"] = {"reference_review": True}
            return None
        return "campaign_state" if family in extra.CAMPAIGN else "settings"
    if row.get("parent_sha256") or ref.project(family, row["path"], data)[1]:
        row["limitations"] = {"reference_review": True}
        return None
    return "settings" if family in ref.LIBRARY_KINDS else "world_state"


def _edition(archive, row, sources, campaigns):
    path, family, scope = row["path"], row["family"], row["scope"]
    expected = (source_editions.coordinate(path.split("/")) if family in source_editions.FAMILIES
                else ref.coordinate(path))
    if expected != family:
        raise OriginalUnavailable("Unrecognized reference path")
    if family in extra.CAMPAIGN:
        legacy = f"v1:{archive}:campaigns/{path.split('/')[1]}/campaign.md"
        if (legacy, scope) not in campaigns:
            raise OriginalUnavailable("Invalid prompt owner")
    elif family in ref.LIBRARY_KINDS:
        if scope != ref.LIBRARY:
            raise OriginalUnavailable("Invalid library scope")
    else:
        legacy = f"v1:{archive}:worlds/{path.split('/')[1]}/world.md"
        if (legacy, scope) not in sources:
            raise OriginalUnavailable("Invalid world scope")
    parent = row.get("parent_sha256")
    status = "selected_members" if parent else "verified_original"
    source = SourceFile(archive, scope, path, family, row["sha256"], row["size"], parent,
                        row.get("members", ()))
    if (row.get("ref") != str(source.pin) or row.get("status") != status
            or source.members != (_MEMBERS if parent else ())):
        raise OriginalUnavailable("Unverified resource")
    return source


def editions(store, archive, owner):
    head, _ = reviewed_head(store, archive, owner)
    sources = {(s["legacy_id"], s["source"]) for s in head["mapping"].get("sources", ())}
    campaigns = {(c["legacy_id"], str(ScopeRef(c["campaign_id"]))) for c in head["mapping"].get("campaigns", ())}
    items = {}
    for row in head["mapping"].get("instruction_sources", ()):
        if row.get("family") in ref.PENDING:
            source = _edition(archive, row, sources, campaigns)
            items[str(source.pin)] = source
    return head, items


def _read(store, owner, source, written):
    data = read_approved(store, owner, source, written)
    if source.family in extra.PENDING:
        portable, partial, original = extra.inspect(source.family, source.path, data, source.parent_sha256)
        return original, portable, partial
    rows, partial, _ = ref.project(source.family, source.path, data)
    if partial and source.family not in (ref.STYLE, ref.TAGS):
        raise OriginalUnavailable("Invalid reference projection")
    return data, rows, partial or bool(source.parent_sha256)


def check(store, archive, owner, key, digest, use):
    head, items = editions(store, archive, owner)
    source = items[use["ref"]]
    if ((source.path, source.parent_sha256 or source.sha256, source.scope, source.family)
            != (key, digest, use["scope"], use["family"])):
        raise OriginalUnavailable("Wrong reference file")
    original, _, partial = _read(store, owner, source, head["written"])
    if use["operation"] == "read_reference_original":
        if original is None or source.parent_sha256 and source.family != extra.CAPTURE:
            raise OriginalUnavailable("No original")
    elif use["operation"] == "read_reference_portable":
        if source.family not in extra.PENDING:
            raise OriginalUnavailable("No portable edition")
    elif partial:
        return {"status": "pending", "reason": "reference_review"}
    return None


def browse(store, archive, owner, run, edition, query, offset, original, model, portable=False):
    with store.read_pass():
        head, items = editions(store, archive, owner)
        if run != head["run"]:
            raise OriginalUnavailable("The V1 report changed. Reopen it.")
        needle = query.casefold()
        if edition is None:
            if original or portable or model is not None:
                raise ValueError
            choices = [{"edition": pin, "path": s.path, "scope": s.scope, "family": s.family,
                        "sha256": s.parent_sha256 or s.sha256} for pin, s in items.items()
                       if needle in s.path.casefold()]
            choices.sort(key=lambda r: r["path"])
            return {"editions": choices[offset:offset + 20], "total": len(choices)}
        source = items[edition]
        raw, rows, partial = _read(store, owner, source, head["written"])
    if original:
        if portable or raw is None or model is not None or source.parent_sha256 and source.family != extra.CAPTURE:
            raise ValueError
        return {"original": base64.b64encode(raw).decode("ascii")}
    if portable:
        if source.family not in extra.PENDING or model is not None:
            raise ValueError
        return {"portable": base64.b64encode(json.dumps(rows, ensure_ascii=False).encode()).decode("ascii")}
    result = {"partial": partial, "has_original": not source.parent_sha256}
    if source.family in extra.PENDING:
        result.update(has_original=raw is not None, has_portable=True)
        text = rows["text"] if source.family in source_editions.FAMILIES else json.dumps(rows, ensure_ascii=False, indent=2)
        rows = [{"text": text[i:i + 4096]} for i in range(0, len(text), 4096)]
    if model is not None:
        if source.family != ref.PRICING:
            raise ValueError
        result["matched"] = ref.rate_for(rows, model)
    if needle:
        rows = [row for row in rows if needle in json.dumps(row, ensure_ascii=False).casefold()]
    return {**result, "rows": rows[offset:offset + 20], "total": len(rows)}
