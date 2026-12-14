"""Qualified tracker heads for imported directives and native corrections."""

from grimoire.core.identity import SourceRef
from grimoire.peersync.pairing import pairing_ended
from grimoire.store.layout import address_parts, manifest_parts
from grimoire.sync.turns import open_conflicts

from .chronicle_records import _source_id

LAYER_SCHEMA = "grimoire.tracker-layer/1"
MARKER = "tracker_layer"


def address(archive, level, target, *, edited=False):
    source = _source_id("tracker-edit" if edited else "tracker", archive, level, target)
    return SourceRef(source, "layer", "current" if edited else "source")


def record_path(ref):
    return "/".join(address_parts(ref))


def head_path(ref):
    return "/".join(manifest_parts(ref.source))


def held(store, path, additional=()):
    conflicts, complete = open_conflicts(store, path, (path,), additional_paths=additional, require_kept=True,
                                         ended=lambda peer: pairing_ended(store, peer))
    return bool(conflicts) or not complete
