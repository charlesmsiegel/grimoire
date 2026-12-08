"""The ``turns/`` family over one open ``LibraryStore`` (035): read a chat's turns, create one, update one.

A turn is created once (create-only, so two posts can never both become turn n) and then changed only by
compare-and-swap against the etag it was read at. A turn file that cannot be read or decoded makes the
chat's turns incomplete: every write to that chat is refused (``turns_unreadable``) rather than renumber
or overwrite history it cannot see. Two devices' turns of one number make it forked (028's turn merge,
``grimoire.scene.branches``): ``choose`` sets the other branches aside, and play goes on.

Reading a chat's history is the runner's main cost (048): every call reads it once, and every write reads it
again under the lock. So only this chat's files are read (a file named as another chat's turn is skipped),
and a file whose bytes are unchanged since this library last read it (the same content etag) is not decoded
again. Every file is still read and hashed on every call, so a change made by another program, a sync or a
hand copy is seen at once; what is reused is a function of the path and the bytes alone.
"""

from __future__ import annotations

import copy
import json
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from types import MappingProxyType

from grimoire.core.identity import ChatRef, InstanceRef, TurnRef
from grimoire.scene import (
    Fork, SceneRefused, SetAside, TurnRecord, arrange, parse_turn_id, turn_from_payload, turn_id, turn_schema,
    turn_to_payload,
)
from grimoire.scene.branches import is_mine, tag_for
from grimoire.store import (
    CampaignRecords, InvalidEnvelope, LibraryStore, ScopeRecord, StaleWrite, StoredScopeRecord, StoreError,
    TakenIdsUnlisted,
)
from grimoire.store.envelope import scope_record_document
from grimoire.store.jsonfmt import MAX_FILE_BYTES, render, thaw
from grimoire.store.layout import CAMPAIGNS, TURNS, address_parts
from grimoire.store.replica import parse_exact
from grimoire.peersync.pairing import pairing_ended
from grimoire.sync.turns import open_conflicts

#: The most bytes a turn file may take: the store's cap on any file it reads back. ``write`` refuses a turn past it
#: ``turn_too_large`` before anything is written; ``size`` measures a turn against it.
MAX_TURN_BYTES = MAX_FILE_BYTES


@dataclass(frozen=True)
class StoredTurn:
    """A turn as stored: its record, the etag it was read at, and its envelope's attribution and unknown
    fields, which a rewrite keeps."""

    record: TurnRecord
    etag: str
    owner: str | None = None
    extra: Mapping[str, object] = field(default_factory=lambda: MappingProxyType({}))
    # The play snapshot's authorization for this operation, never written into the stored turn.
    cast_revision: str | None = field(default=None, compare=False, repr=False)


#: How many chats' decoded turns one library keeps between reads (048); a chat read after it fell out decodes again.
CACHED_CHATS = 16


@dataclass(frozen=True)
class TurnReads:
    """What one read of a chat's history cost (048): the chat's turn files found (each one readable is read
    and hashed; a link or an oversized file is counted but refused unread), how many records were decoded, and
    how many were reused unchanged from this library's previous read."""

    files: int = 0
    decoded: int = 0
    reused: int = 0


