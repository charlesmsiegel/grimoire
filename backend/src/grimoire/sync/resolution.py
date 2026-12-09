"""Ending one conflict by choosing a version (019's ``resolve``, docs/SYNC.md "Ending a conflict").

The device that does not hold the chosen version receives it, keeps its replaced version under
``.conflicts`` in the same transaction (a hold: it may exist nowhere else), and marks the copy in
its pending marker; both archives then record the agreement. Moved out of ``session`` unchanged
in behaviour; it shares the plan's private helpers so that a resolve and a sync judge a record by
the same rules.

Choosing the deletion (``keep=None``, 028) is the same step the other way round: the device that
still holds the record is the receiver; it keeps that version as a hold, removes the record in a
010 transaction (``delete_exact``) and marks ``{"from": E, "to": null}``; both archives then record
the tombstone. It is refused wherever a sync would hold that deletion back (``sync.deletion``).
"""

from __future__ import annotations

import functools
from collections.abc import Mapping
from typing import cast

from grimoire.store import LibraryStore, NameCollision, StaleWrite, StoreError, WriteConflict, WriteDenied, etag
from grimoire.store.layout import definition_parts, manifest_parts
from grimoire.store.replica import CanonicalScan, pinned_by

from .history import invalid_changes, uncertain_pages
from . import bookkeeping, deletion, keeps as kept_record, knowledge as merge, session, semantic
from .art import art_needs, art_unmet
from .decide import archive_candidate, derive_base
from .documents import ArchiveView, PendingView, syncable
from .errors import ResolveRefused, SameDevice, SyncInterrupted
from .model import ASSET_KINDS, HELD_BACK_KINDS, LEDGER_KINDS, PROPAGATED_DELETIONS, Base, Side
from .turns import turn_named, turn_needs
from .session import (
    _HELD, PER_PATH_ERRORS, Copy, _archived, _blob_etag, _campaigns_with_state, _current, _held_campaigns,
    _held_relation, _home_scope, _kind, _knowledge_campaign, _locked, _manifest_heads, _named_paths, _owning_chat,
    _side, _source_of, _unknown_logs, device_of,
)


def _archive(store: LibraryStore, peer: str, pair: tuple[str, str]) -> ArchiveView:
    return cast(ArchiveView, bookkeeping.read_document(store, "archive", peer, pair))


def _pending(store: LibraryStore, peer: str, pair: tuple[str, str]) -> PendingView:
    return cast(PendingView, bookkeeping.read_document(store, "pending", peer, pair))


