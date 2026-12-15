"""Owner editing and retrospective scene review over the active native history."""
from __future__ import annotations

from grimoire.core.authority import DIRECTOR
from grimoire.core.identity import WrapUpRef
from grimoire.core.knowledge import Moment
from grimoire.effects import accepted_from_payload, wrapup_id
from grimoire.effectstore import InvalidEffect, TurnEffectsLibrary
from grimoire.history_original import OriginalUnavailable
from grimoire.scene_instructions.records import InstructionRefused, current, digest, stage
from grimoire.scene_instructions.standing import fields, edited
from grimoire.scene_instructions.steering import steering_field, validate_entries
from grimoire.store import RecordNotFound
from .errors import ApiRefused
from .recovered import _required
from .response_lengths import response_override


def _steering(api, args, save=False):
    _, history, chat = _required(api, args)
    field = steering_field(api.store, history, api.owner)
    if save:
        from grimoire.scene_responses.schemas import protected_schema
        from dataclasses import replace
        edits = validate_entries(args.get("entries"))
        txn = api.store.transaction()
        if stage(api.store, txn, field, api.owner, edits, args.get("expected")):
            schema = protected_schema(chat.record.schema)
            if schema != chat.record.schema:
                txn.put(replace(chat.record, schema=schema), chat.etag)
            txn.commit(api.owner_handle)
    rows, expected, _ = current(api.store, field, api.owner)
    return {"entries": rows, "expected": expected, "original": field.original}


def _scope(api, args, save=False):
    from grimoire.scene_instructions.scoped import scope_field
    if api.player != api.owner:
        raise ApiRefused("not_owner", "Only the owner may open these instructions.")
    field = scope_field(api.store, api.owner, args.get("level"), source=args.get("source"), campaign=args.get("campaign"))
    if save:
        txn = api.store.transaction()
        if stage(api.store, txn, field, api.owner, edited(field, args.get("value")), args.get("expected")):
            from grimoire.scene_instructions.scoped import protect_scope_chats
            for envelope, etag in protect_scope_chats(api.store, field, api.owner):
                txn.put(envelope, etag)
            txn.commit(api.owner_handle)
    value, expected, _ = current(api.store, field, api.owner)
    return {"value": value, "expected": expected, "original": field.original, "scope": field.scope, "level": field.level}


def _standing(api, args, save=False):
    _, history, chat = _required(api, args)
    scoped = fields(api.store, history, chat.record, api.owner, args.get("actor"))
    if save:
        level = args.get("level")
        if not isinstance(level, str) or level not in scoped:
            raise InstructionRefused("invalid_scope", "Choose an instruction belonging to this scene.")
        field = scoped[level]
        txn = api.store.transaction()
        if stage(api.store, txn, field, api.owner, edited(field, args.get("value")), args.get("expected")):
            from grimoire.scene_instructions.scoped import protect_scope_chats
            for envelope, etag in protect_scope_chats(api.store, field, api.owner):
                txn.put(envelope, etag)
            txn.commit(api.owner_handle)
    rows = {}
    for level, field in scoped.items():
        try:
            value, expected, _ = current(api.store, field, api.owner)
        except InstructionRefused as error:
            if error.reason != "instruction_conflict":
                raise
            from grimoire.scene_instructions.conflicts import inspect
            rows[level] = {"conflict": inspect(api.store, field, api.owner), "peers": list(api.peers)}
            continue
        rows[level] = {"value": value, "expected": expected, "scope": field.scope, "target": field.target,
                       "original": field.original}
    from grimoire.scene_instructions.layout import describe
    from grimoire.scene_instructions.standing import cadence_basis
    _, omissions = cadence_basis(api.store, history, chat.record, api.owner, {k:v.get("value") for k,v in rows.items()})
    return {"fields": rows, "omissions":omissions, "layout": describe(api.store, history, chat.record, api.owner)}


def resolve_instruction(api, args):
    from grimoire.scene_instructions.conflicts import resolve
    _, history, chat = _required(api, args)
    try:
        with api.store.read_pass():
            if args.get("level") == "steering":
                field = steering_field(api.store, history, api.owner)
            else:
                field = fields(api.store, history, chat.record, api.owner, args.get("actor")).get(args.get("level"))
            if not field:
                raise InstructionRefused("invalid_scope", "Choose a direction belonging to this scene.")
        return resolve(api, field, args)
    except InstructionRefused as error:
        raise ApiRefused(error.reason, str(error)) from error


