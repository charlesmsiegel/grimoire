"""Owner reads, search and corrections for an admitted V1 campaign chronicle."""
from __future__ import annotations

from collections.abc import Mapping

from grimoire.core.identity import ChatRef, LegacyId, SourceRef
from grimoire.history_original import OriginalUnavailable
from grimoire.scene_material import SourceFile, read_file
from grimoire.store import RecordNotFound, StoredDefinition, StoredSource, StoreError
from grimoire.store.jsonfmt import thaw
from grimoire.store.layout import manifest_parts

from .chronicle_records import (
    ADMISSION,
    ADMISSION_RECEIPT,
    EDITION,
    MIGRATION,
    PAGE,
    RECAP,
    admission_receipt,
    campaign_index,
    manifest,
    matches,
    recap_address,
    revision,
)


def held(store, path):
    from grimoire.peersync.pairing import pairing_ended
    from grimoire.sync.turns import open_conflicts

    conflicts, complete = open_conflicts(store, path, (path,), ended=lambda peer: pairing_ended(store, peer))
    return not complete or bool(conflicts)


def _manifest_path(ref):
    return "/".join(manifest_parts(ref.source))


def _document(store, pin, schema, owner):
    definition = store.check_definition(pin)
    if (not isinstance(definition, StoredDefinition) or definition.envelope.owner != owner
            or definition.envelope.extra.get("schema") != schema):
        raise OriginalUnavailable("The admitted chronicle record is unavailable.")
    data = thaw(definition.envelope.payload)
    if not isinstance(data, dict) or revision(pin.unpinned(), schema, owner, data).address != pin:
        raise OriginalUnavailable("The admitted chronicle revision differs from its contents.")
    return data


def _head(store, ref, schema, identity, owner):
    if store.read_exact(_manifest_path(ref)) is None:
        return None, None
    current = store.check_source(ref.source)
    if (not isinstance(current, StoredSource) or current.manifest.owner != owner
            or current.manifest.extra.get(MIGRATION) != identity):
        raise OriginalUnavailable("The chronicle source belongs to a different campaign or owner.")
    version = current.manifest.heads.get(f"{ref.kind}/{ref.entity_id}")
    if version is None:
        raise OriginalUnavailable("The admitted chronicle record has no current revision.")
    pin = ref.at(version)
    data = _document(store, pin, schema, owner)
    if any(data.get(field) != value for field, value in identity.items()):
        raise OriginalUnavailable("The chronicle record belongs to a different campaign.")
    return data, current.etag


def read_admission(store, owner, archive, scope, campaign):
    ref = campaign_index(archive, scope)
    identity = {"archive": archive, "campaign": campaign, "scope": str(scope)}
    data, _ = _head(store, ref, ADMISSION, identity, owner)
    if data is not None:
        receipt, _ = _head(store, admission_receipt(ref), ADMISSION_RECEIPT, identity, owner)
        if not receipt or receipt["admission"] != str(revision(ref, ADMISSION, owner, data).address):
            raise OriginalUnavailable("The reviewed admission receipt cannot verify this chronicle.")
    return data


def _scope(store, owner, scope):
    from ._map import MARKER

    record = store.read(scope).record
    origin = record.payload.get(MARKER)
    if record.owner != owner or not isinstance(origin, Mapping):
        return None
    key = LegacyId.parse(origin["legacy_id"])
    parts = key.path.split("/")
    if (key.archive_id != origin["archive_id"] or len(parts) != 3 or parts[0] != "campaigns"
            or parts[2] != "campaign.md"):
        raise OriginalUnavailable("The campaign lacks an exact V1 chronicle origin.")
    return key.archive_id, parts[1]


def _recap(store, scope, owner, archive, campaign, sid, value):
    ref = recap_address(archive, scope, sid)
    if value != str(ref):
        raise OriginalUnavailable("The chronicle recap refers to a different record.")
    identity = {"archive": archive, "scope": str(scope), "campaign": campaign, "sid": sid}
    data, expected = _head(store, ref, RECAP, identity, owner)
    if data is None:
        return None
    row = {"id": sid, "original": data["original"], "current": data["current"],
           "chat": _chat(store, owner, scope, data), "expected": expected, "conflicted": held(store, _manifest_path(ref))}
    return ref, identity, data, row


