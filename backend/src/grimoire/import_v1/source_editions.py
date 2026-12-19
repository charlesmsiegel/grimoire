"""Preserve the owner's authored sources separately from playable conversions."""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter

from grimoire.core.identity import ScopeRef
from grimoire.migrate_v1 import TooLarge, _layout
from grimoire.migrate_v1._mechanics import climate_document
from grimoire.migrate_v1._text import safe_id
from grimoire.scene_material import SourceFile

from .continuity import DecisionObject
from .portable_settings import LOCAL_KEYS, sensitive

LIBRARY = "library_source"
WORLD = "world_source"
CAMPAIGN = "campaign_source"
FAMILIES = {LIBRARY, WORLD, CAMPAIGN}
_OWNED = {"campaign_meta", "world_meta", "actor_meta", "card", "persona", "flat_record",
          "ledger_appearances", "ledger_deleted", "ledger_detached", "ledger_sync", "asset_sidecar",
          "placement", "expression_manifest", "collection", "actor_sidecar", "rules_sheet"}
_LOCAL = re.compile(
    r"(?i)(?:^|_)(?:provider|connection|connection_id|auth|nonce|keyring|password|secret_key|"
    r"access_key|api_key|authorization|credential|credentials|lease|token|api_token|cookie|"
    r"store_root|campaign_root|world_root|backup_dir|base_url|private_key)$"
)
_REVISION = re.compile(r"[0-9]{8}T[0-9]{12}Z(?:-[0-9]+)?\.md")


def _actor(parts):
    if len(parts) == 5 and parts[0] == "pcs" and parts[2] == "history":
        return bool(safe_id(parts[1]) and safe_id(parts[3]) and _REVISION.fullmatch(parts[4]))
    if len(parts) != 3 or not safe_id(parts[1]):
        return False
    kind, _, name = parts
    if kind == "characters":
        return name in {"character.md", "voice_anchor.md", "tagline.md"} or (
            name.endswith(".json") and safe_id(name[:-5]))
    return kind == "pcs" and name.endswith(".md") and safe_id(name[:-3])


def _standalone_art(parts):
    if (parts[0] in _layout.ACTOR_BASES and len(parts) >= 5 and parts[2] == "assets"
            and safe_id(parts[1]) and safe_id(parts[3])):
        return _layout._asset(tuple(parts[4:]), {"version": parts[3]}).family
    return None


def coordinate(parts):
    root, *rest = parts
    name = parts[-1]
    if root in ("worlds", "campaigns") and len(rest) >= 2:
        scoped = rest[1:]
        if (root == "campaigns" and len(scoped) == 3 and scoped[0] == "scene-history"
                and re.fullmatch("[0-9a-f]{32}", scoped[1])
                and (name == "presentation.json" or re.fullmatch(r"[0-9a-f]{64}\.json", name))):
            return CAMPAIGN
        if (_layout.classify(tuple(parts), False).family in _OWNED or _actor(scoped)
                or len(scoped) == 1 and name in {"plotmap.json", "regex.json", "default_prompt.md"}
                or root == "campaigns" and len(scoped) == 1 and name in {"activity.txt", "revision.txt"}):
            return WORLD if root == "worlds" else CAMPAIGN
    elif root == "climates" and len(rest) == 1 and name.endswith(".json") and safe_id(name[:-5]):
        return LIBRARY
    elif root == "modules" and len(rest) >= 2 and _layout.classify(tuple(parts), False).family == "module_member":
        return LIBRARY
    elif root in _layout.ACTOR_BASES and (_actor(parts) or _standalone_art(parts) in _OWNED):
        return LIBRARY
    elif not rest and name in {"prompt_layout.json", "regex.json"}:
        return LIBRARY
    return None


def _local(key):
    name = key.strip().lower().replace("-", "_").replace(" ", "_")
    return name in LOCAL_KEYS or name.startswith("route_") or _LOCAL.search(name) or sensitive(name + ":")


