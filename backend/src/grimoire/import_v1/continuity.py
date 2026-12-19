"""Read recorded decisions without treating the historical graph as current campaign state."""
from __future__ import annotations

import json

SECTIONS = ("aliases", "links", "suppressions")
_ALIASABLE = {"thread", "commitment"}
_ENDPOINTS = _ALIASABLE | {"event"}
_RELATIONS = {
    "continues": ({"thread"}, {"thread"}),
    "subthread_of": ({"thread"}, {"thread"}),
    "pays_off": ({"thread"}, {"commitment"}),
    **{name: (_ALIASABLE, {"event"}) for name in ("before", "on", "after", "by")},
    "related_to": (_ENDPOINTS, _ENDPOINTS),
}
_FIELDS = {
    "aliases": ("to", "source", "note", "created"),
    "links": ("a", "b", "relation", "scene", "note", "created"),
    "suppressions": ("kind", "decision", "created"),
}


class DecisionObject(dict):
    """Keep ambiguity local to the affected decision or section."""

    def __init__(self, pairs):
        super().__init__()
        self.duplicates = set()
        for key, value in pairs:
            if key in self:
                self.duplicates.add(key)
            self[key] = value


def _prefix(ref):
    if isinstance(ref, str):
        prefix, _, suffix = ref.partition(":")
        if suffix:
            return prefix
    return None


def _suppression(row, refs):
    if not isinstance(refs, list) or any(not _prefix(ref) for ref in refs):
        return False
    prefixes = [_prefix(ref) for ref in refs]
    kind = row.get("kind")
    if row.get("decision") not in ("dismiss", "keep_open"):
        return False
    if kind == "possible_thread_closure":
        return prefixes == ["thread"]
    if kind == "possible_commitment_resolution":
        return prefixes == ["commitment"]
    if row["decision"] != "dismiss" or len(refs) != 2 or refs[0] == refs[1]:
        return False
    if kind == "possible_duplicate":
        return prefixes[0] == prefixes[1] and prefixes[0] in _ALIASABLE
    return kind == "possible_relation" and set(prefixes) in (_ALIASABLE, {"commitment", "event"})


def _record(section, key, value):
    if not key or not isinstance(value, dict):
        return None
    row = {k: value[k] for k in _FIELDS[section] if k in value}
    if any(not isinstance(v, str) for v in row.values()):
        return None
    if section == "aliases":
        if _prefix(key) not in _ALIASABLE or _prefix(key) != _prefix(row.get("to")):
            return None
    elif section == "links":
        rule = _RELATIONS.get(row.get("relation"))
        if not rule or _prefix(row.get("a")) not in rule[0] or _prefix(row.get("b")) not in rule[1]:
            return None
    else:
        if not _suppression(row, value.get("refs")):
            return None
        row["refs"] = value["refs"]
    return {"status": section, "id": key, **row}


def _resolve(aliases, invalid):
    # A cycle invalidates the entire path into it. V1 returns each origin itself.
    resolved = {}
    for key in aliases:
        if key in resolved:
            continue
        chain = set()
        cursor = key
        while cursor in aliases and cursor not in resolved and cursor not in chain:
            chain.add(cursor)
            cursor = aliases[cursor]["to"]
        if cursor in chain:
            result = (None, "alias cycle")
        elif cursor in invalid:
            result = (None, "ambiguous alias target")
        else:
            result = resolved.get(cursor, (cursor, None))
        for step in chain:
            resolved[step] = result
    return resolved


def project(doc):
    issues, rows = [], []
    if type(doc.get("version", 1)) is not int or doc.get("version", 1) != 1:
        issues.append("unsupported continuity version")
    if doc.duplicates:
        issues.append("duplicate document keys")
    for section in SECTIONS:
        if section not in doc or section in doc.duplicates:
            continue
        records = doc[section]
        if not isinstance(records, dict):
            issues.append(f"{section}: malformed section")
            continue
        valid, invalid = {}, set()
        for index, (key, value) in enumerate(records.items(), 1):
            label = f"{section} {index}"
            try:
                json.dumps([key, value], ensure_ascii=False, allow_nan=False).encode()
            except (ValueError, RecursionError):
                issues.append(f"{label}: unrepresentable decision")
                invalid.add(key)
                continue
            if key in records.duplicates or isinstance(value, DecisionObject) and value.duplicates:
                issues.append(f"{label}: duplicate key")
                invalid.add(key)
                continue
            row = _record(section, key, value)
            if row is None:
                issues.append(f"{label}: malformed decision")
                invalid.add(key)
                continue
            valid[key] = row
        if section == "aliases":
            targets = _resolve(valid, invalid)
            for index, key in enumerate(records, 1):
                if key in valid:
                    target, issue = targets[key]
                    if issue:
                        issues.append(f"aliases {index}: {issue}")
                        valid[key]["warning"] = issue
                    valid[key]["resolved"] = target or key
        rows.extend(valid.values())
    return rows, issues
