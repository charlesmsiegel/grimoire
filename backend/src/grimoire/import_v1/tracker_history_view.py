"""Director-only views of independently proven Tracker editions and originals."""

from collections.abc import Mapping

from grimoire.core.identity import ChatRef, LegacyId, ScopeRef, SourceRef
from grimoire.history_original import OriginalUnavailable, _load
from grimoire.migrate_v1._layout import TRACKER_IDENTITY, TRACKER_INDEX, TRACKER_KEY, TRACKER_SNAPSHOT
from grimoire.scene_material import FILE_SCHEMA, SourceFile, file_descriptors, file_page, read_file
from grimoire.store import RecordEnvelope, StoreError
from grimoire.store.jsonfmt import thaw
from grimoire.store.layout import address_parts
from grimoire.store.replica import parse_exact
from grimoire.textapi.recovered import find_history

from ._receipts import archived_receipts
from .chronicle_records import revision
from .chronicle_view import _scope
from .tracker_history_records import (
    EDITION, MARKER, ROW_PAGE, SNAPSHOT, address, evidence_digest, head_path, held, record_path, snapshot_address,
)


_UNAVAILABLE = (StoreError, KeyError, OSError, TypeError, ValueError)
_PAGE = 75


def _approvals(store, owner, scope, chat):
    if held(store, "/".join(address_parts(scope))):
        raise OriginalUnavailable("The campaign is held for device review.")
    origin = _scope(store, owner, scope)
    if origin is None:
        raise OriginalUnavailable("The campaign has no approved V1 origin.")
    archive, campaign = origin
    legacy = str(LegacyId(archive, f"campaigns/{campaign}/campaign.md"))
    lifetime = None
    if chat is not None:
        if chat.scope != scope or held(store, "/".join(address_parts(chat))):
            raise OriginalUnavailable("The scene is outside this scope or is held for review.")
        found = find_history(store, chat)
        if found is None:
            raise OriginalUnavailable("The original Tracker scene is unavailable.")
        history, current = found
        lifetime = history.source.scene_id
        original = str(history.source.original_ref(chat))
        if current.record.owner != owner or history.source.archive_id != archive or history.source.campaign != campaign:
            raise OriginalUnavailable("The scene has no exact approved Tracker lifetime.")

    def candidates():
        for receipt, is_current in archived_receipts(store, archive, owner):
            mapping = receipt["mapping"]
            if not any((row.get("legacy_id"), row.get("campaign_id")) == (legacy, scope.campaign_id)
                       for row in mapping.get("campaigns", ())):
                continue
            if chat is not None:
                proof = receipt.get("scene_identities", {}).get(str(chat), {})
                if (proof.get("unique") is not True or proof.get("identity") != lifetime
                        or not any((row.get("chat"), row.get("original")) == (str(chat), original)
                                   for row in mapping.get("scenes", ()))):
                    continue
            rows = [row for row in mapping.get("tracker_history", ()) if row.get("scope") == str(scope)]
            if any(not _valid_approval(row) for row in rows):
                continue
            qualified = [row for row in rows if (row["chat"] is None if chat is None else
                         row["chat"] is not None and row["lifetime"] == lifetime)]
            yield receipt, qualified, is_current

    return {"archive": archive, "campaign": campaign, "scope": str(scope)}, candidates()


def _valid_approval(row):
    return ("chat" in row and (row["chat"] is None or isinstance(row["chat"], str))
            and isinstance(row.get("lifetime"), str) and "scene_original" in row
            and "ref" in row and (row["ref"] is None or isinstance(row["ref"], str))
            and isinstance(row.get("inputs"), Mapping) and isinstance(row.get("originals"), Mapping)
            and all(isinstance(ref, str) for ref in row["originals"].values()))


def _evidence(store, owner, scope, chat):
    identity, candidates = _approvals(store, owner, scope, chat)
    chosen = next(candidates, None)
    if chosen is None:
        raise OriginalUnavailable("An independently readable Tracker approval is unavailable.")
    receipt, rows, is_current = chosen
    return identity, receipt, rows, not is_current


def _physical(store, owner, ref, schema):
    path = record_path(ref)
    if held(store, path):
        raise OriginalUnavailable("The Tracker record is held for device review.")
    raw = store.read_exact(path)
    record = parse_exact(tuple(path.split("/")), raw) if raw is not None else None
    if not isinstance(record, RecordEnvelope) or record.owner != owner or record.extra.get("schema") != schema:
        raise OriginalUnavailable("The Tracker record is unavailable.")
    body = thaw(record.payload)
    if revision(ref.unpinned(), schema, owner, body).address != ref:
        raise OriginalUnavailable("The Tracker record differs from its qualified revision.")
    return body


