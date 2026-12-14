"""Separate approved schedule views and original byte custody for Director Time."""

from __future__ import annotations

from collections.abc import Mapping

from grimoire.core.identity import LegacyId, ScopeRef, SourceRef
from grimoire.history_original import OriginalUnavailable, _load
from grimoire.peersync.pairing import pairing_ended
from grimoire.scene_material import FILE_SCHEMA, SourceFile, file_descriptors, file_page, read_file
from grimoire.store import StoreError
from grimoire.store.layout import address_parts
from grimoire.sync.turns import open_conflicts

from ._instruction_sources import EVENT_CALENDAR, EVENT_FILE
from ._receipts import archived_receipts, reviewed_head
from .chronicle_records import custody
from .chronicle_view import _scope
from .scheduled_event_records import (
    _part_key, conflicted, coordinates, edition_catalog, open_edition, open_member, open_selection, read, selection_paths,
)


FAILURES = (KeyError, OSError, StoreError, TypeError, ValueError)


def scope_coordinates(store, scope, owner):
    origin = _scope(store, owner, scope)
    return coordinates(origin[0], scope, origin[1]) if origin is not None else None


def _member_paths(edition, member):
    return tuple("/".join(address_parts(SourceRef.parse(pin))) for pin in (edition["edition"], edition["approval"], member))


def _event_row(store, coords, owner, identity, entry):
    source = entry["source"]
    try:
        paths = _member_paths(source["edition"], source["member"])
        require_clear(store, ScopeRef.parse(coords["scope"]), paths, anchor=paths[0])
        edition = open_edition(store, coords, owner, source["edition"])
        member = open_member(store, coords, owner, edition, source["key"], source["member"])
    except FAILURES:
        return {"id": identity, "status": "source_unavailable", "reason": "scheduled_event_member_unavailable"}
    original = member["original"]
    return {"id": identity, "original": original, "current": {**original, **entry["correction"]},
            "lifetime": entry["lifetime"], "status": entry["status"], "fired": entry["fired"], "candidate": entry["candidate"],
            "source": source["edition"]["edition"], "reset_pending": entry.get("reset_pending", False)}


def _live(store, coords, owner, state, *, active_only=False):
    active = []
    for identity, entry in state["events"].items():
        if active_only and entry["status"] != "active":
            continue
        if entry["status"] == "retired" and entry["candidate"] is None:
            continue
        active.append(_event_row(store, coords, owner, identity, entry))
    if not active_only and state.get("problem_members"):
        current = state["current"]
        existing = {row["id"]: row for row in active}
        try:
            edition = open_edition(store, coords, owner, current)
            members = edition["members"]
        except FAILURES:
            members = {}
        for key, identity in state["problem_members"].items():
            try:
                pin = members[key]
                item = _read_member(store, coords, owner, current, edition, key, pin)
                original = item["original"]
            except FAILURES:
                if identity in existing:
                    existing[identity]["reason"] = "scheduled_event_member_unavailable"
                else:
                    active.append({"id": identity, "status": "source_unavailable", "reason": "scheduled_event_member_unavailable"})
                continue
            if original["id"] in existing:
                existing[original["id"]]["reason"] = item["problem"]
            else:
                active.append({"id": original["id"], "original": original, "current": original,
                               "status": "source_unverified", "reason": item["problem"]})
    return active


def _read_member(store, coords, owner, selected, edition, key, pin):
    paths = _member_paths(selected, pin)
    require_clear(store, ScopeRef.parse(coords["scope"]), paths, anchor=paths[0])
    return open_member(store, coords, owner, edition, key, pin)


def _archived_source(store, scope, owner, coords, locator):
    requested = locator["path"], locator["sha256"]
    source = next(_verified_originals(store, scope, owner, coords["archive"], requested), None)
    if source is None or custody(source) != locator:
        raise OriginalUnavailable("The edition's original file is unavailable.")
    return read_file(store, source.pin, owner)


def _archived_calendar(store, scope, owner, coords, edition):
    from grimoire.calendars import CalendarDefinition
    from grimoire.calendarstore.scheduled import approved_calendar

    if edition.get("calendar_problem"):
        return None
    if edition.get("calendar_default") is True and edition.get("calendar") is None:
        return CalendarDefinition()
    if edition.get("calendar") is not None:
        return approved_calendar(_archived_source(store, scope, owner, coords, edition["calendar"]))
    return None


def _archived_keys(store, scope, owner, coords, edition):
    locator = edition["source"]
    try:
        entries = read(_archived_source(store, scope, owner, coords, locator))
    except FAILURES:
        return {}
    return {_part_key(locator, identity): item["original"]["id"] for identity, item in entries.items()}


