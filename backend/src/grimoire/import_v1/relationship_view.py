"""Read qualified relationship records and their separately verified source bytes."""
from __future__ import annotations

from collections.abc import Mapping
from hashlib import sha256

from grimoire.core.authority import DIRECTOR, AuthorityError, controller_of
from grimoire.core.identity import ChatRef, InstanceRef, LegacyId, SourceRef
from grimoire.ledgers.sovereignty import SovereigntyLedger
from grimoire.scene_material import SourceFile, read_file
from grimoire.store import StoredDefinition, StoredSource, StoreError
from grimoire.store.jsonfmt import render, thaw
from grimoire.store.layout import manifest_parts

from .relationship_records import (
    ADMISSION, AXES, COORDINATE, FILES, HISTORY, PAGE, PROOF, ROW, STANDING,
    family_ref, manifest, meter, proof_ref, revision, standing_ref, text,
)


class RelationshipUnavailable(ValueError):
    pass


_FAILURES = (KeyError, OSError, StoreError, TypeError, ValueError)


def held(store, source):
    from grimoire.peersync.pairing import pairing_ended
    from grimoire.sync.turns import open_conflicts

    path = "/".join(manifest_parts(source))
    conflicts, complete = open_conflicts(store, path, (path,), ended=lambda peer: pairing_ended(store, peer))
    return not complete or bool(conflicts)


def identity(archive, scope, campaign, family):
    return {"archive": archive, "scope": str(scope), "campaign": campaign, "family": family}


def _document(store, pin, schema, owner):
    found = store.check_definition(pin)
    if (not isinstance(found, StoredDefinition) or found.envelope.owner != owner
            or found.envelope.extra.get("schema") != schema):
        raise RelationshipUnavailable("The relationship record is unavailable.")
    result = thaw(found.envelope.payload)
    if not isinstance(result, dict) or revision(pin.unpinned(), schema, owner, result).address != pin:
        raise RelationshipUnavailable("The relationship record differs from its pinned content.")
    return result


def head(store, ref, schema, owner, coordinate):
    source = store.check_source(ref.source)
    if source == "missing_source":
        return None, None
    if (not isinstance(source, StoredSource) or source.manifest.owner != owner
            or source.manifest.extra.get(COORDINATE) != coordinate):
        raise RelationshipUnavailable("The record belongs to a different relationship scope.")
    selected = source.manifest.heads.get(f"{ref.kind}/{ref.entity_id}")
    if selected is None:
        raise RelationshipUnavailable("The relationship source has no active revision.")
    return _document(store, ref.at(selected), schema, owner), source


def admission(store, owner, archive, scope, campaign, family):
    ref = family_ref(archive, scope, family)
    coordinate = identity(archive, scope, campaign, family)
    current, source = head(store, ref, ADMISSION, owner, coordinate)
    if current is None:
        return None
    proof, _ = head(store, proof_ref(ref), PROOF, owner, coordinate)
    expected = str(revision(ref, ADMISSION, owner, current).address)
    if (proof != {**coordinate, "admission": expected, "source": current["source"]}
            or any(current.get(field) != value for field, value in coordinate.items())):
        raise RelationshipUnavailable("The approval receipt does not verify these relationship records.")
    return current, source


def _scope(store, owner, scope):
    record = store.read(scope).record
    marker = record.payload.get("v1_import")
    if record.owner != owner or not isinstance(marker, Mapping):
        return None
    legacy = LegacyId.parse(marker["legacy_id"])
    parts = legacy.path.split("/")
    if legacy.archive_id != marker["archive_id"] or len(parts) != 3 or (parts[0], parts[2]) != ("campaigns", "campaign.md"):
        raise RelationshipUnavailable("The campaign's reviewed origin is unavailable.")
    return legacy.archive_id, parts[1]


def _edition_rows(receipts, scope):
    entries = {}
    for row in receipts.mapping.get("instruction_sources", ()):
        if row["scope"] == str(scope) and row["family"] in FILES.values():
            locator = row["path"], row["sha256"]
            entries[locator] = {key: row[key] for key in ("path", "sha256", "size", "family")}
    return sorted(entries.values(), key=lambda row: (row["path"], row["sha256"]))