def resolve(left: LibraryStore, right: LibraryStore, path: str, keep: str | None, expected: Mapping[str, str | None],
            handles: Mapping[str, object], approvals: Mapping[str, Mapping[str, str]] | None = None) -> str:
    """End one conflict by choosing the version whose etag is ``keep``; returns the device that changed.

    The other device receives those bytes and keeps its replaced version under ``.conflicts``,
    in one transaction; both archives then record the agreement. ``keep=None`` chooses the
    deletion (028): the device still holding the record deletes it, keeping it as a hold. See
    docs/SYNC.md for refusals.
    """
    if _kind(path) in HELD_BACK_KINDS:  # before anything else: these paths are never synced at all
        raise ResolveRefused(f"{path} is {_HELD}; the conflict ends when both devices hold identical "
                             "bytes")
    if _kind(path) in LEDGER_KINDS:  # 028: a campaign's ledger is one unit, never resolved file by file
        raise ResolveRefused(f"{path} is a ledger file: its campaign's ledger is merged as one unit; end its "
                             "conflict with resolve_ledger")
    kind = syncable(path)
    if kind is None:
        raise ResolveRefused(f"{path} is not a synchronized record")
    semantic_plan = None
    if kind in ('turn', 'relation') or (kind in ('image', 'placement') and path.startswith('campaigns/')):
        semantic_plan = session.plan_sync(left, right, handles)
        if kind == 'relation' and _held_relation(path, set(semantic_plan.ledger_campaigns)):
            # Use the same scan that found the semantic premises: a one-shot listing
            # failure must not disappear before the native ledger owner is selected.
            raise ResolveRefused(f"{path} is a ledger file: its campaign has accepted events (021), and a relation "
                                 "they changed must never arrive without them; end its conflict with resolve_ledger")
        if any(path in r.scenes or path in r.endpoints or (kind == 'relation' and path.split('/')[1] == r.campaign)
               for r in semantic.reviews(semantic_plan)):
            raise ResolveRefused(f'{path} requires semantic review; use the continuity owner operation')
    ids = device_of(left), device_of(right)
    if ids[0] == ids[1]:
        raise SameDevice(f"both libraries are device {ids[0]!r}")
    stores = dict(zip(ids, (left, right)))
    pair: tuple[str, str] = tuple(sorted(ids))  # type: ignore[assignment]
    scans = {device: stores[device].scan() for device in pair}
    if kind == "relation" and _held_relation(path, _held_campaigns(scans.values())):  # the scans decided from
        raise ResolveRefused(f"{path} is a ledger file: its campaign has accepted events (021), and a relation "
                             "they changed must never arrive without them; end its conflict with resolve_ledger")
    sides = {device: _side(scans[device], path) for device in pair}
    for device, side in sides.items():
        if side.state == "blocked":
            raise ResolveRefused(f"{path} is {side.reason} on {device}")
        if set(expected) != set(pair) or _current(side) != expected[device]:
            raise ResolveRefused(f"{path} changed on {device} since the conflict was reported")
    other = {pair[0]: pair[1], pair[1]: pair[0]}
    pendings, archived = {}, []
    for device in pair:  # a rebuilt archive or marker would forget why every other path is uncertain
        archive = _archive(stores[device], other[device], pair)
        archived.append(archive)
        pendings[device] = _pending(stores[device], other[device], pair)
        for what, state in (("archive", archive.state), ("pending marker", pendings[device].state)):
            if state == "ignored" or (what == "archive" and state != "valid"):
                raise ResolveRefused(f"the {what} on {device} for this pair is {state}; sync the devices "
                                     "once first, so their uncertainty is recorded")
    if keep is None:  # an absent side's etag is None too, so the deletion is its own branch (028)
        return _resolve_deletion(stores, scans, sides, pair, other, pendings, archived, path, kind, handles,
                                 approvals or {}, semantic_plan=semantic_plan)
    winners = [device for device in pair if _current(sides[device]) == keep]
    if not winners:
        raise ResolveRefused("keep must be the current etag of one device's version, or None for the deletion")
    if len(winners) == 2:
        raise ResolveRefused(f"{path} is already identical on both devices")
    winner = winners[0]
    receiver = pair[1] if winner == pair[0] else pair[0]
    txn = stores[receiver].transaction()
    resolved = [path]
    data: bytes | None = None
    mine: bytes | None = None
    if kind == "blob":
        if sides[receiver].state != "absent":  # unreachable by etag choice; kept as a guard
            raise ResolveRefused(f"{path} is a content-addressed blob {receiver} already holds; repair_blob "
                                 "fixes a corrupt one")
        size = scans[winner].blobs[path]  # type: ignore[attr-defined]
        _verified(stores[winner], path, winner)
        txn.put_blob_exact(path, functools.partial(stores[winner].read_blob_exact, path, size), size=size)
    else:
        data = scans[winner].files[path]
        mine = scans[receiver].files.get(path)
    if kind == "knowledge":
        resolved = _knowledge_log_copies(scans, winner, receiver, path)  # the whole log unit, create-only
        for done in resolved:
            txn.put_exact(done, scans[winner].files[done], None, regenerable=True)
    elif kind == "definition":
        # A manifest byte-identical on both devices names the same revision id on both: once the
        # receiver holds the winner's bytes, that reference means the same thing everywhere.
        manifest = "/".join(manifest_parts(_source_of(path)))  # type: ignore[arg-type]
        same = scans[receiver].files.get(manifest)
        allowed = frozenset({etag(same)}) if same is not None and same == scans[winner].files.get(manifest) else frozenset()
        txn.put_exact(path, data, None if mine is None else etag(mine), replace_unreferenced=mine is not None,  # type: ignore[arg-type]
                      regenerable=True, allowed_manifests=allowed)
    elif kind == "image":
        if mine is not None:
            raise ResolveRefused(f"{path} is a create-only image object both devices hold differently: a "
                                 "different picture is a new image object")
        txn.put_exact(path, data, None, regenerable=True)  # type: ignore[arg-type]
    elif kind == "transcript":
        if mine is not None:
            raise ResolveRefused(f"{path} is a create-only transcript page both devices hold differently: "
                                 "neither replaces the other")
        txn.put_exact(path, data, None, regenerable=True)  # type: ignore[arg-type]
    elif kind != "blob":
        txn.put_exact(path, data, None if mine is None else etag(mine), regenerable=True)  # type: ignore[arg-type]
    if kind in ("image", "placement"):  # sync's dependency rule for art, on the receiver
        _resolve_art(stores, scans, winner, receiver, path, data)  # type: ignore[arg-type]
    if kind == "manifest":
        for head in _manifest_heads(Copy(path, winner, receiver, data, None)):
            theirs, ours = scans[winner].files.get(head), scans[receiver].files.get(head)
            if theirs is None:
                raise ResolveRefused(f"{head} is not readable on {winner}")
            if ours is None:
                txn.put_exact(head, theirs, None, regenerable=True)
                resolved.append(head)
            elif ours != theirs:
                raise ResolveRefused(f"{head} differs between the devices; resolve it first")
    if kind != "blob":
        desired = {done: scans[winner].files[done] for done in resolved}
        reasons = invalid_changes(scans[receiver].files, desired, uncertain=uncertain_pages(scans[receiver]), resolving=path)
        if reasons:
            raise ResolveRefused(next(iter(reasons.values())))
    for done in resolved:  # every record resolve writes, head revisions included: sync's dependency rule
        if syncable(done) in ASSET_KINDS:
            continue  # art never pins a revision or names an actor (``_resolve_art`` checked its needs)
        written = scans[winner].files[done]
        for pinned in sorted({"/".join(definition_parts(ref)) for ref in pinned_by(tuple(done.split("/")), written)}
                             - set(resolved)):
            if scans[winner].files.get(pinned) != scans[receiver].files.get(pinned) or any(
                    scans[device].blocked_reason(pinned) is not None for device in pair):
                raise ResolveRefused(f"{pinned}, which {done} pins, differs between the devices; resolve it first")
        owner = {*_owning_chat(done), *turn_needs(done, written),  # a turn's chain and chat (``sync.turns``)
                 *turn_named(done, written, scans[winner])}
        for named in sorted({*_named_paths(tuple(done.split("/")), written), *_home_scope(done), *owner}):
            if ((named in scans[winner].files or named in owner) and named not in scans[receiver].files) or any(
                    scans[device].blocked_reason(named) is not None for device in pair):
                raise ResolveRefused(f"{named}, which {done} names, is missing on {receiver}; sync or resolve it first")
        campaign = _knowledge_campaign(done)
        if campaign is not None and campaign not in _campaigns_with_state(scans[receiver].files) and (
                campaign in _campaigns_with_state(scans[winner].files) or any(
                    scans[device].blocked_reason(f"campaigns/{campaign}/scope.json") is not None for device in pair)):
            raise ResolveRefused(f"campaign {campaign}, which {done} belongs to, is missing on {receiver}; sync it first")
    if mine is not None:
        txn.keep_version(path, mine)
    # Like a sync's copy, the resolve's copy is marked in the same commit: if the archives are not
    # written after it (a crash, a held file), the next sync still knows the peer held these bytes,
    # and a revert on either device is a conflict rather than an "unchanged" side.
    tags = {done: _blob_etag(done) if syncable(done) == "blob" else etag(scans[winner].files[done])
            for done in resolved}
    marked = dict(pendings[receiver].entries)
    for done in resolved:
        ours = scans[receiver].files.get(done)
        marked[done] = {"from": None if ours is None else etag(ours), "to": tags[done],
                        "base": _archived(archive_candidate(done, *archived))}
    files, _ = bookkeeping.render_files("pending", other[receiver], pair, marked, session.ARCHIVE_LIMIT)
    bookkeeping.stage(txn, bookkeeping.changes(stores[receiver], files, pendings[receiver].files))
    try:
        txn.check()
    except (StaleWrite, *PER_PATH_ERRORS) as error:
        raise ResolveRefused(f"{path} cannot be resolved on {receiver}: {error}") from error
    try:
        with _locked(*stores.values()):  # a blob is loaded from the winner inside this commit
            if semantic_plan is not None:
                stale = semantic.changed(semantic_plan, [Copy(path, winner, receiver, data, None)], {})
                if stale is not None:
                    raise ResolveRefused(stale)
            _end_deliveries(stores, other, pair, resolved)
            if mine is not None:
                _record_hold(stores[receiver], receiver, other[receiver], pair, path, etag(mine))
            txn.commit(handles[receiver], dict((approvals or {}).get(receiver, {})))
    except WriteDenied as error:  # nothing was written: the grant refuses it, like any other refusal
        raise ResolveRefused(f"{path} cannot be resolved on {receiver}: {error}") from error
    try:
        found = stores[receiver].read_exact(path)
    except NameCollision:  # renamed to a look-alike since it was written
        found = None
    if found is None or etag(found) != keep:
        raise SyncInterrupted(f"verification failed on {receiver}: {path} does not hold the chosen bytes")
    _settle(stores, other, pair, {done: ("agreed", tags[done]) for done in resolved})
    return receiver