def view(store, scope, owner, *, edition=None, clock=None):
    from grimoire.calendars import CalendarError
    from grimoire.calendarstore.scheduled import fixed_day

    with store.read_pass():
        coords = scope_coordinates(store, scope, owner)
        if coords is None:
            return {"available": False, "rows": [], "editions": []}
        held = conflicted(store, coords)
        current_unavailable = False
        definition = None
        calendar, landing_calendar, crossings = None, None, {}
        if clock is not None and clock.schedule_armed:
            calendar, landing_calendar, crossings = clock.state, clock.event_calendar, clock.event_crossings
        try:
            state, header = open_selection(store, coords, owner)
            if state is not None:
                paths = selection_paths(coords, header)
                require_clear(store, scope, paths, anchor=paths[0])
        except FAILURES:
            state, current_unavailable = None, True
        editions = state["editions"] if state is not None else edition_catalog(store, coords, owner)
        if edition is None:
            rows = _live(store, coords, owner, state) if state is not None and not held else []
            definition = landing_calendar
            if state is not None and definition is None:
                try:
                    definition = reviewed_calendar(store, scope, owner, coords, state)
                except FAILURES:
                    pass
        else:
            selected = next((row for row in editions if row["edition"] == edition), None)
            if selected is None:
                raise OriginalUnavailable("Choose an approved scheduled-event edition.")
            edition_paths = tuple("/".join(address_parts(SourceRef.parse(selected[name]))) for name in ("edition", "approval"))
            require_clear(store, scope, edition_paths, anchor=edition_paths[0])
            archived = open_edition(store, coords, owner, selected)
            try:
                definition = _archived_calendar(store, scope, owner, coords, archived)
            except FAILURES:
                pass
            keys = archived.get("source_keys")
            rows = []
            for key, pin in archived["members"].items():
                try:
                    item = _read_member(store, coords, owner, selected, archived, key, pin)
                except FAILURES:
                    if keys is None:
                        keys = _archived_keys(store, scope, owner, coords, archived)
                    rows.append({"id": keys.get(key, ""), "status": "source_unavailable",
                                 "reason": "scheduled_event_member_unavailable"})
                    continue
                original = item["original"]
                rows.append({"id": original["id"], "original": original, "current": original, "status": "archived",
                             "reason": item["problem"], "fired": original["fired"]})
        earlier = []
        if state is not None and not held:
            closed = list(state.get("earlier_lifetimes", {}).values())
            closed.extend({"event": identity, **entry} for identity, entry in state["events"].items()
                          if entry["status"] == "retired" and entry["candidate"] is None)
            for entry in closed:
                row = _event_row(store, coords, owner, entry["event"], entry)
                earlier.append({**entry, **row, "source": entry["source"]})
        if landing_calendar is not None:
            for row in (*rows, *earlier):
                crossing = crossings.get(row.get("lifetime"))
                if crossing and row.get("current") is not None:
                    hour, minute = divmod(crossing["minute"], 60)
                    day = landing_calendar.format(crossing["day"])
                    row["crossing"] = {**crossing, "moment": f"{day}T{hour:02}:{minute:02}"}
        for row in rows:
            moment = None
            if definition is not None and row.get("current"):
                try:
                    moment = fixed_day(definition, row["current"]["date"])
                    row["fixed_day"] = moment
                except (CalendarError, ValueError, OverflowError):
                    pass
            if row["status"] != "active":
                continue
            if row["fired"] is not None or row.get("crossing"):
                row["status"] = "reached"
            elif moment is None:
                row["status"] = "date_unverified"
            elif calendar is None:
                row["status"] = "clock_unavailable"
            elif moment < calendar.now.fixed_day:
                row["status"] = "overdue"
            elif moment == calendar.now.fixed_day:
                row["status"] = "today"
            else:
                row["status"] = "upcoming"
        rows.sort(key=lambda row: (row.get("fixed_day") is None, row.get("fixed_day") or 0, row["id"]))
        return {"available": state is not None and not held or edition is not None, "conflicted": held,
                "current_unavailable": current_unavailable, "rows": rows, "editions": editions, "selected": edition,
                "earlier_lifetimes": earlier}


def _verified_originals(store, scope, owner, archive, requested=None):
    coords = scope_coordinates(store, scope, owner)
    if coords is None or archive is not None and coords["archive"] != archive:
        return
    parent = f"campaigns/{coords['campaign']}"
    legacy = str(LegacyId(coords["archive"], f"{parent}/campaign.md"))
    names = {EVENT_FILE: "events.json", EVENT_CALENDAR: "calendar.json"}
    found = set()
    for receipt, _ in archived_receipts(store, coords["archive"], owner):
        mapping = receipt["mapping"]
        campaigns, files = mapping.get("campaigns"), mapping.get("instruction_sources", ())
        if (not isinstance(campaigns, (list, tuple)) or not isinstance(files, (list, tuple))
                or not any((row.get("legacy_id"), row.get("campaign_id")) == (legacy, scope.campaign_id)
                           for row in campaigns if isinstance(row, Mapping))):
            continue
        for row in files:
            if not isinstance(row, Mapping):
                continue
            path, digest, family = row.get("path"), row.get("sha256"), row.get("family")
            if not all(isinstance(value, str) for value in (path, digest, family)) or row.get("scope") != coords["scope"]:
                continue
            directory, _, basename = path.rpartition("/")
            key = path, digest
            if (directory != parent or names.get(family) != basename.casefold() or key in found
                    or requested is not None and key != requested):
                continue
            try:
                source = SourceFile(coords["archive"], coords["scope"], path, family, digest, row["size"])
                if str(source.pin) != row.get("ref"):
                    continue
                index = _load(store, source.pin, owner, FILE_SCHEMA)
                paths = _file_paths(source, index)
                if (index.etag != receipt["written"].get(paths[0])
                        or SourceFile(**index.envelope.payload["source"]) != source):
                    continue
                require_clear(store, scope, paths, anchor=paths[0])
                read_file(store, source.pin, owner)
            except FAILURES:
                continue
            found.add(key)
            yield source


