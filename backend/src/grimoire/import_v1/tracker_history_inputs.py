"""Collect exact tracked file evidence from the already reviewed V1 inventory."""

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from hashlib import sha256
from os import name as _PLATFORM

from grimoire.core.identity import ScopeRef
from grimoire.migrate_v1 import TooLarge
from grimoire.migrate_v1._layout import (
    CAMPAIGN_LEDGERS, REFUSED, TRACKER_IDENTITY, TRACKER_INDEX, TRACKER_KEY, TRACKER_SNAPSHOT, UNREADABLE,
    classify, effective_file_spelling,
)
from grimoire.progress import phase
from grimoire.scene_material import SourceFile

from ._instruction_sources import partial_campaign
from .tracker_history_bindings import coordinates, response_ledger, response_members
from .tracker_history_projection import read_index, read_snapshot


@dataclass
class ReviewedTracker:
    scene: object | None
    lifetime: str
    folder: str
    index_path: str
    index: object
    stored_files: bool
    directory_state: str
    snapshots: dict = field(default_factory=dict)
    originals: dict = field(default_factory=dict)
    play: dict = field(default_factory=dict)
    prior_play: dict = field(default_factory=dict)
    play_paths: set[str] = field(default_factory=set)


def _candidate(entries, path, expected):
    row = entries.get(path)
    spelling = path.rsplit("/", 1)[-1]
    return row is not None and (
        effective_file_spelling(spelling, expected, row.get("flat_lower_alias"))
        or row["disposition"] in (REFUSED, UNREADABLE) and spelling == expected
    )


def _globbed_snapshot(path, row, key):
    stem, _, suffix = path.rsplit("/", 1)[-1].rpartition(".")
    # Path.glob applies case-insensitive matching to the suffix on Windows.
    matches = re.fullmatch("json", suffix, flags=re.IGNORECASE if _PLATFORM == "nt" else 0)
    return (stem == key and matches is not None and row["kind"] in ("file", "dir")
            and row["disposition"] not in (REFUSED, UNREADABLE))


def _exact_inputs(entries, campaigns):
    """Group witnessed physical candidates without mixing two directory trees."""
    folders = defaultdict(lambda: defaultdict(list))
    for path, row in entries.items():
        parts = path.split("/")
        if len(parts) != 5 or parts[0] != "campaigns" or parts[1] not in campaigns:
            continue
        _, cid, tracker, identity, name = parts
        stem, _, extension = name.casefold().rpartition(".")
        if (tracker.casefold() != "tracker" or not TRACKER_IDENTITY.fullmatch(identity.casefold())
                or extension != "json" or not (stem == "index" or TRACKER_KEY.fullmatch(stem))):
            continue
        parent = f"campaigns/{cid}/{tracker}"
        folder = f"{parent}/{identity}"
        if (_candidate(entries, parent, "tracker") and _candidate(entries, folder, identity.casefold())
                and (_candidate(entries, path, stem + ".json") or stem != "index" and _globbed_snapshot(path, row, stem))):
            folders[cid, identity.casefold()][stem].append((path, row))
    return folders


def _directory(entries, names, parent, expected):
    canonical = f"{parent}/{expected}"
    nearby = [path for path in names.get(canonical.casefold(), ()) if path.rpartition("/")[0] == parent]
    candidates = [path for path in nearby if _candidate(entries, path, expected)]
    if canonical in candidates:
        candidates = [canonical]
    if len(candidates) > 1:
        return "unavailable", canonical
    if not candidates:
        uncertain = next((path for path in nearby if entries[path]["disposition"] in (REFUSED, UNREADABLE)), None)
        return ("unavailable", uncertain) if uncertain is not None else ("absent", canonical)
    path, = candidates
    entry = entries[path]
    status = "available" if entry["kind"] == "dir" and entry["disposition"] not in (REFUSED, UNREADABLE) else "unavailable"
    return status, path


def _folder_evidence(entries, names, campaign, lifetime):
    state, parent = _directory(entries, names, f"campaigns/{campaign}", "tracker")
    if state != "available":
        return state, parent
    return _directory(entries, names, parent, lifetime)


def _read(mapper, rows, expected):
    if not rows:
        return expected, None, "absent"
    name = expected.rsplit("/", 1)[-1]
    rows = [item for item in rows if item[0].rsplit("/", 1)[-1] == name] or rows
    if len(rows) != 1:
        mapper.unresolved(mapper.legacy(expected), "tracker_snapshot_path_ambiguous")
        return expected, None, "unavailable"
    path, row = rows[0]
    legacy = mapper.legacy(path)
    if mapper.skipped(legacy) or mapper.skipped(mapper.legacy(expected)):
        return path, None, "declined"
    if row["kind"] != "file" or not row["sha256"]:
        mapper.unresolved(legacy, "tracker_snapshot_unavailable")
        observed_directory = row["kind"] == "dir" and row["disposition"] not in (REFUSED, UNREADABLE)
        return path, None, "directory" if observed_directory else "unavailable"
    try:
        raw = mapper.read(path)
    except (TooLarge, OSError):
        mapper.unresolved(legacy, "tracker_snapshot_unavailable")
        return path, None, "unavailable"
    if (len(raw), sha256(raw).hexdigest()) != (row["size"], row["sha256"]):
        mapper.unresolved(legacy, "tracker_snapshot_source_changed")
        return path, None, "unavailable"
    return path, raw, "available"