@dataclass(frozen=True)
class ChatTurns:
    """One chat's turns in order, and the problems that make the list incomplete (paths and reasons).

    ``turns`` is the chat's line as play reads it: up to its first fork, then every branch not set aside (028).
    ``set_aside`` holds the turns a choice set aside (kept, heard by no one); ``fork`` the first fork, if any.
    ``reads`` says what reading them cost (048); it is not part of the history and is never compared.
    """

    chat: ChatRef
    turns: tuple[StoredTurn, ...]
    problems: tuple[tuple[str, str], ...]
    set_aside: tuple[StoredTurn, ...] = ()
    fork: Fork | None = None
    #: turns of this chat in a sync conflict no ``resolve`` has ended (``CONFLICT_RECORDS`` when this device's
    #: records of them cannot be read), and the players whose pause another device's kept version holds
    conflicted: tuple[str, ...] = ()
    kept_pauses: tuple[str, ...] = ()
    reads: TurnReads = field(default=TurnReads(), compare=False, repr=False)

    @property
    def complete(self) -> bool:
        return not self.problems

    @property
    def last(self) -> StoredTurn | None:
        return self.turns[-1] if self.turns else None

    def records(self) -> tuple[TurnRecord, ...]:
        return tuple(stored.record for stored in self.turns)

    @property
    def paused(self) -> bool:
        """Play waits: a pause stands on a turn of the chat, or on another device's version of one kept here
        while their sync conflict stands (so both devices show it, 016)."""
        return bool(self.pauses or self.kept_pauses)

    @property
    def pauses(self) -> tuple[StoredTurn, ...]:
        """Every turn that holds an open pause, on the line or set aside (016's pause is a safety tool: a turn a
        fork choice set aside keeps its pause, so a merge never lifts one, 028). Play waits while any stands."""
        return tuple(stored for stored in (*self.turns, *self.set_aside) if stored.record.paused)

    def etags(self) -> dict[str, str]:
        return {stored.record.turn_id: stored.etag for stored in (*self.turns, *self.set_aside)}


#: ``ChatTurns.conflicted`` when this device's kept-version records cannot be read: any turn may be in conflict
CONFLICT_RECORDS = "<sync records unreadable>"


def _parsed(path: str, data: bytes):  # type: ignore[no-untyped-def]
    try:
        return parse_exact(tuple(path.split("/")), data)
    except (StoreError, ValueError):
        return None


def _chat_of(turn_id: str) -> str:
    return turn_id.rsplit(".", 1)[0]


def _another_chats(name: str, chat: ChatRef) -> bool:
    """Whether a file name in ``turns/`` spells another chat's turn (``<other chat>.<6 digits>[-<device>].json``).
    Such a file is never read for ``chat``: whatever it holds, ``turns`` would drop it (a record of another chat,
    or a problem ``_other_chat`` leaves out). Any other name is read, and counts against every chat."""
    if not name.endswith(".json"):
        return False
    parsed = parse_turn_id(name[:-len(".json")])
    return parsed is not None and parsed[0] != chat.chat_id


def _handed(turn: TurnRecord | str) -> TurnRecord | str:
    """A decoded turn as handed to a caller: its own copy of ``extras`` (the one mutable field; its values are
    frozen payload values), so a change a caller makes without writing it never reaches what this library
    reuses on its next read."""
    if not isinstance(turn, TurnRecord):
        return turn
    handed = copy.copy(turn)
    object.__setattr__(handed, "extras", dict(turn.extras))  # an empty dict is as mutable as a full one
    return handed


def _other_chat(path: str, chat: ChatRef) -> bool:
    """Whether an unreadable file is plainly another chat's turn (``<other chat>.<6 digits>[-<device>].json``).
    Anything else (the folder itself, a name that does not parse) counts against every chat: fail closed."""
    name = path.rsplit("/", 1)[-1]
    if "/turns/" not in path or not name.endswith(".json"):
        return False
    parsed = parse_turn_id(name[:-len(".json")])
    return parsed is not None and parsed[0] != chat.chat_id


