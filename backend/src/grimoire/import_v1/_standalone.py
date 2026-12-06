"""Import the independent V1 character and PC folders from a whole-library inventory.

Older saved inventories already contain exact hashes for these files as unknown entries.
Read only direct roster members, using the same verified reader as world and campaign cards.
"""
from __future__ import annotations

from collections import defaultdict

from grimoire.migrate_v1 import _layout, _text
from grimoire.migrate_v1._records import card_labels

from ._campaign_versions import alternate_links, local_identity, version_default
from ._map import ImportRefused


def map_standalone(mapper):
    records = defaultdict(list)
    for path, entry in mapper.entries.items():
        parts = path.split("/")
        if len(parts) == 3 and parts[0] in _layout.ACTOR_BASES and entry["kind"] == "file":
            records[tuple(parts[:2])].append(parts[2])
    for (base, actor_id), files in sorted(records.items()):
        mapper.guarded(_actor, mapper, base, actor_id, files)


def _actor(mapper, base, actor_id, files):
    header = "character.md" if base == "characters" else "pc.md"
    ext = ".json" if base == "characters" else ".md"
    # A standalone PC may use any safe Markdown stem as its version name.
    versions = sorted(f for f in files if f != header and f.endswith(ext))
    if not versions:
        return
    directory = f"{base}/{actor_id}"
    header_path = f"{directory}/{header}"
    legacy = mapper.legacy(header_path)
    if mapper.skipped(mapper.legacy(base)) or mapper.skipped(legacy):
        return
    if not _text.safe_id(actor_id) or header not in files:
        mapper.unresolved(legacy, "standalone_actor_metadata_unavailable")
        return
    try:
        meta, _ = _text.parse_frontmatter(_text.decode(mapper.read(header_path)))
    except (KeyError, ValueError):
        mapper.unresolved(legacy, "standalone_actor_metadata_unavailable")
        return
    source = f"roster:{mapper.archive}:{base}"
    if source in mapper.sel.worlds.values():
        raise ImportRefused("A selected world uses the standalone roster's source ID.", "duplicate_target")
    actor = {"id": actor_id, "base": base, "name": meta.get("name")}
    provenance = {"family": base, "provenance": "standalone", "metadata_legacy_id": legacy,
                  **version_default(meta.get("default_version"), (f[:-len(ext)] for f in versions))}
    refs = []
    for filename in versions:
        mapper.guarded(_version, mapper, actor, filename[:-len(ext)], f"{directory}/{filename}",
                       source, provenance, refs)
    if refs:
        info = mapper.out.sources.setdefault(source, {
            "title": "Standalone characters" if base == "characters" else "Standalone PCs",
            "legacy_id": mapper.legacy(base), "links": [], "standalone": True})
        info["links"].extend(alternate_links(refs))


def _version(mapper, actor, version_id, path, source, provenance, refs):
    legacy = mapper.legacy(path)
    if mapper.skipped(legacy):
        return
    if not _text.safe_id(version_id):
        mapper.unresolved(legacy, "no_candidate")
        return
    try:
        raw = mapper.read(path)
        text = _text.decode(raw)
    except _text.Undecodable:
        mapper.unresolved(legacy, "not_utf8")
        return
    except (KeyError, ValueError):
        mapper.unresolved(legacy, "portrayal_unavailable")
        return
    version = {"id": version_id, "path": path, "v1_hash": _text.v1_hash(text)}
    if actor["base"] == "characters":
        card, _ = _text.load_json(raw)
        if not isinstance(card, dict) or not isinstance(card.get("data"), dict):
            mapper.unresolved(legacy, "malformed_portrayal")
            return
        version["display_name"], version["label"] = card_labels(card["data"], actor["id"], version_id)
        version["card_spec"] = card.get("spec") if isinstance(card.get("spec"), str) else None
    else:
        meta, _ = _text.parse_frontmatter(text)
        version.update(display_name=meta.get("name") or actor["id"], label=version_id)
    ref = mapper.portrayal(local_identity(source, actor["base"], actor["id"], version_id), actor,
                           version, legacy, {**provenance, "v1_hash": version["v1_hash"]}, data=raw)
    if ref is not None:
        refs.append(ref)
