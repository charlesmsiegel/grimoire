"""Pack discovery follows the 0.2.1 module registry and load_pack_at member lookups."""
from __future__ import annotations

import re
import hashlib

from grimoire.mechanics.v1 import released_packs

from . import _text

_META_FILES = {"module.md": "manifest", "sheets.json": "sheets", "checks.json": "checks",
               "theme.json": "theme", "layout.json": "layout"}
_CONTENT_KINDS = frozenset(("locations", "lore", "items", "groups", "creatures"))
_MODULE_ID = re.compile(r"[a-z0-9][a-z0-9._-]*")


def member_role(parts):
    """Candidate relative to a pack root. Registry and sibling membership are checked separately."""
    if len(parts) == 1:
        return _META_FILES.get(parts[0])
    if len(parts) == 2 and parts[0] == "rules" and parts[1].endswith(".md"):
        return "rule"
    if len(parts) == 3 and parts[0] == "content" and parts[1] in _CONTENT_KINDS:
        name = parts[2]
        for suffix, role in ((".sheet.json", "content_sheet"), (".md", "content")):
            if name.endswith(suffix) and _text.safe_id(name[:-len(suffix)]):
                return role
    return None


def registry(snapshot):
    result = {}
    for entry in snapshot.files("module_member"):
        parts = entry.path.split("/")
        if (len(parts) == 3 and parts[2] == "module.md" and _MODULE_ID.fullmatch(parts[1])
                and snapshot.is_file(entry.path)):
            result[parts[1]] = entry
    return result


def inventory(ctx, requested=()):
    manifests = registry(ctx.snap)
    packs = {}
    for mid, header in manifests.items():
        text = ctx.read_text(header)
        meta = _text.parse_frontmatter(text)[0] if text is not None else {}
        packs[mid] = {"id": mid, "origin": "user", "name": meta.get("name", mid), "path": f"modules/{mid}", "members": []}
    for entry in ctx.snap.files("module_member"):
        parts = entry.path.split("/")
        pack = packs.get(parts[1])
        if pack is None:
            continue
        role = entry.layout.coords["role"]
        if role == "content_sheet" and not ctx.snap.is_file(entry.path.removesuffix(".sheet.json") + ".md"):
            continue
        pack["members"].append({"path": entry.path, "role": role, "size": entry.size, "sha256": entry.sha256})
    for mid in sorted(set(requested) & set(released_packs.PACK_IDS) - set(packs)):
        # A directory, refused entry or unreadable user manifest at the registry lookup still shadows the release.
        if f"modules/{mid}/module.md" in ctx.snap.entries:
            continue
        root = f"{released_packs.RELEASE}/{mid}"
        header = released_packs.read(f"{root}/module.md").decode("utf-8")
        members = []
        for name in released_packs.filenames(mid):
            path = f"{root}/{name}"
            raw = released_packs.read(path)
            members.append({"path": path, "role": member_role(name.split("/")),
                            "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()})
        packs[mid] = {"id": mid, "origin": released_packs.RELEASE, "name": _text.parse_frontmatter(header)[0]["name"],
                      "path": root, "members": members}
    for mid, pack in packs.items():
        pack["load_errors"] = []
        if pack["origin"] == "user":
            pack["has_css"] = pack["path"] + "/theme.css" in ctx.snap.entries
    for entry in ctx.snap.entries.values():
        parts = entry.path.split("/")
        if len(parts) < 4 or parts[0] != "modules" or parts[2] != "content":
            continue
        pack = packs.get(parts[1])
        if pack is None or pack["origin"] != "user":
            continue
        if len(parts) == 4 and entry.kind == "dir" and parts[3] not in _CONTENT_KINDS:
            pack["load_errors"].append(f"content/{parts[3]}: unknown kind")
        if (len(parts) == 5 and parts[3] in _CONTENT_KINDS and parts[4].endswith(".md")
                and not _text.safe_id(parts[4][:-3])):
            pack["load_errors"].append(f"content/{parts[3]}/{parts[4][:-3]}: unusable id")
    for pack in packs.values():
        pack["load_errors"].sort()
    return [packs[mid] for mid in sorted(packs)]


def sheet_coordinates(rest, scope):
    """Tagged sheets.reader.list_refs and world_list_refs use kind--holder.json."""
    campaign = scope["scope"] == "campaign"
    if rest[0] != "sheets" or len(rest) != (2 if campaign else 3):
        return None
    module = None if campaign else rest[1]
    if module is not None and not _text.safe_id(module):
        return None
    name = rest[-1]
    kind, separator, holder = name.removesuffix(".json").partition("--")
    if (not name.endswith(".json") or not separator or kind not in _CONTENT_KINDS | {"characters", "pcs"}
            or not _text.safe_id(holder)):
        return None
    return {**scope, "module": module, "kind": kind, "holder": holder}


def sheet_inventory(ctx):
    return [{"path": item.path, "sha256": item.sha256, "size": item.size, **item.layout.coords}
            for item in ctx.snap.files("rules_sheet")]