def _original(mapper, tracker, scope, path, raw, projection, family):
    if raw is None:
        return
    if projection.original_allowed:
        source = SourceFile(mapper.archive, scope, path, family, sha256(raw).hexdigest(), len(raw))
        mapper.out.instruction_files.append((source, raw, "verified_original"))
        tracker.originals[path] = str(source.pin)
    else:
        detail = ", ".join(projection.omissions) or None
        mapper.unresolved(mapper.legacy(path), "tracker_original_unclassifiable", detail)


def _declined_key(mapper, folder, candidates, key):
    case = candidates.get(key)
    return (case is not None and case[2] == "declined") or mapper.skipped(mapper.legacy(f"{folder}/{key}.json"))


def _ready_snapshot(mapper, folder, candidates, path, raw, key, lifetime, binding):
    response_post = binding.get("post_id") if binding is not None else None
    if response_post is not None and _declined_key(mapper, folder, candidates, f"p-{response_post}"):
        response_post = None
    snapshot = read_snapshot(raw, key, lifetime, response_post=response_post)
    provenance = snapshot.body.get("provenance") if snapshot.body is not None else None
    predecessor = provenance.get("predecessor") if provenance else None
    if predecessor is not None and _declined_key(mapper, folder, candidates, predecessor["key"]):
        body = {name: value for name, value in snapshot.body.items() if name != "provenance"}
        mapper.unresolved(mapper.legacy(path), "tracker_snapshot_predecessor_excluded_by_selection")
        return replace(snapshot, body=body, original_allowed=False)
    return snapshot


def _selected_snapshot(snapshot, actors):
    if snapshot.body is None:
        return snapshot
    values = {}
    for ref, entry in snapshot.body["snapshot"].items():
        if ref not in actors:
            continue
        fields = {}
        for key, row in entry["fields"].items():
            aware = row["aware"]
            fields[key] = {**row, "aware": [item for item in aware if item in actors] if isinstance(aware, list) else aware}
        values[ref] = {**entry, "fields": fields}
    body = {**snapshot.body, "snapshot": values}
    if not values and snapshot.body["snapshot"]:
        return replace(snapshot, body=None, original_allowed=False)
    if "expressions" in body:
        expressions = body["expressions"]
        body["expressions"] = {**expressions, **{key: {ref: item for ref, item in expressions[key].items() if ref in actors}
                                                for key in ("versions", "collections", "errors") if key in expressions}}
    if body != snapshot.body or body.get("provenance", {}).get("predecessor") is not None:
        body.pop("provenance", None)
    return replace(snapshot, body=body, original_allowed=snapshot.original_allowed and body == snapshot.body)


def _partial_cast_campaigns(mapper):
    """An explicit portrayal skip also protects values left by a departed actor."""
    prefix = f"v1:{mapper.archive}:"
    declined_scopes = set()
    for skip in mapper.sel.skip:
        if skip.startswith(prefix):
            parts = tuple(skip.removeprefix(prefix).split("/"))
            if classify(parts, False).family in ("card", "persona"):
                declined_scopes.add(parts[:2])
    partial = {cid for cid, _ in mapper.declined_appearances}
    partial.update(row["id"] for row in mapper.m["campaigns"]
                   if ("campaigns", row["id"]) in declined_scopes or ("worlds", row.get("world")) in declined_scopes)
    return partial


