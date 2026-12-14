"""Owner review of kept versions of an exact tracker settings head."""

from grimoire.history_original import OriginalUnavailable
from grimoire.peersync import resolve_conflict
from grimoire.peersync.pairing import pairing_ended
from grimoire.store.jsonfmt import etag
from grimoire.store.replica import parse_exact
from grimoire.sync import NoDeviceIdentity, device_of
from grimoire.sync.documents import NO_VERSION
from grimoire.sync.keeps import kept_slots, other_peers, read_keeps

from .chronicle_view import _document
from .tracker_layer_edit import authorize
from .tracker_layer_records import LAYER_SCHEMA, MARKER, address, head_path
from .tracker_layer_view import MISSING


def _preview(store, owner, ref, coordinate, data):
    if data is None:
        return {"status": "deleted"}
    try:
        manifest = parse_exact(tuple(head_path(ref).split("/")), data)
        if manifest.owner != owner or manifest.extra.get(MARKER) != coordinate:
            raise OriginalUnavailable("The kept tracker head belongs to a different scope.")
        revision = manifest.heads[f"{ref.kind}/{ref.entity_id}"]
        payload = _document(store, ref.at(revision), LAYER_SCHEMA, owner)
        if any(payload.get(key) != value for key, value in coordinate.items()):
            raise OriginalUnavailable("The kept tracker fields belong to a different scope.")
        setting = payload.get("setting", payload.get("value"))
        if isinstance(setting, dict):
            setting = setting.get("value")
        return {"status": "verified", "layer": payload.get("directives"), "setting": setting}
    except MISSING:
        return {"status": "unavailable"}


def _kept_bytes(store, path, digest):
    slots, _ = kept_slots(store, path, digest)
    for slot in slots:
        try:
            data = store.read_exact(slot)
        except MISSING:
            continue
        if data is not None and etag(data) == digest:
            return data
    return None


def conflicts(store, owner, archive, level, target):
    with store.read_pass():
        _, _, scene = authorize(store, owner, archive, level, target)
        layer_target = scene["lifetime"] if scene else target
        coordinate = {"archive": archive, "level": level, "target": layer_target}
        addresses = [(address(**coordinate, edited=edited), edited) for edited in (False, True)]
        try:
            local = device_of(store)
        except NoDeviceIdentity:
            return []
        result = []
        for peer in other_peers(store, local):
            if pairing_ended(store, peer):
                continue
            view = read_keeps(store, peer, tuple(sorted((local, peer))))
            if view.state != "valid":
                continue
            for ref, edited in addresses:
                path = head_path(ref)
                entry = view.entries.get(path)
                if entry is None:
                    continue
                versions = (({entry.open} - {None}) | entry.delivered) - entry.dismissed
                if not versions:
                    continue
                current = store.read_exact(path)
                theirs = sorted(versions - {NO_VERSION})
                kept = {tag: _kept_bytes(store, path, tag) for tag in theirs}
                previews = [{"etag": tag, **(_preview(store, owner, ref, coordinate, kept[tag])
                             if kept[tag] is not None else {"status": "unavailable"})} for tag in theirs]
                if NO_VERSION in versions:
                    previews.append({"etag": None, "status": "deleted"})
                result.append({"path": path, "peer": peer, "mine": etag(current) if current is not None else None,
                               "theirs": theirs, "deletion": NO_VERSION in versions, "native_edit": edited,
                               "mine_preview": _preview(store, owner, ref, coordinate, current), "other_previews": previews})
        return result


def resolve(store, authority, owner, coordinate, endpoint, selection):
    path, peer, keep = (selection.get(key) for key in ("path", "peer", "keep"))
    with store.read_pass():
        row = next((item for item in conflicts(store, owner, *coordinate) if (item["path"], item["peer"]) == (path, peer)), None)
        if row is None or any(row[name] != selection.get(name) for name in ("mine", "theirs", "deletion")):
            raise OriginalUnavailable("The tracker conflict changed. Review both versions again.")
        if row["deletion"] and row["theirs"] or len(row["theirs"]) > 1:
            raise OriginalUnavailable("Sync with this peer again to identify its current tracker revision.")
        theirs = row["theirs"][0] if row["theirs"] else None
        if keep not in ("mine", "theirs"):
            raise ValueError("Choose this device's or the peer's tracker settings.")
        if row["mine_preview"]["status"] == "unavailable" or any(item["status"] == "unavailable" for item in row["other_previews"]):
            raise OriginalUnavailable("Both tracker versions must be readable before settling this conflict.")
        expected = {device_of(store): row["mine"], peer: theirs}
    report = resolve_conflict(store, authority, peer, endpoint, path, row["mine"] if keep == "mine" else theirs, expected)
    return {"status": report.status, "reason": report.reason}
