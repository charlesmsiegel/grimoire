"""Reviewed owner edits and explicit approval of a returning V1 event ID."""

from dataclasses import dataclass
from hashlib import sha256

from grimoire.calendarstore import scheduled
from grimoire.core.identity import SourceRef
from grimoire.history_original import OriginalUnavailable
from grimoire.store.jsonfmt import etag, render
from grimoire.store.layout import address_parts

from .chronicle_records import _token
from .clock_input import moment
from .scheduled_event_records import address, open_edition, open_member, open_selection, selection_paths, selector_records
from .scheduled_event_view import scope_coordinates


@dataclass(frozen=True)
class EventEdit:
    transaction: object
    review: str
    before: dict
    after: dict


def plan(store, scope, owner, event, lifetime, action, corrections):
    with store.read_pass():
        saved = store.read(scope)
        coords = scope_coordinates(store, scope, owner)
        if coords is None:
            raise OriginalUnavailable("This campaign has no imported scheduled events.")
        state, header = open_selection(store, coords, owner)
        if state is None:
            raise OriginalUnavailable("This campaign has no reviewed event schedule.")
        old = state["events"].get(event)
        if old is None or old["lifetime"] != lifetime:
            raise OriginalUnavailable("The selected scheduled-event lifetime has changed.")
        clock = scheduled.read(store, saved.record)
        if action == "correct" and old["status"] == "active":
            if "date" in corrections:
                if clock.definition is None:
                    raise OriginalUnavailable("The current calendar cannot verify this date.")
                moment(clock.definition.provider, corrections["date"])
            edition = open_edition(store, coords, owner, old["source"]["edition"])
            open_member(store, coords, owner, edition, old["source"]["key"], old["source"]["member"])
            row = {**old, "correction": {**old["correction"], **corrections}}
        elif action == "new_lifetime" and old["status"] == "retired" and old["candidate"] is not None:
            source = old["candidate"]
            edition = open_edition(store, coords, owner, source["edition"])
            member = open_member(store, coords, owner, edition, source["key"], source["member"])
            if member["problem"] or member["original"]["id"] != event or source["edition"] != state["current"]:
                raise OriginalUnavailable("This returning event's source is no longer current.")
            row = {"lifetime": _token(sha256(render(source)).digest()), "status": "active", "source": source,
                   "digest": sha256(render(member["original"])).hexdigest(), "correction": {},
                   "fired": member["original"]["fired"], "candidate": None}
        else:
            raise OriginalUnavailable("The selected action is unavailable for this event lifetime.")
        from ._receipts import reviewed_head
        from .scheduled_event_view import authorized_source, require_clear

        receipt, proof = reviewed_head(store, coords["archive"], owner)
        authorized_source(coords, edition["source"], receipt)
        paths = list(selection_paths(coords, header))
        for source in (old["source"], row["source"]):
            pins = (source["edition"]["edition"], source["edition"]["approval"], source["member"])
            paths.extend("/".join(address_parts(SourceRef.parse(pin))) for pin in pins)
        paths.extend(path for path, _ in proof)
        paths.extend(path for path, _ in clock.proof)
        require_clear(store, scope, paths)
        reviewed = {}
        for path in set(paths):
            data = store.read_exact(path)
            if data is None:
                raise OriginalUnavailable("A reviewed scheduled-event dependency is missing.")
            reviewed[path] = etag(data)
        retained = state.get("earlier_lifetimes", {})
        if action == "new_lifetime":
            retained[lifetime] = {"event": event, **old}
        revision = {**state, "events": {**state["events"], event: row}, "earlier_lifetimes": retained}
        txn = store.transaction()
        for record in selector_records(address(coords), coords, owner, revision, header):
            if hasattr(record, "heads"):
                txn.put(record, header.etag)
            elif store.read_exact("/".join(address_parts(record.address))) is None:
                txn.put(record, None)
        review = sha256(render({"scope": saved.etag, "selection": header.etag, "proof": reviewed,
                                "event": event, "action": action, "after": row})).hexdigest()
        return EventEdit(txn, review, old, row)