class SceneLibrary:
    """Turn records of one open library. ``handle`` must be able to write ``campaigns/``."""

    def __init__(self, store: LibraryStore, handle: object, *, owner: str | None = None) -> None:
        self.store = store
        self.handle = handle
        self.owner = owner
        # Per chat: each turn's address -> (the stored record last read from its file, its decoded turn or the
        # reason it could not be decoded). Replaced whole on every read, so a file gone from the folder is forgotten;
        # only the chats read most recently are kept, so a long-lived library never holds every chat it has seen.
        self._read_cache: dict[ChatRef, dict[TurnRef, tuple[StoredScopeRecord, TurnRecord | str]]] = {}
        self._cache_lock = threading.Lock()

    def _read(self, chat: ChatRef) -> tuple[CampaignRecords, list[tuple[object, StoredScopeRecord, TurnRecord | str]],
                                            TurnReads]:
        """This chat's turn files as stored (records and problems, others' files skipped) and each record of this
        chat with its decoded turn, reusing what the previous read decoded from the same bytes."""
        with self._cache_lock:
            previous = self._read_cache.get(chat, {})
        found = self.store.campaign_turns(chat.campaign_id, skip=lambda name: _another_chats(name, chat),
                                          known={ref: entry[0] for ref, entry in previous.items()})
        entries, current, decoded, reused = [], {}, 0, 0
        for ref, stored in found.records.items():
            if _chat_of(ref.turn_id) != chat.chat_id:
                continue
            entry = previous.get(ref)
            if entry is not None and entry[0] is stored:  # the same bytes as last time: the same turn
                turn = entry[1]
                reused += 1
            else:
                try:
                    turn = turn_from_payload(ref, stored.record.schema, stored.record.payload)
                except SceneRefused as error:
                    turn = error.reason
                decoded += 1
            current[ref] = (stored, turn)
            entries.append((ref, stored, _handed(turn)))
        with self._cache_lock:
            self._read_cache.pop(chat, None)
            self._read_cache[chat] = current  # newest last
            while len(self._read_cache) > CACHED_CHATS:
                del self._read_cache[next(iter(self._read_cache))]
        reads = TurnReads(len(found.records) + sum(1 for problem in found.problems if problem.path.endswith(".json")),
                          decoded, reused)
        return found, entries, reads

    def turns(self, chat: ChatRef) -> ChatTurns:
        return self._view(chat, *self._read(chat))

    def _view(self, chat: ChatRef, found: CampaignRecords, entries: list[tuple[object, StoredScopeRecord,
                                                                                 TurnRecord | str]],
              reads: TurnReads) -> ChatTurns:
        problems = [(problem.path, problem.code) for problem in found.problems if not _other_chat(problem.path, chat)]
        turns = []
        for ref, stored, record in entries:
            if isinstance(record, str):
                problems.append((str(ref), record))
                continue
            turns.append(StoredTurn(record, stored.etag, stored.record.owner, stored.record.extra))
        by_id = {stored.record.turn_id: stored for stored in turns}
        lineage = arrange(stored.record for stored in turns)  # in one order on every device
        if lineage.fork is not None:
            # two devices' turn n after one turn (sync brought both): both are kept and read, never one silently
            # dropped, and every write waits until someone chooses which goes on (``choose``)
            problems.append((str(chat), "turn_fork"))
        if lineage.orphans:  # a turn whose predecessor is missing or cannot be told
            problems.append((str(chat), "turn_gap"))
        own = [*("/".join(address_parts(ref)) for ref in found.records if _chat_of(ref.turn_id) == chat.chat_id),
               *(path for path, _ in problems if "/" in path)]
        conflicted, kept_pauses = self._conflicts(chat, own)
        return ChatTurns(chat, tuple(by_id[turn.turn_id] for turn in lineage.line), tuple(sorted(problems)),
                         tuple(by_id[turn.turn_id] for turn in lineage.set_aside), lineage.fork, conflicted,
                         kept_pauses, reads)

    def _conflicts(self, chat: ChatRef, paths: list[str]) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """This chat's turns that sync left in a keep-both conflict (019), and who paused in another device's
        version kept beside one. Each device reads its own version until the conflict is resolved, so a pause,
        a take or a choice the other made is unseen here: no play write goes on meanwhile (``turn_conflict``)."""
        found, complete = open_conflicts(self.store, f"{CAMPAIGNS}/{chat.campaign_id}/{TURNS}", paths,
                                         ended=lambda peer: pairing_ended(self.store, peer))
        conflicted, pausers = [] if complete else [CONFLICT_RECORDS], []
        for path, kept in found.items():
            name = path.rsplit("/", 1)[-1].removesuffix(".json")
            if _chat_of(name) != chat.chat_id:
                continue
            conflicted.append(name)
            for data in kept:
                payload = getattr(_parsed(path, data), "payload", None)
                if isinstance(payload, Mapping) and payload.get("paused") is True:
                    pausers.append(str(payload.get("paused_by")))
        return tuple(sorted(conflicted)), tuple(sorted(set(pausers)))

    def fork_problems(self, turns: ChatTurns) -> list[tuple[str, str]]:
        """``("turn_fork", <which turns, which devices, from which number>)`` for a forked chat, else nothing."""
        if turns.fork is None:
            return []
        try:
            own = self.device()
        except SceneRefused:  # a damaged identity: no branch is called this device's
            return [("turn_fork", turns.fork.describe())]
        replays = len(turns.turns) + len(turns.set_aside)
        return [("turn_fork", turns.fork.describe(lambda device: is_mine(own, device, replays)))]

    def tag_for(self, turns: ChatTurns, number: int) -> str | None:
        """The device tag a new turn ``number`` of ``turns.chat`` takes here: this library's own (``device``), or,
        where this device's turn ``number`` is set aside (it chose another device's branch), the first free
        replay tag (``grimoire.scene.branches.replay_tag``), so a turn id is never used twice."""
        taken = [stored.record.turn_id for stored in (*turns.turns, *turns.set_aside)]
        return tag_for(self.device(), taken, lambda tag: turn_id(turns.chat, number, tag))

    def device(self) -> str | None:
        """This library's device tag for new turns (028's ``device_tag``, without its ``-``), or ``None`` for a
        library that was never given a device identity. A damaged identity refuses (``device_identity``), so it
        never quietly brings back ids that collide across devices."""
        from grimoire.chatstore import DeviceIdentityUnusable, device_tag  # chatstore imports this package
        try:
            tag = device_tag(self.store)
        except DeviceIdentityUnusable as error:
            raise SceneRefused("device_identity", str(error)[:200]) from None
        return tag[1:] or None

    def write(self, record: TurnRecord, base: StoredTurn | None, *, after: StoredTurn | None = None,
              last: bool = False, unpaused: bool = False, landing: bool = False,
              before_commit: Callable[[], None] | None = None, on_commit: Callable[[], None] | None = None) -> StoredTurn:
        """Create (``base=None``) or compare-and-swap one turn over ``base``, as read; the turn as now stored.

        A rewrite keeps ``base``'s envelope owner and unknown fields. ``after`` is the chat's previous turn as
        the caller read it: a new turn is created only while that turn is unchanged (a pause written on it
        meanwhile refuses the create), so no turn is ever played over a change it did not see. ``last`` writes
        only while no later turn of the chat exists (a pause belongs on the turn play would go on from).
        ``before_commit`` runs under the store lock just before the commit point (the runner re-checks its
        fence there): raising from it writes nothing. ``on_commit`` runs under the same lock once the write
        has committed (the runner claims its fence there, so publishing a run and claiming are one step).
        ``unpaused`` (implied by a create) writes only while no pause stands (016: play never goes on over one),
        and no write but a pause goes on while a turn of the chat is in a sync conflict (``turn_conflict``). Such a
        write over an existing turn also needs that turn still on the chat's line: one a fork choice set aside
        since it was read is never played on (028). ``landing`` (the runner's finished take, written over its own
        running take) checks nothing of the chat: a run already in flight always lands, wherever a fork, a choice,
        a conflict or a pause put its turn since, so its calls' usage is never lost; only ``base`` must hold.
        A turn whose file would be over ``MAX_TURN_BYTES`` is refused ``turn_too_large`` before any check or hook
        runs, landing or not: the store would write no file a reader refuses.
        """
        envelope = self._envelope(record, base)
        if self._bytes(envelope, base) > MAX_TURN_BYTES:  # a file no reader accepts: refused before anything
            raise SceneRefused("turn_too_large", f"turn {record.turn_id} would be larger than a turn file may be")
        with self.store.lock:
            if not landing:
                self._admits(record, base, after=after, last=last, unpaused=unpaused)
            if before_commit is not None:
                before_commit()
            txn = self.store.transaction()
            txn.put(envelope, None if base is None else base.etag)
            try:
                result = txn.commit(self.handle)
            except StaleWrite:
                raise SceneRefused("turn_changed", "the turn changed since it was read; read it again") from None
            if on_commit is not None:
                on_commit()
        etag = result.etags["/".join(address_parts(record.ref))]
        return StoredTurn(record, etag, envelope.owner, envelope.extra)

    def size(self, record: TurnRecord, base: StoredTurn | None = None) -> int:
        """The bytes ``record``'s turn file would take if written over ``base``, as the store renders it, even past
        what a reader accepts (``MAX_TURN_BYTES``); ``write`` refuses such a turn ``turn_too_large``. 0 for a turn the
        store cannot render at all for another reason: its write then fails as the store says."""
        return self._bytes(self._envelope(record, base), base)

    def _envelope(self, record: TurnRecord, base: StoredTurn | None) -> ScopeRecord:
        payload = turn_to_payload(record)
        if base is None:
            return ScopeRecord(record.ref, turn_schema(record), payload, owner=self.owner)
        return ScopeRecord(record.ref, turn_schema(record), payload, owner=base.owner, extra=base.extra)

    @staticmethod
    def _bytes(envelope: ScopeRecord, base: StoredTurn | None) -> int:
        document = scope_record_document(envelope, None if base is None else base.etag)
        try:
            return len(render(document))
        except InvalidEnvelope:
            # over the cap, or not writable at all: measure it the way ``render`` does, else let the write say why
            try:
                text = json.dumps(thaw(document), sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False)
                size = len((text + "\n").encode("utf-8"))
            except (ValueError, TypeError, RecursionError, UnicodeEncodeError):
                return 0
            return size if size > MAX_TURN_BYTES else 0

    def _admits(self, record: TurnRecord, base: StoredTurn | None, *, after: StoredTurn | None, last: bool,
                unpaused: bool) -> None:
        """``write``'s checks of the chat as it now stands, under the store lock: refuses, or returns."""
        view = self.turns(record.chat)  # one read (048: this chat's files, unchanged ones not decoded again)
        line = view.turns  # turns set aside take no number (028)
        if view.conflicted and not (last and record.paused):
            raise SceneRefused("turn_conflict", "a turn of this chat is in a sync conflict; resolve it first")
        if (unpaused or base is None) and view.paused:  # a pause written meanwhile, here or by sync
            raise SceneRefused("turn_changed", "play was paused since the chat was read; read it again")
        if view.problems:
            # a file of this chat that cannot be read (a peer's newer turn, say) or a fork arrived since the
            # caller read the chat: no turn is created or paused over what this version cannot see
            raise SceneRefused("turn_changed", "the chat's turns changed since they were read; read them again")
        if base is None:
            if any(stored.record.number == record.number for stored in line):
                # this library already holds turn n under another device's tag (made before identify)
                raise SceneRefused("turn_changed", "this turn was played since it was read; read it again")
            if record.device != self.tag_for(view, record.number):
                # identified (or re-identified) since the turn was planned, or its id was taken meanwhile
                raise SceneRefused("turn_changed", "this library's device identity changed; read it again")
            if record.follows is not None and (view.fork is not None or view.last is None
                                               or view.last.record.turn_id != record.follows):
                raise SceneRefused("turn_changed", "the chat's line changed since it was read; read it again")
        elif unpaused and not any(stored.record.ref == base.record.ref for stored in line):
            # a fork choice set this turn aside since it was read (its file unchanged): no reply lands where
            # no one hears it
            raise SceneRefused("turn_changed", "this turn was set aside since it was read; read the chat again")
        if last and any(stored.record.number > record.number for stored in line):
            raise SceneRefused("turn_changed", "a later turn was played since this one was read; read it again")
        if after is not None:
            current = next((stored for stored in line if stored.record.ref == after.record.ref), None)
            if current is None or current.etag != after.etag:
                raise SceneRefused("turn_changed", "the chat's last turn changed since it was read; read it again")

    def choose(self, turns: ChatTurns, chosen: str, by: str) -> ChatTurns:
        """028: at the chat's fork, as read in ``turns``, the branch headed by ``chosen`` goes on; the chat's turns
        afterwards. Every other branch head is marked ``set_aside`` (naming ``chosen``) and a mark on ``chosen``
        is cleared, in one commit, each file by compare-and-swap: two devices making the same choice write the
        same bytes. Refused (nothing written): ``not_forked``, ``not_a_branch``, or ``turn_changed`` when any
        turn of the chat changed since ``turns`` was read."""
        fork = turns.fork
        if fork is None:
            raise SceneRefused("not_forked", "this chat is not forked")
        heads = [branch.head for branch in fork.branches]
        if chosen not in heads:
            raise SceneRefused("not_a_branch", "choose the first turn of one of the fork's branches")
        by_id = {stored.record.turn_id: stored for stored in (*turns.turns, *turns.set_aside)}
        changes = []
        for head in heads:
            record = replace(by_id[head].record, set_aside=None if head == chosen else SetAside(chosen, by))
            if record != by_id[head].record:
                changes.append((record, by_id[head]))
        # only marks are written, never the chosen branch: a pause anywhere stays where it is (``pauses``)
        return self._rewrite(turns, changes)

    def resume(self, turns: ChatTurns, by: str, *, owner: bool) -> ChatTurns:
        """016: lift the open pauses ``by`` may lift (its own; every one for the library's ``owner``), on whichever
        turns hold them, line or set aside, in one commit; the chat's turns afterwards. Another player's pause
        stays until they or the owner resume. Refused (nothing written): ``not_paused``, ``not_yours``, or
        ``turn_changed`` when any turn of the chat changed since ``turns`` was read."""
        if not turns.pauses:
            raise SceneRefused("not_paused", "play is not paused")
        lifted = [stored for stored in turns.pauses if owner or stored.record.paused_by == by]
        if not lifted:
            raise SceneRefused("not_yours", "only the player who paused, or the owner, may resume")
        return self._rewrite(turns, [(replace(stored.record, paused=False, paused_by=None), stored)
                                     for stored in lifted])

    def _rewrite(self, turns: ChatTurns, changes: list[tuple[TurnRecord, StoredTurn]]) -> ChatTurns:
        """Rewrite ``changes`` (each a record over the stored turn it replaces) in one commit, each by
        compare-and-swap, only while every turn of the chat is as ``turns`` read it (a pause or a mark landing
        meanwhile, anywhere in the chat, refuses it: ``turn_changed``)."""
        with self.store.lock:
            now = self.turns(turns.chat)
            if now.conflicted:
                raise SceneRefused("turn_conflict", "a turn of this chat is in a sync conflict; resolve it first")
            if now.etags() != turns.etags() or now.problems != turns.problems:
                raise SceneRefused("turn_changed", "the chat's turns changed since they were read; read them again")
            if not changes:
                return now
            txn = self.store.transaction()
            for record, stored in changes:
                txn.put(ScopeRecord(record.ref, turn_schema(record), turn_to_payload(record), owner=stored.owner,
                                    extra=stored.extra), stored.etag)
            try:
                txn.commit(self.handle)
            except StaleWrite:
                raise SceneRefused("turn_changed", "a turn of the chat changed since it was read") from None
            return self.turns(turns.chat)


