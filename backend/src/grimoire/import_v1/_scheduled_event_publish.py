"""Atomic review of the released schedule and exact event lifetimes."""

from __future__ import annotations

from dataclasses import replace
from hashlib import sha256

from grimoire.calendars import CALENDAR_KEY, CalendarDefinition, CalendarError, state_from_payload
from grimoire.calendarstore.scheduled import approved_calendar, baseline, protected
from grimoire.core.identity import ScopeRef
from grimoire.history_original import OriginalUnavailable
from grimoire.store import SourceManifest, StoreError
from grimoire.store.jsonfmt import etag, render, thaw
from grimoire.store.layout import address_parts

from ._instruction_sources import EVENT_CALENDAR, EVENT_FILE
from ._clock_publish import _source_absent
from .chronicle_records import _token, custody
from .chronicle_view import held
from .clock_input import plugin_reason
from .scheduled_event_records import (
    _part_key, address, arm_record, conflicted, coordinates, edition_records, manifest_path, open_selection, read,
    selection_paths, selector_records,
)
from .scheduled_event_view import require_clear


def publish_events(plan, mapper, campaign):
    scope = ScopeRef(campaign.campaign_id)
    coords = coordinates(plan.archive_id, scope, campaign.v1_id)
    index = address(coords)
    path = manifest_path(index)
    canonical = mapper.legacy(f"campaigns/{campaign.v1_id}/events.json")
    selected = {row["ref"]: row for row in plan.instruction_mapping
                if row["scope"] == str(scope) and row["family"] in (EVENT_FILE, EVENT_CALENDAR)}
    files = [(source, raw) for source, raw, _ in plan.desired.instruction_files if str(source.pin) in selected]
    events = [(source, raw) for source, raw in files if source.family == EVENT_FILE]
    if not events:
        if path in plan.receipts.written:
            plan._unresolve(canonical, "scheduled_events_source_unavailable")
        return
    try:
        with plan.store.read_pass():
            if conflicted(plan.store, coords):
                raise OriginalUnavailable("The scheduled-event selector has a held version.")
            previous, header = open_selection(plan.store, coords, plan.owner)
            if previous is None and path in plan.receipts.written:
                raise OriginalUnavailable("The previous scheduled-event selector is missing.")
            dependencies = ()
            if header is not None:
                paths = selection_paths(coords, header)
                require_clear(plan.store, scope, paths, anchor=path)
                dependencies = tuple((pin, etag(plan.store.read_exact(pin))) for pin in paths[1:])
            source, raw = events[0]
            if len(events) != 1:
                raise OriginalUnavailable("The effective V1 schedule does not have one file.")
            config = [(file, raw) for file, raw in files if file.family == EVENT_CALENDAR]
            config_file, config_raw = config[0] if len(config) == 1 else (None, None)
            entries = read(raw)
            state = dict(previous or {"coordinates": coords, "current": None, "editions": [], "events": {}})
            calendar_evidence = {
                "calendar": custody(config_file) if config_file is not None else None,
                "calendar_default": (config_file is None and _source_absent(mapper.entries, campaign.v1_id, "calendar.json")
                                     and not mapper.skipped(mapper.legacy(f"campaigns/{campaign.v1_id}/calendar.json"))),
                "calendar_problem": plugin_reason(mapper.entries),
            }
            digest = source.sha256, source.size
            earlier = next((row for row in state["editions"]
                            if (row["source"]["sha256"], row["source"]["size"]) == digest), None)
            edition, records = edition_records(index, coords, source, plan.owner, entries, calendar_evidence, earlier)
            arm = None
            if edition in state["editions"] and state["current"] != edition:
                plan._unresolve(canonical, "scheduled_event_earlier_edition_observed", source.path)
            else:
                state["events"] = _lineages(plan, canonical, state["events"], edition, entries, records)
                state["problem_members"] = {_part_key(edition["source"], identity): item["original"]["id"]
                                            for identity, item in entries.items() if item["problem"]}
                state["current"] = edition
                state.update(calendar_evidence)
                if edition not in state["editions"]:
                    state["editions"] = [*state["editions"], edition]
                if state["calendar_problem"]:
                    plan._unresolve(canonical, state["calendar_problem"])
                elif state["events"] and not state.get("arm"):
                    arm = _prepare_arm(plan, scope, index, coords, config_raw, state["calendar_default"])
                    if arm is not None:
                        state["arm"] = str(arm[0].address)
                        records = (*records, arm[0])
                    else:
                        plan._unresolve(canonical, "scheduled_event_clock_unarmed")
            published = selector_records(index, coords, plan.owner, state, header, records)
            if _publish(plan, canonical, coords, published, header, dependencies):
                selected[str(source.pin)]["native_scheduled_events"] = edition["edition"]
                if arm is not None:
                    _stage_arm(plan, *arm[1:])
    except (KeyError, OSError, StoreError, TypeError, ValueError) as error:
        plan._unresolve(canonical, "scheduled_event_custody_unverified", type(error).__name__)