def capture(mapper, *, prior_tracker=None):
    """Capture private Tracker evidence inside the reviewed owning campaign."""
    campaigns = {campaign.v1_id: campaign for campaign in mapper.out.campaigns}
    source_scenes = {(row["campaign"], row["path"]): row["identity"] for row in mapper.m["scenes"] if row.get("identity")}
    counts = Counter((cid, identity) for (cid, _), identity in source_scenes.items())
    selected = {(cid, scene.history.source.scene_id): scene for cid, campaign in campaigns.items() for scene in campaign.scenes
                if source_scenes.get((cid, scene.history.source.path)) == scene.history.source.scene_id
                and scene.history.source.scene_id is not None}
    result = defaultdict(list)
    ledgers = {source.scope: raw for source, raw, _ in mapper.out.instruction_files if source.family == "responses"}
    names = defaultdict(list)
    for path in mapper.entries:
        names[path.casefold()].append(path)
    folders = _exact_inputs(mapper.entries, campaigns)
    partial_cast = _partial_cast_campaigns(mapper)
    for cid, lifetime in selected:
        folders.setdefault((cid, lifetime), {})
    for (cid, lifetime), files in folders.items():
        campaign = campaigns[cid]
        scope = str(ScopeRef(campaign.campaign_id))
        folder = f"campaigns/{cid}/tracker/{lifetime}"
        scene = selected.get((cid, lifetime)) if counts[cid, lifetime] == 1 else None
        declined_cast = cid in partial_cast
        if scene is None and (declined_cast or partial_campaign(mapper, cid)):
            for named in files.values():
                for path, _ in named:
                    mapper.unresolved(mapper.legacy(path), "tracker_snapshot_review_scope_pending")
            continue
        directory_state, witness = _folder_evidence(mapper.entries, names, cid, lifetime)
        index_path = f"{folder}/index.json"
        if directory_state == "unavailable":
            mapper.unresolved(mapper.legacy(witness), "tracker_snapshot_directory_unavailable")
            result[cid].append(ReviewedTracker(scene, lifetime, folder, index_path,
                                               read_index(None, (), state="unavailable"), False, directory_state))
            continue
        index_path, index_raw, status = _read(mapper, files.get("index", ()), index_path)
        candidates = {}
        rebuilt = set()
        for key, rows in files.items():
            if key == "index":
                continue
            filename = f"{key}.json"
            direct = [item for item in rows if _candidate(mapper.entries, item[0], filename)]
            path, raw, state = _read(mapper, direct, f"{folder}/{filename}")
            globbed = [item for item, row in rows if _globbed_snapshot(item, row, key)]
            selected_glob = any(not mapper.skipped(mapper.legacy(item)) for item in globbed)
            if state == "absent" and globbed and not selected_glob:
                state = "declined"
            candidates[key] = path, raw, state
            if state != "declined" and selected_glob:
                rebuilt.add(key)
        bindings = {}
        if scene is not None and (candidates or declined_cast):
            bindings = coordinates(scene, response_members(response_ledger(ledgers.get(scope)), lifetime))
        approved_actors = {actor.ref.replace("/", ":", 1) for actor in scene.history.appearances
                           if actor.availability == "available"} if declined_cast else None
        index = read_index(index_raw, rebuilt, state="available" if status == "absent" else status,
                           keys=bindings if declined_cast else None, actors=approved_actors)
        declined_keys = {key for key in index.entries if _declined_key(mapper, folder, candidates, key)}
        if declined_keys:
            index = replace(index, entries={key: entry for key, entry in index.entries.items() if key not in declined_keys},
                            original_allowed=False)
        tracker = ReviewedTracker(scene, lifetime, folder, index_path, index, bool(files), directory_state)
        if not declined_keys and any(row["recorded_status"] == "ok" for row in index.entries.values()):
            from .tracker_play_inputs import capture_play

            tracker.play = capture_play(mapper, campaign, tracker, bindings, candidates, names, prior_tracker)
        if index.scope_omitted:
            mapper.unresolved(mapper.legacy(index_path), "tracker_index_members_excluded_by_selection")
        native_limits = sum("omitted" in row for row in index.entries.values())
        if native_limits:
            mapper.unresolved(mapper.legacy(index_path), "tracker_index_native_value_limit",
                              f"{native_limits} Tracker index entries exceed the native change display limit.")
        if declined_keys:
            mapper.unresolved(mapper.legacy(index_path), "tracker_index_original_excluded_by_selection")
        elif not index.scope_omitted:
            _original(mapper, tracker, scope, index_path, index_raw, index, TRACKER_INDEX)
        for key, (path, raw, state) in candidates.items():
            if state == "declined":
                continue
            if approved_actors is not None and key not in bindings:
                mapper.unresolved(mapper.legacy(path), "tracker_snapshot_review_scope_pending")
                continue
            snapshot = _ready_snapshot(mapper, folder, candidates, path, raw, key, lifetime, bindings.get(key))
            if approved_actors is not None:
                selected_snapshot = _selected_snapshot(snapshot, approved_actors)
                if selected_snapshot != snapshot:
                    mapper.unresolved(mapper.legacy(path), "tracker_snapshot_members_excluded_by_selection")
                    tracker.snapshots[key] = {"path": path, "status": "readable" if selected_snapshot.body is not None else "unavailable",
                                              "body": selected_snapshot.body}
                    continue
            tracker.snapshots[key] = {"path": path, "status": "unavailable" if raw is None else
                                      "readable" if snapshot.body is not None else "malformed", "body": snapshot.body}
            _original(mapper, tracker, scope, path, raw, snapshot, TRACKER_SNAPSHOT)
        result[cid].append(tracker)
    return result