def _resolve_deletion(stores: Mapping[str, LibraryStore], scans: Mapping[str, CanonicalScan], sides: Mapping[str, Side],
                      pair: tuple[str, str], other: Mapping[str, str], pendings: Mapping[str, PendingView],
                      archived: list[ArchiveView], path: str, kind: str, handles: Mapping[str, object],
                      approvals: Mapping[str, Mapping[str, str]], *, semantic_plan: session.SyncPlan | None = None) -> str:
    """``resolve(..., keep=None)`` (028): the device still holding ``path`` deletes it as row 9's propagated
    deletion would, and returns that device. A manifest takes along each revision of its source that
    both archives agree on and the other device deleted too (a source is deleted as a whole: alone,
    the manifest pins its heads and each revision needs its manifest). Refused for families sync
    never deletes, and wherever anything left on that device still needs what goes
    (``delete_dependency``)."""
    holders = [device for device in pair if sides[device].state == "present"]
    if len(holders) != 1:
        raise ResolveRefused(f"{path} is already absent on both devices" if not holders else
                             f"{path} is held by both devices: choosing the deletion needs one device without it")
    if kind not in PROPAGATED_DELETIONS:
        raise ResolveRefused(f"{path} is a {kind} record, which sync never deletes (create-only or content-"
                             "addressed: a missing one is damage, never a choice); keep its version instead")
    receiver = holders[0]
    winner = other[receiver]
    mine = scans[receiver].files
    paths = [path]
    if kind == "manifest":
        source = _source_of(path)
        for candidate in sorted(mine):
            if candidate == path or syncable(candidate) != "definition" or _source_of(candidate) != source:
                continue
            current = tuple(None if device != receiver else etag(mine[candidate]) for device in pair)
            if (candidate not in scans[winner].files and scans[winner].blocked_reason(candidate) is None
                    and derive_base(candidate, (archived[0], archived[1]), (pendings[pair[0]], pendings[pair[1]]),
                                    current) == Base("agreed", etag(mine[candidate]))):  # type: ignore[arg-type]
                paths.append(candidate)
    held = deletion.orphaned(mine, scans[receiver].blobs, scans[receiver].blocked, paths)  # type: ignore[attr-defined]
    if held:
        what, why = sorted(held.items())[0]
        raise ResolveRefused(f"{what} cannot be deleted on {receiver} (delete_dependency): {why}; "
                             "resolve or delete that first")
    store = stores[receiver]
    try:
        deletes = [deletion.Delete(done, mine[done], deletion.hold_slot(store, done, mine[done]))
                   for done in paths]
    except (StoreError, OSError) as error:  # no slot can take the hold: the record stays
        raise ResolveRefused(f"{path} cannot be deleted on {receiver}: its version cannot be kept: {error}") from error
    txn = store.transaction()
    try:
        deletion.stage(txn, deletes)
    except StaleWrite as error:  # its hold's slot was taken meanwhile: nothing was written
        raise ResolveRefused(f"{path} cannot be deleted on {receiver}: {error}") from error
    marked = dict(pendings[receiver].entries)
    for gone in deletes:  # marked in the same commit, as a copy is: a restore before the archives is a conflict
        marked[gone.path] = {"from": gone.expected, "to": None, "base": _archived(archive_candidate(gone.path, *archived))}
    files, _ = bookkeeping.render_files("pending", winner, pair, marked, session.ARCHIVE_LIMIT)
    bookkeeping.stage(txn, bookkeeping.changes(store, files, pendings[receiver].files))
    try:
        txn.check()
    except (StaleWrite, *PER_PATH_ERRORS) as error:
        raise ResolveRefused(f"{path} cannot be deleted on {receiver}: {error}") from error
    try:
        with _locked(*stores.values()):
            if semantic_plan is not None:
                stale = semantic.changed(semantic_plan, [], {}, deletes)
                if stale is not None:
                    raise ResolveRefused(stale)
            _unchanged_since_scan(stores, receiver, winner, {gone.path: gone.expected for gone in deletes})
            again = deletion.still_needed(store, {}, {}, paths)  # anything written there since the scan
            if again:
                what, why = min(again.items())
                raise ResolveRefused(f"{what} cannot be deleted on {receiver} (delete_dependency): {why}; "
                                     "resolve or delete that first")
            _end_deliveries(stores, other, pair, paths)
            _commit_holds(store, receiver, deletion.holds_state(
                store, kept_record.read_keeps(store, winner, pair), receiver, winner, pair, deletes))
            deletion.confirm_with_peer(stores[winner], [gone.path for gone in deletes])
            txn.commit(handles[receiver], dict(approvals.get(receiver, {})))
    except WriteDenied as error:  # nothing was written: the grant refuses it, like any other refusal
        raise ResolveRefused(f"{path} cannot be deleted on {receiver}: {error}") from error
    for gone in deletes:
        for where, tag in ((gone.hold, gone.expected), (gone.path, None)):
            try:
                found = store.read_exact(where)
            except NameCollision:  # a look-alike where the record was is not "gone"
                found = b"" if tag is None else None
            if (None if found is None else etag(found)) != tag:
                raise SyncInterrupted(f"verification failed on {receiver}: {where} does not hold what the "
                                      "deletion left")
    _settle(stores, other, pair, {gone.path: ("deleted", gone.expected) for gone in deletes})
    return receiver


