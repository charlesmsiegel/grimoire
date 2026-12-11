"""Capture sidecars from the specific directories belonging to the admitted native subject."""
import json
from collections import defaultdict

from grimoire.art_original import Original
from grimoire.core.identity import OwnerRef
from grimoire.migrate_v1 import _text
from grimoire.migrate_v1._images import _route
from grimoire.placement_metadata import SCHEMA, metadata_ref
from ._art_collections import greeting_collection_keys
from ._map import Definition, _display, _sha, revision_of, storable


def directories(mapper):
    for (world, family, key, version), ref in mapper.portrayals.items():
        yield f"worlds/{world}/{family}/{key}/assets/{version}", ref.source, ref.source, ref.unpinned()
    campaigns = {c.v1_id: c for c in mapper.out.campaigns}
    for (kind, scope, family, key), ref in mapper.flat_art_subjects.items():
        root = "worlds" if kind == "world" else "campaigns"
        custody = ref.source if kind == "world" else "campaign:" + campaigns[scope].campaign_id
        yield f"{root}/{scope}/{family}/{key}/assets/default", ref.source, custody, ref.unpinned()
    for row in mapper.m["campaigns"]:
        campaign = campaigns.get(row["id"])
        if campaign is None:
            continue
        versions = {r["ref"]: r.get("version") for r in row["appearances"]}
        for actor in campaign.actors:
            key = actor.extras["v1"]["ref"]
            version = versions.get(key)
            if version:
                yield (f"campaigns/{campaign.v1_id}/{key}/assets/{version}", mapper.cast_source(campaign.campaign_id),
                       "campaign:" + campaign.campaign_id, actor.ref)
    for kind, scope, source, custody in [
        *(("worlds", key, value, value) for key, value in mapper.sel.worlds.items() if value in mapper.out.sources),
        *(("campaigns", c.v1_id, mapper.cast_source(c.campaign_id), "campaign:" + c.campaign_id)
          for c in mapper.out.campaigns),
    ]:
        yield f"{kind}/{scope}/assets", source, custody, OwnerRef(custody)
        yield f"{kind}/{scope}/assets/images", source, custody, OwnerRef(custody)


def greeting_target_files(row):
    """A cross-world record image is catalogued only if the target record also exists."""
    slot = row.get("slot", {})
    scope, world, base = slot.get("scope"), slot.get("scope_id"), slot.get("base")
    if scope != "world" or not _text.safe_id(world):
        return ()
    root = f"worlds/{world}"
    if base == "library":
        return (f"{root}/world.md",)
    record = slot.get("record")
    if not _text.safe_id(record):
        return ()
    if base in ("characters", "pcs"):
        version = slot.get("version")
        if not _text.safe_id(version):
            return ()
        header, suffix = ("character.md", ".json") if base == "characters" else ("pc.md", ".md")
        return (f"{root}/{base}/{record}/{header}", f"{root}/{base}/{record}/{version}{suffix}")
    return (f"{root}/{base}/{record}.md",)


def map_sidecars(mapper):
    admitted = mapper.m.get("reviewed_placement_sidecars")
    collection_keys = mapper.m.get("greeting_collection_keys")
    if collection_keys is None:
        collection_keys = greeting_collection_keys(mapper.m["images"], lambda path: True)
    resolved = defaultdict(set)
    for row in mapper.m["images"]["references"]:
        if row.get("kind") != "local" or row.get("status") != "resolved" or "/greetings/" not in row["source"]:
            continue
        required = greeting_target_files(row)
        if required and all(mapper.entries.get(path, {}).get("kind") == "file" for path in required):
            slot = row["slot"]
            resolved[row["source"]].add(tuple(slot[k] for k in ("scope", "scope_id", "base", "record", "version", "name")))
    campaigns = {c.campaign_id: c for c in mapper.out.campaigns}
    known = {}
    for actor in mapper.m["actors"]:
        if actor["base"] == "characters":
            known.setdefault((actor["scope"], actor["scope_id"]), set()).add(actor["id"])
    for directory, source, custody, subject in directories(mapper):
        fields = {}
        paths = {}
        for field in ("descriptions", "subjects"):
            if field == "subjects" and "/greetings/" not in directory:
                continue
            path = directory + "/" + field + ".json"
            entry = mapper.entries.get(path)
            if (not entry or entry.get("kind") != "file" or entry.get("family") != "asset_sidecar"
                    or admitted is not None and path not in admitted):
                continue
            legacy = mapper.guarded(mapper.legacy, path)
            if legacy is None or mapper.skipped(legacy):
                continue
            try:
                data = mapper.out.art_capture.file(path, mapper.read)
                if data.sha256 != entry.get("sha256"):
                    raise ValueError("changed")
                mapper.out.originals[custody, path] = Original(mapper.archive, custody, path, data.sha256, data, None)
                raw = json.loads(data.read())
                if not isinstance(raw, dict):
                    raise ValueError("invalid mapping")
            except (OSError, ValueError, RecursionError):
                mapper.unresolved(legacy, "placement_metadata_unreadable")
                continue
            if field == "descriptions":
                fields[field] = {k: v for k, v in raw.items() if isinstance(v, str)}
            else:
                kind, scope, *_ = directory.split("/")
                cids = known.get(("world" if kind == "worlds" else "campaign", scope), set())
                fields[field] = {k: ([cid for cid in values if isinstance(cid, str) and cid in cids]
                                     if isinstance(values, list) else None)
                                 for k, values in raw.items()}
            paths[field] = path
        if not fields:
            continue
        if source not in mapper.out.sources:
            campaign = campaigns.get(custody.removeprefix("campaign:"))
            if not campaign:
                continue
            mapper.out.sources[source] = {"campaign_id": campaign.campaign_id, "legacy_id": campaign.legacy_id,
                                          "title": _display(f"{campaign.title} cast", campaign.v1_id), "links": []}
        payload = {"subject": str(subject), "paths": paths, **fields}
        if "subjects" in fields:
            greeting = directory.removesuffix("/assets/default") + ".md"
            collection = collection_keys.get(greeting, {})
            available_members = set()
            covers = {}
            for url, members in collection.items():
                if url.endswith("/image"):
                    answers = {index: key for index, key in members.items() if key in fields["subjects"]}
                    if answers:
                        covers[url] = answers
                else:
                    available_members.add(url)
            if collection:
                payload["collection_subject_keys"] = covers
            payload["listed_subject_keys"] = sorted(key for key in fields["subjects"] if key.startswith("/api/worlds/")
                                                    and (key in available_members or _route(key) in resolved[greeting]))
        revision = revision_of(_sha(json.dumps(payload, sort_keys=True)))
        ref = metadata_ref(source, subject, cover=directory.endswith("/assets")).at(revision)
        legacy = mapper.legacy(next(iter(paths.values())))
        if storable(ref):
            parts = {"name": "Picture captions and subjects", "schema": SCHEMA, "payload": payload}
            mapper.out.definitions[ref] = Definition(ref, legacy, parts)
        else:
            mapper.unresolved(legacy, "unstorable_id", str(ref))