def _clean(value, depth=0):
    if depth > 64:
        raise ValueError
    if isinstance(value, DecisionObject):
        if value.duplicates:
            raise ValueError
        return {key: _clean(v, depth + 1) for key, v in value.items() if not _local(key)}
    if isinstance(value, list):
        return [_clean(v, depth + 1) for v in value]
    if isinstance(value, str) and sensitive(value):
        raise ValueError
    return value


def project(path, raw):
    text = raw.decode("utf-8")
    if "\x00" in text:
        raise ValueError
    if path.endswith(".json"):
        doc = json.loads(text, object_pairs_hook=DecisionObject)
        value = _clean(doc)
        # Validate finite numbers and Unicode even on a byte-exact transfer.
        encoded = json.dumps(value, allow_nan=False, ensure_ascii=False).encode()
        if path.startswith("climates/"):
            climate_document(encoded, path.split("/")[-1][:-5])
        if doc != value:
            return encoded
    else:
        # Omit device settings in the header while preserving the exact body.
        lines = text.splitlines(keepends=True)
        if lines and lines[0].rstrip("\r\n") == "---":
            end = next((i for i in range(1, len(lines)) if lines[i].rstrip("\r\n") == "---"), None)
            if end is None:
                raise ValueError
            header = [line for line in lines[1:end] if ":" not in line or not _local(line.partition(":")[0])
                      or re.fullmatch(r"inference_(?:format|retired):\s*[0-9]+", line.strip())]
            text = "".join([lines[0], *header, *lines[end:]])
        if sensitive(text):
            raise ValueError
        return text.encode()
    return raw


def declined_paths(selection, archive):
    """Declining a header also declines its owned tree, through every native writer."""
    prefix = f"v1:{archive}:"
    result = set()
    for legacy in selection.skip:
        if not legacy.startswith(prefix):
            continue
        path = legacy[len(prefix):].casefold()
        result.add(path)
        parts = path.split("/")
        if len(parts) >= 3 and (parts[-3], parts[-1]) in {
            ("characters", "character.md"), ("pcs", "pc.md"), ("modules", "module.md"),
            ("worlds", "world.md"), ("campaigns", "campaign.md")
        }:
            result.add(path.rpartition("/")[0])
    return result


def declined(path, skipped):
    parts = path.casefold().split("/")
    return any("/".join(parts[:i]) in skipped for i in range(1, len(parts) + 1))


def _blocked_owners(mapper):
    chosen = {"world": mapper.sel.worlds, "campaign": mapper.sel.campaigns}
    blocked = {(kind + "s", name.casefold()) for kind, name in mapper.sel.unproposed if name not in chosen[kind]}
    for legacy in mapper.sel.skip:
        coords = legacy.split(":", 2)[-1].casefold().split("/")
        if coords[0] in ("worlds", "campaigns", "characters", "pcs", "modules"):
            blocked.add(tuple(coords[:2]))
    for cid, _ in mapper.declined_appearances:
        blocked.add(("campaigns", cid.casefold()))
    for row in mapper.m["campaigns"]:
        if ("worlds", (row.get("world") or "").casefold()) in blocked:
            blocked.add(("campaigns", row["id"].casefold()))
    return blocked


def _public_history(mapper, parts, identities, data):
    from ._stage_art import checkpoint, presentation

    _, cid, _, identity, name = parts
    if identities[cid, identity] != 1:
        return False
    if name == "presentation.json":
        doc = json.loads(data)
        return (isinstance(doc, dict) and type(doc.get("format")) is int and doc["format"] == 1
                and doc.get("posts") == presentation(mapper, cid, identity))
    return checkpoint(mapper, "/".join(parts), identity, name[:-5]) is not None


