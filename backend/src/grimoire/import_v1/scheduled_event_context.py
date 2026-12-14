"""Director use of an approved schedule on the imported scene's own dated moment."""

import json
from contextlib import contextmanager
from datetime import date

from grimoire.calendarstore import scheduled
from grimoire.calendars import CalendarError
from grimoire.core.identity import ScopeRef, SourceRef
from grimoire.history_original import OriginalUnavailable, _index, read_original
from grimoire.migrate_v1._text import decode, parse_frontmatter
from grimoire.store.jsonfmt import etag
from grimoire.store.layout import address_parts
from grimoire.textapi.errors import ApiRefused

from ._receipts import reviewed_head
from .chronicle_records import _LegacyObject, _has_repeated_fields
from .scheduled_event_records import open_selection
from .scheduled_event_view import FAILURES, _live, authorized_source, exact_source, require_clear, scope_coordinates


def director_events(store, owner, chat):
    from grimoire.play.historical_pages import history_record

    with store.read_pass():
        try:
            scope = ScopeRef(chat.campaign_id)
            coords = scope_coordinates(store, scope, owner)
            if coords is None:
                return (), ()
            campaign = store.read(scope)
            clock = scheduled.read(store, campaign.record)
            if clock.arm is None:
                return (), ()
            selected, _ = open_selection(store, coords, owner)
            scene = store.read(chat)
            history = history_record(scene.record, chat)
            receipt, receipt_paths = reviewed_head(store, coords["archive"], owner)
            if (history is None or scene.record.owner != owner or history.source.archive_id != coords["archive"]
                    or history.source.campaign != coords["campaign"] or not any(
                        row["chat"] == str(chat) and row["sha256"] == history.source.sha256 and row["original"]
                        for row in receipt["mapping"]["scenes"])):
                return (), ()
            source = history.source
            header, _ = parse_frontmatter(decode(read_original(store, chat, source, owner)))
            moments = [value for value in header.get("time_history", "").split(",") if value]
            if not moments:
                return (), ()
            fixed = scheduled.fixed_day(clock.definition, moments[-1])
            _, raw_calendar, config_paths = (None, None, ()) if selected["calendar_default"] else exact_source(
                store, coords, owner, selected["calendar"], receipt)
            source_paths = ["/".join(address_parts(ref)) for ref in (chat, source.original_ref(chat))]
            source_paths.extend("/".join(address_parts(SourceRef.parse(row["ref"])))
                                for row in _index(store, chat, source, owner))
            rows = _live(store, coords, owner, selected, active_only=True)
            for row in rows:
                if row["status"] == "source_unavailable":
                    raise OriginalUnavailable("The event-day projection cannot verify every selected row.")
            for entry in selected["events"].values():
                if entry["status"] != "active":
                    continue
                pin = entry["source"]
                source_paths.extend("/".join(address_parts(SourceRef.parse(ref))) for ref in (
                    pin["edition"]["edition"], pin["edition"]["approval"], pin["member"]))
                authorized_source(coords, pin["edition"]["source"], receipt)
            require_clear(store, scope, (*source_paths, *config_paths))
            proof = (*clock.proof, *receipt_paths, (str(scope), campaign.etag), (str(chat), scene.etag),
                     *((path, etag(store.read_exact(path))) for path in sorted(set(source_paths))))
            return _lines(rows, fixed, clock, raw_calendar), proof
        except (*FAILURES, RecursionError):
            return (), ()


def _lines(rows, fixed, clock, raw):
    dated = []
    for row in rows:
        if row["status"] != "active":
            continue
        try:
            day = scheduled.fixed_day(clock.definition, row["current"]["date"])
        except CalendarError:
            continue
        dated.append((day, row["current"]["name"], row["id"], row["fired"] is not None or row["lifetime"] in clock.crossings))
    today = [name for day, name, _, _ in sorted(dated) if day == fixed]
    lines = ["Today: " + ", ".join(today)] if today else []
    events = [(day, name) for day, name, _, fired in sorted(dated, key=lambda row: (row[0], row[2]))
              if not fired and fixed < day <= fixed + 30]
    observances = _holidays(raw, fixed)
    if observances is not None:
        upcoming = min((*observances, *events), key=lambda row: row[0], default=None)
        if upcoming:
            day, name = upcoming
            lines.append(f"Upcoming: {name} (in {day - fixed} days).")
    return tuple(" ".join(line.split()) for line in lines)


def _holidays(raw, fixed):
    if raw is None:
        return None
    config = json.loads(raw, object_pairs_hook=_LegacyObject)
    if not isinstance(config, dict) or _has_repeated_fields(config) or config.get("primary") is None:
        return None
    blocks = (config["primary"], config.get("secondary"))
    dates = {}
    for block in blocks:
        if block is None:
            continue
        if not isinstance(block, dict) or block.get("provider") != "gregorian" or block.get("region") != "":
            return None
        rules = block.get("custom_holidays", [])
        if not isinstance(rules, list) or len(rules) > 256:
            return None
        for rule in rules:
            try:
                name, month = rule["name"], _holiday_number(rule["month"])
                if not isinstance(name, str) or not name.strip() or not 1 <= month <= 12:
                    return None
                for year in range(date.fromordinal(fixed).year, date.fromordinal(fixed + 30).year + 1):
                    day = _holiday_day(rule, year, month)
                    if day is not None and fixed < day <= fixed + 30:
                        dates[day, name] = None
            except (KeyError, TypeError, ValueError):
                return None
    return tuple(dates)


def _holiday_number(value):
    if type(value) is int or isinstance(value, str):
        return int(value)
    raise ValueError("Unverified holiday number.")


def _holiday_day(rule, year, month):
    if "day" in rule:
        day = _holiday_number(rule["day"])
        date(2000, month, day)
    else:
        nth, weekday = _holiday_number(rule["nth"]), _holiday_number(rule["weekday"])
        if not 1 <= nth <= 5 or not 0 <= weekday <= 6:
            raise ValueError("Unverified weekday holiday.")
        day = 1 + (weekday - date(year, month, 1).weekday()) % 7 + 7 * (nth - 1)
    try:
        return date(year, month, day).toordinal()
    except ValueError:
        return None


def event_send_guard(store, owner, chat, prepared, history_guard):
    @contextmanager
    def check():
        with store.read_pass():
            if director_events(store, owner, chat) != prepared:
                raise ApiRefused("scheduled_events_changed", "The scene date or event schedule changed before narration.")
            if history_guard is None:
                yield
            else:
                with history_guard():
                    yield

    return check
