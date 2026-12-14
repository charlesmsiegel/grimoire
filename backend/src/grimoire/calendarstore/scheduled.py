"""Protect imported event crossings alongside the native clock's receipts."""

from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256

from grimoire.calendars import CALENDAR_KEY, Advance, CalendarDefinition, CalendarError, CalendarState, state_from_payload, state_to_payload
from grimoire.calendars.codec import receipt_to_payload
from grimoire.core.identity import SourceRef
from grimoire.history_original import OriginalUnavailable
from grimoire.store.jsonfmt import etag, is_etag, render, thaw
from grimoire.store.layout import address_parts


SCHEMA = "grimoire.calendar-with-imported-events/1"


def approved_calendar(raw):
    from grimoire.import_v1.clock_input import selected_provider

    provider, problem = selected_provider(raw)
    return CalendarDefinition(provider) if problem is None else None


def fixed_day(definition, native):
    from grimoire.import_v1.clock_input import fixed_day as v1_fixed_day

    try:
        return v1_fixed_day(definition, native)
    except (ValueError, OverflowError) as error:
        raise CalendarError("The V1 scheduled date could not be resolved.") from error


def baseline(state, count=None):
    receipts = () if state is None else state.receipts
    prefix = receipts if count is None else receipts[:count]
    return {"count": len(prefix), "digest": sha256(render({"prefix": [_receipt_digest(row) for row in prefix]})).hexdigest()}


def _receipt_digest(receipt):
    return sha256(render(receipt_to_payload(receipt))).hexdigest()


def protected(arm, base, advances):
    return {"schema": SCHEMA, "arm": arm, "native": base, "advances": advances}


def is_protected(value):
    from collections.abc import Mapping

    return isinstance(value, Mapping) and value.get("schema") == SCHEMA


def review_token(expected, proof):
    return sha256(render({"scope": expected, "schedule": proof})).hexdigest() if proof else None


def _cross(receipt, members, crossings):
    lo, hi = receipt.before.fixed_day, receipt.after.fixed_day
    operation = receipt.operation.operation_id
    return {lifetime: {"operation": operation, "receipt": _receipt_digest(receipt), "due": due, "name": name,
                       "day": hi, "minute": receipt.after.minute, "source": source}
            for lifetime, due, name, source in members if lo < due <= hi and lifetime not in crossings}


@dataclass(frozen=True)
class Projection:
    state: CalendarState | None
    arm: str | None = None
    definition: CalendarDefinition | None = None
    crossings: dict = field(default_factory=dict)
    members: tuple = ()
    proof: tuple = ()
    selection: tuple = ()
    advances: dict = field(default_factory=dict)

    def advance_review(self, operation_id):
        return self.advances.get(operation_id, {}).get("review")

    def encode(self, state, *, review=None):
        base = state_to_payload(state)
        if self.arm is None:
            return base
        if self.definition != state.calendar:
            raise CalendarError("The initialized calendar differs from the reviewed V1 schedule.", "scheduled_calendar_mismatch")
        advances = dict(self.advances)
        receipt = state.receipts[-1]
        if isinstance(receipt.operation, Advance):
            index, approval = self.selection
            crossings = _cross(receipt, self.members, self.crossings)
            witness = {"index": index, "approval": approval, "crossings": crossings}
            if review is not None:
                witness["review"] = review
            advances[receipt.operation.operation_id] = witness
        return protected(self.arm, base, advances)


def read(store, record):
    from grimoire.import_v1 import scheduled_event_view as events

    with store.read_pass():
        try:
            return _read(store, record, events)
        except events.FAILURES as error:
            if isinstance(error, CalendarError):
                raise
            raise CalendarError("The imported schedule could not verify this campaign clock.", "scheduled_events_unavailable") from error


