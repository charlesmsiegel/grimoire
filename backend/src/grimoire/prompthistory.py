"""An opt-in prompt archive for one app session. Its contents never go to the store."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from hashlib import sha256
import json
from threading import RLock

from grimoire.chats import ChatCodecError, chat_from_payload
from grimoire.core.identity import ChatRef, InstanceRef, TurnRef
from grimoire.peersync.pairing import pairing_ended
from grimoire.scenestore import SceneLibrary, StoredTurn
from grimoire.store import LibraryStore, StoreError
from grimoire.store.layout import address_parts
from grimoire.sync.turns import open_conflicts

MAX_CHATS = 12
MAX_SNAPSHOTS = 24
MAX_SNAPSHOT_BYTES = 128 * 1024


class HistoryRefused(ValueError):
    def __init__(self, reason: str, message: str) -> None:
        self.reason = reason
        super().__init__(message)


def _unavailable() -> HistoryRefused:
    return HistoryRefused("history_unavailable", "History is unavailable for this session or native chat.")


@dataclass(frozen=True, slots=True)
class _Slot:
    creation: str
    ticket: object | None = None


@dataclass(frozen=True, slots=True)
class CaptureRef:
    turn: TurnRef
    take: int
    actor: InstanceRef
    call: str

    def view(self) -> dict:
        return {"turn": str(self.turn), "take": self.take, "actor": str(self.actor), "call": self.call}

    def fingerprint(self, turn: StoredTurn) -> str | None:
        record = turn.record
        if record.ref != self.turn:
            return None
        take = next((item for item in record.takes if item.take == self.take), None)
        if take is None or take.state in ("running", "stale", "superseded", "withdrawn"):
            return None
        stamp = record.plan_turn(self.take)
        call = next((item for item in take.calls if item.status == "accepted"
                     and str(item.call_id(record.chat.campaign_id, stamp)) == self.call), None)
        lines = tuple(line for line in take.lines if line.actor == self.actor and line.state == "shown")
        if call is None or call.actor_id != self.actor.instance_id or len(lines) != 1:
            return None
        line = lines[0]
        fields = (call, line.line_id, line.actor, line.text, line.audience, line.actor_revision, line.voice_profile)
        # Only a digest is held here. The native line and ledger route stay in their own records.
        return sha256(repr(fields).encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class BufferedPrompt:
    ref: CaptureRef
    payload: bytes = field(repr=False)

    @classmethod
    def build(cls, ref: CaptureRef, data: dict) -> BufferedPrompt | None:
        try:
            payload = json.dumps({**data, **ref.view()}, ensure_ascii=False, allow_nan=False,
                                 separators=(",", ":")).encode("utf-8")
        except (ValueError, TypeError, UnicodeError, MemoryError):
            return None
        return cls(ref, payload) if len(payload) <= MAX_SNAPSHOT_BYTES else None


@dataclass(frozen=True, slots=True)
class _Capture:
    revision: str
    fingerprint: str
    payload: bytes = field(repr=False)


class PromptHistory:
    def __init__(self) -> None:
        self._lock = RLock()
        self._library: object | None = None
        self._closed = False
        self._slots: dict[ChatRef, _Slot] = {}
        self._captures: dict[tuple[ChatRef, CaptureRef], _Capture] = {}

    def bind(self, library: object) -> bool:
        with self._lock:
            if self._closed:
                return False
            if self._library is None:
                self._library = library
            return self._library is library

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._library = None
            self._slots.clear()
            self._captures.clear()

    def _forget(self, chat: ChatRef) -> None:
        for key in tuple(self._captures):
            if key[0] == chat:
                del self._captures[key]

    def admit(self, chat: ChatRef, creation: str) -> bool:
        with self._lock:
            if self._closed:
                raise _unavailable()
            current = self._slots.get(chat)
            if current is not None:
                if current.creation == creation:
                    return current.ticket is not None
                self._forget(chat)
                del self._slots[chat]
            if len(self._slots) >= MAX_CHATS:
                disabled = next((ref for ref, slot in self._slots.items() if slot.ticket is None), None)
                if disabled is None:
                    raise HistoryRefused("history_capacity", "Disable capture for a chat before admitting another.")
                del self._slots[disabled]
            self._slots[chat] = _Slot(creation)
            return False

    def configure(self, chat: ChatRef, enabled: bool) -> bool:
        with self._lock:
            slot = self._slots.get(chat)
            if self._closed or slot is None:
                raise _unavailable()
            if enabled:
                if slot.ticket is None:
                    self._slots[chat] = replace(slot, ticket=object())
            else:
                self._slots[chat] = replace(slot, ticket=None)
                self._forget(chat)
            return enabled

    def ticket(self, chat: ChatRef, creation: str) -> object | None:
        with self._lock:
            slot = self._slots.get(chat)
            if not self._closed and slot is not None and slot.creation == creation:
                return slot.ticket
            return None

    def tracks(self, chat: ChatRef, turn: TurnRef) -> bool:
        with self._lock:
            return any(owned == chat and ref.turn == turn for owned, ref in self._captures)

    def advance(self, previous: StoredTurn | None, accepted: StoredTurn, *, verified: bool) -> None:
        """Only a known preceding local revision can extend an already captured turn's lineage."""
        with self._lock:
            for key, old in tuple(self._captures.items()):
                chat, ref = key
                if chat != accepted.record.chat or ref.turn != accepted.record.ref:
                    continue
                if (not verified or previous is None or previous.etag != old.revision
                        or ref.fingerprint(accepted) != old.fingerprint):
                    del self._captures[key]
                else:
                    self._captures[key] = replace(old, revision=accepted.etag)

    def publish(self, chat: ChatRef, creation: str, ticket: object, accepted: StoredTurn,
                prompts: Iterable[BufferedPrompt]) -> None:
        with self._lock:
            if ticket is None or accepted.record.chat != chat or self.ticket(chat, creation) is not ticket:
                return
            for entry in prompts:
                ref = entry.ref
                signature = ref.fingerprint(accepted)
                if signature is None:
                    continue
                key = (chat, ref)
                if key in self._captures:
                    continue
                if len(self._captures) >= MAX_SNAPSHOTS:
                    del self._captures[next(iter(self._captures))]
                self._captures[key] = _Capture(accepted.etag, signature, entry.payload)

    def project(self, chat: ChatRef, creation: str, ticket: object | None, turns: Mapping[TurnRef, StoredTurn],
                ref: CaptureRef | None = None) -> dict:
        with self._lock:
            enabled = ticket is not None and self.ticket(chat, creation) is ticket
            snapshots: list[dict] = []
            if enabled:
                for key, entry in tuple(self._captures.items()):
                    owner, captured = key
                    if owner != chat:
                        continue
                    current = turns.get(captured.turn)
                    if current is None:
                        continue
                    if current.etag != entry.revision or captured.fingerprint(current) != entry.fingerprint:
                        del self._captures[key]
                        continue
                    if captured == ref:
                        return {"status": "recorded", "snapshot": json.loads(entry.payload)}
                    if ref is None:
                        snapshots.append(captured.view())
            if ref is not None:
                return {"status": "unavailable", "snapshot": None}
            return {"chat": str(chat), "enabled": enabled, "snapshots": list(reversed(snapshots))}


