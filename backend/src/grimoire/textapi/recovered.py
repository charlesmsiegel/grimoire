"""Bounded human views of native V1 history, independent of future play bindings."""
from __future__ import annotations

import base64
from collections.abc import Mapping
from dataclasses import replace

from grimoire import history_directions as directions
from grimoire.chats import CHAT_SCHEMA
from grimoire.core.identity import LegacyId, TranscriptRef
from grimoire.play.historical_pages import history_record
from grimoire.recovered_history import (
    RECOVERED_CHAT_SCHEMA, HistorySource, RecoveredChat, history_page_from_payload,
)
from grimoire.store import RecordEnvelope, RecordNotFound, SourceManifest, StoreError, StoredDefinition
from grimoire.store.jsonfmt import DocumentTooLarge
from .errors import ApiRefused


class AttachmentUnverified(ApiRefused):
    """An optional V1 attachment has invalid provenance on a readable native chat."""


def find_history(store, ref):
    try:
        current = store.read(ref)
    except (RecordNotFound, StoreError):
        return None
    record = current.record
    try:
        history = history_record(record, ref)
    except ValueError as error:
        raise ApiRefused("history_unreadable", "This historical scene has unreadable metadata.") from error
    if history is None and record.schema == CHAT_SCHEMA and isinstance(record.payload, Mapping):
        history = _reconciled(store, record)
    return (history, current) if history else None


def _reconciled(store, record):
    """An edited, already played chat keeps its original envelope. Its receipt owns the attachment."""
    from grimoire.history_original import ORIGINAL_SCHEMA
    from grimoire.import_v1 import read_receipts, ImportRefused

    marker = record.payload.get("v1_import")
    if not isinstance(marker, Mapping):
        return None
    ref = record.address
    try:
        legacy = LegacyId.parse(marker.get("legacy_id"))
        coordinate = HistorySource(legacy.archive_id, legacy.path.split("/")[1], legacy.path, marker["sha256"],
                                   0, marker.get("identity"))
        pin = coordinate.original_ref(ref)
        found = store.check_definition(pin)
        if not isinstance(found, StoredDefinition):
            return None
        if found.envelope.owner != record.owner or found.envelope.extra.get("schema") != ORIGINAL_SCHEMA:
            raise ValueError("attachment owner or schema differs")
        payload = found.envelope.payload
        source = HistorySource(**payload["source"])
        if (source.original_ref(ref) != pin or source.path != coordinate.path or source.sha256 != coordinate.sha256
                or source.scene_id != coordinate.scene_id or payload.get("chat") != str(ref)):
            raise ValueError("attachment coordinates differ")
        receipt = read_receipts(store, legacy.archive_id)
        valid = {"scene_played_or_referenced", "scene_edited_in_v2", "scene_transcript_changed",
                 "scene_page_provenance_unverified", "scene_state_unreadable"}
        statuses = [r["history_status"] for r in receipt.mapping.get("scenes", ()) if isinstance(r, Mapping)
                    and r.get("history_status") in valid and r.get("chat") == str(ref) and r.get("original") == str(pin)
                    and r.get("legacy_id") == str(legacy) and r.get("sha256") == source.sha256]
        if statuses:
            return RecoveredChat(ref, record.payload.get("label") or legacy.path, source, (), statuses[-1])
    except (ValueError, TypeError, KeyError, IndexError, StoreError, ImportRefused) as error:
        raise AttachmentUnverified("history_unreadable", "The receipt could not verify this scene file.") from error
    return None


def summary(history, etag, *, playable=False):
    return {"status": history.status, "pages": history.page_count, "etag": etag, "path": history.source.path,
            "sha256": history.source.sha256, "size": history.source.size, "future_reviewed": history.future is not None, "playable": playable,
            "cast": [{"ref": entry.ref, "role": entry.role, "version": entry.version,
                      "availability": entry.availability} for entry in history.appearances]}


def presented_history(store, history, current, read_turns):
    from grimoire.history_cast import CastRefused, check_turn_cast, verify_identity, witnessed_history

    try:
        witness = verify_identity(store.load(), history, current)
        if history.future is None:
            check_turn_cast(read_turns(history.ref), None)
        history = witnessed_history(history, witness)
        if history.future and history.future.get("admission") != witness:
            history = replace(history, future=None)
    except CastRefused as error:
        return history, {"code": error.reason, "detail": str(error)}
    return history, None


def pending_scene(history, etag, problem=None):
    problems = [problem] if problem else []
    return {"chat": str(history.ref), "label": history.label, "scope": {"campaign": history.ref.campaign_id},
            "launch": None, "persona": None, "cast": [], "history": [], "turns": [], "drafts": [], "set_aside": [],
            "fork": None, "problems": [{"code": history.status, "detail": ""}, *problems],
            "state": {"waiting": "history", "seated": False, "open_turn": None, "keepable": [], "unscreened": [],
                      "conflicted_turns": [], "conflicts": []}, "recovered_history": summary(history, etag)}


def _required(api, args):
    chat = api._chat(args)
    found = find_history(api.store, chat)
    if found is None:
        raise ApiRefused("no_history", "The selected chat has no recovered V1 history.")
    history, current = found
    if current.record.owner != api.owner or api.player != api.owner:
        raise ApiRefused("not_owner", "This history belongs to another owner.")
    return chat, history, current