def _chat(store, owner, scope, data):
    from grimoire.play.historical_pages import history_record

    if data.get("chat") is None:
        return None
    try:
        chat = ChatRef.parse(data["chat"])
        stored = store.read(chat).record
        found = history_record(stored, chat)
    except (RecordNotFound, StoreError, OSError, ValueError):
        return None
    path = f"campaigns/{data['campaign']}/scenes/{data['sid']}.md"
    if (found is None or chat.scope != scope or stored.owner != owner
            or (found.source.archive_id, found.source.path, found.source.sha256, found.source.scene_id)
            != (data["archive"], path, data.get("scene_sha256"), data.get("scene_id"))):
        return None
    return str(chat)


def related_scene_date(store, owner, chat, history):
    """The current recap date for an independently qualified original scene."""
    scope = chat.scope
    ref = campaign_index(history.archive_id, scope)
    if held(store, _manifest_path(ref)):
        return None
    admitted = read_admission(store, owner, history.archive_id, scope, history.campaign)
    sid = history.path.rsplit("/", 1)[-1].removesuffix(".md")
    target = admitted["recaps"].get(sid) if admitted else None
    if target is None:
        return None
    recap = _recap(store, scope, owner, history.archive_id, history.campaign, sid, target)
    if recap is None:
        return None
    _, _, data, current = recap
    if current["chat"] != str(chat) or current["conflicted"] or (
        data.get("scene_sha256"), data.get("scene_id")
    ) != (history.sha256, history.scene_id):
        return None
    return current["current"].get("date") or None


def _timeline(store, archive, scope, owner, raw_pin):
    if raw_pin is None:
        return [], None
    pin = SourceRef.parse(raw_pin)
    if pin.source != campaign_index(archive, scope).source or pin.kind != "timeline":
        raise OriginalUnavailable("The timeline edition belongs to a different campaign.")
    edition = _document(store, pin, EDITION, owner)
    lines = []
    last = 0
    for index, item in enumerate(edition["pages"], 1):
        page = SourceRef.parse(item["ref"])
        if page.source != pin.source or page.kind != "timeline-page":
            raise OriginalUnavailable("The timeline page belongs to a different edition.")
        body = _document(store, page, PAGE, owner)
        rows = body["lines"]
        coordinates = [row["line"] for row in rows]
        if (body["page"] != index or body["source"] != edition["source"] or len(rows) != item["count"] or not rows
                or coordinates[0] != item["first"] or coordinates[-1] != item["last"]
                or coordinates[0] <= last or coordinates != sorted(set(coordinates))):
            raise OriginalUnavailable("The timeline edition has missing or out-of-order rows.")
        last = coordinates[-1]
        lines.extend(rows)
    if len(lines) != edition["count"]:
        raise OriginalUnavailable("The timeline edition has missing rows.")
    return lines, edition["source"]