def _read(store, record, events):
    from grimoire.import_v1._receipts import reviewed_head
    from grimoire.import_v1.scheduled_event_records import open_selection, read_arm, selection_paths, selection_pins

    payload = thaw(record.payload)
    base = payload.get(CALENDAR_KEY)
    scope, owner = record.address, record.owner
    coords = events.scope_coordinates(store, scope, owner)
    approved, header = open_selection(store, coords, owner) if coords is not None else (None, None)
    arm = None if approved is None else approved.get("arm")
    wrapped = is_protected(base)
    if arm is None:
        if wrapped:
            raise OriginalUnavailable("The imported calendar arm approval is missing.")
        return Projection(None if base is None else state_from_payload(scope.campaign_id, base))
    if not wrapped or set(base) != {"schema", "arm", "native", "advances"} or base["arm"] != arm:
        raise OriginalUnavailable("The protected calendar or its exact arm is missing.")
    paths = set(selection_paths(coords, header))
    selection = tuple(map(str, selection_pins(coords, header)))
    receipt, receipt_paths = reviewed_head(store, coords["archive"], owner)
    paths.update(path for path, _ in receipt_paths)
    definition = _definition(store, coords, owner, approved, receipt, paths)
    state = state_from_payload(scope.campaign_id, base["native"]) if base["native"] is not None else None
    if state is not None and state.calendar != definition:
        raise OriginalUnavailable("The native calendar differs from the current reviewed event calendar.")
    advances = base["advances"]
    start = read_arm(store, coords, owner, arm)
    if type(start["count"]) is not int or start["count"] < 0 or baseline(state, start["count"]) != start:
        raise OriginalUnavailable("The campaign lacks the native clock history approved with this schedule.")
    members = _members(store, coords, owner, approved, receipt, definition, paths)
    prior = () if state is None else state.receipts[start["count"]:]
    crossings = _verify_crossings(store, coords, owner, arm, prior, advances, receipt, paths,
                                  {selection: members})
    events.require_clear(store, scope, paths)
    proof = tuple((path, etag(data)) for path in sorted(paths) if (data := store.read_exact(path)) is not None)
    if len(proof) != len(paths):
        raise OriginalUnavailable("A scheduled-event dependency disappeared.")
    return Projection(state, arm, definition, crossings, members, proof, selection, advances)


def _definition(store, coords, owner, index, receipt, paths):
    from grimoire.import_v1.scheduled_event_view import exact_source

    if index.get("calendar_problem"):
        raise OriginalUnavailable("The released calendar lookup needs review.")
    if index.get("calendar_default") is True and index["calendar"] is None:
        return CalendarDefinition()
    _, raw, config = exact_source(store, coords, owner, index["calendar"], receipt)
    paths.update(config)
    definition = approved_calendar(raw)
    if definition is None:
        raise OriginalUnavailable("The scheduled-event calendar provider is unconfirmed.")
    return definition


def _member(store, coords, owner, source, receipt, paths):
    from grimoire.import_v1.scheduled_event_records import open_edition, open_member
    from grimoire.import_v1.scheduled_event_view import authorized_source

    edition = open_edition(store, coords, owner, source["edition"])
    if edition["members"].get(source["key"]) != source["member"]:
        raise OriginalUnavailable("The event is absent from its approved edition.")
    pins = (source["edition"]["edition"], source["edition"]["approval"], source["member"])
    authorized_source(coords, edition["source"], receipt)
    paths.update("/".join(address_parts(SourceRef.parse(pin))) for pin in pins)
    return open_member(store, coords, owner, edition, source["key"], source["member"])


def _members(store, coords, owner, approved, receipt, definition, paths):
    active = []
    for identity, entry in approved["events"].items():
        if entry["status"] != "active" or entry["fired"] is not None:
            continue
        source = entry["source"]
        row = _member(store, coords, owner, source, receipt, paths)
        if row["problem"] or row["original"]["id"] != identity:
            raise OriginalUnavailable("The armed event does not match its approved member.")
        fields = {**row["original"], **entry["correction"]}
        try:
            due = fixed_day(definition, fields["date"])
        except CalendarError:
            continue
        active.append((entry["lifetime"], due, fields["name"], source))
    return tuple(active)


def _verify_crossings(store, coords, owner, arm, receipts, advances, approval, paths, cache):
    from grimoire.import_v1.scheduled_event_records import approved_index

    traversed = {row.operation.operation_id: row for row in receipts if isinstance(row.operation, Advance)}
    if not isinstance(advances, dict) or advances.keys() != traversed.keys():
        raise OriginalUnavailable("The clock advances differ from their scheduled-event witnesses.")
    crossings = {}
    for operation, receipt in traversed.items():
        witness = advances[operation]
        if (not isinstance(witness, dict) or set(witness) - {"review"} != {"index", "approval", "crossings"}
                or "review" in witness and (not isinstance(witness["review"], str)
                                            or not is_etag("sha256:" + witness["review"]))):
            raise OriginalUnavailable("A scheduled-event crossing witness is malformed.")
        pins = witness["index"], witness["approval"]
        if pins not in cache:
            index = approved_index(store, coords, owner, *pins)
            if index.get("arm") != arm:
                raise OriginalUnavailable("A scheduled-event crossing refers to another calendar arm.")
            paths.update("/".join(address_parts(SourceRef.parse(pin))) for pin in pins)
            definition = _definition(store, coords, owner, index, approval, paths)
            cache[pins] = _members(store, coords, owner, index, approval, definition, paths)
        expected = _cross(receipt, cache[pins], crossings)
        if witness["crossings"] != expected:
            raise OriginalUnavailable("The scheduled-event crossings contradict their approved clock receipt.")
        crossings.update(expected)
    return crossings


def write(payload, state, projection, *, review=None):
    payload[CALENDAR_KEY] = projection.encode(state, review=review)
