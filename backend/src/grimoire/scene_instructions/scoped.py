"""Open a native standing default from its campaign or source, independently of a historical chat."""
from __future__ import annotations

import json
from collections.abc import Mapping

from grimoire.core.identity import ScopeRef, SourceRef, LegacyId
from grimoire.history_original import OriginalUnavailable
from grimoire.import_v1 import ImportRefused, read_receipts
from grimoire.scene_material import SourceFile, read_file
from grimoire.store import StoredDefinition, StoredSource, RecordNotFound
from .composition import normalized_note
from .records import Field, InstructionRefused, current


def scope_field(store, owner, level, *, campaign=None, source=None, actor=None):
    if level == "world_default" and isinstance(source, str) and campaign is None:
        found = store.check_source(source)
        if not isinstance(found, StoredSource) or found.manifest.owner != owner:
            raise InstructionRefused("unknown_scope", "The requested world is unavailable.")
        scope, marker = source, found.manifest.extra.get("v1_import")
    elif level in ("campaign_default", "campaign_note", "character_note") and isinstance(campaign, str) and source is None:
        try:
            found = store.read(ScopeRef(campaign)).record
        except (ValueError, RecordNotFound) as error:
            raise InstructionRefused("unknown_scope", "The requested campaign is unavailable.") from error
        if found.owner != owner:
            raise InstructionRefused("unknown_scope", "The requested campaign is unavailable.")
        scope, marker = str(found.address), found.payload.get("v1_import")
    else:
        raise InstructionRefused("invalid_scope", "Choose a qualified world or campaign default.")
    note = level.endswith("_note")
    family = "authors_notes" if note else level
    target = scope
    archive = "native"
    pin = None
    if marker is not None:
        try:
            legacy = LegacyId.parse(marker["legacy_id"])
            if legacy.archive_id != marker["archive_id"]:
                raise ValueError
            archive = legacy.archive_id
            prefix = "/".join(legacy.path.split("/")[:2])
            if level == "character_note":
                if actor is None or actor.campaign_id != campaign:
                    raise InstructionRefused("unknown_actor", "Choose a character from this campaign.")
                instance = store.read(actor).envelope
                meta = instance.payload.get("v1", {})
                if (instance.owner != owner or not isinstance(meta, Mapping) or
                    meta.get("legacy_id") != str(LegacyId(archive, prefix + "/appearances.json")) or
                    not isinstance(meta.get("ref"),str) or not meta["ref"].startswith("characters/")):
                    raise InstructionRefused("unknown_actor", "The character has no verified imported membership here.")
                target = meta["ref"]
            path = prefix + ("/authors_notes.json" if note else "/default_prompt.md")
            matches = {row["ref"] for row in read_receipts(store, archive).mapping.get("instruction_sources", ())
                       if row.get("scope") == scope and row.get("family") == family and row.get("path") == path}
            if len(matches) > 1:
                raise InstructionRefused("instruction_conflict", "More than one reviewed original claims this default.")
            if matches:
                pin = SourceRef.parse(matches.pop())
                stored = store.check_definition(pin)
                if not isinstance(stored, StoredDefinition):
                    raise ValueError
                original = SourceFile(**stored.envelope.payload["source"])
                if (original.pin, original.scope, original.family, original.path, original.archive) != (pin, scope, family, path, archive):
                    raise ValueError
        except InstructionRefused:
            raise
        except (ImportRefused, TypeError, KeyError, ValueError) as error:
            raise InstructionRefused("instruction_unavailable", "The reviewed scope or original cannot be verified.") from error
    try:
        value = read_file(store, pin, owner).decode("utf-8") if pin else ""
        if note:
            raw = json.loads(value) if value else {}
            if not isinstance(raw,dict):
                raise ValueError
            if level == "character_note":
                if target == scope:
                    raise InstructionRefused("unknown_actor", "The character lacks an imported membership.")
                notes = raw.get("characters", {})
                if not isinstance(notes, dict):
                    raise ValueError
                value = normalized_note(notes.get(target.replace("/",":",1)))
            else:
                value = normalized_note(raw.get("campaign"))
    except InstructionRefused:
        raise
    except (ValueError, OriginalUnavailable) as error:
        raise InstructionRefused("instruction_unavailable", "The reviewed default is unreadable.") from error
    return Field(archive, scope, level, target, str(pin) if pin else "absent:" + scope + "/" + level,
                 value if note or value.strip() else "")