def _unchanged_since_scan(stores: Mapping[str, LibraryStore], receiver: str, winner: str,
                          held: Mapping[str, str]) -> None:
    """Under the pair's locks, before anything of a deletion is written (028): the receiver still
    holds each version it deletes and the winner still lacks each path. A record written again on
    the winner since the scan is a new version there: deleting it here and archiving the tombstone
    would make it ``resurrected`` at the next sync, so the resolve is refused and the conflict stays.

    A mirror of a device on the other end of a connection (``peersync``) reads as its snapshot, so
    that device confirms itself, under its own lock, just before the deletion commits
    (``confirm_absent``)."""
    for device, wanted in ((receiver, dict(held)), (winner, dict.fromkeys(held))):
        for path, tag in wanted.items():
            try:
                found = stores[device].read_exact(path)
            except NameCollision:  # a look-alike where the record was (or was not) is a change
                found = b""
            if (None if found is None else etag(found)) != tag:
                raise ResolveRefused(f"{path} changed on {device} since the conflict was reported")


def _settle(stores: Mapping[str, LibraryStore], other: Mapping[str, str], pair: tuple[str, str],
            settled: Mapping[str, tuple[str, str]]) -> None:
    """After the receiver's verified data commit: both archives record ``settled`` (an agreement or a
    tombstone), each kept-version record forgets the conflicts it ended, and each marker drops them."""
    resolved = list(settled)
    for device in reversed(pair):
        store = stores[device]
        archive = _archive(store, other[device], pair)
        if archive.state != "valid":  # damaged since the check: never rebuild it from nothing
            raise SyncInterrupted(f"the archive on {device} changed during resolve")
        entries = {**archive.entries, **settled}
        files, _ = bookkeeping.render_files("archive", other[device], pair, entries, session.ARCHIVE_LIMIT)
        states = bookkeeping.changes(store, files, archive.files)
        # the conflicts this resolve ended take their kept-version entries with them (028): a dismissal
        # never outlives its conflict, even before the next sync completes
        record = kept_record.without(kept_record.read_keeps(store, other[device], pair), other[device], pair, resolved,
                                     standing=False)  # the data landed and was verified: the conflict ends
        if record is not None:
            states.append(record)
        if states:
            writes = store.transaction()
            bookkeeping.stage(writes, states)
            _commit_state(writes, device)
    for device in reversed(pair):
        store = stores[device]
        pending = _pending(store, other[device], pair)
        if pending.state != "valid" or not set(resolved) & set(pending.entries):
            continue
        files, _ = bookkeeping.render_files("pending", other[device], pair, {
            key: value for key, value in pending.entries.items() if key not in resolved}, session.ARCHIVE_LIMIT)
        writes = store.transaction()
        bookkeeping.stage(writes, bookkeeping.changes(store, files, pending.files))
        _commit_state(writes, device)


