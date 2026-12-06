"""Map the authored cast of a V1 campaign, including versions absent from its appearances."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from itertools import combinations

from grimoire.core.identity import SourceRef
from grimoire.migrate_v1 import _text

from ._map import Campaign, _display, _Mapper, _sha


def local_identity(source: str, family: str, record_id: str, version_id: str) -> SourceRef:
    """An authored version's portable identity, independent of the label, file contents and default."""
    # The slash between the exact record and version preserves boundaries even if either includes dots.
    coordinates = f"{family}/{record_id}/{version_id}"
    return SourceRef(source, "character", f"v1-{_sha(coordinates)[:24]}")


def alternate_links(refs: Iterable[SourceRef]) -> list[tuple[str, str, str]]:
    """Each pair of readable and selected versions of one actor produces one link."""
    return [(str(a), "alternate_portrayal", str(b)) for a, b in combinations(refs, 2)]


def version_default(configured: str | None, versions: Iterable[str]) -> dict:
    """V1 uses the first safe version when its authored default is missing or stale."""
    listed = sorted(v for v in versions if _text.safe_id(v))
    if listed and configured not in listed:
        return {"default_version": listed[0], "configured_default_version": configured}
    return {"default_version": configured}


def map_versions(mapper: _Mapper, campaign: Campaign, row: Mapping) -> None:
    source = mapper.cast_source(campaign.campaign_id)
    legacy = mapper.legacy(row["path"])
    if mapper.skipped(legacy):
        return
    info = {"title": _display(f"{campaign.title} cast", campaign.v1_id), "legacy_id": legacy,
            "campaign_id": campaign.campaign_id, "links": []}
    detached = set(row.get("detached", ()))
    for record, actor in mapper.campaign_actors.get(campaign.v1_id, {}).items():
        # V1's actor_root gives an extant campaign header precedence over a world tombstone.
        if not actor.get("meta_path"):
            continue
        refs = mapper.guarded(_map_actor, mapper, actor, record, record in detached, source, row["world"]) or []
        local = [ref for ref in refs if ref.source == source]
        if local:
            reused = [ref for ref in refs if ref.source != source]
            info["links"].extend(alternate_links(local))
            info["links"].extend((str(subject), "alternate_portrayal", str(target))
                                 for subject in local for target in reused)
            mapper.out.sources[source] = info


def _readable_header(mapper: _Mapper, path: str) -> bool:
    try:
        data = mapper.read(path)
        _text.decode(data)
    except (KeyError, ValueError):
        return False
    return _sha(data) == mapper.entries.get(path, {}).get("sha256")


def _map_actor(mapper: _Mapper, actor: Mapping, record: str, detached: bool,
               source: str, world: str) -> list[SourceRef]:
    path = actor["meta_path"]
    meta_legacy = mapper.legacy(path)
    if not _readable_header(mapper, path):
        mapper.unresolved(meta_legacy, "actor_unreadable")
        return []
    metadata = {"campaign": actor["scope_id"], "family": actor["base"],
                "metadata_legacy_id": meta_legacy,
                **version_default(actor.get("default_version"), (v["id"] for v in actor["versions"]))}
    # An orphan world version file does not own the campaign actor. Scoped review witnesses the
    # exact parent header even when the review does not import any members of that world actor.
    parent_header = f"worlds/{world}/{record}/{path.rsplit('/', 1)[-1]}"
    world_base = None
    if detached:
        metadata["provenance"] = "detached"
    elif parent_header in mapper.entries:
        if not _readable_header(mapper, parent_header):
            mapper.unresolved(meta_legacy, "parent_actor_unavailable", parent_header)
            return []
        metadata["parent_actor_legacy_id"] = mapper.legacy(parent_header)
        world_base = world
    else:
        metadata["provenance"] = "campaign_origin"
    refs = []
    for version in actor["versions"]:
        ref = mapper.guarded(_map_version, mapper, actor, record, version, source, metadata, world_base)
        if ref is not None:
            refs.append(ref)
    return refs


def _map_version(mapper: _Mapper, actor: Mapping, record: str, version: Mapping,
                 source: str, metadata: Mapping, world: str | None) -> SourceRef | None:
    legacy = mapper.legacy(version["path"])
    key = actor["scope_id"], record, version["id"]
    metadata = {**metadata, "v1_hash": version.get("v1_hash")}
    skipped = mapper.skipped(legacy)
    if world is not None:
        parent_path = f"worlds/{world}/{record}/{version['path'].rsplit('/', 1)[-1]}"
        parent = mapper.entries.get(parent_path)
        if parent is None:
            metadata["provenance"] = "campaign_extra"
        else:
            parent_hash = parent.get("sha256")
            if not parent_hash or parent.get("kind") != "file":
                mapper.unresolved(legacy, "parent_version_unavailable", parent_path)
                return None
            if parent_hash == mapper.entries[version["path"]].get("sha256"):
                # Only an accepted world version with exactly these coordinates represents the copy.
                return None if skipped else mapper.portrayals.get((world, actor["base"], actor["id"], version["id"]))
            metadata.update(provenance="campaign_override", parent_version_legacy_id=mapper.legacy(parent_path),
                            parent_version_sha256=parent_hash)
    # A distinct copy with an existing world version is archived as a definition. Its actor keeps its
    # standard world pin and override evidence. Only a genuinely absent parent version can bind locally.
    local_base = metadata["provenance"] != "campaign_override"
    if skipped:
        if local_base:
            mapper.declined_campaign_versions.add(key)
        return None
    if version.get("malformed"):
        mapper.unresolved(legacy, "malformed_portrayal")
        return None
    if not (_text.safe_id(actor["id"]) and _text.safe_id(version["id"])):
        mapper.unresolved(legacy, "no_candidate")
        return None
    identity = local_identity(source, actor["base"], actor["id"], version["id"])
    ref = mapper.portrayal(identity, actor, version, legacy, metadata)
    if ref is not None and local_base:
        mapper.campaign_portrayals[key] = ref
    return ref
