"""Qualified tracker heads for imported directives and native corrections."""

from collections.abc import Mapping
from hashlib import sha256

from grimoire.core.identity import SourceRef
from grimoire.peersync.pairing import pairing_ended
from grimoire.store.jsonfmt import render, thaw
from grimoire.store.layout import address_parts, manifest_parts
from grimoire.sync.turns import open_conflicts

from .chronicle_records import _source_id

LAYER_SCHEMA = "grimoire.tracker-layer/1"
EDIT_SCHEMA = "grimoire.tracker-layer-edit/2"
MARKER = "tracker_layer"


def address(archive, level, target, *, edited=False):
    source = _source_id("tracker-edit" if edited else "tracker", archive, level, target)
    return SourceRef(source, "layer", "current" if edited else "source")


def field_lineage(coordinate, directives, previous, *, seed=None):
    """Keep continuing owned fields and distinguish every observed remove/re-add cycle."""
    before = previous if isinstance(previous, Mapping) else {}
    known = before.get("owned", {})
    keys = {row["key"] for row in (directives or {}).get("fields", ())}
    if keys == known.keys():
        return thaw(before) if before else None
    generation = sha256(render([coordinate, before.get("generation"), seed, sorted(keys)])).hexdigest()
    owned = {key: known.get(key) or sha256(render([generation, key])).hexdigest() for key in sorted(keys)}
    retired = sorted(set(before.get("retired", ())) | (known.keys() - keys))
    return {"generation": generation, "owned": owned, **({"retired": retired} if retired else {})}


def source_approval(pin, payload):
    return str(pin) if pin is not None else "absent-" + sha256(render(thaw(payload))).hexdigest()


def record_path(ref):
    return "/".join(address_parts(ref))


def head_path(ref):
    return "/".join(manifest_parts(ref.source))


def held(store, path, additional=()):
    conflicts, complete = open_conflicts(store, path, (path,), additional_paths=additional, require_kept=True,
                                         ended=lambda peer: pairing_ended(store, peer))
    return bool(conflicts) or not complete