def original(store, owner, scope, path, digest):
    from ._plan import read_receipts

    with store.read_pass():
        origin = _scope(store, owner, scope)
        if origin:
            archive, _ = origin
            for entry in _edition_rows(read_receipts(store, archive), scope):
                if (entry["path"], entry["sha256"]) == (path, digest):
                    source = SourceFile(archive, str(scope), **entry)
                    return read_file(store, source.pin, owner)
    raise RelationshipUnavailable("The reviewed relationship source is unavailable.")


def _actor(store, owner, scope, archive, campaign, evidence):
    try:
        ref = InstanceRef.parse(evidence["ref"])
        item = store.read(ref).envelope
        proof = item.payload["v1"]
        expected = str(LegacyId(archive, f"campaigns/{campaign}/appearances.json"))
        if (ref.campaign_id != scope.campaign_id or item.owner != owner or proof["legacy_id"] != expected
                or proof["ref"] != evidence["token"].replace(":", "/", 1)
                or proof["base_sha256"] != evidence["base_sha256"]):
            return None, None
        return str(ref), item.name
    except _FAILURES:
        return None, None


def _standing_body(store, owner, archive, scope, campaign, key, locator):
    ref = standing_ref(archive, scope, key)
    keys = {**identity(archive, scope, campaign, STANDING), "key": key}
    if locator != str(ref):
        raise RelationshipUnavailable("The standing address does not identify this pair.")
    body, source = head(store, ref, ROW, owner, keys)
    if body is None or any(body.get(field) != value for field, value in keys.items()):
        raise RelationshipUnavailable("The standing no longer identifies this pair.")
    return ref, keys, body, source


def _endpoints(store, owner, archive, scope, campaign, body):
    a, b = (body["standing"][name] for name in ("a", "b"))
    return tuple(_actor(store, owner, scope, archive, campaign, body["actors"].get(token, {})) for token in (a, b))


def _director_controls(scope, controls, kind, a, b):
    if not (a and b) or controls is None:
        return False
    required = (a,) if kind == "feeling" else (a, b)
    return all(controller_of(scope.campaign_id, InstanceRef.parse(ref).instance_id, controls) == DIRECTOR
               for ref in required)


def _controls(authority, scope):
    try:
        return SovereigntyLedger(authority).load(scope.campaign_id).controls
    except (AuthorityError, *_FAILURES):
        return None


def save(store, authority, handle, owner, scope, key, expected, a, b, fields):
    """Edit only the reviewed standing after rechecking scope, endpoints, conflict and control."""
    from grimoire.textapi import ApiRefused

    if not (authority.issued(handle) and getattr(handle, "trusted", False) is True
            and handle.principal == owner and owner in authority.owners):
        raise ApiRefused("director_only", "Only the campaign Director may edit imported standing.")
    with store.read_pass():
        origin = _scope(store, owner, scope)
        if origin is None:
            raise RelationshipUnavailable("Choose a reviewed campaign.")
        archive, campaign = origin
        current = admission(store, owner, archive, scope, campaign, STANDING)
        if current is None:
            raise RelationshipUnavailable("The standing has no current approval.")
        published, family = current
        if published.get("upstream_removed") or key not in published["rows"] or key in published["removed"]:
            raise RelationshipUnavailable("The standing is no longer active in the reviewed source.")
        ref, coordinate, body, source = _standing_body(
            store, owner, archive, scope, campaign, key, published["rows"][key])
        if held(store, family.manifest.source) or held(store, ref.source):
            raise ApiRefused("relationship_conflict", "Review the competing relationship revisions before editing.")
        (a_ref, _), (b_ref, _) = _endpoints(store, owner, archive, scope, campaign, body)
        if expected != source.etag or (a, b) != (a_ref, b_ref):
            raise ApiRefused("changed", "The standing or its actors changed. Reload and review it again.")
        row = body["standing"]
        if not _director_controls(scope, _controls(authority, scope), row["kind"], a_ref, b_ref):
            raise ApiRefused("relationship_control", "The required actors are no longer under Director control.")
        allowed = {*AXES, "note"} if row["kind"] == "feeling" else {"type"}
        if not fields or not fields.keys() <= allowed or any(
                (type(value) is not int or not 0 <= value <= 5) if field in AXES
                else (not isinstance(value, str) or len(value) > 4096)
                for field, value in fields.items()):
            raise ApiRefused("invalid_field", "Save eligible feeling meters, a feeling note, or a bond type.")
        updated = dict(row["values"], **fields)
        if updated == row["values"] and all(type(updated[field]) is type(row["values"][field]) for field in fields):
            return
        row["values"] = updated
        new = revision(ref, ROW, owner, body)
        tx = store.transaction()
        if store.check_definition(new.address) == "missing_revision":
            tx.put(new, None)
        else:
            _document(store, new.address, ROW, owner)
        tx.put(manifest(new, coordinate), expected)
        tx.commit(handle)