def _read_edition(store, owner, identity, rows, lifetime, requested):
    ref = address(identity["archive"], identity["scope"], lifetime)
    coordinate = {**identity, "lifetime": lifetime}
    if requested is None:
        if held(store, head_path(ref)):
            raise OriginalUnavailable("The current Tracker edition is held for device review.")
        current = store.read_source(ref.source).manifest
        if current.owner != owner or current.extra.get(MARKER) != coordinate:
            raise OriginalUnavailable("The Tracker history belongs to a different source or scope.")
        requested = str(ref.at(current.heads["edition/history"]))
    approval = next((row for row in rows if row["ref"] == requested and row["lifetime"] == lifetime), None)
    if approval is None:
        raise OriginalUnavailable("This Tracker edition has no approval for this scope.")
    pin = SourceRef.parse(requested)
    if not pin.pinned or pin.unpinned() != ref:
        raise OriginalUnavailable("This Tracker edition belongs to another scene.")
    body = _physical(store, owner, pin, EDITION)
    if (any(body.get(field) != value for field, value in coordinate.items())
            or any(body[field] != approval[field] for field in ("chat", "scene_original"))):
        raise OriginalUnavailable("This Tracker edition differs from its approval.")
    for field in ("inputs", "originals"):
        if field in body:
            matches = body[field] == approval[field]
        else:
            matches = body[f"{field}_digest"] == evidence_digest(approval[field])
        if not matches:
            raise OriginalUnavailable("This Tracker edition differs from its approval.")
        body[field] = approval[field]
    if "row_pages" in body:
        loaded = {}
        for number, raw in enumerate(body["row_pages"], 1):
            try:
                page = SourceRef.parse(raw)
                if page.unpinned() != SourceRef(ref.source, "rows", f"page-{number}"):
                    raise OriginalUnavailable("A Tracker page belongs to another edition.")
                data = _physical(store, owner, page, ROW_PAGE)
                if (data["number"] != number or any(data.get(field) != value for field, value in coordinate.items())
                        or loaded.keys() & data["rows"].keys()):
                    raise OriginalUnavailable("A Tracker page has mismatched rows.")
            except _UNAVAILABLE:
                continue
            loaded.update(data["rows"])
        body["rows"] = loaded
    body["missing_rows"] = max(0, body.get("row_count", len(body["rows"])) - len(body["rows"]))
    return body, pin


def _original_path(campaign, lifetime, path, family):
    parts = path.split("/")
    if (len(parts) != 5 or parts[:2] != ["campaigns", campaign] or parts[2].casefold() != "tracker"
            or not isinstance(lifetime, str) or not TRACKER_IDENTITY.fullmatch(lifetime)
            or parts[3].casefold() != lifetime):
        return False
    stem, _, extension = parts[-1].casefold().rpartition(".")
    return extension == "json" and (stem == "index" if family == TRACKER_INDEX else bool(TRACKER_KEY.fullmatch(stem)))


def _originals(store, owner, identity, approvals, lifetime, requested=None):
    found = set()
    for receipt, rows, _ in approvals:
        pins = {(path, ref) for row in rows if row["lifetime"] == lifetime
                for path, ref in row["originals"].items()}
        for row in receipt["mapping"].get("instruction_sources", ()):
            path, digest, ref = row.get("path"), row.get("sha256"), row.get("ref")
            family = row.get("family")
            if (row.get("scope") != identity["scope"] or family not in (TRACKER_INDEX, TRACKER_SNAPSHOT)
                    or not all(isinstance(value, str) for value in (path, digest, ref))
                    or (path, ref) not in pins or (path, digest) in found
                    or not _original_path(identity["campaign"], lifetime, path, family)
                    or requested is not None and (path, digest) != requested):
                continue
            try:
                source = SourceFile(identity["archive"], identity["scope"], path, family, digest, row["size"])
                if str(source.pin) != ref:
                    continue
                stored = _load(store, source.pin, owner, FILE_SCHEMA)
                index_path = record_path(source.pin)
                if (stored.etag != receipt["written"].get(index_path)
                        or SourceFile(**stored.envelope.payload["source"]) != source):
                    continue
                chunks = tuple(record_path(SourceRef.parse(chunk["ref"]))
                               for chunk in file_descriptors(source.pin, stored.envelope))
                if held(store, index_path, chunks):
                    continue
                read_file(store, source.pin, owner)
            except _UNAVAILABLE:
                continue
            found.add((path, digest))
            yield source


def _edition_from_approvals(store, owner, identity, approvals, lifetime, selected):
    for _, rows, is_current in approvals:
        if selected is None:
            if is_current:
                return _read_edition(store, owner, identity, rows, lifetime, selected)
            break
        try:
            return _read_edition(store, owner, identity, rows, lifetime, selected)
        except _UNAVAILABLE:
            continue
    raise OriginalUnavailable("The Tracker edition has no independently readable approval.")


def _history_order(item):
    key, row = item
    binding = row["binding"]
    if binding is None:
        return True, 0, False, key
    return False, binding["ordinal"], not binding["active"], key


