"""Read historical changes, citations and raw scene-start sheet values in isolation."""
from __future__ import annotations

import json
import re

from grimoire.migrate_v1._mechanics import sheet_coordinates

from .continuity import DecisionObject

CHANGES = "record_changes"
CITATIONS = "field_citations"
BASELINES = "sheet_baselines"
LIVE = {CHANGES: "review_current_record_changes", CITATIONS: "bind_current_field_citations",
        BASELINES: "compare_sheet_baselines"}
FILTERS = {"changes": ("record",), "provenance": ("cited", "unrated"),
           "sheet_baselines": ("sheet", "empty")}
_CHANGE = {"field", "label", "before", "after"}
_CITATION = {"quote", "speaker", "authority", "band", "recorded"}


def _text(value):
    return isinstance(value, str) and not re.search(r"[\ud800-\udfff]", value)


def _id(value):
    return _text(value) and bool(value.strip())


def _record_key(key):
    kind, _, target = key.partition("/")
    return _id(kind) and _id(target)


def _changes(key, record, where, issues):
    fields = record.get("fields")
    if not isinstance(fields, list):
        issues.append(where + " fields")
        return []
    row = {"id": key, "status": "record", "fields": []}
    if not _record_key(key) or record.keys() - {"scene", "fields"} or not fields:
        issues.append(where)
    if _id(record.get("scene")):
        row["scene"] = record["scene"]
    else:
        issues.append(where + " scene")
    for index, entry in enumerate(fields, 1):
        spot = f"{where} field {index}"
        if (not isinstance(entry, DecisionObject) or entry.duplicates
                or not all(_text(entry.get(k)) for k in _CHANGE)):
            issues.append(spot)
            continue
        if entry.keys() - _CHANGE:
            issues.append(spot)
        row["fields"].append({k: entry[k] for k in _CHANGE})
    return [row]


def _citation(key, record, where, issues):
    ref, sep, _ = key.partition("#")
    certainty = record.get("certainty")
    if (not sep or not _record_key(ref) or not _id(record.get("quote"))
            or not all(_text(record.get(k)) for k in _CITATION)
            or certainty is not None and (type(certainty) not in (int, float) or not 0 <= certainty <= 1)):
        issues.append(where)
        return []
    scene = record.get("scene")
    if not _id(scene) or record.keys() != _CITATION | {"certainty", "scene"}:
        issues.append(where)
    return [{"id": key, "status": "unrated" if certainty is None else "cited",
             "scene": scene if _text(scene) else "",
             "certainty": certainty, **{k: record[k] for k in _CITATION}}]


def _ambiguous(value):
    if isinstance(value, DecisionObject):
        return bool(value.duplicates) or any(_ambiguous(v) for v in value.values())
    return isinstance(value, list) and any(_ambiguous(v) for v in value)


def _values(fields, where, issues):
    result = []
    if not isinstance(fields, DecisionObject):
        issues.append(where + " fields")
        return result
    for index, (key, value) in enumerate(fields.items(), 1):
        try:
            if not _id(key) or key in fields.duplicates or _ambiguous(value):
                raise ValueError
            # Keep numbers as V1 read them, even when JS cannot represent them exactly.
            text = json.dumps(value, ensure_ascii=False, allow_nan=False)
            text.encode("utf-8")
        except (ValueError, RecursionError):
            issues.append(f"{where} field {index}")
            continue
        result.append({"key": key, "value": text})
    return result


def _baselines(scene, record, where, issues):
    common = {"scene": scene}
    if record.keys() - {"module", "schema", "sheets"} or not _id(record.get("module")):
        issues.append(where)
    if _id(record.get("module")):
        common["module"] = record["module"]
    stamp = record.get("schema")
    if not isinstance(stamp, DecisionObject) or stamp.duplicates:
        issues.append(where + " schema")
    else:
        if stamp.keys() - {"hash", "mtime"}:
            issues.append(where + " schema")
        if type(stamp.get("mtime")) is int:
            common["mtime"] = str(stamp["mtime"])
        else:
            issues.append(where + " mtime")
        if _text(stamp.get("hash")):
            common["hash"] = stamp["hash"]
        if not re.fullmatch("[0-9a-f]{64}", common.get("hash", "")):
            issues.append(where + " hash")
    sheets = record.get("sheets")
    if not isinstance(sheets, DecisionObject):
        issues.append(where + " sheets")
        return []
    if not sheets:
        return [{**common, "id": scene, "status": "empty"}]
    rows = []
    for index, (ref, sheet) in enumerate(sheets.items(), 1):
        spot = f"{where} sheet {index}"
        if (not _id(ref) or ref in sheets.duplicates or not isinstance(sheet, DecisionObject)
                or sheet.duplicates):
            issues.append(spot)
            continue
        coordinates = sheet_coordinates(("sheets", ref + ".json"), {"scope": "campaign"})
        gen = sheet.get("gen")
        if (not coordinates or sheet.keys() - {"sheet_type", "gen", "fields"}
                or not _id(sheet.get("sheet_type")) or gen is not None and not _id(gen)):
            issues.append(spot)
        rows.append({**common, "status": "sheet", "id": ref, "gen": gen if _id(gen) else None,
                     "sheet_type": sheet["sheet_type"] if _id(sheet.get("sheet_type")) else None,
                     "fields": _values(sheet.get("fields"), spot, issues)})
    return rows


def project(family, doc):
    reader = {CHANGES: _changes, CITATIONS: _citation, BASELINES: _baselines}[family]
    rows, issues = [], []
    for index, (key, record) in enumerate(doc.items(), 1):
        where = f"record {index}"
        if (not _id(key) or key in doc.duplicates or not isinstance(record, DecisionObject)
                or record.duplicates):
            issues.append(where)
            continue
        rows.extend(reader(key, record, where, issues))
    return rows, issues