def _review(api, args, save=False):
    chat, history, record = _required(api, args)
    steering = _steering(api, args)
    scan = api.store.campaign_accepted(chat.campaign_id)
    if scan.problems:
        raise ApiRefused("evidence_unavailable", "Some accepted events are unreadable.")
    events = []
    for ref, saved in scan.records.items():
        event = accepted_from_payload(ref, saved.record.schema, saved.record.payload)
        if event.active and event.chat == chat and event.moment.scene_id == chat.chat_id:
            events.append((event.moment.sequence, event.event_id, saved.etag))
    events.sort()
    turns = api.runner.scenes.turns(chat)
    if not turns.complete or turns.conflicted:
        raise ApiRefused("scene_conflict", "Resolve this scene's conflicting turns before reviewing it.")
    wrap = WrapUpRef(chat.campaign_id, wrapup_id(chat, chat.chat_id))
    try:
        previously = api.store.read(wrap)
    except RecordNotFound:
        previously = None
    from .recovered import page
    story = []
    for number in range(1, history.page_count + 1):
        rows = page(api, {"chat": str(chat), "page": number})["posts"]
        story.extend({"speaker": row["label"], "text": row["text"]} for row in rows
                     if row["kind"] == "text" and not row["excluded"] and row["role"] != "unresolved" and row["text"].strip())
    live = api._open({"chat": str(chat)})
    for turn in live["turns"]:
        story.extend({"speaker": row["speaker"], "text": row["text"]} for row in turn["posts"]
                     if not row["withheld"] and not row["private"])
        if turn["kept"]:
            story.extend({"speaker": row["speaker"], "text": row["text"]} for row in turn["kept"]["lines"])
    through = max((row[0] for row in events), default=0)
    basis = digest([str(chat), record.etag, steering["expected"], events, history.source.sha256,
                    [(str(ref), stored.etag) for ref, stored in api.store.campaign_turns(chat.campaign_id).records.items()
                     if stored.record.payload.get("chat") == str(chat)], previously.etag if previously else None])
    if save:
        if args.get("expected") != basis:
            raise ApiRefused("changed", "The steering, story or evidence changed. Review this scene again.")
        if not story and not events:
            raise ApiRefused("no_evidence", "This scene has no transcript or accepted events to review.")
        library = api.runner.effects or TurnEffectsLibrary(api.store, api.owner_handle, issued=api.authority.issued,
                                                          clock=api.clock, new_id=api._new_image, owner=api.owner)
        change = library.wrap_up(chat, chat.chat_id, through=Moment(through, chat.chat_id),
                                 summary=args.get("summary"), cites=args.get("cites"), written_by=api.owner,
                                 requested_by=DIRECTOR, expected=previously.etag if previously else None)
        change.commit()
        return {"saved": str(change.ref)}
    return {"basis": basis, "steering": [e["text"] for e in steering["entries"]],
            "cites": [e[1] for e in events], "summary": previously.record.payload["summary"] if previously else "",
            "story": story}


def _operation(api, args, action, save=False):
    try:
        with api.store.lock:
            return action(api, args, save)
    except (InstructionRefused, InvalidEffect) as error:
        raise ApiRefused(error.reason, str(error)) from error
    except OriginalUnavailable as error:
        raise ApiRefused("instruction_unavailable", str(error)) from error


def generate_opener(api, args):
    response = response_override(args)
    chat, _, _ = _required(api, args)
    mode, seed = args.get("mode"), args.get("seed", "")
    if mode not in ("generate", "adapt") or not isinstance(seed, str) or len(seed) > 1900 or (mode == "adapt" and not seed.strip()):
        raise ApiRefused("invalid_field", "Choose an opening mode and an adaptation seed of up to 1900 characters.")
    api.runner.generate(chat, api.owner_handle, speakers=(), director=True, response=response, _opener=(mode, seed))
    return api._scene(chat)


def generate_offscreen(api, args):
    from grimoire.core.identity import InstanceRef
    chat, _, _ = _required(api, args)
    scene = api.runner.open(chat)
    if any(scene.controller(actor) != DIRECTOR for actor in scene.on_stage):
        raise ApiRefused("player_present", "Choose a scene whose present cast is entirely director-controlled.")
    target = args.get("speaker")
    if target == "director":
        api.runner.generate(chat, api.owner_handle, speakers=(), director=True, _offscreen=True)
    else:
        try:
            actor = InstanceRef.parse(target)
        except (TypeError, ValueError) as error:
            raise ApiRefused("invalid_field", "Select a participating actor or the director.") from error
        if actor not in scene.on_stage or scene.controller(actor) != DIRECTOR:
            raise ApiRefused("offscreen_actor_unavailable", "Choose a present director-controlled actor.")
        api.runner.generate(chat, api.owner_handle, speakers=(actor,), _offscreen=True)
    return api._scene(chat)


OPS = {"instructions.scope_read": lambda api, args: _operation(api, args, _scope),
       "instructions.scope_save": lambda api, args: _operation(api, args, _scope, True),
       "instructions.resolve": resolve_instruction, "scene.generate_opener": generate_opener, "scene.generate_offscreen": generate_offscreen, "instructions.read": lambda api, args: _operation(api, args, _standing),
       "instructions.save": lambda api, args: _operation(api, args, _standing, True),
       "steering.read": lambda api, args: _operation(api, args, _steering),
       "steering.save": lambda api, args: _operation(api, args, _steering, True),
       "scene.end_review": lambda api, args: _operation(api, args, _review),
       "scene.end_save": lambda api, args: _operation(api, args, _review, True)}