def original_versions(store, scope, owner, *, archive=None):
    with store.read_pass():
        return tuple({"path": source.path, "sha256": source.sha256, "size": source.size, "family": source.family}
                     for source in _verified_originals(store, scope, owner, archive))


def authorized_source(coords, locator, receipt):
    source = SourceFile(coords["archive"], coords["scope"], **locator)
    rows = receipt["mapping"].get("instruction_sources", ())
    if not any(row["scope"] == source.scope and row["ref"] == str(source.pin)
               and all(row[key] == value for key, value in locator.items()) for row in rows):
        raise OriginalUnavailable("The scheduled-event file is missing its import approval.")
    return source


def _file_paths(source, index):
    paths = ["/".join(address_parts(source.pin))]
    paths.extend("/".join(address_parts(SourceRef.parse(row["ref"])))
                 for row in file_descriptors(source.pin, index.envelope))
    return paths


def exact_source(store, coords, owner, locator, receipt):
    source = authorized_source(coords, locator, receipt)
    index = _load(store, source.pin, owner, FILE_SCHEMA)
    return source, read_file(store, source.pin, owner), _file_paths(source, index)


def reviewed_calendar(store, scope, owner, coords, selected):
    from grimoire.calendarstore import scheduled

    receipt, _ = reviewed_head(store, coords["archive"], owner)
    paths = set()
    definition = scheduled._definition(store, coords, owner, selected, receipt, paths)
    if paths:
        require_clear(store, scope, paths, anchor=min(paths))
    return definition


def require_clear(store, scope, paths, *, anchor=None):
    anchor = anchor or "/".join(address_parts(scope))
    conflicts, complete = open_conflicts(store, anchor, (), additional_paths=paths, require_kept=True,
                                         ended=lambda peer: pairing_ended(store, peer))
    if conflicts or not complete:
        raise OriginalUnavailable("Scheduled-event dependencies have held or unreadable versions.")


def original(store, scope, owner, path, digest, page, *, archive=None):
    with store.read_pass():
        source = next(_verified_originals(store, scope, owner, archive, (path, digest)), None)
        if source is None:
            raise OriginalUnavailable("The approved original schedule is unavailable.")
        chunk, pages = file_page(store, source.pin, owner, page)
        return chunk, pages, source


def coverage(store, owner, scope, archive, path, digest, use):
    from grimoire.calendarstore import scheduled
    from .scheduled_event_context import _holidays

    operation = use["operation"]
    if operation == "read_scheduled_event_original":
        original(store, scope, owner, path, digest, 1, archive=archive)
        return {"status": "verified"}
    coords = scope_coordinates(store, scope, owner)
    if coords is None or coords["archive"] != archive:
        raise OriginalUnavailable("The imported schedule belongs to another archive.")
    edition = next((row for row in edition_catalog(store, coords, owner)
                    if (row["edition"], row["source"]["sha256"]) == (use["edition"], digest)), None)
    if edition is None:
        raise OriginalUnavailable("The scheduled-event edition differs from this coverage entry.")
    if operation == "read_scheduled_events":
        inspected = view(store, scope, owner, edition=edition["edition"])
        if any(row.get("reason") for row in inspected["rows"]):
            return {"status": "partial", "reason": "scheduled_event_members_need_review"}
        return {"status": "verified"}
    if conflicted(store, coords):
        raise OriginalUnavailable("The imported schedule has held versions.")
    selected, _ = open_selection(store, coords, owner)
    if edition != selected["current"]:
        return {"status": "pending", "reason": "scheduled_event_edition_is_historical"}
    clock = scheduled.read(store, store.read(scope).record)
    if clock.arm is None or operation == "advance_scheduled_events" and clock.state is None:
        return {"status": "pending", "reason": "scheduled_event_clock_unarmed"}
    if operation == "director_upcoming":
        receipt, _ = reviewed_head(store, coords["archive"], owner)
        _, raw, _ = (None, None, ()) if selected.get("calendar_default") else exact_source(
            store, coords, owner, selected["calendar"], receipt)
        if _holidays(raw, 735000) is None:
            return {"status": "pending", "reason": "scheduled_event_holiday_comparison_unverified"}
    return {"status": "supported"}