_CURRENT: ContextVar[tuple[object | None, PromptHistory] | None] = ContextVar("prompt_history", default=None)


def history_for(dispatcher: object | None) -> PromptHistory | None:
    """A server's override is addressed to its next dispatcher, until that dispatch begins."""
    current = _CURRENT.get()
    return current[1] if current is not None and current[0] is dispatcher else None


def current_history(store: LibraryStore | None = None) -> PromptHistory | None:
    history = history_for(None)
    return history if history is not None and (store is None or history.bind(store)) else None


@contextmanager
def history_session(history: PromptHistory | None, *, dispatcher: object | None = None):
    token = _CURRENT.set((dispatcher, history) if history is not None else None)
    try:
        yield
    finally:
        _CURRENT.reset(token)


def native_chat_creation(store: LibraryStore, chat: ChatRef) -> str:
    """Read the authorized native identity. The caller holds store.lock across the entire admission."""
    parts = address_parts(chat)
    path = "/".join(parts)
    try:
        held, complete = open_conflicts(store, "/".join(parts[:-1]), (path,),
                                        ended=lambda peer: pairing_ended(store, peer))
        if not complete or path in held:
            raise _unavailable()
        stored = store.read(chat)
        return chat_from_payload(chat, stored.record.schema, stored.record.payload).created_at
    except (OSError, StoreError, ChatCodecError):
        raise _unavailable() from None


def native_turns(scenes: SceneLibrary, chat: ChatRef) -> dict[TurnRef, StoredTurn]:
    """Current active, unheld turn files, read under the same store lock as the chat."""
    try:
        view = scenes.turns(chat)
        if not view.complete or view.fork is not None or view.conflicted:
            return {}
        return {entry.record.ref: entry for entry in view.turns}
    except (OSError, StoreError, ValueError):
        return {}
