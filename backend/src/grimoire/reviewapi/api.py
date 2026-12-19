"""The import, migration and change review API (110): the review UI's ops, as JSON over one open library.

``ReviewApi`` is trusted application code acting for the library's owner, like 044's ``TextApi``. It keeps no
record of its own and writes only through the services that own each write:

- 037's ``CardImporter`` (character, scenario and lorebook cards)
- 036's ``StImporter`` (a SillyTavern chat history)
- 011's ``scan`` (read-only V0.2.1 inventory) and 026's ``plan_import`` (the reviewed apply)
- 042's ``SourceRebase`` (take-or-keep rebase of a campaign actor)
- 043's ``ChangeSetLibrary`` (a reviewed world change set)

Every write is a two-step **proposal**: a ``*.preview`` op plans it and returns the exact bytes of every file
and their digest; ``proposal.apply`` names the proposal and that digest. A preview writes no library file;
the authority records its decision on each staged path in the security audit, as every planner's ask
does. See docs/REVIEW_UI.md.
"""

from __future__ import annotations

import base64
import binascii
import errno
import json
import threading
import uuid
from collections import OrderedDict
from collections.abc import Callable, Mapping
from datetime import datetime, timezone

from grimoire.archaeologystore import MAX_EXPORT_BYTES, StImporter, scan_st_export
from grimoire.archaeologystore import ImportRefused as StRefused
from grimoire.cards import CardError
from grimoire.cardstore import (
    MAX_BATCH_CARDS, MAX_CARD_BYTES, MAX_CARD_PNG_BYTES, MAX_LOREBOOK_FILES, PNG_SIGNATURE, CardImporter, ImportDenied,
    card_facts,
)
from grimoire.changesets import ChangeSetError
from grimoire.changesets import decode as decode_changeset
from grimoire.changesetstore import ChangeSetLibrary
from grimoire.changesetstore.library import ChangeSetConflict
from grimoire.chatstore import ChatLibrary
from grimoire.core.identity import ChatRef, InstanceRef, SourceRef
from grimoire.imagestore.disk import InvalidImage
from grimoire.import_v1 import ImportRefused as V1Refused
from grimoire.import_v1 import Selection, plan_import, read_receipts
from grimoire.library import LibraryPathError
from grimoire.migrate_v1 import ManifestMismatch, NotAV1Library, render_json, scan
from grimoire.migrate_v1._fs import SourceChanged, TooLarge
from grimoire.import_v1.catalog import Catalog
from grimoire.progress import count, phase
from grimoire.rebase import RebaseError
from grimoire.rebasestore import SourceRebase
from grimoire.security import Permission
from grimoire.store import LibraryStore, StaleWrite, StoreError, UnstorableIdentifier
from grimoire.store.errors import WriteDenied
from grimoire.store.import_publication import ImportOperation, review_digest, valid_operation_id
from grimoire.store.layout import classify
from grimoire.textapi import ApiRefused

from .cardbatch import MAX_BATCH_BYTES, MAX_HELD_BATCHES, BatchFile, BatchRefused, plan_cards, scan_cards
from .proposals import Proposal, Proposals, preview_digest
from .views import bounded, file_views, jsonable

#: 038's cap on one picture: a card's portrait may be no larger
MAX_PORTRAIT_BYTES = 32 * 1024 * 1024
#: V1 scans and rebase reviews held at once (each is a few previews' worth); the oldest is dropped past this
MAX_HELD = 4
#: rows of one manifest list shown at once; the rest are counted
MAX_ROWS = 500
V1_FILES_PER_PAGE = 32
V1_SPOOL_BYTES = 8 * 1024 * 1024
MAX_TEXT = 1000

NOT_FOUND = frozenset({"unknown_op", "no_proposal", "no_scan", "no_review", "no_chat", "missing_actor",
                       "no_source", "no_batch"})
BAD_REQUEST = frozenset({
    "invalid_field", "too_large", "invalid_json", "invalid_card", "unsupported_format", "invalid_options",
    "invalid_target", "not_a_card_source", "not_a_v1_library", "unsafe_paths", "unknown_speaker", "role_kind",
    "invalid_selection", "unstorable", "unstorable_id", "invalid_portrait", "unsupported_schema", "invalid_message",
    "invalid_png", "no_embedded_card", "too_many_cards",
})


class ReviewRefused(ApiRefused):
    """One review op could not be done; nothing was written. ``details`` carries what the reviewer needs to
    act on (the stale paths, the conflicts, the paths a handle may not write), never a record's text."""

    def __init__(self, reason: str, message: str = "", status: int | None = None, details: object = None) -> None:
        if status is None:
            status = 404 if reason in NOT_FOUND else 400 if reason in BAD_REQUEST else 409
        super().__init__(reason, message, status)
        self.details = details

    def __reduce__(self) -> tuple[object, ...]:
        return (type(self), (self.reason, str(self), self.status, self.details))

    def to_json(self) -> dict:
        out = super().to_json()
        if self.details is not None:
            out["details"] = self.details
        return out


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _field(args: Mapping[str, object], key: str, kind: type, *, required: bool = True, default=None):  # type: ignore[no-untyped-def]
    value = args.get(key, default)
    if value is None and not required:
        return default
    if type(value) is not kind:
        raise ReviewRefused("invalid_field", f"{key} must be a {kind.__name__}")
    return value


def _text(args: Mapping[str, object], key: str, *, required: bool = True, limit: int = MAX_TEXT) -> str | None:
    value = _field(args, key, str, required=required)
    if value is not None and (not value or len(value) > limit):
        raise ReviewRefused("invalid_field", f"{key} must be nonblank text of at most {limit} characters")
    return value


def _ref(parse: Callable[[str], object], args: Mapping[str, object], key: str, *, required: bool = True):  # type: ignore[no-untyped-def]
    text = _field(args, key, str, required=required)
    if text is None:
        return None
    try:
        return parse(text)
    except (ValueError, TypeError):
        raise ReviewRefused("invalid_field", f"{key} is not a valid reference") from None


def _bytes(args: Mapping[str, object], key: str, limit: int, *, required: bool = True) -> bytes | None:
    """A base64 argument, decoded, at most ``limit`` bytes."""
    text = _field(args, key, str, required=required)
    if text is None:
        return None
    if len(text) > (limit + 2) // 3 * 4 + 4:
        raise ReviewRefused("too_large", f"{key} is larger than {limit} bytes")
    try:
        data = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        raise ReviewRefused("invalid_field", f"{key} must be base64") from None
    if len(data) > limit:
        raise ReviewRefused("too_large", f"{key} is larger than {limit} bytes")
    return data


def _refused(error: Exception, details: object = None) -> ReviewRefused:
    """The service's own reason code; an error that carries none is ``refused``, its kind in ``details``."""
    reason = getattr(error, "reason", None)
    if isinstance(reason, str) and reason:
        return ReviewRefused(reason, str(error), details=details)
    return ReviewRefused("refused", str(error), details={"error": type(error).__name__} if details is None else details)