def _recognized_owner(mapper, parts, pack_members):
    if parts[0] == "modules":
        return "/".join(parts) in pack_members
    offset = 2 if parts[0] in {"worlds", "campaigns"} else 0
    if parts[offset] not in _layout.ACTOR_BASES:
        return True
    base, actor = parts[offset:offset + 2]
    if not safe_id(actor):
        return False
    name = "pc.md" if base == "pcs" else "character.md"
    header = "/".join([*parts[:offset + 2], name])
    return bool(mapper.entries.get(header, {}).get("sha256"))


def native_safe(path, data):
    try:
        return project(path, data) == data
    except (ValueError, RecursionError, OverflowError):
        return False


def check_instructions(mapper):
    """An overlapping native instruction must not republish withheld fields."""
    retained = []
    for source, data, status in mapper.out.instruction_files:
        if source.family in {"campaign_default", "world_default", "campaign_regex", "world_regex",
                             "global_regex", "prompt_layout", "connection_regex"}:
            if mapper.skipped(mapper.legacy(source.path)) or not native_safe(source.path, data):
                mapper.unresolved(mapper.legacy(source.path), "instruction_fields_withheld")
                continue
        retained.append((source, data, status))
    mapper.out.instruction_files = retained


def capture(mapper, library, members):
    if not mapper.m.get("preserve_sources") or not mapper.m.get("artwork_whole_library"):
        return
    campaigns = {c.v1_id: str(ScopeRef(c.campaign_id)) for c in mapper.out.campaigns}
    identities = Counter((c.v1_id, s.history.source.scene_id) for c in mapper.out.campaigns for s in c.scenes)
    blocked = _blocked_owners(mapper)
    pack_members = {item["path"] for pack in mapper.m.get("mechanics_packs", ())
                    if pack["origin"] == "user" and pack["id"] in mapper.sel.packs for item in pack["members"]}
    skipped = mapper.declined_paths
    for path, row in mapper.entries.items():
        if row["kind"] != "file":
            continue
        parts = path.split("/")
        kind = coordinate(parts)
        portrait = _standalone_art(parts) == "legacy_image"
        local_art = parts[0] == "campaigns" and row.get("family") == "legacy_image"
        if portrait or local_art:
            kind = LIBRARY if portrait else CAMPAIGN
        if not kind or not _recognized_owner(mapper, parts, pack_members):
            continue
        legacy = mapper.guarded(mapper.legacy_of, row)
        if not legacy or mapper.skipped(legacy):
            continue
        folded = path.casefold().split("/")
        if (tuple(folded[:2]) in blocked
                or "assets" in folded and any(s == "assets" or s.startswith("assets/") for s in skipped)):
            mapper.unresolved(legacy, "whole_file_excluded_by_selection")
            continue
        scope = library
        if kind == WORLD:
            scope = mapper.sel.worlds.get(parts[1])
            if scope not in mapper.out.sources:
                scope = None
        elif kind == CAMPAIGN:
            scope = campaigns.get(parts[1])
        if not scope or not row.get("sha256"):
            mapper.unresolved(legacy, "source_edition_unavailable")
            continue
        if portrait or local_art:
            from ._scope_art import archive_original
            archive_original(mapper, row, "import:" + mapper.archive if portrait else scope)
            continue
        try:
            raw = mapper.read(path)
            if len(raw) != row["size"] or hashlib.sha256(raw).hexdigest() != row["sha256"]:
                raise ValueError
            data = project(path, raw)
            if kind == CAMPAIGN and parts[2] == "scene-history" and (
                    data != raw or not _public_history(mapper, parts, identities, data)):
                raise ValueError
        except (TooLarge, ValueError, RecursionError, OverflowError):
            mapper.unresolved(legacy, "source_edition_unreadable")
            continue
        parent = row["sha256"] if data != raw else None
        source = SourceFile(mapper.archive, scope, path, kind, hashlib.sha256(data).hexdigest(), len(data),
                            parent, members if parent else ())
        mapper.out.instruction_files.append((source, data, "selected_members" if parent else "verified_original"))


AUDIT_OPERATIONS = {"verify_protected_original", "verify_protected_projection", "verify_art_original",
                    "preserve_source"}