def view(store, owner, scope, *, query="", offset=0, limit=20, focus=None):
    with store.read_pass():
        origin = _scope(store, owner, scope)
        if origin is None:
            return None
        archive, campaign = origin
        admission_unavailable = False
        try:
            admission = read_admission(store, owner, archive, scope, campaign)
        except (ValueError, KeyError, TypeError, StoreError, OSError):
            admission = None
            admission_unavailable = True
        try:
            editions = _original_versions(store, archive, scope, campaign)
        except (ValueError, StoreError, OSError):
            editions = []
        if admission is None:
            if not editions and not admission_unavailable:
                return None
            admission = {"recaps": {}, "chronicle_source": None, "timeline": None, "timeline_source": None}
        recaps = []
        unavailable = ["current chronicle admission"] if admission_unavailable else []
        for sid, value in sorted(admission["recaps"].items()):
            try:
                recap = _recap(store, scope, owner, archive, campaign, sid, value)
            except (ValueError, KeyError, TypeError, StoreError, OSError):
                recap = None
            if recap is None:
                unavailable.append(sid)
            else:
                recaps.append(recap[-1])
        try:
            lines, timeline = _timeline(store, archive, scope, owner, admission["timeline"])
        except (ValueError, KeyError, TypeError, StoreError, OSError):
            lines, timeline = [], None
            unavailable.append("timeline.md")
        active_files = [item for item in (admission["chronicle_source"], admission["timeline_source"]) if item is not None]
        editions.extend(item for item in active_files if item not in editions)
        hits = matches(query, recaps, lines, timeline)
        end = max(0, len(recaps) - offset)
        return {"archive": archive, "recaps": recaps[max(0, end - limit):end], "recap_total": len(recaps),
                "focused_recap": next((row for row in recaps if row["id"] == focus), None),
                "chronicle_source": admission["chronicle_source"],
                "timeline_source": timeline or admission["timeline_source"],
                "editions": editions,
                "timeline_count": len(lines), "unavailable": unavailable, "admission_conflict": held(store, _manifest_path(campaign_index(archive, scope))),
                "matches": {"rows": hits[offset:offset + limit], "total": len(hits), "truncated": len(hits) > offset + limit}}


def correct(store, handle, owner, scope, sid, expected, fields):
    with store.lock:
        origin = _scope(store, owner, scope)
        if origin is None:
            raise OriginalUnavailable("The campaign has no approved chronicle.")
        archive, campaign = origin
        admission = read_admission(store, owner, archive, scope, campaign)
        if admission is None or sid not in admission["recaps"]:
            raise OriginalUnavailable("There is no admitted recap for that scene.")
        current = _recap(store, scope, owner, archive, campaign, sid, admission["recaps"][sid])
        if current is None:
            raise OriginalUnavailable("The previously admitted recap is unavailable.")
        ref, identity, data, row = current
        if (row["conflicted"] or held(store, _manifest_path(campaign_index(archive, scope)))
                or row["expected"] != expected):
            raise OriginalUnavailable("The chronicle changed. Reopen it before saving.")
        updated = {**data["current"], **{key: value.strip() for key, value in fields.items()}}
        if updated == data["current"]:
            return row
        changed = revision(ref, RECAP, owner, {**data, "current": updated})
        tx = store.transaction()
        if store.check_definition(changed.address) == "missing_revision":
            tx.put(changed, None)
        tx.put(manifest(changed, identity), expected)
        tx.commit(handle)
        return _recap(store, scope, owner, archive, campaign, sid, str(ref))[-1]


def original(store, owner, scope, family, edition=None, path=None):
    with store.read_pass():
        origin = _scope(store, owner, scope)
        if origin is None:
            raise OriginalUnavailable("The campaign has no approved chronicle.")
        archive, campaign = origin
        versions = [row for row in _original_versions(store, archive, scope, campaign) if row["family"] == family]
        if edition is None:
            try:
                active = read_admission(store, owner, archive, scope, campaign)
            except (ValueError, KeyError, TypeError, StoreError, OSError):
                active = None
            field = "chronicle_source" if family == "chronicle_source" else "timeline_source"
            if active and active[field]:
                edition = active[field]["sha256"]
        if edition is not None:
            versions = [row for row in versions if row["sha256"] == edition]
        if path is not None:
            versions = [row for row in versions if row["path"] == path]
        if not versions:
            raise OriginalUnavailable("The reviewed original is unavailable.")
        row = versions[-1]
        source = SourceFile(archive, str(scope), **row)
        return source, read_file(store, source.pin, owner)


def _original_versions(store, archive, scope, campaign):
    from ._plan import read_receipts

    paths = {"chronicle_source": f"campaigns/{campaign}/chronicle.json",
             "search_timeline_source": f"campaigns/{campaign}/timeline.md"}
    found = {}
    for row in read_receipts(store, archive).mapping.get("instruction_sources", ()):
        family = row["family"]
        if family in paths and row["path"].casefold() == paths[family].casefold() and row["scope"] == str(scope):
            found[family, row["path"], row["sha256"]] = {key: row[key] for key in ("path", "sha256", "size", "family")}
    return list(found.values())