def turn_instance_ids(store: LibraryStore, campaign_id: str) -> frozenset[str]:
    """Instance ids named by the campaign's turn files (posts, audiences, casts, lines).

    Like 021's ``accepted_instance_ids``, every allocator treats them as taken, so a deleted actor's id never
    goes to another individual that would inherit what it heard. Raw payloads are scanned without decoding,
    and a file the store cannot read raises ``TakenIdsUnlisted`` (fail closed).
    """
    found = store.campaign_turns(campaign_id)
    if found.problems:
        paths = tuple(sorted({problem.path for problem in found.problems}))
        raise TakenIdsUnlisted(f"turn files of {campaign_id} cannot all be read ({', '.join(paths)}), so the "
                               "instance ids they name cannot be reserved", paths)
    taken: set[str] = set()
    for stored in found.records.values():
        _collect(stored.record.payload, campaign_id, taken)
    return frozenset(taken)


def _collect(value: object, campaign_id: str, into: set[str]) -> None:
    if isinstance(value, str):
        try:
            ref = InstanceRef.parse(value)
        except ValueError:
            return
        if ref.campaign_id == campaign_id:
            into.add(ref.instance_id)
    elif isinstance(value, Mapping):
        for item in value.values():
            _collect(item, campaign_id, into)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _collect(item, campaign_id, into)
