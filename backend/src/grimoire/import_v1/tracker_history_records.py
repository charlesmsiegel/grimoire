"""Canonical Tracker history coordinates, separate from editable scene state."""

import json
from hashlib import sha256

from grimoire.core.identity import SourceRef
from grimoire.peersync.pairing import pairing_ended
from grimoire.store.jsonfmt import render, thaw
from grimoire.store.layout import address_parts, manifest_parts
from grimoire.sync.turns import open_conflicts

from .chronicle_records import _source_id, _token, revision


MARKER = "v1_tracker_history"
EDITION = "grimoire.v1-tracker-history/1"
SNAPSHOT = "grimoire.v1-tracker-post-snapshot/1"
PLAY_WITNESS = "grimoire.v1-tracker-play-witness/1"
ROW_PAGE = "grimoire.v1-tracker-history-rows/1"
ROW_PAGE_BYTES = 512 * 1024


def address(archive, scope, lifetime):
    return SourceRef(_source_id("tracker-history", archive, scope, lifetime), "edition", "history")


def snapshot_address(source, payload):
    return SourceRef(source, "snapshot", "k-" + _token(sha256(render(payload)).digest()))


def play_witness_address(source, payload):
    return SourceRef(source, "play-witness", "k-" + _token(sha256(render(payload)).digest()))


def evidence_digest(value):
    data = json.dumps(thaw(value), sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode()
    return sha256(data).hexdigest()


def row_pages(ref, coordinate, owner, rows):
    records = []
    page_rows = {}
    size = 0

    def stage():
        number = len(records) + 1
        page_ref = SourceRef(ref.source, "rows", f"page-{number}")
        records.append(revision(page_ref, ROW_PAGE, owner, {**coordinate, "number": number, "rows": page_rows}))

    for key, row in rows.items():
        width = len(render({key: row}))
        if page_rows and size + width > ROW_PAGE_BYTES:
            stage()
            page_rows = {}
            size = 0
        page_rows[key] = row
        size += width
    if not records:
        return {"rows": rows, "row_count": len(rows)}, ()
    stage()
    return {"row_pages": [str(record.address) for record in records], "row_count": len(rows)}, records


def record_path(ref):
    return "/".join(address_parts(ref))


def head_path(ref):
    return "/".join(manifest_parts(ref.source))


def held(store, path, required=()):
    conflicts, complete = open_conflicts(store, path, (path,), additional_paths=required, require_kept=True,
                                         ended=lambda peer: pairing_ended(store, peer))
    return bool(conflicts) or not complete
