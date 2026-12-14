"""Keep imported calendar authority when reconciling transport-neutral record bytes."""

from grimoire.calendars import CALENDAR_KEY
from grimoire.calendarstore.scheduled import is_protected
from grimoire.core.identity import LegacyId, ScopeRef, SourceRef
from grimoire.import_v1._map import MARKER as IMPORTED
from grimoire.import_v1.scheduled_event_records import MARKER, address, arm_ref, coordinates, manifest_path
from grimoire.store.envelope import parse_record, parse_scope_record, parse_source
from grimoire.store.jsonfmt import parse_strict
from grimoire.store.layout import address_parts


def _record(files, path, decoder):
    value = files.get(path)
    return None if value is None else decoder(parse_strict(value))[0]


def _arm(record):
    if record is None:
        return None, False
    calendar = record.payload.get(CALENDAR_KEY)
    if is_protected(calendar):
        return calendar["arm"], calendar["native"] is not None
    return None, False


def _expected(scope):
    if scope is None or IMPORTED not in scope.payload:
        return None
    data = scope.payload[IMPORTED]
    legacy = LegacyId.parse(data["legacy_id"])
    origin = legacy.path.split("/")
    if legacy.archive_id != data["archive_id"] or len(origin) != 3 or origin[0] != "campaigns" or origin[2] != "campaign.md":
        return None
    coords = coordinates(legacy.archive_id, scope.address, origin[1])
    ref = address(coords)
    return ref, coords, manifest_path(ref)


def manifest_candidate(path):
    return path.startswith("sources/v1-scheduled-events/") and path.endswith("/manifest.json")


def invalid_changes(current, files, changed):
    problems = {}
    for path in changed:
        if manifest_candidate(path):
            try:
                before = _record(current, path, parse_source)
                after = _record(files, path, parse_source)
                if before is not None and (arm := before.heads.get("arm/calendar")) and (
                        after is None or after.heads.get("arm/calendar") != arm or after.extra.get(MARKER) != before.extra.get(MARKER)):
                    problems[path] = "The imported schedule must retain its previously approved calendar arm."
            except (TypeError, ValueError, KeyError):
                problems[path] = "The imported schedule's calendar arm could not be read."
        elif path.startswith("campaigns/") and path.endswith("/scope.json") and path.count("/") == 2:
            if problem := _scope_problem(current, files, path):
                problems[path] = problem
    return problems


def _scope_problem(current, files, path):
    try:
        before = _record(current, path, parse_scope_record)
        after = _record(files, path, parse_scope_record)
        if after is None or not isinstance(after.address, ScopeRef):
            return None
        old_arm, was_wrapped = _arm(before)
        new_arm, wrapped = _arm(after)
        if old_arm is not None and (new_arm != old_arm or was_wrapped and not wrapped):
            return "A paired clock cannot replace the imported schedule with an unprotected or reset version."
        coordinate = _expected(after)
        if coordinate is None:
            return "The protected campaign lacks its imported schedule identity." if new_arm else None
        index, coords, manifest = coordinate
        source = _record(files, manifest, parse_source)
        revision = source.heads.get("arm/calendar") if source else None
        if revision is None:
            return "The paired campaign is waiting for its scheduled-event arm approval." if new_arm else None
        expected = arm_ref(index).at(revision)
        if (not isinstance(new_arm, str) or SourceRef.parse(new_arm) != expected or source.owner != after.owner
                or source.extra.get(MARKER) != coords):
            return "The paired clock differs from the approved schedule arm."
        record = _record(files, "/".join(address_parts(expected)), parse_record)
        if record is None or record.address != expected or record.owner != after.owner:
            return "The scheduled-event arm approval has not arrived."
    except (KeyError, TypeError, ValueError):
        return "The paired campaign's imported calendar protection could not be verified."
    return None