def _standing_rows(store, owner, archive, scope, campaign, current, controls, admission_held):
    rows, unavailable = [], []
    for key, locator in sorted(current["rows"].items(), key=lambda item: ("|" in item[0], item[0])):
        try:
            ref, _, body, source = _standing_body(store, owner, archive, scope, campaign, key, locator)
            row, values = body["standing"], body["standing"]["values"]
            (a, a_name), (b, b_name) = _endpoints(store, owner, archive, scope, campaign, body)
            conflicted = admission_held or held(store, ref.source)
            removed = current.get("upstream_removed", False) or key in current["removed"]
            rows.append({field: row[field] for field in ("id", "kind", "a", "b")} | {
                "key": key,
                **{axis: meter(values.get(axis)) for axis in AXES},
                "a_ref": a, "b_ref": b, "a_name": a_name or row["a"].partition(":")[2],
                "b_name": b_name or row["b"].partition(":")[2], "note": text(values.get("note")),
                "type": text(values.get("type")), "since_scene": text(values.get("since_scene")), "since_chat": None,
                "expected": source.etag, "conflicted": conflicted, "removed_upstream": removed,
                "editable": not (conflicted or removed) and _director_controls(scope, controls, row["kind"], a, b),
            })
        except _FAILURES:
            unavailable.append(key)
    return rows, unavailable


def _calendar(store, archive, scope):
    from .portrayal_sidecars import FieldEvidence

    try:
        qualified = FieldEvidence(store).campaign(archive, scope.campaign_id)
        return qualified[1].get("scene_calendar", {}) if qualified else {}
    except _FAILURES:
        return {}


def _current_date(store, owner, chat, history, calendar):
    from .chronicle_view import related_scene_date
    from .portrayal_macros import scene_datetime

    try:
        chronicle_date = related_scene_date(store, owner, chat, history.source)
    except _FAILURES:
        chronicle_date = None
    if chronicle_date:
        return chronicle_date
    pin = str(history.source.original_ref(chat))
    native = calendar.get("times", {}).get(pin)
    return scene_datetime(calendar.get("provider"), native).get("date")


def _scene_link(store, owner, scope, archive, campaign, row, calendar, identities, scene_dates):
    from grimoire.play.historical_pages import history_record

    try:
        link = row.get("link")
        if row["scene_gone"] or row["repeated_id"] or not link:
            return None
        chat = ChatRef.parse(link["chat"])
        found = store.read(chat).record
        history = history_record(found, chat)
        path = f"campaigns/{campaign}/scenes/{row['scene']}.md"
        proof = identities.get(str(chat), {})
        if (found.owner == owner and chat.scope == scope and history is not None and history.status != "scene_identity_duplicate"
                and proof.get("unique") is True
                and (proof.get("legacy_id"), proof.get("identity"), proof.get("sha256"))
                == (str(LegacyId(archive, path)), link["scene_id"], link["sha256"])
                and (history.source.archive_id, history.source.path, history.source.sha256, history.source.scene_id)
                == (archive, path, link["sha256"], link["scene_id"])):
            if chat not in scene_dates:
                scene_dates[chat] = _current_date(store, owner, chat, history, calendar)
            return str(chat), history.label, scene_dates[chat]
    except _FAILURES:
        pass
    return None