def list_history(store, owner, scope, chat, lifetime=None, selected=None, *, page=1):
    if type(page) is not int or page < 1:
        raise OriginalUnavailable("Choose a valid Tracker history page.")
    with store.read_pass():
        identity, choices = _approvals(store, owner, scope, chat)
        approvals = list(choices)
        if not approvals:
            raise OriginalUnavailable("An independently readable Tracker approval is unavailable.")
        rows = [row for _, qualified, _ in approvals for row in qualified]
        lifetimes = sorted({row["lifetime"] for row in rows})
        if chat is not None:
            lifetime = next(iter(lifetimes), None)
        bound = [row for row in rows if row["lifetime"] == lifetime]
        editions = list(dict.fromkeys(row["ref"] for row in bound if row["ref"] is not None))
        originals = [{"path": item.path, "size": item.size, "sha256": item.sha256,
                      "family": item.family, "ref": str(item.pin)}
                     for item in _originals(store, owner, identity, approvals, lifetime)]
        view = {"lifetimes": lifetimes, "lifetime": lifetime, "editions": editions, "edition": None,
                "originals": originals, "index": None, "status": "empty", "rows": [], "page": page, "pages": 0}
        if not bound:
            return view
        try:
            body, pin = _edition_from_approvals(store, owner, identity, approvals, lifetime, selected)
        except _UNAVAILABLE:
            return {**view, "status": "unavailable"}
        items = sorted(body["rows"].items(), key=_history_order)
        count = (len(items) + _PAGE - 1) // _PAGE
        window = items[(page - 1) * _PAGE:page * _PAGE]
        return {**view, "edition": str(pin), "index": body["index"], "pages": count,
                "status": "unavailable" if body["directory"] == "unavailable" else "removed" if body["removed"] else
                "partial" if body["missing_rows"] else "available", "missing_rows": body["missing_rows"],
                "rows": [{"key": key, **{field: value for field, value in item.items() if field != "snapshot"}}
                         for key, item in window]}


def detail(store, owner, scope, chat, lifetime, selected, key):
    with store.read_pass():
        if selected is None:
            identity, _, rows, held_receipt = _evidence(store, owner, scope, chat)
            if held_receipt:
                raise OriginalUnavailable("The current archive approval is held for review.")
            body, pin = _read_edition(store, owner, identity, rows, lifetime, selected)
        else:
            identity, approvals = _approvals(store, owner, scope, chat)
            body, pin = _edition_from_approvals(store, owner, identity, approvals, lifetime, selected)
        item = body["rows"].get(key)
        if item is None:
            raise OriginalUnavailable("This Tracker key is outside the approved edition.")
        result = {**item, "key": key, "body": None}
        if item["snapshot"] is not None:
            snapshot = SourceRef.parse(item["snapshot"])
            if (not snapshot.pinned or snapshot.source != pin.source or snapshot.kind != "snapshot"):
                raise OriginalUnavailable("The Tracker record belongs to a different post.")
            if selected is None and held(store, head_path(pin), (record_path(snapshot),)):
                raise OriginalUnavailable("The current Tracker snapshot is held for device review.")
            try:
                data = _physical(store, owner, snapshot, SNAPSHOT)
            except _UNAVAILABLE:
                return {**result, "status": "unavailable"}
            expected = {**identity, "lifetime": lifetime, "key": key, "path": item["path"],
                        "original": body["originals"].get(item["path"])}
            if (snapshot.unpinned() != snapshot_address(pin.source, data)
                    or any(data.get(field) != value for field, value in expected.items())):
                raise OriginalUnavailable("The Tracker snapshot differs from its approved coordinates.")
            result["body"] = data["snapshot"]
        return result


def original(store, owner, scope, chat, lifetime, path, digest, page):
    with store.read_pass():
        identity, approvals = _approvals(store, owner, scope, chat)
        source = next(_originals(store, owner, identity, approvals, lifetime, (path, digest)), None)
        if source is None:
            raise OriginalUnavailable("This Tracker original is outside the approved scope.")
        data, pages = file_page(store, source.pin, owner, page)
        return data, pages, source.size


def coverage(store, owner, archive, path, digest, use):
    scope = ScopeRef.parse(use["scope"])
    chat = ChatRef.parse(use["tracker_chat"]) if use["tracker_chat"] is not None else None
    lifetime = use["lifetime"]
    with store.read_pass():
        identity, approvals = _approvals(store, owner, scope, chat)
        if identity["archive"] != archive:
            raise OriginalUnavailable("The Tracker file belongs to another archive.")
        if use["operation"] == "read_tracker_history_original":
            original(store, owner, scope, chat, lifetime, path, digest, 1)
            return
        body, _ = _edition_from_approvals(store, owner, identity, approvals, lifetime, use["ref"])
        entry = body["inputs"].get(path)
        if entry is None or entry["sha256"] != digest or not entry["native"]:
            raise OriginalUnavailable("The Tracker edition describes a different file.")
        key = entry["key"]
        if key is not None and detail(store, owner, scope, chat, lifetime, use["ref"], key)["body"] is None:
            raise OriginalUnavailable("The typed Tracker values are unavailable.")
        if key is None and (body["missing_rows"] or any(row["index"] and row["index"].get("omitted") for row in body["rows"].values())):
            return {"status": "partial", "reason": "tracker_index_values_partially_unavailable"}
