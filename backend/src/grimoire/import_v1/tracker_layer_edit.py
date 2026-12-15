"""Prepare one exact native tracker settings correction for owner review."""

from grimoire.history_original import OriginalUnavailable
from grimoire.store import SourceManifest, StaleWrite

from .chronicle_records import revision
from .tracker_fields import validate_layer
from .tracker_layer_records import EDIT_SCHEMA, LAYER_SCHEMA, MARKER, address, field_lineage, head_path, record_path
from .tracker_layer_view import _authorize, _check_paths, _selected, _source_layer, _view


def authorize(store, owner, archive, level, target):
    with store.read_pass():
        return _authorize(store, owner, archive, level, target, {})


def plan(store, owner, archive, level, target, expected, changes):
    with store.read_pass():
        watch = {}
        view = _view(store, owner, archive, level, target, watch)
        coordinate = {"archive": archive, "level": level, "target": view["layer_target"]}
        ref = address(**coordinate, edited=True)
        if view["expected"] != expected:
            raise StaleWrite([(head_path(ref), "tracker layer or inheritance changed since review")])
        saved, saved_pin = _selected(store, owner, ref, coordinate, watch)
        payload = {**coordinate, **(saved or {})}
        if "layer" in changes:
            if view["effective"] is None:
                raise OriginalUnavailable("Review the missing tracker field evidence before editing this layer.")
            payload["directives"] = validate_layer(changes["layer"], view["inherited"], scene=level == "scene",
                                                   previous=view["layer"])
            _, _, _, source, source_pin = _source_layer(store, owner, archive, level, target, watch)
            prior, pin = (saved, saved_pin) if saved is not None and "directives" in saved else (source, source_pin)
            lineage = field_lineage(coordinate, payload["directives"], prior.get("field_lineage"), seed=str(pin) if pin else None)
            if lineage is not None:
                payload["field_lineage"] = lineage
        if "setting" in changes:
            payload["setting"] = changes["setting"]
        if "default_mode" in changes:
            _view(store, owner, archive, "library", archive, watch)
            payload["default_mode"] = changes["default_mode"]
        schema = EDIT_SCHEMA if "directives" in payload else LAYER_SCHEMA
        row = revision(ref, schema, owner, payload)
        if not store.definition_fits(row.address) or not store.manifest_fits(ref.source):
            raise OriginalUnavailable("The tracker settings do not fit this library's filesystem.")
        _check_paths(store, record_path(row.address), watch)
        header = SourceManifest(ref.source, owner, heads={"layer/current": row.address.revision}, extra={MARKER: coordinate})
        transaction = store.transaction()
        if watch[record_path(row.address)] is None:
            transaction.put(row, None)
        transaction.put(header, watch[head_path(ref)])
        return transaction, watch, str(row.address)