def scope_defaults(store, owner, campaign, actor=None):
    try:
        record = store.read(ScopeRef(campaign)).record
    except RecordNotFound:
        return {}
    if record.owner != owner:
        raise InstructionRefused("unknown_scope", "The scene belongs to another campaign owner.")
    field = scope_field(store, owner, "campaign_default", campaign=campaign)
    result = {field.level: current(store, field, owner)[0]}
    if record.payload.get("v1_import"):
        note = scope_field(store, owner, "campaign_note", campaign=campaign)
        result[note.level] = current(store, note, owner)[0]
        if actor is not None:
            try:
                note = scope_field(store, owner, "character_note", campaign=campaign, actor=actor)
                result[note.level] = current(store, note, owner)[0]
            except InstructionRefused as error:
                if error.reason != "unknown_actor":
                    raise
    world = record.payload.get("world")
    if isinstance(world, Mapping) and world.get("source"):
        field = scope_field(store, owner, "world_default", source=world["source"])
        result[field.level] = current(store, field, owner)[0]
    return result


def protect_new_chat(store, envelope, scope):
    from dataclasses import replace
    from grimoire.scene_responses.schemas import protected_schema
    values = scope_defaults(store, envelope.owner, scope.campaign_id)
    if not any(values.values()):
        from grimoire.chats import chat_from_payload
        chat = chat_from_payload(envelope.address,envelope.schema,envelope.payload)
        for member in chat.roster:
            try:
                character = scope_defaults(store,envelope.owner,scope.campaign_id,member.actor).get("character_note")
            except RecordNotFound:  # a new native actor in this same uncommitted start has no V1 membership
                continue
            if character:
                break
        else:
            return envelope
    return replace(envelope, schema=protected_schema(envelope.schema), extra={**envelope.extra, "scope_instructions":True})


def protect_scope_chats(store, field, owner):
    """The same commit that activates a shared instruction fences every established dependent chat."""
    from dataclasses import replace
    from grimoire.scene_responses.schemas import protected_schema
    from grimoire.store.layout import classify
    if field.level in ("campaign_default","campaign_note","character_note"):
        scopes = [ScopeRef.parse(field.scope)]
    elif field.level == "world_default":
        library = store.load()
        for problem in library.problems:
            key = classify(tuple(problem.path.split("/")))
            if key and key[0] == "scope":
                raise InstructionRefused("instruction_unavailable", "A campaign's world binding cannot be verified.")
        scopes = [ref for ref, entry in library.scopes.items() if entry.record.owner == owner
                  and isinstance((world := entry.record.payload.get("world")),Mapping) and world.get("source") == field.scope]
    else:
        return ()
    updates = []
    for scope in scopes:
        chats = store.campaign_chats(scope.campaign_id)
        if chats.problems:
            raise InstructionRefused("instruction_unavailable", "A dependent campaign chat is unreadable.")
        for saved in chats.records.values():
            record = saved.record
            if record.owner != owner:
                raise InstructionRefused("instruction_unavailable", "A dependent campaign chat has a different owner.")
            schema = protected_schema(record.schema)
            from grimoire.play.historical_pages import history_record
            if schema != record.schema or (history_record(record, record.address) is None and not record.extra.get("scope_instructions")):
                updates.append((replace(record, schema=schema, extra={**record.extra, "scope_instructions":True}), saved.etag))
    return updates
