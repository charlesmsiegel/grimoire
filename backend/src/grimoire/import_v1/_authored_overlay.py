"""Verified V1 plot and campaign visibility inputs, independent of authored Markdown."""
import hashlib
import json

from grimoire.core.identity import SourceRef
from grimoire.migrate_v1 import parse_frontmatter
from grimoire.migrate_v1._text import safe_id

from ._authored_records import KINDS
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


def _scene_calendar(mapper, root, campaign):
    times = {str(scene.history.source.original_ref(scene.ref)): scene.current_time
             for scene in campaign.scenes if scene.current_time}
    if not times:
        return {}
    path = root + "/calendar.json"
    provider = "gregorian"
    if path in mapper.entries:
        if mapper.legacy(path) in mapper.sel.skip:
            return {}
        try:
            raw = mapper.read(path)
            if hashlib.sha256(raw).hexdigest() != mapper.entries[path]["sha256"]:
                return {}
            try:
                config = json.loads(raw)
            except json.JSONDecodeError:
                config = {}  # the released reader uses the default after a syntax error
            primary = config.get("primary") or {}
            provider = primary.get("provider", "gregorian")
        except (AttributeError, KeyError, ValueError, RecursionError):
            return {}
    return {"scene_calendar": {"provider": provider, "times": times}}


def _scene_presentation(mapper, campaign, row):
    # The original chat marker also identifies prior V2 imports. Keep new prompt inputs in the
    # reviewed overlay so the original chat and its receipt digest survive an upgrade.
    dismissed = {str(s.history.source.original_ref(s.ref)): list(s.dismissed) for s in campaign.scenes if s.dismissed}
    result = {"dismissed_suggestions": dismissed} if dismissed else {}
    pcless = [str(s.history.source.original_ref(s.ref)) for s in campaign.scenes if s.pcless]
    if not pcless or row["semantics"] != "resolved":
        return result
    players = []
    appearances = {a["ref"]: a for a in row["appearances"]}
    for actor in campaign.actors:
        if actor.role != "player":
            continue
        record = actor.extras["v1"]["ref"]
        family = mapper.campaign_actors[campaign.v1_id].get(record, {})
        locked = next((v for v in family.get("versions", ()) if v["id"] == appearances[record]["version"]), None)
        if (not family.get("meta_path") or not locked or mapper.legacy(family["meta_path"]) in mapper.sel.skip
                or mapper.legacy(locked["path"]) in mapper.sel.skip):
            continue
        copy = mapper.campaign_copy(locked)
        if copy is None:
            continue
        raw = copy[0]["text"]
        if family["base"] == "pcs":
            name = parse_frontmatter(raw)[0].get("name")
        else:
            name = json.loads(raw)["data"].get("name", family["id"])
        if isinstance(name, str) and name:
            players.append({"actor": str(actor.ref), "name": name})
    return {**result, "pcless_scenes": pcless, "offscreen_players": players}


def map_overlays(mapper):
    local = {}
    for record in mapper.m["records"]:
        local.setdefault((record["scope"], record["scope_id"]), []).append(record)
    # The tagged flat writer reserves both the Markdown file and the asset directory,
    # even after a sweep removed the record but left assets behind.
    full = mapper.m.get("reviewed_full_worlds", mapper.sel.worlds)
    reserved = {("worlds", wid): set() for wid in full}
    reserved.update({("campaigns", c.v1_id): set() for c in mapper.out.campaigns})
    for path, entry in mapper.entries.items():
        parts = path.split("/")
        if len(parts) != 4 or (parts[0], parts[1]) not in reserved or parts[2] not in KINDS:
            continue
        name = parts[3]
        spellings = (name, name.lower()) if entry.get("flat_lower_alias") else (name,)
        for spelling in spellings:
            holders = [spelling] if entry["kind"] == "dir" else []
            if spelling.endswith(".md"):
                holders.append(spelling[:-3])
            reserved[parts[0], parts[1]].update(f"{parts[2]}/{holder}" for holder in holders if safe_id(holder))
    for wid in full:
        source = mapper.sel.worlds.get(wid)
        if source not in mapper.out.sources:
            continue
        mapper.out.sources[source]["flat_reservations"] = sorted(reserved["worlds", wid])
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
        mapper.out.sources[source]["flat_reservations"] = sorted(reserved["campaigns", campaign.v1_id])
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
                                      "appearance_roster": [a["ref"] for a in row.get("appearances", ())],
                                      **_scene_calendar(mapper, row["path"], campaign),
                                      **_scene_presentation(mapper, campaign, row),
                                      **({"group_actors": group_identity["actors"]} if group_identity else {}),
                                      "deleted": row["deleted"], "detached": row["detached"], "local": files,
                                      "ledgers": ledgers, "plot": _plot(mapper, path), "inherited_map": inherited},
               records)