def _history_rows(store, owner, archive, scope, campaign, current, pair, identities):
    rows, unavailable = [], []
    actors = {}
    before = 0
    family = family_ref(archive, scope, HISTORY).source
    if (sum(page["count"] for page in current["pages"]) != current["entry_count"]
            or current["entry_count"] > current["physical_count"]):
        unavailable.append("edition count")
    for page in current["pages"]:
        try:
            first, last, count = (page[field] for field in ("first", "last", "count"))
            if (not all(type(value) is int for value in (first, last, count))
                    or not before < first <= last <= current["physical_count"] or not 0 < count <= last - first + 1):
                raise RelationshipUnavailable("Relationship history page order could not be verified.")
            before = last
            pin = SourceRef.parse(page["ref"])
            if pin.source != family or pin.kind != "history-page":
                raise RelationshipUnavailable("The relationship history page has a different owner.")
            body = _document(store, pin, PAGE, owner)
            values = body["rows"]
            positions = [row["position"] for row in values]
            if (body["source"] != current["source"] or len(positions) != count
                    or positions != sorted(set(positions)) or (positions[0], positions[-1]) != (first, last)
                    or sha256(render(body)).hexdigest() != page["sha256"]):
                raise RelationshipUnavailable("The relationship history page differs from its edition.")
        except _FAILURES:
            unavailable.append(page.get("first"))
            continue
        for row in values:
            for token in (row["a"], row["b"]):
                actors.setdefault(token, row["actors"].get(token, {}))
            if pair is None or frozenset((row["a"], row["b"])) == pair:
                rows.append(row)
    names = {token: _actor(store, owner, scope, archive, campaign, evidence) for token, evidence in actors.items()}
    calendar = _calendar(store, archive, scope)
    scene_dates = {}
    shown = []
    for row in reversed(rows[-200:]):
        public = {key: value for key, value in row.items() if key not in ("link", "actors")}
        a, a_name = names[row["a"]]
        b, b_name = names[row["b"]]
        chat, title, date = _scene_link(
            store, owner, scope, archive, campaign, row, calendar, identities, scene_dates) or (None, None, None)
        shown.append({**public, "a_ref": a, "b_ref": b,
                      "a_name": a_name or row["a"].partition(":")[2], "b_name": b_name or row["b"].partition(":")[2],
                      "chat": chat, "scene_title": title, "scene_date": date})
    choices = [{"value": token, "name": name or token.partition(":")[2]} for token, (_, name) in sorted(names.items())]
    return shown, unavailable, choices


def view(store, owner, scope, pair=None, *, authority=None):
    from ._plan import read_receipts

    with store.read_pass():
        origin = _scope(store, owner, scope)
        if not origin:
            return {"available": False}
        archive, campaign = origin
        identities = {}
        try:
            receipts = read_receipts(store, archive)
            editions = _edition_rows(receipts, scope)
            if not held(store, f"import:{archive}"):
                identities = receipts.report.get("scene_identities", {})
        except _FAILURES:
            editions = []
        result = {"editions": editions, "available": bool(editions)}
        for family, key in ((STANDING, "standing"), (HISTORY, "history")):
            try:
                found = admission(store, owner, archive, scope, campaign, family)
                if found is None:
                    if any(edition["family"] == family for edition in editions):
                        raise RelationshipUnavailable("The typed source has no current approval.")
                    continue
                state, source = found
                conflicted = held(store, source.manifest.source)
                if family == STANDING:
                    controls = _controls(authority, scope) if authority is not None else None
                    rows, unavailable = _standing_rows(store, owner, archive, scope, campaign, state, controls, conflicted)
                    extra = {}
                else:
                    rows, unavailable, choices = _history_rows(store, owner, archive, scope, campaign, state, pair, identities)
                    extra = {"choices": choices}
                result[key] = {"rows": rows, "unavailable": unavailable, "source": state["source"],
                               "conflicted": conflicted, "unresolved": state["unresolved"],
                               "upstream_removed": state.get("upstream_removed", False), **extra}
                result["available"] = True
            except _FAILURES:
                result[key] = {"rows": [], "unavailable": ["current admission"], "unresolved": {}}
                result["available"] = True
        return result
