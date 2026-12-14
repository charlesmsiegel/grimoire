"""Match tracker files against their reviewed world, campaign and scene owners."""

from collections import Counter, defaultdict
from hashlib import sha256

from grimoire.core.identity import ScopeRef
from grimoire.migrate_v1 import TooLarge
from grimoire.migrate_v1._layout import REFUSED, TRACKER_FIELD_LAYER, UNREADABLE, effective_file_spelling
from grimoire.progress import phase
from grimoire.scene_material import SourceFile


def _lookup(entries, names, canonical):
    expected = canonical.split("/")
    parent = ""
    for depth in range(1, len(expected) + 1):
        prefix = "/".join(expected[:depth])
        nearby = [path for path in names.get(prefix.casefold(), ()) if path.rpartition("/")[0] == parent]
        rows = [path for path in nearby if effective_file_spelling(
            path.rsplit("/", 1)[-1], expected[depth - 1], entries[path].get("flat_lower_alias"))]
        if len(rows) > 1:
            return "ambiguous", prefix
        if not rows:
            blocked = next((path for path in nearby if entries[path]["disposition"] in (REFUSED, UNREADABLE)), None)
            if blocked is not None:
                return "unavailable", blocked
            return "absent", canonical
        actual, = rows
        row = entries[actual]
        if row["disposition"] in (REFUSED, UNREADABLE):
            return "unavailable", actual
        if depth < len(expected) and row["kind"] != "dir":
            return "unavailable", actual
        parent = actual
    return ("present", actual) if row["kind"] == "file" and row["sha256"] else ("unavailable", actual)


def _layer(mapper, names, path, scope):
    status, physical = _lookup(mapper.entries, names, path)
    result = {"path": physical, "status": status}
    if mapper.skipped(mapper.legacy(path)) or mapper.skipped(mapper.legacy(physical)):
        return {**result, "status": "skipped"}
    mapper.tracker_review_paths.add(path)
    if status in ("ambiguous", "unavailable"):
        mapper.unresolved(mapper.legacy(physical), f"tracker_layer_{status}")
    if status != "present":
        return result
    row = mapper.entries[physical]
    try:
        data = mapper.read(physical)
    except TooLarge:
        mapper.unresolved(mapper.legacy(physical), "tracker_layer_exceeds_read_limit")
        return {**result, "status": "unavailable"}
    digest = sha256(data).hexdigest()
    if (digest, len(data)) != (row["sha256"], row["size"]):
        mapper.unresolved(mapper.legacy(physical), "tracker_layer_changed")
        return {**result, "status": "unavailable"}
    source = SourceFile(mapper.archive, scope, physical, TRACKER_FIELD_LAYER, digest, len(data))
    mapper.out.instruction_files.append((source, data, "verified_original"))
    return {**result, "original": str(source.pin), "sha256": digest}


def capture(mapper):
    mapper.tracker_review_paths = set()
    names = defaultdict(list)
    for name in mapper.entries:
        names[name.casefold()].append(name)
    worlds = {path: _layer(mapper, names, f"worlds/{path}/tracker.json", target)
              for path, target in mapper.sel.worlds.items()}
    campaigns, scenes = {}, {}
    embedded = {row["path"]: row["identity"] for row in mapper.m["scenes"] if row.get("identity")}
    claims = Counter((row["campaign"], row["identity"]) for row in mapper.m["scenes"] if row.get("identity"))
    for campaign in mapper.out.campaigns:
        scope = str(ScopeRef(campaign.campaign_id))
        root = f"campaigns/{campaign.v1_id}"
        campaigns[campaign.v1_id] = _layer(mapper, names, f"{root}/tracker.json", scope)
        owners = defaultdict(list)
        for scene in campaign.scenes:
            identity = embedded.get(scene.history.source.path)
            if identity is not None and identity == scene.history.source.scene_id:
                owners[identity].append(scene.legacy_id)
        for identity, legacy_ids in owners.items():
            path = f"{root}/tracker/{identity}/fields.json"
            row = _layer(mapper, names, path, scope)
            if claims[(campaign.v1_id, identity)] != 1:
                if row["status"] == "present":
                    mapper.unresolved(mapper.legacy(row["path"]), "tracker_lifetime_ambiguous")
                    scenes[legacy_ids[0]] = {**row, "identity": identity, "campaign": scope, "ambiguous": True}
                continue
            legacy_id, = legacy_ids
            scenes[legacy_id] = {**row, "identity": identity, "campaign": scope}
    return worlds, campaigns, scenes


def approval_guard(mapper, root, root_identity, *, whole):
    """Check connected Tracker evidence, while retaining detached snapshot approval."""
    from grimoire.migrate_v1._context import Context
    from grimoire.migrate_v1._fs import NotADirectory, Options, Snapshot, SourceChanged
    from grimoire.migrate_v1._tracker import _setting

    from ._catalog_files import identity
    from ._map import ImportRefused

    paths = set(mapper.tracker_review_paths)
    settings = mapper.m.get("tracker_settings")
    watch_default = whole or bool(mapper.out.campaigns)
    if not settings or not paths and not watch_default:
        return None
    scene_folders = set()
    for campaign in mapper.out.campaigns:
        prefix = f"campaigns/{campaign.v1_id}"
        paths.add(f"{prefix}/campaign.md")
        scene_folders.add(f"{prefix}/scenes".casefold())
    if watch_default:
        paths.add("config.md")
    prefixes = {tuple(path.casefold().split("/")[:depth]) for path in paths | scene_folders
                for depth in range(1, len(path.split("/")) + 1)}

    def visits(parts):
        folded = tuple(part.casefold() for part in parts)
        return folded in prefixes or (len(parts) == 4 and "/".join(folded[:-1]) in scene_folders and folded[-1].endswith(".md"))

    expected = {path: (row["kind"], row["disposition"], row["size"], row["sha256"], row.get("flat_lower_alias", False))
                for path, row in mapper.entries.items() if visits(path.split("/")) and path.casefold() != "config.md"}
    default = settings["library"]
    archive = mapper.archive
    root_identity = tuple(root_identity)

    def changed(paths):
        names = ", ".join(sorted(paths)[:6])
        phase(f"source_changed - selected V1 Tracker settings: {names}")
        raise ImportRefused(f"The selected V1 Tracker evidence changed ({names}). Refresh the inventory and preview again.",
                            "source_changed") from None

    def verify():
        try:
            current_root = identity(root)
        except FileNotFoundError:
            return
        except (ImportRefused, OSError):
            changed({"source directory"})
        if current_root != root_identity:
            changed({"source directory"})
        try:
            snap = Snapshot.take(str(root), Options(includes=visits), phase_label="Checking reviewed V1 Tracker files")
            try:
                observed = {path: (row.kind, row.disposition, row.size, row.sha256, row.flat_lower_alias)
                            for path, row in snap.entries.items() if path.casefold() != "config.md"}
                differences = {path for path in expected.keys() | observed.keys() if expected.get(path) != observed.get(path)}
                index = {"config.md": [row for path, row in snap.entries.items() if path.casefold() == "config.md"]}
                if watch_default and _setting(Context(snap, archive), index, "config.md", default="on") != default:
                    differences.add("config.md")
                if snap._root_identity != root_identity:
                    differences.add("source directory")
                if differences:
                    changed(differences)
                snap.verify_unchanged()
            finally:
                snap.close()
        except SourceChanged as error:
            changed({error.diagnostic})
        except (NotADirectory, OSError):
            changed({"source directory"})

    return verify
