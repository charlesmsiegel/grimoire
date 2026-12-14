"""Owned event provenance and the released V1 event projection."""

from __future__ import annotations

import json
from dataclasses import replace
from hashlib import sha256

from grimoire.core.identity import SourceRef
from grimoire.history_original import OriginalUnavailable
from grimoire.store import SourceManifest, StoreError
from grimoire.store.jsonfmt import render
from grimoire.store.layout import address_parts, manifest_parts

from .chronicle_records import _LegacyObject, _has_repeated_fields, _source_id, _token, custody, revision
from .chronicle_view import _document, held


MARKER = "v1_scheduled_events"
INDEX = "grimoire.v1-scheduled-event-index/1"
ADMISSION = "grimoire.v1-scheduled-event-admission/1"
ARM = "grimoire.v1-scheduled-event-arm/1"
EDITION = "grimoire.v1-scheduled-event-edition/1"
APPROVAL = "grimoire.v1-scheduled-event-approval/1"
MEMBER = "grimoire.v1-scheduled-event-member/1"


def coordinates(archive, scope, campaign):
    return {"archive": archive, "scope": str(scope), "campaign": campaign}


def address(coords):
    return SourceRef(_source_id("scheduled-events", coords["scope"], coords["archive"], coords["campaign"]), "index", "current")


def manifest_path(ref):
    return "/".join(manifest_parts(ref.source))


def _text(value, fallback=""):
    return value.strip() if isinstance(value, str) else fallback


def read(raw):
    try:
        document = json.loads(raw.decode("utf-8"), object_pairs_hook=_LegacyObject)
    except RecursionError as error:
        raise OriginalUnavailable("V1 events are nested too deeply.") from error
    if not isinstance(document, _LegacyObject):
        raise OriginalUnavailable("V1 events must be an object keyed by event ID.")
    entries = {}
    for identity, raw_row in document.items():
        problem = None
        row = raw_row if isinstance(raw_row, _LegacyObject) else {}
        if identity in document.repeated or _has_repeated_fields(raw_row):
            problem = "scheduled_event_repeated_field"
        elif not isinstance(raw_row, _LegacyObject):
            problem = "scheduled_event_malformed"
        fired = row.get("fired")
        text = {"id": identity, "name": _text(row.get("name"), identity), "date": _text(row.get("date")),
                "note": _text(row.get("note")),
                "fired": {"at": _text(fired.get("at")), "moment": _text(fired.get("moment"))}
                if isinstance(fired, dict) and fired else None}
        try:
            if len(render(text)) > 96 * 1024:
                raise ValueError("Scheduled event exceeds the typed member limit.")
        except (StoreError, ValueError):
            problem = "scheduled_event_unrepresentable"
            label = identity.encode("utf-8", "backslashreplace")[:1024].decode("utf-8", "replace")
            text = {"id": label, "name": label, "date": "", "note": "", "fired": None}
        entries[identity] = {"original": text, "problem": problem}
    return entries


def _part_key(source, identity):
    return _token(sha256(source["sha256"].encode("ascii") + b"\0" + identity.encode("utf-8", "surrogatepass")).digest())


def edition_records(index, coords, source, owner, entries, calendar_evidence, earlier=None):
    raw = earlier["source"] if earlier is not None else custody(source)
    members, keys, records = {}, {}, []
    for identity, item in entries.items():
        key = _part_key(raw, identity)
        record = revision(SourceRef(index.source, "event", f"e-{key}"), MEMBER, owner,
                          {**coords, "source": raw, "key": key, **item})
        members[key] = str(record.address)
        keys[key] = item["original"]["id"]
        records.append(record)
    if earlier is not None:
        return earlier, tuple(records)
    name = "d-" + _token(bytes.fromhex(source.sha256))
    edition = revision(SourceRef(index.source, "edition", name), EDITION, owner,
                       {**coords, "source": raw, "members": members, "source_keys": keys, **calendar_evidence})
    approval = revision(SourceRef(index.source, "approval", f"approve-{name}"), APPROVAL, owner,
                        {**coords, "source": raw, "edition": str(edition.address)})
    return {"source": raw, "edition": str(edition.address), "approval": str(approval.address)}, (*records, edition, approval)


def admission_ref(index):
    return SourceRef(index.source, "admission", "approved")


def arm_ref(index):
    return SourceRef(index.source, "arm", "calendar")


def arm_record(index, coords, owner, baseline):
    return revision(arm_ref(index), ARM, owner, {**coords, "baseline": baseline})


def _header(store, coords, owner):
    ref = address(coords)
    if store.read_exact(manifest_path(ref)) is None:
        return None
    source = store.read_source(ref.source)
    if source.manifest.owner != owner or source.manifest.extra.get(MARKER) != coords:
        raise OriginalUnavailable("This scheduled-event selector belongs to a different campaign.")
    return source


def selection_pins(coords, header):
    ref = address(coords)
    return tuple(pin.at(header.manifest.heads[f"{pin.kind}/{pin.entity_id}"]) for pin in (ref, admission_ref(ref)))


