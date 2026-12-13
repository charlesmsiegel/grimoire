"""Owner corrections and canonical removal for a reviewed fact incarnation."""
from __future__ import annotations

from grimoire.store import SourceManifest
from grimoire.store.jsonfmt import is_etag
from grimoire.store.layout import manifest_parts
from grimoire.textapi import ApiRefused

from .fact_records import MARKER, correction_source, deletion_source, index_for
from .fact_view import edition_record, held, local_state, read_index, read_pages, scope_identity


def _target(store, owner, scope, args):
    approval, expected = args.get("approval"), args.get("expected")
    key = args.get("incarnation")
    if (not is_etag(approval) or "expected" not in args or (expected is not None and not is_etag(expected))
            or type(key) is not str or len(key) != 26):
        raise ApiRefused("review_required", "Open the current reviewed fact before editing it.")
    coordinates = scope_identity(store, owner, scope)
    if coordinates is None:
        raise ApiRefused("facts_unavailable", "This campaign has no approved facts.")
    ref = index_for(coordinates["archive"], scope)
    index, _, source = read_index(store, owner, ref, coordinates)
    if index is None or index["current"] is None or approval != source.etag or held(store, ref.source):
        raise ApiRefused("changed", "The approved edition changed. Reopen Imported facts.")
    edition = edition_record(store, owner, ref, index["current"], coordinates)
    rows, gaps = read_pages(store, owner, ref, edition)
    matches = [row for row in rows if row.get("incarnation") == key]
    if gaps or len(matches) != 1:
        raise ApiRefused("facts_unavailable", "The current fact could not be verified.")
    row, = matches
    opened, fields, status = local_state(store, owner, coordinates, row)
    if status != "available" or expected != (opened.etag if opened is not None else None):
        raise ApiRefused("changed", "The local fact changed. Reopen it before editing.")
    exact = {**coordinates, "id": row["id"], "incarnation": key}
    return exact, opened, fields, row


def correct(store, handle, owner, scope, args):
    fields = args.get("fields")
    if (type(fields) is not dict or not fields or set(fields) - {"text", "date"}
            or any(type(value) is not str or len(value) > 128_000 for value in fields.values())):
        raise ApiRefused("invalid_field", "Enter the fact's text or fictional date.")
    fields = {key: value.strip() for key, value in fields.items()}
    if "text" in fields and not fields["text"]:
        raise ApiRefused("invalid_field", "Fact text cannot be blank.")
    with store.read_pass():
        exact, opened, previous, row = _target(store, owner, scope, args)
        if all(previous.get(key, row.get(key, "")) == value for key, value in fields.items()):
            return {"status": "saved", "expected": opened.etag if opened is not None else None}
        source = correction_source(exact["incarnation"])
        tx = store.transaction()
        tx.put(SourceManifest(source, owner, extra={MARKER: exact, "correction": previous | fields}),
               opened.etag if opened is not None else None)
        tx.commit(handle)
        return {"status": "saved", "expected": store.read_source(source).etag}


def remove(store, handle, owner, scope, args):
    """Remove an existing local binding while keeping an independent typed deletion witness."""
    with store.read_pass():
        exact, opened, _, _ = _target(store, owner, scope, args)
        if opened is None:
            raise ApiRefused("review_required", "A saved local fact is required for canonical removal.")
        key = exact["incarnation"]
        path = "/".join(manifest_parts(correction_source(key)))
        data = store.read_exact(path)
        if data is None:
            raise ApiRefused("changed", "The local fact changed. Reopen it before editing.")
        tx = store.transaction()
        tx.keep_version(path, data, regenerable=False)
        tx.delete_exact(path, opened.etag)
        tx.put(SourceManifest(deletion_source(key), owner,
                              extra={MARKER: exact, "deleted": {"path": path, "etag": opened.etag}}), None)
        tx.commit(handle)