def _import_io(error: OSError) -> ReviewRefused:
    if error.errno == errno.ENOSPC:
        return ReviewRefused("disk_full", "Free space on the library device and check the import status.")
    return ReviewRefused("import_io", "The library device could not finish the import. Check the import status.")


def _unreadable(error: OSError, what: str) -> ReviewRefused:
    if isinstance(error, FileNotFoundError):
        return ReviewRefused("no_source", f"{what} is not there")
    return ReviewRefused("unreadable_source", f"{what} cannot be read ({type(error).__name__})")


def _stale(error: StaleWrite) -> ReviewRefused:
    return ReviewRefused("stale", "the library changed since this was previewed; nothing was written. Preview "
                         "it again", details=[{"path": path, "reason": reason} for path, reason in error.stale])


class _Held(OrderedDict):
    """A bounded id -> value map; the oldest goes past ``limit``."""

    def __init__(self, limit: int) -> None:
        super().__init__()
        self.limit = limit

    def hold(self, key: str, value: object) -> None:
        self[key] = value
        while len(self) > self.limit:
            self.popitem(last=False)


class _OwnerProposes:
    """037's planner asks its handle to ``propose`` every staged path. Here the owner proposes to
    themselves and approves on this very screen, so a path the owner may ``apply`` may be proposed:
    the answer is the owner's own ``propose`` decision, or failing that their ``apply`` decision for the
    same bytes. Every other ask, and every write (037 writes through the real handle), is the owner's."""

    __slots__ = ("_handle",)

    def __init__(self, handle) -> None:  # type: ignore[no-untyped-def]
        self._handle = handle

    def authorize(self, permission, resource, payload=None, approval_id=None):  # type: ignore[no-untyped-def]
        if permission is Permission.PROPOSE:  # one recorded decision per path: the owner's apply, else propose
            applied = self._handle.authorize(Permission.APPLY, resource, payload, approval_id)
            if applied.allowed:
                return applied
        return self._handle.authorize(permission, resource, payload, approval_id)