def _end_deliveries(stores: Mapping[str, LibraryStore], other: Mapping[str, str], pair: tuple[str, str],
                    resolved: list[str]) -> None:
    """Take the conflicts this resolve ends out of conflict in both devices' kept-version records
    (``keeps.without``), each in a commit of its own **before** anything of the resolve is written (028).

    Only the receiver's data commit writes a pending marker, so after a crash between that commit
    and the archive steps the winner's own archive, marker and record still read as the open
    conflict: its kept copy of the receiver's former version (perhaps the only copy once the
    receiver holds the winner's) would be dismissable. Cleared first, it never is. If the resolve
    then stops, the conflict stays open with those deliveries unrecorded: that only fails closed. Each
    path's ``open`` stays: the conflict ends only in the archive steps, after the data commit landed."""
    for device in reversed(pair):
        state = kept_record.without(kept_record.read_keeps(stores[device], other[device], pair),
                                    other[device], pair, resolved, standing=True)  # it ends after the data
        if state is not None:
            writes = stores[device].transaction()
            bookkeeping.stage(writes, [state])
            try:
                writes.commit(None)
            except (StaleWrite, WriteConflict) as error:  # nothing of the resolve is written yet
                raise SyncInterrupted(f"the kept-version record on {device} changed during resolve; "
                                      f"resolve again: {error}") from error


