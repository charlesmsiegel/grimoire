"""Bounded human views of native V1 history, independent of future play bindings."""
from __future__ import annotations

from grimoire.scene_responses.schemas import base_schema

import base64
from collections.abc import Mapping
from dataclasses import replace

from grimoire import history_directions as directions
from grimoire.chats import CHAT_SCHEMA
from grimoire.core.identity import LegacyId, TranscriptRef
from grimoire.import_v1.replay_safety import original_requires_director, refusal as refuse_replay, visibility as replay_visibility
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
    if history is None and base_schema(record.schema) == CHAT_SCHEMA and isinstance(record.payload, Mapping):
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


def summary(store, history, current, *, playable=False):
    return {"status": history.status, "pages": history.page_count, "etag": current.etag, "path": history.source.path,
            "sha256": history.source.sha256, "size": history.source.size, "future_reviewed": history.future is not None, "playable": playable,
            "original_requires_director": original_requires_director(store, current, history),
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


def pending_scene(store, history, current, problem=None):
    problems = [problem] if problem else []
    return {"chat": str(history.ref), "label": history.label, "scope": {"campaign": history.ref.campaign_id},
            "launch": None, "persona": None, "cast": [], "history": [], "turns": [], "drafts": [], "set_aside": [],
            "fork": None, "problems": [{"code": history.status, "detail": ""}, *problems],
            "state": {"waiting": "history", "seated": False, "open_turn": None, "keepable": [], "unscreened": [],
                      "conflicted_turns": [], "conflicts": []}, "recovered_history": summary(store, history, current)}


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


def has_response_projection(record):
    return bool(record.extra.get("response_state") or record.extra.get("response_rules"))


def selected_rows(store, history, current, owner):
    from grimoire.scene_responses.library import load_choices
    groups, selected = load_choices(store, history, current, owner)
    if current.record.extra.get("response_rules"):
        from grimoire.scene_responses.regex import Rules
        selected = Rules(store, history, current.record, owner).project(selected, "display")
    return groups, selected


def _selected_stage(api, history, original, part, proof, groups, page_stages=None):
    from grimoire.historical_stage import checkpoint_ref, checkpoint_stage, presentation_ref, stage_read, stage_source
    if part.get("response_id"):
        if not proof:
            return None, None, None
        token = part.get("scene_state_token")
        original_variant = groups[proof["response_id"]]["record"].get("active_variant")
        if proof["variant"] == original_variant and proof["post_id"] == original.original_id:
            # The verified original part owns its ordinal presentation, including tokenless legacy cast.
            stage, base = stage_read(api.store, history, original, api.owner, page_stages)
            return stage, base, presentation_ref(history, original.ordinal, source=base.source) if base else None
        source = page_stages[2] if page_stages is not None else stage_source(api.store, history, api.owner)
        if source is None:
            return None, None, None
        stage = checkpoint_stage(api.store, history, token, api.owner, proof, source=source)
        if stage is None:
            return None, None, None
        return stage, checkpoint_ref(history, token, source=source), presentation_ref(history, None, proof, source=source)
    if original.original_id == part.get("post_id"):
        stage, base = stage_read(api.store, history, original, api.owner, page_stages)
        return stage, base, presentation_ref(history, original.ordinal, source=base.source) if base else None
    return None, None, None


def page(api, args):
    from grimoire.historical_stage import stage_lookup, stage_read, stage_visuals

    show_notes = args.get("directions", False)
    if type(show_notes) is not bool:
        raise ApiRefused("invalid_field", "Choose whether to reveal stage directions.")
    with api.store.read_pass():
        history, number, block, etag = _page(api, args)
        current = api.store.read(history.ref)
        replay = replay_visibility(api.store, current, history)
        if replay.accepted == 0 or replay.projection_problem:
            return {"page": number, "pages": history.page_count, "etag": current.etag, "posts": [],
                    "replay_review_required": not replay.qualified or replay.projection_problem is not None,
                    "replay_projection_reason": replay.projection_problem}
        posts = []
        manifest = None
        view, visuals, pictures = None, {}, None
        page_stages = stage_lookup(api.store, history, api.owner)
        if replay.accepted is None and has_response_projection(current.record):
            groups, selected = selected_rows(api.store, history, current, api.owner)
            span = {p.ordinal: p for p in block.posts}
            for ordinal, part in enumerate(selected):
                if part["ordinal"] not in span or part["kind"] == "comment":
                    continue
                kind = part["kind"]
                if kind == "note" and not show_notes:
                    continue
                row = {"ordinal": ordinal, "original_ordinal": part["ordinal"], "original_id": part.get("post_id"),
                       "role": part["role"], "kind": kind, "label": part["label"], "text": part["content"],
                       "excluded": bool(part.get("excluded")), "stamp": part.get("stamp"),
                       "context_changed": bool(part.get("context_changed"))}
                if kind == "note":
                    if manifest is None:
                        manifest, _ = _note_source(api, history)
                    _, row["revision"], row["text"] = _note(api, history, span[part["ordinal"]], manifest)
                if kind == "text" and not row["excluded"] and row["role"] != "unresolved":
                    from grimoire.scene_responses.evidence import source_part
                    original = span[part["ordinal"]]
                    proof = source_part(groups, part, history.source.sha256)
                    stage, _, _ = _selected_stage(api, history, original, part, proof, groups, page_stages)
                    if stage is not None:
                        stage["selection"] = current.etag
                        if view is None:
                            view = api.store.load()
                        row["stage"] = stage_visuals(api, history, stage, view, visuals)
                    if "![" in row["text"] and (not part.get("response_id") or proof):
                        from grimoire.play.post_art import CampaignArtwork
                        if pictures is None:
                            pictures = CampaignArtwork(api.store, api.images, history, api.owner)
                        row["occurrences"] = pictures.occurrences(row["text"])
                posts.append(row)
            return {"page": number, "pages": history.page_count, "etag": current.etag, "posts": posts}
        for p in block.posts:
            if not replay.permits(p.ordinal):
                continue
            if (p.kind == "note" and not show_notes) or (p.kind == "comment" and not p.text.strip()):
                continue
            row = {"ordinal": p.ordinal, "original_id": p.original_id, "role": p.role, "kind": p.kind,
                   "label": p.label, "text": p.text, "excluded": p.excluded, "stamp": p.stamp}
            if p.kind == "note":
                if manifest is None:
                    manifest, _ = _note_source(api, history)
                _, row["revision"], row["text"] = _note(api, history, p, manifest)
            if p.kind == "text" and not p.excluded:
                if "![" in p.text:
                    from grimoire.play.post_art import CampaignArtwork
                    if pictures is None:
                        pictures = CampaignArtwork(api.store, api.images, history, api.owner)
                    row["occurrences"] = pictures.occurrences(p.text)
                stage, _ = stage_read(api.store, history, p, api.owner, page_stages)
                if stage is not None:
                    if view is None:
                        view = api.store.load()
                    row["stage"] = stage_visuals(api, history, stage, view, visuals)
            posts.append(row)
        return {"page": number, "pages": history.page_count, "etag": etag, "posts": posts}


def edit_direction(api, args):
    ordinal, text, expected = args.get("ordinal"), args.get("text"), args.get("expected")
    if type(ordinal) is not int or not isinstance(expected, str) or not isinstance(text, str) or not text.strip():
        raise ApiRefused("invalid_field", "Choose a stage direction and enter its text.")
    with api.store.read_pass():
        history, _, block, _ = _page(api, args)
        refuse_replay(api.store, api.store.read(history.ref), history)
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
    from grimoire.import_v1.replay_archive import scene_original_page

    with api.store.read_pass():
        chat, history, current = _required(api, args)
        protected = original_requires_director(api.store, current, history)
        if args.get("audience") != "director" and protected:
            raise ApiRefused("original_requires_director", "Open the Director history to download this scene's original Markdown.")
        number = args.get("page", 1)
        if type(number) is not int or number < 1:
            raise ApiRefused("invalid_field", "Choose a positive original-file page.")
        try:
            read_page = scene_original_page if protected else original_page
            data, count = read_page(api.store, chat, history.source, api.owner, number)
        except (ValueError, StoreError) as error:
            raise ApiRefused("original_unavailable", "The original Markdown file could not be verified.") from error
        return {"page": number, "pages": count, "size": history.source.size, "sha256": history.source.sha256,
                "data": base64.b64encode(data).decode("ascii")}

def edit_stage(api, args):
    from grimoire.historical_stage import PRESENTATION, edit_revision, presentation_ref, stage_read, stage_visuals
    from grimoire.scene_responses.evidence import source_part

    with api.store.read_pass():
        history, _, block, _ = _page(api, args)
        ordinal = args.get("ordinal")
        if type(ordinal) is not int or ordinal < 0 or args.get("source") != history.source.sha256:
            raise ApiRefused("invalid_field", "Choose an existing post in this scene revision.")
        current = api.store.read(history.ref)
        refuse_replay(api.store, current, history)
        if has_response_projection(current.record):
            if args.get("selection") != current.etag:
                raise ApiRefused("changed", "The selected response changed. Reopen the post before editing.")
            groups, selected = selected_rows(api.store, history, current, api.owner)
            part = selected[ordinal] if ordinal < len(selected) else None
            if (not part or part["kind"] != "text" or part.get("excluded") or part["role"] == "unresolved"
                    or args.get("post_id") != part.get("post_id")):
                raise ApiRefused("invalid_field", "Choose a visible response part on this page.")
            post = next((p for p in block.posts if p.ordinal == part["ordinal"]), None)
            if post is None:
                raise ApiRefused("invalid_field", "Choose a visible response part on this page.")
            proof = source_part(groups, part, history.source.sha256)
            stage, base_ref, ref = _selected_stage(api, history, post, part, proof, groups)
        else:
            post = next((p for p in block.posts if p.ordinal == ordinal and p.kind == "text" and not p.excluded), None)
            if post is None or args.get("post_id") != post.original_id:
                raise ApiRefused("invalid_field", "Choose an existing post in this scene revision.")
            stage, base_ref = stage_read(api.store, history, post, api.owner)
            ref = presentation_ref(history, ordinal, source=base_ref.source) if base_ref else None
        if stage is None or stage["revision"] != args.get("expected"):
            raise ApiRefused("changed", "The historical stage changed. Reopen it before editing.")
        actors, background = args.get("actors"), args.get("background")
        stage_visuals(api, history, stage, api.store.load(), {})
        allowed = {a["ref"]: a for a in stage["actors"]}
        if not isinstance(actors, dict) or set(actors) - allowed.keys() or background not in (None, "none", *(r["name"] for r in stage["backgrounds"])):
            raise ApiRefused("invalid_field", "Choose an available actor or background for this post.")
        for key, selection in actors.items():
            if not isinstance(selection, dict) or set(selection) - {"hidden", "outfit", "expression"}:
                raise ApiRefused("invalid_field", "Unknown historical actor presentation.")
            outfits = allowed[key].get("outfits", {})
            outfit = selection.get("outfit", allowed[key].get("automatic_outfit"))
            if (("hidden" in selection and type(selection["hidden"]) is not bool)
                    or ("outfit" in selection and (not isinstance(outfit, str) or outfit not in outfits))
                    or ("expression" in selection and selection["expression"] not in outfits.get(outfit, ()))):
                raise ApiRefused("invalid_field", "The selected outfit or expression is unavailable.")
        base = api.store.check_definition(base_ref)
        source = api.store.check_source(base.ref.source)
        data = {"base": str(base.ref), "target": str(ref), "previous": stage["revision"],
                "override": {"actors": actors, "background": background}}
        target = ref.at(edit_revision(data))
        txn = api.store.transaction()
        txn.put(RecordEnvelope(target, data, owner=api.owner, extra={"schema": PRESENTATION}), None)
        txn.put(replace(source.manifest, heads={**source.manifest.heads,
                        f"{ref.kind}/{ref.entity_id}": target.revision}), source.etag)
        txn.commit(api.owner_handle)
        return page(api, args)