def _page(api, args):
    chat, history, _ = _required(api, args)
    number = args.get("page", 1)
    if type(number) is not int or not 1 <= number <= history.page_count:
        raise ApiRefused("invalid_field", "Choose an existing historical page.")
    address = TranscriptRef(chat.campaign_id, chat.chat_id, history.first_page + number - 1)
    try:
        stored = api.store.read(address)
        block = history_page_from_payload(address, stored.record.schema, stored.record.payload)
        if stored.record.owner != api.owner or block.source_sha256 != history.source.sha256:
            raise ValueError("page provenance differs")
    except (ValueError, StoreError) as error:
        raise ApiRefused("history_unreadable", "The historical page is missing or has different provenance.") from error
    return history, number, block, stored.etag


def _note_source(api, history):
    source = directions.source_for(history.source.archive_id)
    marker = {"history_directions": history.source.archive_id}
    try:
        stored = api.store.read_source(source)
    except RecordNotFound:
        return SourceManifest(source, api.owner, "Scene directions", extra=marker), None
    manifest = stored.manifest
    try:
        directions.check_manifest(history.source.archive_id, api.owner, manifest)
    except ValueError as error:
        raise ApiRefused("source_exists", "This scene's direction source has a different owner or origin.") from error
    return manifest, stored.etag


def _note(api, history, post, manifest):
    ref = directions.direction_ref(history, post.ordinal)
    revision = manifest.heads.get(f"{ref.kind}/{ref.entity_id}")
    if revision is None:
        return ref, "original", post.text
    found = api.store.check_definition(ref.at(revision))
    if isinstance(found, StoredDefinition):
        try:
            text = directions.verified_text(history, post.ordinal, api.owner, ref.at(revision), found.envelope)
        except ValueError as error:
            raise ApiRefused("history_unreadable", "The current stage direction has different provenance.") from error
        return ref, revision, text
    raise ApiRefused("history_unreadable", "The current version of this stage direction could not be verified.")


def page(api, args):
    show_notes = args.get("directions", False)
    if type(show_notes) is not bool:
        raise ApiRefused("invalid_field", "Choose whether to reveal stage directions.")
    with api.store.read_pass():
        history, number, block, etag = _page(api, args)
        posts = []
        manifest = None
        for p in block.posts:
            if (p.kind == "note" and not show_notes) or (p.kind == "comment" and not p.text.strip()):
                continue
            row = {"ordinal": p.ordinal, "original_id": p.original_id, "role": p.role, "kind": p.kind,
                   "label": p.label, "text": p.text, "excluded": p.excluded, "stamp": p.stamp}
            if p.kind == "note":
                if manifest is None:
                    manifest, _ = _note_source(api, history)
                _, row["revision"], row["text"] = _note(api, history, p, manifest)
            posts.append(row)
        return {"page": number, "pages": history.page_count, "etag": etag, "posts": posts}


def edit_direction(api, args):
    ordinal, text, expected = args.get("ordinal"), args.get("text"), args.get("expected")
    if type(ordinal) is not int or not isinstance(expected, str) or not isinstance(text, str) or not text.strip():
        raise ApiRefused("invalid_field", "Choose a stage direction and enter its text.")
    with api.store.read_pass():
        history, _, block, _ = _page(api, args)
        post = next((p for p in block.posts if p.ordinal == ordinal and p.kind == "note"), None)
        if post is None:
            raise ApiRefused("invalid_field", "The selected historical post is not a stage direction.")
        manifest, etag = _note_source(api, history)
        ref, revision, current = _note(api, history, post, manifest)
        if revision != expected:
            raise ApiRefused("changed", "The stage direction changed. Reopen it before editing.")
        if text != current:
            data = {"chat": str(history.ref), "ordinal": ordinal, "original_sha256": history.source.sha256,
                    "previous": revision, "text": text}
            target = ref.at(directions.revision_of(data))
            txn = api.store.transaction()
            txn.put(RecordEnvelope(target, data, owner=api.owner, extra={"schema": directions.SCHEMA}), None)
            txn.put(replace(manifest, heads={**manifest.heads, f"{ref.kind}/{ref.entity_id}": target.revision}), etag)
            try:
                txn.commit(api.owner_handle)
            except DocumentTooLarge as error:
                raise ApiRefused("too_large", "The edited stage direction exceeds the native record limit.") from error
        return page(api, {**args, "directions": True})


def original(api, args):
    from grimoire.history_original import original_page

    with api.store.read_pass():
        chat, history, _ = _required(api, args)
        number = args.get("page", 1)
        if type(number) is not int or number < 1:
            raise ApiRefused("invalid_field", "Choose a positive original-file page.")
        try:
            data, count = original_page(api.store, chat, history.source, api.owner, number)
        except (ValueError, StoreError) as error:
            raise ApiRefused("original_unavailable", "The original Markdown file could not be verified.") from error
        return {"page": number, "pages": count, "size": history.source.size, "sha256": history.source.sha256,
                "data": base64.b64encode(data).decode("ascii")}
