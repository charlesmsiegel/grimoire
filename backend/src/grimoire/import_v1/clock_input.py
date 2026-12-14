"""Interpret reviewed V1 clock and built-in calendar data without loading plugins."""
from __future__ import annotations

import json
import re
from datetime import date

from grimoire.calendars import CalendarDefinition, CalendarError, Moment
from grimoire.migrate_v1._fs import calendar_plugin_lookup
from grimoire.migrate_v1._layout import CAMPAIGN_CLOCK_FILES, REFUSED, UNREADABLE


CLOCK, CALENDAR = CAMPAIGN_CLOCK_FILES["clock.json"], CAMPAIGN_CLOCK_FILES["calendar.json"]
BUILT_INS = frozenset({"gregorian", "hebrew"})
_TIME = re.compile(r"T(\d{1,2}):(\d{1,2})$")
_FIELDS = ("from", "to", "reason", "at")
_MAX_MOMENT_LABEL = 4096


class _Object(dict):
    def __init__(self, items):
        super().__init__()
        self.repeated = set()
        for key, value in items:
            if key in self:
                self.repeated.add(key)
            self[key] = value


def _text(value):
    if not isinstance(value, str):
        return ""
    return value.encode("utf-8", errors="replace").decode("utf-8")


def _load(data):
    return json.loads(data.decode("utf-8"), object_pairs_hook=_Object)


def clock_data(data):
    try:
        clock = _load(data)
    except (ValueError, RecursionError):
        clock = None
    if not isinstance(clock, _Object):
        return {"stored_now": "", "has_time": False, "log": [], "problems": ["clock_document"]}, None
    stamp = clock.get("now", "")
    shown = _text(stamp)
    raw_log = clock.get("log", [])
    rows, problems = [], []
    if not isinstance(stamp, str) or stamp != shown or "now" in clock.repeated:
        problems.append("stored_now")
    if not isinstance(raw_log, list) or "log" in clock.repeated:
        problems.append("movement_log")
    if isinstance(raw_log, list):
        for position, member in enumerate(raw_log, 1):
            if not isinstance(member, _Object):
                continue
            fields = {key: _text(member.get(key)) for key in _FIELDS}
            inconsistent = [key for key in _FIELDS if key in member and
                            (fields[key] != member[key] or key in member.repeated)]
            rows.append({**fields, "position": position, "problems": inconsistent})
    native = stamp if "stored_now" not in problems else None
    if len(shown) > _MAX_MOMENT_LABEL:
        problems.append("stored_moment_label_shortened")
    return {"stored_now": shown[:_MAX_MOMENT_LABEL], "has_time": bool(_TIME.search(shown)),
            "log": rows, "problems": problems}, native


def selected_provider(data, *, verified_absence=False):
    if data is None:
        return ("gregorian", None) if verified_absence else (None, "calendar_source_unverified")
    try:
        document = _load(data)
    except (ValueError, RecursionError):
        document = None
    if not isinstance(document, _Object) or "primary" in document.repeated:
        return None, "calendar_document"
    primary = document.get("primary")
    if primary is None:
        return "gregorian", None
    if not isinstance(primary, _Object) or "provider" in primary.repeated:
        return None, "calendar_primary_unverified"
    provider = primary.get("provider", "gregorian")
    if isinstance(provider, str) and provider in BUILT_INS:
        return provider, None
    return _text(provider)[:512] or None, "calendar_provider_unavailable"


def moment(provider, stamp):
    """Normalize the tagged built-in's accepted spelling onto the existing native axis."""
    calendar = CalendarDefinition(provider)
    match = _TIME.search(stamp)
    minute = 0
    if match:
        hour, minutes = map(int, match.groups())
        if not 0 <= hour < 24 or not 0 <= minutes < 60:
            raise CalendarError("The V1 time of day is out of range.")
        minute = hour * 60 + minutes
        stamp = stamp[:match.start()]
    return calendar, Moment(_parse_day(calendar, stamp), minute)


def fixed_day(calendar, stamp):
    """Use the day part of an existing V1 date, as its event reader does."""
    return _parse_day(calendar, _TIME.sub("", stamp))


def _parse_day(calendar, stamp):
    if calendar.provider == "gregorian":
        try:
            year, month, day = (int(piece) for piece in stamp.split("-"))
            canonical = date(year, month, day).isoformat()
        except OverflowError as error:
            raise CalendarError("The V1 Gregorian moment is out of range.") from error
    else:
        year, month, day = stamp.rsplit("-", 2)
        canonical = f"{int(year)}-{month}-{int(day)}"
    return calendar.parse(canonical)


def plugin_reason(rows):
    """The scoped census follows the tagged lookup without reading a module as code."""
    roots = []
    for path, entry in rows.items():
        if "/" in path or path.casefold() != "calendars":
            continue
        if entry["disposition"] in (REFUSED, UNREADABLE):
            return "calendar_plugin_lookup_unverified"
        if path == "calendars" or entry.get("flat_lower_alias") is True:
            roots.append(path)
    if len(roots) > 1:
        return "calendar_plugin_lookup_unverified"
    if not roots or rows[roots[0]]["kind"] != "dir":
        return None
    root = roots[0]
    if any(path.rpartition("/")[0] == root and entry["kind"] != "dir" and calendar_plugin_lookup(path.split("/"))
           for path, entry in rows.items()):
        return "calendar_plugin_override_possible"
    return None