def _cast_watches(mapper, bindings):
    """Capture the appearance and portrayal inputs used to exclude declined cast values."""
    partial = _partial_cast_campaigns(mapper) & bindings
    parents = {row["id"]: row.get("world") for row in mapper.m["campaigns"] if row["id"] in partial}
    files, actors = set(), set()
    for campaign in mapper.out.campaigns:
        if campaign.v1_id not in partial:
            continue
        own = ("campaigns", campaign.v1_id.casefold())
        files.update((*own, name) for name in CAMPAIGN_LEDGERS)
        scopes = [own]
        if world := parents.get(campaign.v1_id):
            scopes.append(("worlds", world.casefold()))
            files.add((*scopes[-1], "world.md"))
        refs = {tuple(appearance.ref.casefold().split("/")) for scene in campaign.scenes
                for appearance in scene.history.appearances}
        actors.update((*scope, *ref) for scope in scopes for ref in refs)
    prefixes = {path[:depth] for path in files | actors for depth in range(1, len(path) + 1)}
    return prefixes, actors


def approval_guard(mapper, root, root_identity, *, reviewed_lifetimes, reviewed_visits=None):
    """Refuse stale Tracker evidence while V1 remains attached."""
    from grimoire.migrate_v1._fs import NotADirectory, Options, Snapshot, SourceChanged

    from ._catalog_files import identity
    from ._map import ImportRefused

    selected = {campaign.v1_id for campaign in mapper.out.campaigns}
    if not selected:
        return None
    reviewed_scopes = {row["scope"] for row in reviewed_lifetimes}
    bindings = {campaign.v1_id for campaign in mapper.out.campaigns
                if str(ScopeRef(campaign.campaign_id)) in reviewed_scopes}
    bindings.update(cid for cid, trackers in mapper.tracker_history_inputs.items() if any(tracker.stored_files for tracker in trackers))
    cast_paths, cast_actors = _cast_watches(mapper, bindings)
    expected_root = tuple(root_identity)
    play_paths = {tuple(path.casefold().split("/")) for trackers in mapper.tracker_history_inputs.values()
                  for tracker in trackers for path in tracker.play_paths}
    play_prefixes = {path[:length] for path in play_paths for length in range(1, len(path) + 1)}

    def visits(parts):
        if reviewed_visits is not None and not reviewed_visits(parts):
            return False
        folded = tuple(part.casefold() for part in parts)
        if folded in play_prefixes or folded in cast_paths or (folded[:-1] in cast_actors and
                                   classify(folded, False).family in ("actor_meta", "card", "persona")):
            return True
        if folded[0] != "campaigns":
            return False
        if len(parts) == 1:
            return True
        cid = parts[1]
        if cid not in selected:
            return False
        if len(parts) == 2:
            return True
        if folded[2] == "tracker":
            if len(parts) < 5:
                return len(parts) == 3 or TRACKER_IDENTITY.fullmatch(folded[3]) is not None
            stem, _, suffix = folded[4].rpartition(".")
            return len(parts) == 5 and suffix == "json" and (stem == "index" or TRACKER_KEY.fullmatch(stem) is not None)
        if cid not in bindings:
            return False
        if len(parts) == 3:
            return folded[2] in ("campaign.md", "responses.json", "scenes")
        return len(parts) == 4 and folded[2] == "scenes" and folded[3].endswith(".md")

    expected = {path: (item["kind"], item["disposition"], item["size"], item["sha256"], item.get("flat_lower_alias", False))
                for path, item in mapper.entries.items() if visits(path.split("/"))}

    def changed(paths):
        found = ", ".join(sorted(paths)[:6])
        phase(f"source_changed - selected V1 Tracker history: {found}")
        raise ImportRefused(f"The selected V1 Tracker history changed ({found}). Refresh the inventory and preview again.",
                            "source_changed") from None

    def verify():
        try:
            current_root = identity(root)
        except FileNotFoundError:
            return
        except (ImportRefused, OSError):
            changed({"source directory"})
        if current_root != expected_root:
            changed({"source directory"})
        try:
            snapshot = Snapshot.take(str(root), Options(includes=visits), phase_label="Checking reviewed V1 Tracker history")
            try:
                observed = {path: (item.kind, item.disposition, item.size, item.sha256, item.flat_lower_alias)
                            for path, item in snapshot.entries.items()}
                differences = {path for path in expected.keys() | observed.keys() if expected.get(path) != observed.get(path)}
                if snapshot._root_identity != expected_root:
                    differences.add("source directory")
                if differences:
                    changed(differences)
                snapshot.verify_unchanged()
            finally:
                snapshot.close()
        except SourceChanged as error:
            changed({error.diagnostic})
        except (NotADirectory, OSError):
            changed({"source directory"})

    return verify