def preservation(uses, status):
    ready = [u["operation"] for u in uses if u["status"] == status]
    if any(op == "read_original" or op.endswith("_original") for op in ready):
        return "original"
    if any(op in ("read_reference_portable", "read_portable_history", "verify_protected_projection")
           for op in ready):
        return "projected"
    if any(u["operation"] == "preserve_source" and u["status"] == "excluded" for u in uses):
        return "excluded"
    return "unverified"


def account(entries, selection, mapping, reviewed, local_files, archive):
    """Account for the actual preview. Never infer custody from a file hash or an editable conversion."""
    saved = {}
    for s in mapping.get("instruction_sources", ()):
        key = (s["path"], s.get("parent_sha256") or s["sha256"])
        if key not in saved or s["family"] in FAMILIES:
            saved[key] = s
    art = {(s["path"], s["sha256"]): s for s in mapping.get("art_originals", ())}
    sidecars = {s["legacy_id"]: s for s in mapping.get("portrayal_sidecars", ())}
    skipped = declined_paths(selection, archive)
    for path, entry in entries.items():
        if entry["kind"] != "file":
            continue
        digest = entry.get("sha256")
        before = reviewed.get(path, {})
        uses = list(before.get("uses", ())) if before.get("sha256") == digest else []
        source = saved.get((path, digest))
        image = art.get((path, digest))
        if (declined(path, skipped) or entry.get("disposition") in {"excluded", "ignored"}
                or path in local_files or entry.get("family") == "expression_pins"
                or path.split("/")[-1] == "membership_review_tokens.json"):
            uses = [{"operation": "preserve_source", "status": "excluded", "reason": "selection_or_local_only"}]
        elif source and source["family"] in FAMILIES:
            partial = bool(source.get("parent_sha256"))
            uses.append({"operation": "read_reference_portable" if partial else "read_reference_original",
                         "ref": source["ref"], "scope": source["scope"], "family": source["family"],
                         "status": "planned"})
            if partial:
                uses.append({"operation": "read_reference_original", "family": source["family"], "status": "excluded",
                             "reason": "local_fields_withheld"})
        elif preservation(uses, "planned") == "unverified":
            if image:
                uses.append({"operation": "verify_art_original", "pin": image["pin"], "scope": image["scope"],
                             "status": "planned"})
            elif source:
                operation = "verify_protected_projection" if source.get("parent_sha256") else "verify_protected_original"
                uses.append({"operation": operation, "ref": source["ref"], "status": "planned"})
            elif entry.get("legacy_id") in sidecars:
                sidecar = sidecars[entry["legacy_id"]]
                uses.append({"operation": "read_original", "ref": sidecar["ref"],
                             "legacy_id": sidecar["legacy_id"], "status": "planned"})
            else:
                uses.append({"operation": "preserve_source", "status": "pending", "reason": "preservation_unverified"})
        reviewed[path] = {"sha256": digest, "uses": uses, "preservation": preservation(uses, "planned")}


def verify_protected(store, archive, owner, key, digest, use):
    """Verify protected bytes privately without adding a download or granting play access."""
    from ._receipts import reviewed_head
    from .story_ledgers import read_approved

    head, _ = reviewed_head(store, archive, owner)
    row = next((s for s in head["mapping"]["instruction_sources"] if s["ref"] == use["ref"]), None)
    if not row or row["path"] != key or (row.get("parent_sha256") or row["sha256"]) != digest:
        raise ValueError("Unapproved source")
    source = SourceFile(archive, row["scope"], key, row["family"], row["sha256"], row["size"],
                        row.get("parent_sha256"), row.get("members", ()))
    if (str(source.pin) != use["ref"]
            or bool(source.parent_sha256) != (use["operation"] == "verify_protected_projection")):
        raise ValueError("Wrong source edition")
    data = read_approved(store, owner, source, head["written"])
    if hashlib.sha256(data).hexdigest() != source.sha256:
        raise ValueError("Damaged source edition")
