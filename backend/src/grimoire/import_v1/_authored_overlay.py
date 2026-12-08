"""Verified V1 plot and campaign visibility inputs, independent of authored Markdown."""
import hashlib
import json

from grimoire.core.identity import SourceRef

from ._map import Definition, revision_of

SCHEMA = "grimoire.v1-overlay/1"
KIND = "v1-overlay"
ENTITY = "v1-authored-scope"


def _plot(mapper, path):
    entry = mapper.entries.get(path)
    if entry is None:
        return {"path": path, "sha256": None, "edges": {}}
    try:
        raw = mapper.read(path)
        if hashlib.sha256(raw).hexdigest() != entry["sha256"]:
            raise ValueError
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict) or not all(
            isinstance(node, dict) and set(node) <= {"leads_to", "excludes"} and
            all(isinstance(ids, list) and all(isinstance(x, str) for x in ids) for ids in node.values())
            for node in data.values()
        ):
            raise ValueError
    except (KeyError, ValueError, RecursionError):
        mapper.unresolved(mapper.legacy(path), "plotmap_unverified", "Greeting play eligibility is pending.")
        data = None
    return {"path": path, "sha256": entry.get("sha256"), "edges": data}


def plot_gate(overlay, gid):
    """Return the V1 gate still requiring play state, or None for a verified clear map."""
    if not overlay.get("verified", True):
        return "unverified campaign overlay"
    if (overlay.get("v1_parent") and not overlay.get("parent") and not overlay["plot"]["sha256"]
            and "plotmap" not in overlay["deleted"]):
        return "missing parent plot map"
    edges = overlay["plot"]["edges"]
    if edges is None:
        return "unverified plot map"
    detached = {r.partition("/")[2] for r in overlay.get("detached", ())
                if r.startswith("greetings/")} if overlay.get("inherited_map") else set()
    if gid in detached:
        return None
    if any(node not in detached and gid in links.get("leads_to", ()) for node, links in edges.items()):
        return "plot predecessor"
    if (any(node not in detached and gid in links.get("excludes", ()) for node, links in edges.items())
            or any(target not in detached for target in edges.get(gid, {}).get("excludes", ()))):
        return "plot exclusion"
    return None


def _store(mapper, source, owner, payload, records, *, prior_only=False):
    greetings = []
    for r in records:
        if r["kind"] == "greetings":
            legacy = mapper.guarded(mapper.legacy, r["path"])
            if not legacy or legacy in mapper.sel.skip:
                continue
            greetings.append(legacy)
            gate = plot_gate(payload, r["id"])
            if gate:
                mapper.out.not_imported.append({"legacy_id": legacy, "family": "greetings",
                                                "reason": "authored_runtime_pending", "gates": [gate]})
    payload.update(owner=owner, archive=mapper.archive)
    digest = hashlib.sha256(json.dumps(payload, ensure_ascii=True, sort_keys=True).encode()).hexdigest()
    ref = SourceRef(source, KIND, ENTITY, revision_of(digest))
    definition = Definition(ref, owner, {"schema": SCHEMA, "name": "V1 authored scope",
                                         "payload": payload, "greetings": greetings})
    if prior_only:
        mapper.out.sources[source]["empty_plot_overlay"] = definition
    else:
        mapper.out.definitions[ref] = definition


def map_overlays(mapper):
    local = {}
    for record in mapper.m["records"]:
        local.setdefault((record["scope"], record["scope_id"]), []).append(record)
    full = mapper.m.get("reviewed_full_worlds", mapper.sel.worlds)
    for wid in full:
        source = mapper.sel.worlds.get(wid)
        if source not in mapper.out.sources:
            continue
        path = f"worlds/{wid}/plotmap.json"
        records = local.get(("world", wid), ())
        mapper.out.sources[source]["plot_sha256"] = mapper.entries.get(path, {}).get("sha256")
        empty = path not in mapper.entries and not any(r["kind"] == "greetings" for r in records)
        _store(mapper, source, mapper.out.sources[source]["legacy_id"], {"plot": _plot(mapper, path)},
               records, prior_only=empty)
    rows = {r["id"]: r for r in mapper.m["campaigns"]}
    for campaign in mapper.out.campaigns:
        row = rows[campaign.v1_id]
        source = f"overlay:{mapper.archive}:{campaign.campaign_id}"
        owner = campaign.legacy_id
        if mapper.skipped(mapper.legacy(row["path"])):
            continue
        mapper.out.sources.setdefault(source, {"title": f"{campaign.title} import evidence"[:200], "legacy_id": owner,
                                               "campaign_id": campaign.campaign_id, "links": []})
        path = row["path"] + "/plotmap.json"
        verified = row["semantics"] == "resolved"
        inherited = verified and path not in mapper.entries and "plotmap" not in row["deleted"] and bool(campaign.world)
        if inherited:
            path = f"worlds/{row['world']}/plotmap.json"
        records = local.get(("campaign", campaign.v1_id), ())
        files = sorted(f"{r['kind']}/{r['id']}" for r in records)
        ledgers = {name: mapper.entries.get(row["path"] + "/" + name, {}).get("sha256")
                   for name in ("deleted.json", "detached.json")}
        group_identity = row.get("group_identity", {})
        for group_path, field, actor in group_identity.get("pending", ()):
            mapper.unresolved(owner, "group_actor_identity_pending", f"{group_path} {field}: {actor}")
        _store(mapper, source, owner, {"parent": campaign.world, "v1_parent": row["world"], "verified": verified,
                                      **({"group_actors": group_identity["actors"]} if group_identity else {}),
                                      "deleted": row["deleted"], "detached": row["detached"], "local": files,
                                      "ledgers": ledgers, "plot": _plot(mapper, path), "inherited_map": inherited},
               records)