class ReviewApi:
    """The review ops on one open library, for its ``owner`` (a ``human:`` principal). ``authority`` is the
    library's durable authority: its trusted owner handle is what every planner and service writes with. Calls
    are serialized: one library, one writer at a time. ``environ`` and ``home`` are what 011's path checks
    read to keep a V1 library and its scan apart from this one (default: this process's)."""

    def __init__(self, store: LibraryStore, authority, *, owner: str,  # type: ignore[no-untyped-def]
                 clock: Callable[[], str] = _utc_now, new_id: Callable[[str], str] | None = None,
                 environ: Mapping[str, str] | None = None, home=None, handle=None, scene_runner=None,
                 actor_entries: Callable[[ChatRef], frozenset[str]] | None = None) -> None:
        self.store = store
        self.authority = authority
        self.owner = owner
        # the app passes its one trusted owner handle (108: an adapter asks for none of its own)
        self.handle = handle if handle is not None else authority.handle_for(owner, trusted=True)
        self._clock = clock
        self._new_id = new_id or (lambda prefix: f"{prefix}-{uuid.uuid4().hex[:16]}")
        self._environ = environ
        self._home = home
        self._scene_runner = scene_runner
        self._actor_entries = actor_entries
        self.proposals = Proposals(new_id=lambda: self._new_id("p"))
        self.scans = _Held(MAX_HELD)
        self.catalog = Catalog(store, home=home, environ=environ, clock=clock)
        self.reviews = _Held(MAX_HELD)
        self.batches = _Held(MAX_HELD_BATCHES)
        self.cards = CardImporter(store, self.handle, owner=owner, clock=clock)
        self.cards.handle = _OwnerProposes(self.handle)  # only its plan-time propose check reads this
        self.histories = StImporter(store, self.handle, clock=clock, owner=owner)
        self.chats = ChatLibrary(store, self.handle, clock=clock, new_id=self._new_id, owner=owner)
        self.rebases = SourceRebase(store, self.handle, clock=clock)
        self.changesets = ChangeSetLibrary(store, self.handle)
        self._lock = threading.RLock()
        self._ops: dict[str, Callable[[Mapping[str, object]], dict]] = {
            "review.capabilities": self._capabilities,
            "v1.catalog_open": self._catalog_open, "v1.catalog_refresh": self._catalog_refresh,
            "v1.catalog_preview": self._catalog_preview, "v1.catalog_reconcile": self._catalog_reconcile,
            "card.inspect": self._card_inspect, "card.preview": self._card_preview,
            "card.batch_scan": self._card_batch_scan, "card.batch_preview": self._card_batch_preview,
            "history.scan": self._history_scan, "history.preview": self._history_preview,
            "v1.scan": self._v1_scan, "v1.preview": self._v1_preview, "v1.receipts": self._v1_receipts,
            "v1.file_coverage": self._v1_file_coverage,
            "v1.reference_files": self._v1_reference_files,
            "v1.status": self._v1_status,
            "rebase.candidates": self._rebase_candidates, "rebase.review": self._rebase_review,
            "rebase.preview": self._rebase_preview,
            "changeset.review": self._changeset_review,
            "proposal.get": self._proposal_get, "proposal.apply": self._proposal_apply,
            "proposal.reject": self._proposal_reject,
        }

    @property
    def ops(self) -> tuple[str, ...]:
        return tuple(self._ops)

    def call(self, op: str, args: Mapping[str, object] | None = None) -> dict:
        """Run one op. ``ReviewRefused`` (an ``ApiRefused``) carries the domain service's own reason."""
        handler = self._ops.get(op)
        if handler is None:
            raise ReviewRefused("unknown_op", f"no op {op!r}")
        if args is not None and not isinstance(args, Mapping):
            raise ReviewRefused("invalid_field", "the arguments must be an object")
        with self._lock:
            return handler(dict(args or {}))

    # -- what this slice can and cannot do ------------------------------------------------------
    def _capabilities(self, args: Mapping[str, object]) -> dict:
        return {
            "ops": list(self._ops),
            "imports": {
                "card": {"formats": ["chara_card_v3", "chara_card_v2", "grimoire.scenario-card/1", "lorebook_v3"],
                         "containers": ["JSON document", "PNG card (a ccv3 or chara text chunk)"],
                         "max_bytes": MAX_CARD_BYTES, "png_max_bytes": MAX_CARD_PNG_BYTES,
                         "portrait_max_bytes": MAX_PORTRAIT_BYTES, "lorebook_files_max": MAX_LOREBOOK_FILES,
                         "batch": {"max_cards": MAX_BATCH_CARDS, "max_bytes": MAX_BATCH_BYTES}},
                "history": {"formats": ["SillyTavern chat export (JSONL)"], "max_bytes": MAX_EXPORT_BYTES},
                "v1": {"formats": ["Grimoire 0.2.1 library folder, read only"]},
            },
            "unavailable": [
                {"feature": "charx_cards", "blocked_by": "037 later milestone",
                 "detail": "CHARX card archives are refused unsupported_format"},
                {"feature": "card_v1_and_world_info", "blocked_by": "037 later milestone",
                 "detail": "Character Card V1 and SillyTavern world info are refused unsupported_format"},
                {"feature": "library_lorebook_on_a_card", "blocked_by": "037 (a card record names one lorebook)",
                 "detail": "a lorebook already in the library is not bound to a card at import; choose it when "
                           "starting a chat"},
                {"feature": "remote_card_art", "blocked_by": "037 (nothing is fetched)",
                 "detail": "remote pictures stay unresolved slots"},
                {"feature": "choose_link_suggestions", "blocked_by": "037 later milestone",
                 "detail": "name-mention suggestions are shown, never linked"},
                {"feature": "persisted_changeset_proposals", "blocked_by": "043 milestone 3",
                 "detail": "a change set is reviewed from its document; pending proposals are not stored"},
                {"feature": "non_actor_rebase", "blocked_by": "042 later milestone",
                 "detail": "a pinned scenario or lorebook moves only by detaching and attaching it again"},
                {"feature": "v1_campaign_sprites", "blocked_by": "026 later milestones",
                 "detail": "listed as not imported in the V1 review"},
            ],
        }

    # -- proposals ------------------------------------------------------------------------------
    def _propose(self, kind: str, preview: Callable[[], dict[str, bytes]], commit: Callable[[], dict], view: dict,
                 *, diffs: Mapping[str, str] | None = None, reject: Callable[[], None] | None = None,
                 authorize: Callable[[], None] | None = None) -> dict:
        if authorize is not None:
            authorize()
        files = file_views(preview(), self._current, diffs)
        return self.proposals.add(kind, preview=preview, commit=commit, view=view, files=files,
                                  reject=reject, authorize=authorize).describe()

    def _current(self, path: str) -> bytes | None:
        return self.store.read_exact(path)

    def _proposal(self, args: Mapping[str, object]):  # type: ignore[no-untyped-def]
        proposal_id = _text(args, "proposal", limit=128)
        proposal = self.proposals.get(proposal_id)  # type: ignore[arg-type]
        if proposal is None:
            raise ReviewRefused("no_proposal", "no such proposal here: it was applied, rejected, dropped or made "
                                "before the app restarted. Preview it again")
        if proposal.authorize is not None:
            proposal.authorize()
        return proposal

    def _proposal_get(self, args: Mapping[str, object]) -> dict:
        proposal = self._proposal(args)
        offset = _field(args, "offset", int, required=False, default=0)
        if offset < 0 or (offset and (proposal.page is None or offset >= proposal.total)):
            raise ReviewRefused("invalid_field", "file offset is outside this review")
        try:
            return proposal.describe(offset)
        except StaleWrite as error:
            self.proposals.drop(proposal.proposal_id)
            raise _stale(error) from None

    def _proposal_apply(self, args: Mapping[str, object]) -> dict:
        """Commit a proposal, only for the digest the reviewer approved, and only while its plan still stages
        exactly those bytes. The domain service re-checks the library under its lock."""
        digest = _text(args, "digest", limit=128)
        key = _text(args, "proposal", limit=128)
        if self.proposals.get(key) is None and valid_operation_id(key):
            done = self.store.import_outcome(key)
            if done is not None:
                if done["digest"] != digest:
                    raise ReviewRefused("stale_approval", "approval digest differs from the completed import")
                return {"proposal": key, "kind": "v1", "state": "applied", "result": done}
        proposal = self._proposal(args)
        if proposal.kind == "v1":
            phase("Checking approved V1 bytes")
        if digest != proposal.digest:
            raise ReviewRefused("stale_approval", "the approval names other bytes than this proposal stages; "
                                "review it again", details={"proposal": proposal.digest})
        if proposal.kind != "v1" and preview_digest(proposal.kind, proposal.preview()) != proposal.digest:
            proposal.state = "failed"
            self.proposals.drop(proposal.proposal_id)
            raise ReviewRefused("stale_approval", "the staged bytes changed since they were shown; preview again")
        try:
            result = proposal.commit()
        except StaleWrite as error:
            proposal.state = "failed"
            self.proposals.drop(proposal.proposal_id)
            raise _stale(error) from None
        except ChangeSetConflict as error:
            proposal.state = "failed"
            self.proposals.drop(proposal.proposal_id)
            raise ReviewRefused("conflict", "the world changed since review; nothing was written",
                                details={"conflicts": jsonable(error.conflicts), "redraft": error.needs_redraft}) \
                from None
        except WriteDenied as error:
            raise ReviewRefused("denied", "the library's authority refused this write; nothing was written",
                                details=jsonable(error.decisions)) from None
        except (OSError, CardError, StRefused, V1Refused, RebaseError, ChangeSetError, StoreError) as error:
            proposal.state = "failed"
            self.proposals.drop(proposal.proposal_id)
            if proposal.kind == "v1":
                cause = error
                while cause is not None:
                    if isinstance(cause, OSError):
                        raise _import_io(cause) from None
                    cause = cause.__cause__
            if isinstance(error, OSError):
                raise
            raise _refused(error) from None
        proposal.state = "applied"
        self.proposals.drop(proposal.proposal_id)
        return {"proposal": proposal.proposal_id, "kind": proposal.kind, "state": "applied", "result": result}

    def _proposal_reject(self, args: Mapping[str, object]) -> dict:
        proposal = self._proposal(args)
        if proposal.reject is not None:
            try:
                proposal.reject()
            except (ChangeSetError, StoreError) as error:
                raise _refused(error) from None
        proposal.state = "rejected"
        self.proposals.drop(proposal.proposal_id)
        return {"proposal": proposal.proposal_id, "kind": proposal.kind, "state": "rejected"}

    # -- 037: cards -----------------------------------------------------------------------------
    def _card_file(self, args: Mapping[str, object], key: str = "card") -> bytes:
        """A card file: a JSON document of at most ``MAX_CARD_BYTES``, or a PNG card of at most
        ``MAX_CARD_PNG_BYTES`` (the picture is the portrait; the card inside it has the JSON limit)."""
        data = _bytes(args, key, MAX_CARD_PNG_BYTES)
        assert data is not None
        if len(data) > MAX_CARD_BYTES and not data.startswith(PNG_SIGNATURE):
            raise ReviewRefused("too_large", f"{key} is larger than {MAX_CARD_BYTES} bytes")
        return data

    def _card_inspect(self, args: Mapping[str, object]) -> dict:
        """What a card file says of itself (037's ``card_facts``): reads no library and proposes nothing."""
        card = self._card_file(args)
        as_scenario = _field(args, "as_scenario", bool, required=False, default=False)
        try:
            return jsonable(card_facts(card, as_scenario=as_scenario))  # type: ignore[return-value]
        except CardError as error:
            raise ReviewRefused(error.reason, str(error), details={"detail": getattr(error, "detail", "")}) \
                from None

    def _card_preview(self, args: Mapping[str, object]) -> dict:
        card = self._card_file(args)
        portrait = _bytes(args, "portrait", MAX_PORTRAIT_BYTES, required=False)
        lorebook = _bytes(args, "lorebook", MAX_CARD_BYTES, required=False)
        origin = _text(args, "origin", required=False)
        target = _text(args, "target", required=False, limit=256)
        as_scenario = _field(args, "as_scenario", bool, required=False, default=False)
        replace_edits = _field(args, "replace_edits", bool, required=False, default=False)
        embedded_lorebook = _field(args, "embedded_lorebook", bool, required=False, default=True)
        update_same_card = _field(args, "update_same_card", bool, required=False, default=False)
        given = _field(args, "lorebooks", list, required=False, default=[])
        if len(given) > MAX_LOREBOOK_FILES:
            raise ReviewRefused("invalid_options", f"a card takes at most {MAX_LOREBOOK_FILES} separate lorebook files")
        lorebooks = [_bytes({"lorebooks": item}, "lorebooks", MAX_CARD_BYTES) for item in given]
        try:
            planned = self.cards.plan(card, origin=origin, target=target, portrait=portrait, lorebook=lorebook,  # type: ignore[arg-type]
                                      as_scenario=as_scenario, replace_edits=replace_edits,
                                      embedded_lorebook=embedded_lorebook, lorebooks=lorebooks,  # type: ignore[arg-type]
                                      update_same_card=update_same_card)
        except CardError as error:
            raise ReviewRefused(error.reason, str(error), details={"detail": getattr(error, "detail", "")}) \
                from None
        except ImportDenied as error:
            raise ReviewRefused("denied", str(error), details=[list(item) for item in error.denied]) from None
        except InvalidImage as error:
            raise ReviewRefused("invalid_portrait", f"the portrait is not a supported picture ({error})",
                                details={"detail": "portrait"}) from None
        except StaleWrite as error:
            raise _stale(error) from None
        except StoreError as error:
            raise _refused(error) from None
        report = planned.report

        def commit() -> dict:
            result = planned.commit(None)
            return {"status": report.status, "source": report.source, "main": str(report.main),
                    "records": [str(ref) for ref in report.records], "written": sorted(result.etags)}

        return self._propose("card", planned.preview, commit, jsonable(report))

    # -- 037: several cards, one review ------------------------------------------------------------
    def _card_batch_scan(self, args: Mapping[str, object]) -> dict:
        """List a batch of card files: what each is and what importing it would do. Proposes nothing; the
        files are held (a bounded few batches) so ``card.batch_preview`` needs no second upload."""
        given = _field(args, "cards", list)
        if not given:
            raise ReviewRefused("invalid_field", "cards must list at least one file")
        if len(given) > MAX_BATCH_CARDS:
            raise ReviewRefused("too_many_cards", f"a batch takes at most {MAX_BATCH_CARDS} cards, and this one has "
                                f"{len(given)}; import the rest in another batch")
        total = 0
        for row in given:
            if not isinstance(row, Mapping) or type(row.get("card")) is not str or \
                    not (row.get("origin") is None or type(row.get("origin")) is str):
                raise ReviewRefused("invalid_field", "each of cards is {card, origin?}: a base64 file and its name")
            total += len(row["card"]) // 4 * 3
        if total > MAX_BATCH_BYTES:
            raise ReviewRefused("too_large", f"the files of a batch may be {MAX_BATCH_BYTES} bytes together, and "
                                "these are more; import them in smaller batches")
        files = []
        for row in given:
            try:
                files.append(BatchFile(row.get("origin"), self._card_file(row)))
            except ReviewRefused as error:  # one file too large or not base64: a refused row, not a refused batch
                files.append(BatchFile(row.get("origin"), None, (error.reason, str(error))))
        try:
            scanned = scan_cards(self.cards, files)
        except ImportDenied as error:
            raise ReviewRefused("denied", str(error), details=[list(item) for item in error.denied]) from None
        except StaleWrite as error:
            raise _stale(error) from None
        batch_id = self._new_id("batch")
        self.batches.hold(batch_id, scanned)
        return {"batch": batch_id, **scanned.view()}

    def _card_batch_preview(self, args: Mapping[str, object]) -> dict:
        """One proposal for the chosen cards of a scanned batch: every file of every card under one digest,
        committed as one store transaction."""
        batch_id = _text(args, "batch", limit=128)
        scanned = self.batches.get(batch_id)
        if scanned is None:
            raise ReviewRefused("no_batch", "no such batch here: it was dropped or made before the app restarted. "
                                "Choose the files again")
        include = _field(args, "include", list)
        if not all(type(item) is int for item in include):
            raise ReviewRefused("invalid_field", "include lists the batch's files by number")
        try:
            planned, view = plan_cards(self.cards, scanned, include)
        except BatchRefused as error:
            raise ReviewRefused(error.reason, str(error), details=error.details) from None
        except ImportDenied as error:
            raise ReviewRefused("denied", str(error), details=[list(item) for item in error.denied]) from None
        except InvalidImage as error:
            raise ReviewRefused("invalid_portrait", f"a card's picture is not a supported picture ({error})") from None
        except StaleWrite as error:
            raise _stale(error) from None
        except StoreError as error:
            raise _refused(error) from None

        def commit() -> dict:
            result = planned.commit(None)
            return {"cards": [{"origin": row["origin"], "name": row["name"], "status": card.report.status,
                               "source": card.report.source, "main": str(card.report.main)}
                              for row, card in zip(view["cards"], planned.cards)],
                    "written": sorted(result.etags)}

        return self._propose("cards", planned.preview, commit, view)

    # -- 036: chat history ----------------------------------------------------------------------
    def _history_scan(self, args: Mapping[str, object]) -> dict:
        data = _bytes(args, "export", MAX_EXPORT_BYTES)
        try:
            found = scan_st_export(data)  # type: ignore[arg-type]
        except StRefused as error:
            raise ReviewRefused(error.reason, str(error), details={"line": error.line}) from None
        return {"sha256": found.sha256, "bytes": found.byte_length, "counts": dict(found.counts),
                "speakers": jsonable(found.speakers), "losses": jsonable(found.losses)}

    def _history_preview(self, args: Mapping[str, object]) -> dict:
        data = _bytes(args, "export", MAX_EXPORT_BYTES)
        given = _field(args, "speakers", dict, required=False, default={})
        speakers: dict[str, SourceRef] = {}
        for sid, ref in given.items():
            if type(ref) is not str:
                raise ReviewRefused("invalid_field", "each speaker maps to a character source ref")
            try:
                speakers[sid] = SourceRef.parse(ref)
            except ValueError:
                raise ReviewRefused("invalid_field", f"speaker {sid} does not map to a valid source ref") from None
        books = _field(args, "lorebooks", list, required=False, default=[])
        lorebooks = []
        for ref in books:
            try:
                lorebooks.append(SourceRef.parse(ref) if type(ref) is str else None)
            except ValueError:
                lorebooks.append(None)
        if None in lorebooks:
            raise ReviewRefused("invalid_field", "lorebooks must be source refs")
        label = _text(args, "label", required=False)
        name = _text(args, "name", required=False)
        try:
            planned = self.histories.plan(data, speakers=speakers, lorebooks=tuple(lorebooks), label=label,  # type: ignore[arg-type]
                                          name=name)
        except StRefused as error:
            raise ReviewRefused(error.reason, str(error), details={"line": error.line}) from None
        except StoreError as error:
            raise _refused(error) from None
        kinds: dict[str, list[str]] = {}
        for path in planned.preview():
            found = classify(tuple(path.split("/")))
            kinds.setdefault(found[0] if found is not None else "other", []).append(path)
        view = {"status": planned.status, "chat": str(planned.chat), "provider_calls": planned.provider_calls,
                "speakers": {sid: str(ref) for sid, ref in planned.speakers.items()},
                "actors": {sid: str(ref) for sid, ref in planned.actors.items()},
                "counts": dict(planned.scan.counts), "pages": len(planned.pages),
                "losses": jsonable(planned.losses), "following": [str(ref) for ref in planned.following],
                "staged": {kind: len(paths) for kind, paths in sorted(kinds.items())},
                # what an import must never stage: accepted events, wrap-ups, played turns, actor knowledge
                "accepted_events": sorted(kinds.get("accepted", []) + kinds.get("wrapup", [])),
                "turns": sorted(kinds.get("turn", [])), "memories": sorted(kinds.get("knowledge", []))}

        def commit() -> dict:
            result = planned.commit(None)
            return {"status": planned.status, "chat": str(planned.chat),
                    "written": sorted(getattr(result, "etags", {}) or {})}

        return self._propose("history", planned.preview, commit, view)

    # -- 011 + 026: V0.2.1 libraries ---------------------------------------------------------------
    def _v1_scan(self, args: Mapping[str, object]) -> dict:
        source = _text(args, "source", limit=4096)
        archive_id = _text(args, "archive_id", limit=128)
        try:
            result = scan(source, archive_id=archive_id, destination=self.store.root,  # type: ignore[arg-type]
                          environ=self._environ, home=self._home)
        except LibraryPathError as error:
            raise ReviewRefused("unsafe_paths", str(error)) from None
        except NotAV1Library as error:
            raise ReviewRefused("not_a_v1_library", str(error)) from None
        except SourceChanged as error:
            raise ReviewRefused("source_changed", f"the V1 library changed while it was read; stop V1 or scan a "
                                f"frozen copy ({error})") from None
        except TooLarge as error:
            raise ReviewRefused("too_large", str(error)) from None
        except ValueError as error:  # an archive id that is no identity segment
            raise ReviewRefused("invalid_field", str(error)) from None
        except OSError as error:
            raise _unreadable(error, "the V1 library folder") from None
        phase("Preparing V1 inventory for review")
        manifest = json.loads(render_json(result.manifest))  # exactly what a reviewer saves and reloads
        scan_id = self._new_id("scan")
        self.proposals.supersede_v1(archive_id)
        for key, (_, prior) in list(self.scans.items()):
            if prior["archive_id"] == archive_id:
                self.scans.pop(key)
        self.scans.hold(scan_id, (source, manifest))
        view = _manifest_view(manifest)
        view["scan"] = scan_id
        view["proposed_selection"] = _selection_view(Selection.proposed(manifest))
        return view

    def _catalog_call(self, fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except V1Refused as error:
            raise ReviewRefused(error.reason, str(error), details=getattr(error, "details", None)) from None
        except LibraryPathError as error:
            raise ReviewRefused("unsafe_paths", str(error)) from None
        except (SourceChanged, ManifestMismatch) as error:
            raise ReviewRefused("source_changed", f"The source changed. Refresh the inventory. {error}") from None
        except (NotAV1Library, ValueError, StoreError) as error:
            raise _refused(error) from None
        except OSError as error:
            if error.errno == errno.ENOSPC:
                raise ReviewRefused("disk_full", "Free disk space on the device that stores the private V1 "
                                    "inventory, then try again.") from None
            raise ReviewRefused("catalog_unavailable", "The source or private inventory is offline or unreadable. "
                                "Reconnect it and try again.", details={"error": type(error).__name__}) from None

    def _catalog_open(self, args):
        return self._catalog_call(self.catalog.open, _text(args, "archive_id", limit=128))

    def _catalog_refresh(self, args):
        try:
            result = self._catalog_call(self.catalog.refresh, _text(args, "source", limit=4096),
                                        _text(args, "archive_id", limit=128),
                                        expected_generation=_text(args, "expected_generation", limit=128, required=False))
        except ReviewRefused as error:
            if error.reason != "reconciliation_required":
                raise
            return {"status": error.reason, "reconciliation": error.details}
        self.proposals.supersede_v1(result["archive_id"])
        return result

    def _catalog_reconcile(self, args):
        result = self._catalog_call(self.catalog.refresh, _text(args, "source", limit=4096),
                                    _text(args, "archive_id", limit=128),
                                    reconciliation=_text(args, "confirmation", limit=128))
        self.proposals.supersede_v1(result["archive_id"])
        return result

    def _catalog_preview(self, args):
        plan = self._catalog_call(self.catalog.plan, _text(args, "archive_id", limit=128),
                                  _text(args, "generation", limit=128), _field(args, "selection", dict),
                                  handle=self.handle, owner=self.owner, verification=args.get("verification", "scoped"))
        return self._v1_proposal(plan)

    def _scan(self, args: Mapping[str, object]) -> tuple[str, dict]:
        scan_id = _text(args, "scan", limit=128)
        held = self.scans.get(scan_id)
        if held is None:
            raise ReviewRefused("no_scan", "no such scan here; scan the V1 library again")
        return held  # type: ignore[return-value]

    def _v1_preview(self, args: Mapping[str, object]) -> dict:
        source, manifest = self._scan(args)
        selection = _selection(args.get("selection"), manifest)
        try:
            plan = plan_import(self.store, source, manifest, handle=self.handle, owner=self.owner,
                               selection=selection, clock=self._clock, environ=self._environ, home=self._home)
        except ManifestMismatch as error:
            raise ReviewRefused(error.reason, f"{error}; scan the V1 library again") from None
        except V1Refused as error:
            raise _refused(error) from None
        except LibraryPathError as error:
            raise ReviewRefused("unsafe_paths", str(error)) from None
        except SourceChanged as error:
            raise ReviewRefused("source_changed", f"the V1 library changed while it was read ({error})") from None
        except NotAV1Library as error:
            raise ReviewRefused("not_a_v1_library", f"{error}; scan the V1 library again") from None
        except TooLarge as error:
            raise ReviewRefused("too_large", str(error)) from None
        except StoreError as error:
            raise _refused(error) from None
        except OSError as error:
            if error.errno == errno.ENOSPC:
                raise _import_io(error) from None
            raise _unreadable(error, "the scanned V1 library folder") from None
        return self._v1_proposal(plan)

    def _v1_proposal(self, plan):
        phase("Preparing V1 proposal for review")
        report = plan.review()
        view = _v1_review_view(report)
        coverage = report.get("file_coverage", {})
        view["file_coverage_total"] = len(coverage)
        preview = plan.preview()
        if not preview:
            if coverage and plan.receipts.run and coverage == plan.receipts.report.get("file_coverage"):
                view["coverage_run"] = plan.receipts.run
            phase("No V1 changes to apply", 0, "paths")
            return {"kind": "v1", "state": "unchanged", "proposal": None, "writes": 0, "files": [], "report": view}

        key = self.proposals.new_id()
        while self.store.import_outcome(key) is not None:
            key = self.proposals.new_id()
        digest = review_digest(preview.etags)
        operation = ImportOperation(key, digest, plan.archive_id, str(plan.receipt))
        paths = sorted(preview)
        large = len(paths) > V1_FILES_PER_PAGE or sum(preview.sizes.values()) > V1_SPOOL_BYTES
        spool = None

        def commit() -> dict:
            result = plan.apply(None, import_operation=operation)
            return {"receipt": str(result.receipt), "written": len(result.etags) if large else sorted(result.etags),
                    "provider_calls": 0}

        try:
            if large:
                phase("Preparing V1 review files", len(paths), "total paths")
                spool = plan.prepare_review(lambda n: count(n, "prepared paths"))
                del preview
                phase("V1 review files prepared", len(spool), "paths")

                def page(offset: int) -> list[dict]:
                    return [row for path, data in spool.page(paths[offset:offset + V1_FILES_PER_PAGE])
                            for row in file_views({path: data}, self._current)]

                proposal = Proposal(key, "v1", plan.preview, commit, view, digest, [], page=page,
                                    total=len(paths), cleanup=spool.close)
            else:
                proposal = Proposal(key, "v1", plan.preview, commit, view, digest, file_views(preview, self._current))
            proposal.v1_file_coverage = coverage
            response = proposal.describe()
            self.proposals.hold(proposal)
            return response
        except Exception as error:
            if spool is not None:
                spool.close()
            if isinstance(error, OSError):
                raise _import_io(error) from None
            raise

    def _v1_status(self, args: Mapping[str, object]) -> dict:
        key = _text(args, "operation_id", required=False, limit=128)
        if key is not None and not valid_operation_id(key):
            raise ReviewRefused("invalid_field", "invalid import operation id")
        archive = _text(args, "archive_id", required=False, limit=128)
        if key is not None and archive is not None:
            raise ReviewRefused("invalid_field", "choose either operation_id or archive_id")
        pending = self.store.pending_import()
        if (pending is not None and (key is None or pending.get("operation_id") == key)
                and (archive is None or pending.get("archive_id") == archive)):
            return {**pending, "state": "recovery_required"}
        try:
            done = self.store.latest_import_outcome(archive_id=archive) if key is None else self.store.import_outcome(key)
        except ValueError as error:
            raise ReviewRefused("invalid_field", str(error)) from None
        if done is not None:
            return done
        held = self.proposals.get(key) if key is not None else None
        return {"state": "open" if held is not None and held.kind == "v1" else "unaccepted",
                "operation_id": key}

    def _v1_receipts(self, args: Mapping[str, object]) -> dict:
        archive_id = _text(args, "archive_id", limit=128)
        offset = args.get("portrayal_offset", 0)
        if type(offset) is not int or offset < 0:
            raise ReviewRefused("invalid_field", "Choose a nonnegative portrayal file offset.")
        try:
            receipts = read_receipts(self.store, archive_id)  # type: ignore[arg-type]
        except V1Refused as error:
            raise _refused(error) from None
        except (ValueError, UnstorableIdentifier) as error:
            raise ReviewRefused("invalid_field", str(error)) from None
        if "portrayal_run" in args and args["portrayal_run"] != receipts.run:
            raise ReviewRefused("changed", "The import receipt changed. Reopen the report.")
        files = receipts.mapping.get("portrayal_sidecars", ())
        return {"archive_id": archive_id, "runs": receipts.run, "written": len(receipts.written),
                "portrayal_files": {"rows": files[offset:offset + MAX_ROWS], "total": len(files)},
                "mapping": {key: len(rows) for key, rows in receipts.mapping.items()},
                "report": _receipt_report_view(receipts.report) if receipts.run else None}

    def _tracker_context(self, chat, selected):
        from grimoire.import_v1.tracker_play_context import has_current_actor_context
        from grimoire.play.runner import SceneRunner

        if self._scene_runner is None:
            self._scene_runner = SceneRunner(self.store, self.authority, self.handle, owner=self.owner)
        return has_current_actor_context(self._scene_runner, self.owner, chat, selected)

    def _v1_reference_files(self, args: Mapping[str, object]) -> dict:
        from grimoire.import_v1.reference_files import browse

        if args.get("audience") != "director":
            raise ReviewRefused("director_only", "Open the Director view of the saved import.")
        archive = _text(args, "archive_id", limit=128)
        run = _field(args, "run", int)
        edition = _text(args, "edition", required=False, limit=512)
        query = _field(args, "query", str, required=False, default="")
        model = _field(args, "model", str, required=False)
        offset = _field(args, "offset", int, required=False, default=0)
        original = _field(args, "original", bool, required=False, default=False)
        portable = _field(args, "portable", bool, required=False, default=False)
        if len(query) > 500 or len(model or "") > 500 or offset < 0 or run < 1:
            raise ReviewRefused("invalid_field", "Choose a saved report, search and page.")
        try:
            return browse(self.store, archive, self.owner, run, edition, query, offset, original, model, portable)
        except (V1Refused, OSError, KeyError, TypeError, ValueError, StoreError, RecursionError) as error:
            raise ReviewRefused("reference_unavailable", "Reopen the saved report and check the selected file.") from error

    def _v1_file_coverage(self, args: Mapping[str, object]) -> dict:
        from grimoire.import_v1._plan import receipt_source
        from grimoire.import_v1.file_coverage import evidence_page, receipt_page
        from grimoire.store import StoredSource

        archive = _text(args, "archive_id", limit=128)
        path = _text(args, "path", limit=1000, required=False)
        offset = _field(args, "offset", int, required=False, default=0)
        run = _field(args, "run", int, required=False)
        key = _text(args, "proposal", required=False, limit=128)
        if offset < 0:
            raise ReviewRefused("invalid_field", "The page offset must be nonnegative.")
        if key is not None:
            proposal = self.proposals.get(key)
            if (proposal is None or proposal.kind != "v1" or proposal.state != "open"
                    or proposal.view["archive_id"] != archive):
                raise ReviewRefused("no_proposal", "Open the import preview again.")
            return evidence_page(proposal.v1_file_coverage or {}, path=path, offset=offset)
        try:
            with self.store.read_pass():
                source = self.store.check_source(receipt_source(archive))
                if not isinstance(source, StoredSource) or source.manifest.owner != self.owner:
                    raise ReviewRefused("no_source", "The import source is unavailable.")
                receipt = read_receipts(self.store, archive)
                if run is not None and receipt.run != run:
                    raise ReviewRefused("changed", "The import report changed. Open the first page again.")
                page = receipt_page(self.store, receipt.report.get("file_coverage", {}), archive,
                                    self.owner, path=path, offset=offset, tracker_context=self._tracker_context,
                                    actor_entries=self._actor_entries)
        except ReviewRefused:
            raise
        except V1Refused as error:
            raise _refused(error) from None
        except (ValueError, UnstorableIdentifier) as error:
            raise ReviewRefused("invalid_field", str(error)) from None
        return {"run": receipt.run, **page}

    # -- 042: rebase ----------------------------------------------------------------------------
    def _rebase_candidates(self, args: Mapping[str, object]) -> dict:
        """The actors of one chat whose pinned source has a newer head: what a rebase review could offer."""
        chat = _ref(ChatRef.parse, args, "chat")
        try:
            record, _ = self.chats.read_chat(chat)  # type: ignore[arg-type]
        except StoreError as error:
            raise ReviewRefused("no_chat", f"{chat} cannot be read ({type(error).__name__})") from None
        except Exception as error:  # noqa: BLE001 - a chat library refusal: shown by reason
            raise _refused(error) from None
        rows = []
        for binding in record.bindings:
            if binding.detached_seq is not None or binding.actor is None:
                continue
            found = self.store.check_definition(binding.ref.unpinned())
            head = None if isinstance(found, str) else str(found.ref)
            rows.append({"actor": str(binding.actor), "role": binding.role, "binding": str(binding.ref),
                         "pinned": binding.ref.pinned, "head": head,
                         "problem": found if isinstance(found, str) else None,
                         "behind": head is not None and binding.ref.pinned and head != str(binding.ref)})
        return {"chat": str(chat), "actors": rows}

    def _rebase_review(self, args: Mapping[str, object]) -> dict:
        actor = _ref(InstanceRef.parse, args, "actor")
        target = _ref(SourceRef.parse, args, "target", required=False)
        try:
            review = self.rebases.review(actor, target)  # type: ignore[arg-type]
        except RebaseError as error:
            raise ReviewRefused(error.reason, str(error), details={"fields": list(getattr(error, "fields", ()))}) \
                from None
        except (StoreError, ValueError) as error:
            raise _refused(error) from None
        review_id = self._new_id("rebase")
        self.reviews.hold(review_id, review)
        return {"review": review_id, **_rebase_view(review)}

    def _rebase_preview(self, args: Mapping[str, object]) -> dict:
        review_id = _text(args, "review", limit=128)
        review = self.reviews.get(review_id)
        if review is None:
            raise ReviewRefused("no_review", "no such review here; review the rebase again")
        decisions = _field(args, "decisions", dict, required=False, default={})
        if not all(type(key) is str and value in ("take", "keep") for key, value in decisions.items()):
            raise ReviewRefused("invalid_field", "each decision is take or keep")
        try:
            change = self.rebases.apply(review, decisions)  # type: ignore[arg-type]
        except RebaseError as error:
            raise ReviewRefused(error.reason, str(error), details={"fields": list(getattr(error, "fields", ()))}) \
                from None
        view = {**_rebase_view(review), "decisions": dict(decisions)}

        def commit() -> dict:
            result = change.commit(None)
            self.reviews.pop(review_id, None)
            return {"actor": str(review.actor), "upstream": str(review.upstream.ref),
                    "repinned": [str(ref) for ref in review.repinned], "written": sorted(result.etags)}

        return self._propose("rebase", change.preview, commit, view)

    # -- 043: world change sets -----------------------------------------------------------------
    def _changeset_review(self, args: Mapping[str, object]) -> dict:
        document = _field(args, "changeset", dict)
        try:
            changeset = decode_changeset(document)
            review = self.changesets.review(changeset)
        except ChangeSetError as error:
            raise ReviewRefused(error.reason, str(error), details={"detail": error.detail}) from None
        except StoreError as error:
            raise _refused(error) from None
        diffs = {item.path: item.diff for item in review.files}
        view = {"changeset": changeset.changeset_id, "source": changeset.source, "title": changeset.title,
                "author": changeset.author, "rationale": changeset.rationale,
                "changes": [{"path": item.path, "action": item.action, "target": item.target,
                             "summary": item.summary, "old_path": item.old_path} for item in review.files],
                "conflicts": jsonable(review.conflicts), "permissions": jsonable(review.permissions),
                "blocked": list(review.blocked), "applicable": review.applicable,
                "needs_approval": list(review.needs_approval),
}
        library, authority = self.changesets, self.authority

        def commit() -> dict:
            # the owner's trusted handle writes with its grant: no per-file approval (``needs_approval`` is
            # empty for it); an authority that refuses the write anyway is ``denied``, and nothing is written
            result = library.apply(review, {})
            return {"changeset": result.changeset_id, "revisions": [str(ref) for ref in result.revisions],
                    "written": sorted(result.etags)}

        def reject() -> None:
            if review.state in ("open", "failed"):
                library.reject(review, authority)

        return self._propose("changeset", review.preview, commit, view, diffs=diffs, reject=reject)


# -- views ----------------------------------------------------------------------------------------
def _manifest_view(manifest: Mapping) -> dict:
    """The parts of an 011 inventory a reviewer decides on; ``entries`` (every file) are only counted."""
    identities = manifest.get("identity_candidates", {})
    images = manifest.get("images", {})
    return {
        "archive_id": manifest.get("archive_id"), "status": manifest.get("status"),
        "source_fingerprint": manifest.get("source_fingerprint"), "counts": manifest.get("counts", {}),
        "roots": manifest.get("roots", {}), "provider_calls": manifest.get("inference", {}).get("provider_calls", 0),
        "worlds": manifest.get("worlds", []),
        "campaigns": [{"id": row.get("id"), "name": row.get("name"), "appearances": len(row.get("appearances", ())),
                       "scenes": len(row.get("scenes", ())) if isinstance(row.get("scenes"), list) else row.get("scenes")}
                      for row in manifest.get("campaigns", [])],
        "findings": bounded(list(manifest.get("findings", [])), MAX_ROWS),
        "identities": bounded([{key: row.get(key) for key in ("legacy_id", "family", "status", "candidate", "path")}
                               for row in identities.get("definitions", [])], MAX_ROWS),
        "images": {key: (len(value) if isinstance(value, list) else value) for key, value in images.items()},
        "placements": bounded(list(images.get("placements", [])), MAX_ROWS) if isinstance(images.get("placements"), list)
        else None,
        "losses": bounded(list(manifest.get("losses", [])), MAX_ROWS),
        "unresolved": bounded(list(manifest.get("unresolved", [])), MAX_ROWS),
        "scenes": bounded([{key: row.get(key) for key in ("campaign", "path", "authorship", "number")}
                           for row in manifest.get("scenes", [])], MAX_ROWS),
    }


def _selection_view(selection: Selection) -> dict:
    return {"worlds": dict(selection.worlds), "campaigns": dict(selection.campaigns), "skip": sorted(selection.skip),
            "unproposed": [list(item) for item in selection.unproposed]}


def _selection(value: object, manifest: Mapping) -> Selection:
    if value is None:
        return Selection.proposed(manifest)
    if not isinstance(value, Mapping):
        raise ReviewRefused("invalid_field", "selection must be an object")
    worlds, campaigns, skip = value.get("worlds", {}), value.get("campaigns", {}), value.get("skip", [])
    for label, mapping in (("worlds", worlds), ("campaigns", campaigns)):
        if not isinstance(mapping, Mapping) or not all(type(k) is str and type(v) is str for k, v in mapping.items()):
            raise ReviewRefused("invalid_field", f"selection.{label} maps V1 ids to V2 ids")
    if not isinstance(skip, list) or not all(type(item) is str for item in skip):
        raise ReviewRefused("invalid_field", "selection.skip is a list of legacy ids")
    standalone = value.get("standalone", False)
    if type(standalone) is not bool:
        raise ReviewRefused("invalid_field", "selection.standalone must be a boolean")
    try:
        return Selection(dict(worlds), dict(campaigns), frozenset(skip), standalone=standalone,
                         replay_bindings=value.get("replay_bindings", ()))
    except V1Refused as error:
        raise _refused(error) from None


def _authored_report(records: list, omissions: list) -> dict:
    mapped = {row["legacy_id"] for row in records}
    pending: dict[str, dict] = {}
    artwork, omitted = [], []
    for row in omissions:
        if not isinstance(row, Mapping):
            omitted.append(row)
            continue
        reason = row.get("reason")
        if reason in ("authored_runtime_pending", "campaign_authored_context_pending") and row.get("legacy_id") in mapped:
            key = row["legacy_id"]
            previous = pending.get(key, {})
            added = ("campaign context",) if reason == "campaign_authored_context_pending" else row.get("gates", ())
            gates = dict.fromkeys([*previous.get("gates", ()), *added])
            pending[key] = {**previous, **row, "gates": list(gates)}
        elif row.get("reason") == "authored_art_pending" and row.get("legacy_id") in mapped:
            artwork.append(row)
        else:
            omitted.append(row)
    return {"authored_records": bounded(records, MAX_ROWS), "authored_play_pending": bounded(list(pending.values()), MAX_ROWS),
            "authored_art_pending": bounded(artwork, MAX_ROWS), "not_imported": bounded(omitted, MAX_ROWS)}


def _transfer_view(report: Mapping) -> dict:
    """Count the whole review before truncation. File evidence spans previously reviewed owners."""
    exceptions = [{"path": path, "outcome": outcome} for path, outcome in report.get("outcomes", {}).items()
                  if outcome not in ("write", "present")]
    findings = [row for row in report.get("findings", ()) if row.get("severity") != "info"]
    flags = [row for row in report.get("flags", ()) if not isinstance(row, Mapping) or
             row.get("code") not in ("ids_derived", "campaign_copy_preserved", "scene_history_upgrade")]
    sources = report.get("mapping", {}).get("instruction_sources", report.get("instruction_sources", ()))
    pending = [{key: row[key] for key in ("path", "pending", "pending_consumers", "limitations", "rule_issues")
                if key in row} for row in sources
               if any(row.get(key) for key in ("pending", "pending_consumers", "limitations", "rule_issues"))]
    pending_files = sum(any(use["status"] == "pending" for use in row["uses"])
                        for row in report.get("file_coverage", {}).values())
    custody = {path: row["preservation"] for path, row in report.get("file_coverage", {}).items()
               if "preservation" in row}
    counts = {state: sum(value == state for value in custody.values())
              for state in ("original", "projected", "excluded", "unverified")}
    gaps = [path for path, state in custody.items() if state == "unverified"]
    omissions = sum(len(report.get(key, ())) for key in
                    ("losses", "not_imported", "skipped", "unresolved", "manifest_unresolved"))
    return {"partial": bool(omissions or pending_files or exceptions or findings or flags or pending or
                            report.get("unreadable")),
            "omissions": omissions, "pending_files": pending_files,
            **({"preservation": counts, "unverified_files": bounded(gaps, MAX_ROWS)} if custody else {}),
            "exceptions": bounded(exceptions, MAX_ROWS), "pending_sources": bounded(pending, MAX_ROWS),
            "findings": bounded(findings, MAX_ROWS), "flags": bounded(flags, MAX_ROWS)}


def _receipt_report_view(report: Mapping) -> dict:
    """The newest applied run's report, kept with its receipt: what it did not carry over, bounded like a preview."""
    view: dict = {"run": report.get("run"), "applied_at": report.get("applied_at"),
                  "unreadable": list(report.get("unreadable", [])), "transfer": _transfer_view(report)}
    view.update(_authored_report(report.get("authored_records", []), report.get("not_imported", [])))
    if "portrayal_sidecars" in report:
        view["portrayal_sidecars"] = bounded(report["portrayal_sidecars"], MAX_ROWS)
    view["knowledge_sources"] = bounded(list(report.get("knowledge_sources", ())), MAX_ROWS)
    for key in ("losses", "unresolved", "manifest_unresolved", "flags", "skipped"):
        view[key] = bounded(list(report.get(key, [])), MAX_ROWS)
    return view


def _v1_review_view(review: Mapping) -> dict:
    outcomes = review.get("outcomes", {})
    tally: dict[str, int] = {}
    for outcome in outcomes.values():
        tally[outcome] = tally.get(outcome, 0) + 1
    return {"archive_id": review.get("archive_id"), "provider_calls": review.get("provider_calls", 0),
            "reviewed_scope": review.get("reviewed_scope"), "findings": bounded(list(review.get("findings", ())), MAX_ROWS),
            "selection": review.get("selection"), "outcome_counts": tally, "transfer": _transfer_view(review),
            "outcomes": bounded([{"path": path, "outcome": outcome} for path, outcome in outcomes.items()], MAX_ROWS),
            "mapping": {key: bounded(list(rows), MAX_ROWS) for key, rows in review.get("mapping", {}).items()},
            "knowledge_sources": bounded(list(review.get("knowledge_sources", ())), MAX_ROWS),
            "replay_candidates": bounded(list(review.get("replay_candidates", ())), MAX_ROWS),
            "unresolved": bounded(list(review.get("unresolved", [])), MAX_ROWS),
            **_authored_report(list(review.get("mapping", {}).get("records", [])), list(review.get("not_imported", []))),
            "skipped": review.get("skipped", []), "flags": bounded(list(review.get("flags", [])), MAX_ROWS),
            "manifest_unresolved": bounded(list(review.get("manifest_unresolved", [])), MAX_ROWS),
            "losses": bounded(list(review.get("losses", [])), MAX_ROWS)}


def _rebase_view(review) -> dict:  # type: ignore[no-untyped-def]
    return {"actor": str(review.actor), "ancestor": str(review.ancestor.ref), "upstream": str(review.upstream.ref),
            "rows": [{"field": row.field, "status": row.status, "needs_decision": row.needs_decision,
                      "keepable": row.keepable, "ancestor": jsonable(row.ancestor), "upstream": jsonable(row.upstream),
                      "local": jsonable(row.local), "changed": list(row.changed)} for row in review.rows],
            "decisions_needed": list(review.decisions_needed),
            "repinned": [str(ref) for ref in review.repinned], "following": [str(ref) for ref in review.following],
            "history": {name: len(getattr(review.history, name)) for name in
                        ("chats", "relations", "accepted", "turns", "transcripts", "knowledge", "problems")},
            "notices": list(review.notices), "art": jsonable(review.art)}


__all__ = ["MAX_PORTRAIT_BYTES", "ReviewApi", "ReviewRefused"]
