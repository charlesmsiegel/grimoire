"""Typed V1 recap and timeline records, with a separately verified original."""
from __future__ import annotations

import json
import re
from base64 import b32encode
from hashlib import sha256

from grimoire.core.identity import SourceRef
from grimoire.migrate_v1._text import safe_id
from grimoire.store import RecordEnvelope, SourceManifest
from grimoire.store.jsonfmt import render

ADMISSION = "grimoire.v1-chronicle-admission/1"
ADMISSION_RECEIPT = "grimoire.v1-chronicle-receipt/1"
RECAP = "grimoire.v1-chronicle-recap/1"
EDITION = "grimoire.v1-timeline-edition/1"
PAGE = "grimoire.v1-timeline-page/1"
MIGRATION = "v1_chronicle"
_TEXT_FIELDS = ("one_line", "summary", "location", "date", "absorbed")
_LIST_FIELDS = ("keywords", "cast")
_TERM = re.compile(r'"([^"]*)"|([^\s"]+)')
_PAGE_BUDGET = 256 * 1024


def campaign_index(archive, scope):
    return SourceRef(_source_id("chronicle", archive, str(scope)), "admission", "current")


def admission_receipt(index):
    return SourceRef(index.source, "admission-receipt", "receipt")


def recap_address(archive, scope, sid):
    return SourceRef(_source_id("recap", archive, str(scope), sid), "recap", "current")


def _source_id(kind, *coordinates):
    key = _token(sha256(render({"coordinates": coordinates})).digest())
    return f"import:{kind}-{key}"


def _token(digest):
    """Encode the same 128 digest bits with fewer case-insensitive path characters."""
    return b32encode(digest[:16]).decode("ascii").rstrip("=").lower()


def read_recaps(raw):
    """Decode members separately so a malformed recap leaves its siblings usable."""
    try:
        document = json.loads(raw.decode("utf-8"), object_pairs_hook=_LegacyObject)
    except RecursionError as error:
        raise ValueError("Chronicle entries are nested too deeply.") from error
    if not isinstance(document, _LegacyObject):
        raise TypeError("Chronicle must map scene IDs to absorbed records.")
    recaps = {}
    invalid = {}
    for sid, row in document.items():
        if sid in document.repeated:
            invalid[sid] = "chronicle_scene_id_repeated"
        elif not safe_id(sid) or not isinstance(row, dict) or row.get("id") != sid:
            invalid[sid] = "chronicle_scene_id_unverified"
        elif (_has_repeated_fields(row)
              or any(not isinstance(row.get(name, ""), str) for name in _TEXT_FIELDS)
              or any(not isinstance(row.get(name, []), list)
                     or any(not isinstance(value, str) for value in row.get(name, [])) for name in _LIST_FIELDS)):
            invalid[sid] = "chronicle_fields_unreadable"
        else:
            recaps[sid] = row
    return recaps, invalid


class _LegacyObject(dict):
    def __init__(self, pairs):
        super().__init__()
        self.repeated = set()
        for key, item in pairs:
            if key in self:
                self.repeated.add(key)
            self[key] = item


def _has_repeated_fields(row):
    pending = [row]
    while pending:
        value = pending.pop()
        if isinstance(value, _LegacyObject):
            if value.repeated:
                return True
            pending.extend(value.values())
        elif isinstance(value, list):
            pending.extend(value)
    return False


def read_timeline(raw):
    lines = []
    for index, text in enumerate(raw.decode("utf-8").splitlines(), 1):
        content = text.strip().lstrip("-").strip()
        if not content or content.startswith("#"):
            continue
        lines.append({"line": index, "text": content})
    return lines


def custody(source):
    """The raw coordinates resolve to a SourceFile only on the download path."""
    return {"path": source.path, "sha256": source.sha256, "size": source.size, "family": source.family}


def revision(address, schema, owner, payload):
    token = _token(sha256(render(payload)).digest())
    return RecordEnvelope(address.at("r-" + token), payload, owner=owner, extra={"schema": schema})


def manifest(record, identity, required=()):
    address = record.address
    heads = {f"{ref.kind}/{ref.entity_id}": ref.revision for ref in (*required, address)}
    return SourceManifest(address.source, record.owner, heads=heads, extra={MIGRATION: identity})


def timeline_records(index, source, owner, lines):
    """Publish ordered typed pages and their complete edition descriptor."""
    file = custody(source)
    source_revision = _token(bytes.fromhex(source.sha256))
    address = SourceRef(index.source, "timeline", f"edition-{source_revision}")
    pages = []
    size, pending = 0, []
    for line in lines:
        count = len(render(line))
        if pending and size + count > _PAGE_BUDGET:
            pages.append(pending)
            pending, size = [], 0
        pending.append(line)
        size += count
    if pending:
        pages.append(pending)
    records = [
        revision(SourceRef(index.source, "timeline-page", f"page-{source_revision}-{seq}"), PAGE, owner,
                 {"source": file, "page": seq, "lines": rows})
        for seq, rows in enumerate(pages, 1)
    ]
    edition = revision(address, EDITION, owner, {"source": file, "count": len(lines), "pages": [
        {"ref": str(page.address), "first": rows[0]["line"], "last": rows[-1]["line"], "count": len(rows)}
        for page, rows in zip(records, pages, strict=True)
    ]})
    return edition, records


def matches(query, recaps, lines, edition):
    terms = sorted({" ".join(part.casefold().split()) for pair in _TERM.findall(query) for part in pair if part.strip()})
    if not terms:
        return []
    output = []
    for row in recaps:
        fields = row["current"]
        name = fields.get("one_line") or row["id"]
        parts = [fields.get(name, "") for name in ("one_line", "summary", "location")] + fields.get("keywords", [])
        if _matches(terms, [name, *parts]):
            output.append({"kind": "chronicle", "id": row["id"], "title": name,
                           "text": " ".join(part for part in parts if part), "chat": row["chat"]})
    for line in lines:
        if _matches(terms, ["Timeline", line["text"]]):
            output.append({"kind": "timeline", **line, "source": edition})
    return output


def _matches(terms, parts):
    text = " ".join(" ".join(parts).casefold().split())
    return all(term in text for term in terms)
