"""Per-file migration evidence checked against the destination's actual readers."""
from __future__ import annotations

from grimoire.core.identity import ChatRef, LegacyId
from grimoire.history_original import read_original
from grimoire.play.historical_pages import history_record
from grimoire.recovered_history import page_set_gap, verified_page
from grimoire.store import StoreError


def review_files(manifest, selection, mapping, previous):
    """Describe independently reviewable uses and keep evidence for previously selected owners."""
    scenes = {LegacyId.parse(row["legacy_id"]).path: row for row in mapping["scenes"]}
    scene_paths = {row["path"] for row in manifest["scenes"]}
    selected_campaigns = set(selection.campaigns)
    reviewed = dict(previous)
    for entry in manifest["entries"]:
        path = entry["path"]
        parts = path.split("/")
        if (entry["kind"] != "file" or len(parts) < 3 or parts[0] != "campaigns"
                or parts[1] not in selected_campaigns):
            continue
        is_scene = path in scene_paths
        if not is_scene and parts[2:] != ["journal.json"]:
            continue
        legacy = entry.get("legacy_id")
        if not legacy:
            continue
        if legacy in selection.skip:
            continue
        row = {"sha256": entry["sha256"], "uses": []}
        if is_scene:
            for operation in ("read_transcript", "read_original"):
                destination = scenes.get(path)
                usable = destination and destination["sha256"] == row["sha256"] and destination.get("original")
                use = {"operation": operation, "status": "pending"}
                if usable:
                    use.update(status="planned", chat=destination["chat"], original=destination["original"])
                else:
                    use["reason"] = "unmapped_scene"
                row["uses"].append(use)
        else:
            row["uses"].append({"operation": "read_journal", "status": "pending", "reason": "journal_consumer_pending"})
        reviewed[path] = row
    return reviewed


def _check_history(store, path, digest, use, archive, owner):
    chat = ChatRef.parse(use["chat"])
    record = store.read(chat).record
    history = history_record(record, chat)
    if (record.owner != owner or history is None
            or (history.source.archive_id, history.source.path, history.source.sha256) != (archive, path, digest)
            or str(history.source.original_ref(chat)) != use["original"]):
        raise ValueError("The imported scene does not match this file")
    if use["operation"] == "read_original":
        read_original(store, chat, history.source, owner)
        return
    physical = store.chat_transcript(chat)
    if physical.problems or page_set_gap(history, physical.records) is not None:
        raise ValueError("The imported transcript is incomplete")
    ordinal = 0
    for address in sorted(physical.records, key=lambda ref: ref.seq):
        page = verified_page(history, owner, address, physical.records[address].record, ordinal)
        if page is not None:
            ordinal += len(page.posts)


def evidence_page(files, *, path=None, offset=0, limit=20, verify=None):
    paths = sorted(files) if path is None else [path] if path in files else []
    rows = []
    for key in paths[offset:offset + limit]:
        source = files[key]
        uses = []
        for use in source["uses"]:
            outcome = dict(use)
            if verify is not None and use["status"] == "planned":
                try:
                    verify(key, source["sha256"], use)
                except (KeyError, OSError, StoreError, ValueError):
                    outcome.update(status="unavailable", reason="destination_unreadable")
                else:
                    outcome["status"] = "verified"
            uses.append(outcome)
        rows.append({"path": key, "sha256": source["sha256"], "uses": uses})
    next_offset = offset + len(rows)
    return {"rows": rows, "total": len(paths), "next_offset": next_offset if next_offset < len(paths) else None}


def receipt_page(store, files, archive, owner, *, path=None, offset=0):
    def verify(key, digest, use):
        _check_history(store, key, digest, use, archive, owner)

    with store.read_pass():
        return evidence_page(files, path=path, offset=offset, verify=verify)
