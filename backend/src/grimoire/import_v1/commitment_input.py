"""The released physical commitment ledger projection and exact member census."""
from __future__ import annotations

import json
from dataclasses import dataclass
from hashlib import sha256

from grimoire.store import StoreError
from grimoire.store.jsonfmt import render

from .chronicle_records import _LegacyObject


RESOLVED = frozenset(("fulfilled", "broken", "expired"))
KINDS = frozenset(("promise", "threat", "foreshadowing"))
_ROW_BYTES = 128 * 1024


@dataclass(frozen=True, slots=True)
class Commitment:
    original: dict
    digest: str
    beats: list[dict]
    problems: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Ledger:
    keys: frozenset[str]
    rows: dict[str, Commitment]
    problems: dict[str, str]


class _Object(_LegacyObject):
    def __init__(self, pairs):
        super().__init__(pairs)
        self.pairs = pairs


def text(value, default=""):
    return value.strip() if isinstance(value, str) else default


def decode(raw):
    try:
        document = json.loads(raw.decode("utf-8"), object_pairs_hook=_Object)
    except RecursionError as error:
        raise ValueError("The commitment ledger is nested too deeply.") from error
    if not isinstance(document, _LegacyObject):
        raise ValueError("The commitment ledger must map its physical IDs to records.")
    rows, problems = {}, {}
    for key, record in document.items():
        if key in document.repeated:
            problems[key] = "commitment_id_repeated"
            continue
        if not isinstance(record, _LegacyObject) or record.repeated:
            problems[key] = "commitment_member_unreadable"
            continue
        try:
            rows[key] = _parsed(key, record)
        except (StoreError, ValueError):
            problems[key] = "commitment_member_unrepresentable"
    return Ledger(frozenset(document), rows, problems)


def _parsed(key, record):
    raw_beats = record.get("beats")
    last = raw_beats[-1] if isinstance(raw_beats, list) and raw_beats else None
    fields = {"id": key, "title": text(record.get("title"), key), "kind": text(record.get("kind"), "promise"),
              "status": text(record.get("status"), "open"), "due": text(record.get("due")),
              "last_scene": text(record.get("last_scene")), "latest_beat": text(last.get("text")) if isinstance(last, dict) else ""}
    problems = []
    if fields["kind"].lower() not in KINDS:
        problems.append("unknown_kind")
    if fields["status"].lower() not in RESOLVED | {"open"}:
        problems.append("unknown_status")
    if not _fits({"latest_beat": fields["latest_beat"]}):
        fields["latest_beat"] = ""
        problems.append("unrepresentable_latest_beat")
    if not _fits(fields):
        raise ValueError("Commitment summary exceeds the native page budget.")
    beats = []
    if isinstance(raw_beats, list):
        for index, row in enumerate(raw_beats, 1):
            beats.append(_beat(index, row))
    elif raw_beats is not None:
        problems.append("malformed_beats")
    return Commitment(fields, _member_digest(record), beats, tuple(problems))


def _member_digest(value):
    """Hash the lossless V1 object pairs without doubling the JSON encoder's nesting."""
    encode = json.JSONEncoder(ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode
    digest = sha256()
    pending = [iter((value,))]
    while pending:
        for item in pending[-1]:
            if isinstance(item, bytes):
                digest.update(item)
            elif isinstance(item, (_Object, list)):
                pending.append(_member_parts(item, encode))
                break
            else:
                digest.update(encode(item).encode("ascii"))
        else:
            pending.pop()
    return digest.hexdigest()


def _member_parts(value, encode):
    if isinstance(value, _Object):
        yield b'["object",['
        for index, (key, item) in enumerate(value.pairs):
            if index:
                yield b","
            yield b"[" + encode(key).encode("ascii") + b","
            yield item
            yield b"]"
    else:
        yield b'["array",['
        for index, item in enumerate(value):
            if index:
                yield b","
            yield item
    yield b"]]"


def _beat(index, row):
    if not isinstance(row, _LegacyObject) or row.repeated:
        return {"position": index, "problem": "malformed_beat"}
    beat = {"position": index, "scene": text(row.get("scene")), "text": text(row.get("text"))}
    return beat if _fits(beat) else {"position": index, "problem": "unrepresentable_beat"}


def _fits(value):
    try:
        return len(render(value)) <= _ROW_BYTES
    except (StoreError, ValueError):
        return False