def _record_hold(store: LibraryStore, receiver: str, peer: str, pair: tuple[str, str], path: str, tag: str) -> None:
    """Record ``tag`` as held for ``path`` in the pair's kept-version record, and as delivered by no other
    pair, in a commit of its own that lands **before** resolve's data commit (028).

    Neither a peer's sync nor ``dismiss`` may ever take this device's own version (perhaps its only
    copy) for a peer's delivered one. Staged inside the data commit, the record would be ``.sync``
    state that 010's recovery may drop (a staged file gone or damaged) while it finishes the hold and
    the chosen version: the old record would then still list a slot the hold reused as delivered. Written
    first, the hold's provenance no longer depends on how that commit is recovered. If the data commit
    never lands, the record holds bytes resolve did not take: that fails closed (a held version is
    never dismissable), and a sync drops the entry once no slot holds those bytes."""
    held = kept_record.with_held(kept_record.read_keeps(store, peer, pair), peer, pair, path, tag)
    # the hold may reuse another pair's slot. Over the transport the mirror holds this pair's record
    # alone, so the serving device drops the bytes from its other pairs' records itself, likewise
    # in a commit before its data commit (``peersync.replay``): a peer may write none of them
    _commit_holds(store, receiver, [*([] if held is None else [held]),
                                    *kept_record.not_delivered_elsewhere(store, receiver, peer, path, tag)])


def _commit_holds(store: LibraryStore, receiver: str, states: list[kept_record.State]) -> None:
    """``_record_hold``'s commit of its own, before the data commit; a race stops the resolve unwritten."""
    if states:
        writes = store.transaction()
        bookkeeping.stage(writes, states)
        try:
            writes.commit(None)
        except (StaleWrite, WriteConflict) as error:  # nothing of the resolve is written yet
            raise SyncInterrupted(f"the kept-version records on {receiver} changed during resolve; "
                                  f"resolve again: {error}") from error


def _verified(store: LibraryStore, path: str, device: str) -> str:
    """A blob's etag after hashing it; ``ResolveRefused`` if it is corrupt or unreadable."""
    try:
        return store.verify_blob(path)
    except (StoreError, OSError, ValueError) as error:
        raise ResolveRefused(f"{path} is not a readable, intact blob on {device}: {error}") from error