def _prepare_arm(plan, scope, index, coords, config, default):
    from ._plan import WRITE

    try:
        definition = CalendarDefinition() if default else None if config is None else approved_calendar(config)
    except (ValueError, RecursionError):
        return None
    path = "/".join(address_parts(scope))
    if definition is None or held(plan.store, path):
        return None
    target = plan.targets[path]
    stored = None if target.outcome == WRITE else plan.store.read(scope)
    record = target.envelope if stored is None else stored.record
    payload = thaw(record.payload)
    native = payload.get(CALENDAR_KEY)
    calendar = None
    if native is not None:
        try:
            calendar = state_from_payload(scope.campaign_id, native)
        except CalendarError:
            return None
        if calendar.calendar != definition:
            return None
    guard = arm_record(index, coords, plan.owner, baseline(calendar))
    payload[CALENDAR_KEY] = protected(str(guard.address), native, {})
    revised = replace(record, payload=payload)
    if plan._rendered(path, "campaign", target.legacy_id, revised) is None:
        plan.targets[path] = target
        return None
    return guard, target, record, revised, stored.etag if stored is not None else None


def _stage_arm(plan, target, original, revised, expected):
    from ._plan import WRITE

    if target.outcome == WRITE:
        plan.puts[plan.puts.index(original)] = revised
        target.envelope = revised
    else:
        plan.history_expected[target.path] = expected
        target.outcome, target.etag, target.envelope = WRITE, expected, revised
        plan._put(target)


def _lineages(plan, origin, previous, edition, entries, records):
    pins = {row.address.entity_id: str(row.address) for row in records if row.address.kind == "event"}
    rows = {}
    for identity in sorted(set(previous) | entries.keys()):
        prior = previous.get(identity)
        incoming = entries.get(identity)
        if incoming is None:
            rows[identity] = {**prior, "status": "retired", "candidate": None}
            continue
        if incoming["problem"]:
            plan._unresolve(origin, incoming["problem"], incoming["original"]["id"])
            if prior is not None:
                rows[identity] = ({**prior, "candidate": None} if prior["status"] == "retired"
                                  else {**prior, "status": "source_unverified"})
            continue
        key = _part_key(edition["source"], identity)
        source = {"edition": edition, "key": key, "member": pins[f"e-{key}"]}
        source_digest = sha256(render(incoming["original"])).hexdigest()
        if prior is None:
            lifetime = _token(sha256(render(source)).digest())
            rows[identity] = {"lifetime": lifetime, "status": "active", "source": source, "digest": source_digest,
                              "correction": {}, "fired": incoming["original"]["fired"], "candidate": None}
        elif prior["status"] == "retired":
            rows[identity] = {**prior, "candidate": source}
            plan._unresolve(origin, "scheduled_event_identity_review_required", identity)
        else:
            fired = prior["fired"] or incoming["original"]["fired"]
            reset = fired is not None and incoming["original"]["fired"] is None and prior["fired"] is not None
            if reset and source_digest != prior["digest"]:
                plan._unresolve(origin, "scheduled_event_reset_pending", identity)
            rows[identity] = {**prior, "source": source, "digest": source_digest, "status": "active", "fired": fired,
                              "reset_pending": reset}
    return rows


def _publish(plan, legacy, coords, records, prior, dependencies):
    from ._plan import PRESENT, WRITE, _Target

    path = manifest_path(address(coords))
    expected = prior.etag if prior is not None else None
    targets = []
    for record in records:
        is_manifest = isinstance(record, SourceManifest)
        location = path if is_manifest else "/".join(address_parts(record.address))
        data = plan._rendered(location, "scheduled_event", legacy, record)
        if data is None:
            break
        digest = etag(data)
        if is_manifest and prior is not None:
            # Native corrections can advance the verified selector after the previous import.
            current = plan.store.read_exact(path)
            if current is None or etag(current) != expected:
                break
            outcome = PRESENT if current == data else WRITE
            target = _Target(location, "scheduled_event", legacy, outcome, expected, record)
            plan.targets[location] = target
            if outcome == WRITE:
                plan.digests[location] = digest
        else:
            target = plan._decide(location, "scheduled_event", legacy, data, record, digest)
        if target.outcome not in (PRESENT, WRITE) or not is_manifest and target.etag != digest:
            break
        targets.append(target)
    else:
        for target in targets:
            plan._put(target)
        if targets[-1].outcome == WRITE:
            plan.source_expected[path] = expected
        plan.event_heads[path] = (coords, expected, dependencies)
        return True
    for target in targets:
        if target.outcome == WRITE:
            plan.targets.pop(target.path, None)
            plan.digests.pop(target.path, None)
    plan._unresolve(legacy, "scheduled_event_destination_unavailable")
    return False