def selection_paths(coords, header):
    index = address(coords)
    pins = selection_pins(coords, header)
    guard = header.manifest.heads.get("arm/calendar")
    if guard is not None:
        pins = (*pins, arm_ref(index).at(guard))
    return (manifest_path(index), *("/".join(address_parts(pin)) for pin in pins))


def open_selection(store, coords, owner):
    source = _header(store, coords, owner)
    if source is None:
        return None, None
    selected, approval = selection_pins(coords, source)
    result = approved_index(store, coords, owner, str(selected), str(approval))
    guard = source.manifest.heads.get("arm/calendar")
    selected_arm = str(arm_ref(address(coords)).at(guard)) if guard is not None else None
    if result.get("arm") != selected_arm:
        raise OriginalUnavailable("The scheduled-event calendar differs from its arm approval.")
    return result, source


def edition_catalog(store, coords, owner):
    source = _header(store, coords, owner)
    if source is None:
        return []
    heads = source.manifest.heads
    rows = []
    for key, version in heads.items():
        kind, _, name = key.partition("/")
        if kind != "edition" or (approval := heads.get(f"approval/approve-{name}")) is None:
            continue
        pin = SourceRef(source.manifest.source, kind, name, version)
        proof = SourceRef(pin.source, "approval", f"approve-{name}", approval)
        try:
            saved = _document(store, proof, APPROVAL, owner)
            edition = {"source": saved["source"], "edition": str(pin), "approval": str(proof)}
            open_edition(store, coords, owner, edition)
        except (KeyError, OSError, StoreError, TypeError, ValueError):
            continue
        rows.append(edition)
    return rows


def read_arm(store, coords, owner, arm):
    pin = SourceRef.parse(arm)
    if pin.unpinned() != arm_ref(address(coords)):
        raise OriginalUnavailable("The scheduled-event calendar arm belongs to another campaign.")
    data = _document(store, pin, ARM, owner)
    if any(data.get(field) != value for field, value in coords.items()):
        raise OriginalUnavailable("The scheduled-event calendar arm has different coordinates.")
    return data["baseline"]


def approved_index(store, coords, owner, index, admission):
    selected, approval = SourceRef.parse(index), SourceRef.parse(admission)
    ref = address(coords)
    if selected.unpinned() != ref or approval.unpinned() != admission_ref(ref):
        raise OriginalUnavailable("The scheduled-event selector belongs to another campaign.")
    if _document(store, approval, ADMISSION, owner) != {**coords, "index": index}:
        raise OriginalUnavailable("The scheduled-event selector differs from its approval.")
    result = _document(store, selected, INDEX, owner)
    if result.get("coordinates") != coords:
        raise OriginalUnavailable("The scheduled-event index belongs to a different campaign.")
    return result


def selector_records(index, coords, owner, state, previous, records=()):
    selected = revision(index, INDEX, owner, state)
    proof = revision(admission_ref(index), ADMISSION, owner, {**coords, "index": str(selected.address)})
    heads = dict(previous.manifest.heads) if previous is not None else {}
    for row in (*records, selected, proof):
        ref = row.address
        heads[f"{ref.kind}/{ref.entity_id}"] = ref.revision
    manifest = (replace(previous.manifest, heads=heads) if previous is not None
                else SourceManifest(index.source, owner, heads=heads, extra={MARKER: coords}))
    return (*records, selected, proof, manifest)


def open_edition(store, coords, owner, chosen):
    index = address(coords)
    pin, proof = (SourceRef.parse(chosen[key]) for key in ("edition", "approval"))
    if (pin.source != index.source or pin.kind != "edition"
            or proof.unpinned() != SourceRef(index.source, "approval", f"approve-{pin.entity_id}")):
        raise OriginalUnavailable("This scheduled-event edition belongs to another campaign.")
    raw = chosen["source"]
    if _document(store, proof, APPROVAL, owner) != {**coords, "source": raw, "edition": str(pin)}:
        raise OriginalUnavailable("The scheduled-event edition differs from its approval.")
    result = _document(store, pin, EDITION, owner)
    if any(result.get(key) != value for key, value in {**coords, "source": raw}.items()):
        raise OriginalUnavailable("The scheduled-event edition names a different source.")
    return result


def open_member(store, coords, owner, edition, key, raw_pin):
    pin = SourceRef.parse(raw_pin)
    ref = address(coords)
    if pin.unpinned() != SourceRef(ref.source, "event", f"e-{key}"):
        raise OriginalUnavailable("This scheduled event belongs to another edition.")
    result = _document(store, pin, MEMBER, owner)
    source = edition["source"]
    if any(result.get(field) != value for field, value in {**coords, "source": source, "key": key}.items()):
        raise OriginalUnavailable("The scheduled event differs from its approved member.")
    return result


def conflicted(store, coords):
    return held(store, manifest_path(address(coords)))