def _resolve_art(stores: Mapping[str, LibraryStore], scans: Mapping[str, CanonicalScan], winner: str, receiver: str,
                 path: str, data: bytes) -> None:
    """``resolve`` delivers an image object or placement only where sync would copy it (``art_needs``):
    every file it needs identical on both devices and blocked on neither (blobs hashed on the
    receiver), every owner or subject it needs present on the receiver, and every source it belongs
    to or shows a picture of admitted by ``load()`` on both devices (each store's cached
    ``excluded_sources``, read now, as a sync's plan reads it)."""
    needs = art_needs(path, data, scans[winner].files, scans[winner].blobs,  # type: ignore[attr-defined]
                      stores[winner].excluded_sources())

    def held(where: str) -> bool:
        return any(scans[device].blocked_reason(where) is not None for device in scans)

    def tag(device: str, where: str) -> str | None:
        if where in scans[device].blobs:  # type: ignore[attr-defined]
            return _verified(stores[device], where, device) if device == receiver else _blob_etag(where)
        found = scans[device].files.get(where)
        return None if found is None else etag(found)
    here = _campaigns_with_state(scans[receiver].files)
    why = art_unmet(needs, held, lambda where: tag(receiver, where), lambda where: tag(winner, where), here, receiver,
                    stores[receiver].excluded_sources())
    if why:
        raise ResolveRefused(f"{path} cannot be resolved on {receiver} yet: {why}; sync or resolve those first")


def _knowledge_log_copies(scans: Mapping[str, CanonicalScan], winner: str, receiver: str, path: str) -> list[str]:
    """What resolving one knowledge path delivers: every knowledge record of its campaign that the
    winner holds and the receiver lacks (020 writes records and their batch as one unit), never a
    replacement. Two logs that diverged (a path both hold with different bytes) cannot be merged, and
    neither can two whose union would not read whole (028's merge check, as a sync makes it)."""
    if scans[receiver].files.get(path) is not None:
        raise ResolveRefused(f"{path} is a create-only knowledge record both devices hold differently: two "
                             "devices' knowledge logs cannot be merged yet. If one copy was edited by hand, "
                             "delete that copy, sync, and resolve the resulting deleted conflict")
    campaign = _knowledge_campaign(path)
    unknown = _unknown_logs(scans.values())
    if campaign in unknown or "*" in unknown:
        raise ResolveRefused(f"the knowledge log of campaign {campaign} cannot be seen whole on both devices "
                             "(a folder is unreadable or spelled differently); fix it first")
    log = sorted({candidate for scan in scans.values() for candidate in (*scan.files, *scan.blocked)
                  if _knowledge_campaign(candidate) == campaign})
    copies = []
    for candidate in log:
        if any(scan.blocked_reason(candidate) is not None for scan in scans.values()):
            raise ResolveRefused(f"{candidate}, in the same knowledge log, is blocked; fix it first")
        theirs, ours = scans[winner].files.get(candidate), scans[receiver].files.get(candidate)
        if theirs is not None and ours is not None and theirs != ours:
            raise ResolveRefused(f"{candidate} differs between the devices: their knowledge logs diverged and "
                                 "cannot be merged yet")
        if theirs is not None and ours is None:
            copies.append(candidate)
    if copies and any(scans[winner].files.get(candidate) is None and scans[receiver].files.get(candidate) is not None
                      for candidate in log):  # the receiver ends with both devices' appends: a merge (028)
        why = merge.merge_refusal(campaign, (scans[winner], scans[receiver]))  # type: ignore[arg-type]
        if why is not None:
            raise ResolveRefused(f"the two devices' knowledge logs of campaign {campaign} cannot be merged: {why}")
    return copies


def _commit_state(txn, device: str) -> None:  # type: ignore[no-untyped-def]
    """A trusted ``.sync`` commit after resolve's data landed; a race is ``SyncInterrupted`` (the next
    sync sees equal bytes and records the agreement)."""
    try:
        txn.commit(None)
    except (StaleWrite, WriteConflict) as error:
        raise SyncInterrupted(f"the sync state on {device} changed during resolve: {error}") from error


__all__ = ["resolve"]
