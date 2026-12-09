"""The latest reviewed V1 reference statuses, independent of the immutable referring file."""
import re
from collections.abc import Mapping

from grimoire.core.identity import LegacyId


def updated_evidence(previous, records, mapping, archive):
    """Carry unselected scopes forward. Only a usable mapped file may supply new evidence."""
    evidence = dict(previous)
    mapped = {row["legacy_id"]: row["ref"] for row in mapping}
    for row in records:
        if not row.get("refs"):
            continue
        legacy = f"v1:{archive}:{row['path']}"
        if legacy in mapped:
            evidence[mapped[legacy]] = {"legacy_id": legacy, "refs": [
                {"field": item["field"], "target": item["target"], "status": item["status"]} for item in row["refs"]]}
    return evidence


def observed_refs(record, ref, receipts):
    refs = [r for r in record.get("refs", ()) if isinstance(r, Mapping) and
            isinstance(r.get("field"), str) and isinstance(r.get("target"), str)]
    # A native owner edit advances the head, but still carries the original input digest.
    digest = record.get("sha256", "")
    if receipts and isinstance(digest, str) and re.fullmatch("[0-9a-f]{64}", digest):
        pin = str(ref.unpinned().at("v1-" + digest[:16]))
        evidence = receipts.report.get("reference_evidence", {})
        saved = evidence.get(pin) if isinstance(evidence, Mapping) else None
        if isinstance(saved, Mapping) and saved.get("legacy_id") == record.get("legacy_id"):
            by_slot = {(r["field"], r["target"]): r["status"] for r in saved.get("refs", ())
                       if isinstance(r, Mapping) and all(isinstance(r.get(k), str) for k in ("field", "target", "status"))}
            return [{**r, "status": by_slot.get((r["field"], r["target"]), "unverified")} for r in refs]
    return [{**r, "status": "unverified"} for r in refs]


def source_references(store, ref, record):
    from ._plan import read_receipts

    if not isinstance(record, Mapping) or not record.get("refs"):
        return []
    try:
        archive = LegacyId.parse(record["legacy_id"]).archive_id
        receipts = read_receipts(store, archive)
    except (ValueError, KeyError):
        receipts = None
    return observed_refs(record, ref, receipts)
