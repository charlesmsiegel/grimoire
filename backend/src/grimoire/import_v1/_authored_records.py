"""Lossless V1 flat authored files in their reviewed native source scopes."""

from collections.abc import Mapping

from grimoire.cards import ENTITY_SCHEMA, LOREBOOK_SCHEMA, SCENARIO_SCHEMA
from grimoire.cards.v1_access import classify, content_issue, literal_limits
from grimoire.core.entity import EntityDefinition
from grimoire.core.entity_codec import definition_to_payload
from grimoire.core.facets import FacetSet, Spatial
from grimoire.core.identity import LegacyId, SourceRef
from grimoire.migrate_v1 import _text, parse_frontmatter
from grimoire.migrate_v1._fs import TooLarge

from ._map import Definition, _display, _sha, revision_of

KINDS = {"locations": "location", "items": "item", "groups": "organization", "creatures": "creature",
         "lore": "lorebook", "greetings": "scenario"}


def record_id(path):
    return f"v1-{_sha(path)[:24]}"


def record_origin(payload, legacy_id, kind):
    """An authored head still identifies the reviewed V1 record and its family."""
    if not isinstance(payload, Mapping):
        return None
    origin = payload.get("v1_record")
    if not isinstance(origin, Mapping) or origin.get("legacy_id") != legacy_id:
        return None
    family, record = origin.get("family"), origin.get("id")
    if (not isinstance(family, str) or KINDS.get(family) != kind or not _text.safe_id(record)
            or not isinstance(origin.get("refs", ()), (list, tuple))):
        return None
    if LegacyId.parse(legacy_id).path.endswith(f"/{family}/{record}.md"):
        return origin
    return None


def map_records(mapper):
    campaigns = {campaign.v1_id: campaign for campaign in mapper.out.campaigns}
    coordinates = {}
    for row in mapper.m.get("records", ()):
        if row["kind"] not in KINDS:
            continue
        campaign = None
        if row["scope"] == "campaign":
            if row["scope_id"] not in mapper.sel.campaigns:
                continue
            campaign = campaigns.get(row["scope_id"])
            source = mapper.cast_source(campaign.campaign_id) if campaign else None
        elif row["scope"] == "world" and row["scope_id"] in mapper.sel.worlds:
            source = mapper.sel.worlds[row["scope_id"]]
            if source not in mapper.out.sources:
                source = None
        else:
            continue
        key = source, record_id(row["path"])
        coordinates.setdefault(key, []).append((row, source, campaign))
    for rows in coordinates.values():
        if len({row["path"] for row, _, _ in rows}) > 1:
            for row, _, _ in rows:
                mapper.guarded(lambda path: mapper.unresolved(mapper.legacy(path), "record_id_collision"), row["path"])
            continue
        row, source, campaign = rows[0]
        mapper.guarded(_map_record, mapper, row, source, campaign)


def _map_record(mapper, row, source, campaign):
    path, family, rid = row["path"], row["kind"], row["id"]
    legacy = mapper.legacy(path)
    if mapper.skipped(legacy):
        return
    if not source:
        mapper.unresolved(legacy, "record_owner_not_imported")
        return
    if not _text.safe_id(rid) or path != f"{row['scope']}s/{row['scope_id']}/{family}/{rid}.md":
        mapper.unresolved(legacy, "invalid_record_coordinate")
        return
    expected = mapper.entries.get(path, {}).get("sha256")
    if not expected:
        mapper.unresolved(legacy, "record_digest_unavailable")
        return
    try:
        raw = mapper.read(path)
        original = raw.decode("utf-8")
    except UnicodeDecodeError:
        mapper.unresolved(legacy, "not_utf8")
        return
    except TooLarge:
        mapper.unresolved(legacy, "too_large")
        return
    except (KeyError, ValueError):
        mapper.unresolved(legacy, "record_unreadable")
        return
    if _sha(raw) != expected:
        mapper.unresolved(legacy, "record_digest_mismatch")
        return
    if not mapper.allow_original(path, raw):
        return
    text = original.replace("\r\n", "\n").replace("\r", "\n")
    meta, body = parse_frontmatter(text)
    if text.startswith("---\n") and body == text:
        mapper.unresolved(legacy, "invalid_record_frontmatter")
        return
    name = _display(meta.get("name"), rid)
    kind = KINDS[family]
    ref = SourceRef(source, kind, record_id(path)).at(revision_of(expected))
    policy = classify(family, meta)
    if kind == "scenario":
        schema = SCENARIO_SCHEMA
        payload = {"format": "v1", "title": name, "openings": [], "roles": {}}
        policy["authored_openings"] = [{"id": "opening-1", "text": body, "group_only": False}]
    elif kind == "lorebook":
        schema = LOREBOOK_SCHEMA
        payload = {"name": name, "entries": []}
        policy["authored_entries"] = [{"keys": _text.split_list(meta.get("keys", "")), "content": body,
                                       "enabled": True}]
    else:
        schema = ENTITY_SCHEMA
        description = body
        if campaign or policy["audience"] != "common" or policy["activation"] != "none":
            policy["authored_description"] = body
            description = ""
        traits = FacetSet((Spatial(),)) if kind == "location" else FacetSet(())
        payload = definition_to_payload(EntityDefinition(ref, name, "individual", traits, description))
    payload["v1_access"] = policy
    payload["v1_record"] = {"family": family, "scope": row["scope"], "scope_id": row["scope_id"],
                            "id": rid, "path": path, "sha256": expected, "text": original, "frontmatter": meta,
                            "refs": [{"field": ref["field"], "target": ref["target"], "status": "symbolic"}
                                     for ref in row.get("refs", ())], "legacy_id": legacy}
    if campaign:
        mapper.out.sources.setdefault(source, {"title": _display(f"{campaign.title} cast", campaign.v1_id),
                                               "legacy_id": mapper.legacy(f"campaigns/{campaign.v1_id}"),
                                               "campaign_id": campaign.campaign_id,
                                               "links": []})
    mapper.flat_art_subjects[row["scope"], row["scope_id"], family, rid] = ref
    mapper.out.definitions[ref] = Definition(ref, legacy, {"name": name, "payload": payload, "schema": schema})
    pending_gates = list(policy["gates"])
    if policy["activation"] == "literal_keys":
        pending_gates.extend(literal_limits(meta))
    issue = content_issue(payload)
    if issue:
        pending_gates.append(issue)
    if policy["audience"] != "common" or policy["activation"] == "pending" or pending_gates:
        mapper.out.not_imported.append({"legacy_id": legacy, "family": family, "reason": "authored_runtime_pending",
                                        "audience": policy["audience"], "activation": policy["activation"],
                                        "gates": pending_gates})
    if campaign and schema == ENTITY_SCHEMA:
        mapper.out.not_imported.append({"legacy_id": legacy, "family": family,
                                        "reason": "campaign_authored_context_pending"})
    if "![" in body or meta.get("sd_prompt"):
        mapper.out.not_imported.append({"legacy_id": legacy, "family": family, "reason": "authored_art_pending"})
