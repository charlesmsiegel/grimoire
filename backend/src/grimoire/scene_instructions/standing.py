"""Read only the reviewed world, campaign, scene and selected character's own standing notes."""
from __future__ import annotations

import json
from collections.abc import Mapping

from grimoire.core.identity import ScopeRef, SourceRef
from grimoire.history_original import OriginalUnavailable, read_original
from grimoire.migrate_v1 import decode_v1_text, parse_frontmatter
from grimoire.scene_material import SourceFile, read_file
from grimoire.store import StoredDefinition
from .composition import compose, instructions, normalized_note, note_turn
from .records import Field, InstructionRefused, current


def _selected(store, history, record, owner, *, regex=False):
    scope = ScopeRef(history.ref.campaign_id)
    scope_record = store.read(scope).record
    if scope_record.owner != owner:
        raise InstructionRefused("instruction_unavailable", "The scene's campaign cannot be verified.")
    binding = scope_record.payload.get("world")
    world = binding.get("source") if isinstance(binding, Mapping) else None
    root = f"campaigns/{history.source.campaign}/"
    found = {}
    for raw in record.extra.get("response_files", ()):
        ref = SourceRef.parse(raw)
        saved = store.check_definition(ref)
        if not isinstance(saved, StoredDefinition) or saved.envelope.owner != owner or ref.kind != "instruction-file":
            raise OriginalUnavailable("missing reviewed scene instruction")
        src = SourceFile(**saved.envelope.payload["source"])
        if ref != src.pin or src.archive != history.source.archive_id:
            raise OriginalUnavailable("wrong reviewed instruction identity")
        eligible = ("world_regex","campaign_regex","global_regex","connection_regex") if regex else ("world_default","campaign_default","authors_notes")
        if src.family not in eligible:
            continue
        if src.family in ("world_default", "world_regex"):
            if src.scope != world:
                continue
        elif src.scope != str(scope) or (src.family not in ("global_regex","connection_regex") and not src.path.startswith(root)):
            raise OriginalUnavailable("wrong instruction owner")
        family = src.family
        if family == "connection_regex":
            if not (src.path.startswith("llm_connections/") and src.path.endswith(".regex.json")):
                raise OriginalUnavailable("wrong connection instruction path")
            family = "connection:" + src.path.split("/")[1].removesuffix(".regex.json")
        if family in found:
            raise OriginalUnavailable("multiple reviewed versions require reconciliation")
        found[family] = ref
    return str(scope), world, found


def fields(store, history, record, owner, actor=None):
    campaign, world, selected = _selected(store, history, record, owner)
    if actor is not None and (not isinstance(actor, str) or not actor.startswith("characters/") or
            not any(a.ref == actor and a.member and a.availability == "available" for a in history.appearances)):
        raise InstructionRefused("unknown_actor", "Choose a verified character from this scene.")
    scene = str(history.ref)
    source = history.source
    result = {}
    def add(key, level_scope, target, pin, value):
        original = str(pin) if pin else "absent:" + level_scope + "/" + key
        result[key] = Field(source.archive_id, level_scope, key, target, original, value)
    for family, scope in (("world_default", world), ("campaign_default", campaign)):
        if scope:
            pin = selected.get(family)
            try:
                txt = read_file(store, pin, owner).decode("utf-8") if pin else ""
            except UnicodeError as error:
                raise InstructionRefused("unreadable_instruction", "The standing prompt is not readable UTF-8.") from error
            add(family, scope, scope, pin, txt if txt.strip() else "")
    raw = read_original(store, history.ref, source, owner)
    meta, _ = parse_frontmatter(decode_v1_text(raw))
    add("focus", scene, source.scene_id or source.path, source.original_ref(history.ref), normalize_focus(meta.get("focus", "")))
    pin = selected.get("authors_notes")
    try:
        notes = json.loads(read_file(store, pin, owner)) if pin else {}
        if not isinstance(notes, dict):
            raise ValueError
    except (ValueError, UnicodeError, RecursionError) as error:
        raise InstructionRefused("unreadable_instruction", "The author-note source is unreadable.") from error
    add("campaign_note", campaign, campaign, pin, normalized_note(notes.get("campaign")))
    if source.scene_id:
        entries = notes.get("scenes")
        add("scene_note", scene, source.scene_id, pin,
            normalized_note(entries.get(source.scene_id) if isinstance(entries, dict) else None))
    if actor:
        entries = notes.get("characters")
        add("character_note", campaign, actor, pin,
            normalized_note(entries.get(actor.replace("/", ":", 1)) if isinstance(entries, dict) else None))
    return result


def normalize_focus(value):
    if not isinstance(value, str):
        return ""
    return "".join(" " if ch in "\r\n\v\f\x1c\x1d\x1e\x85\u2028\u2029" else ch for ch in value).strip()


def edited(field, value):
    if field.level.endswith("_note"):
        if value is None or (isinstance(value, dict) and isinstance(value.get("text"), str) and not value["text"].strip()):
            return None
        note = normalized_note(value)
        if note is None:
            raise InstructionRefused("invalid_field", "Supply author-note text, depth and cadence.")
        return note
    if not isinstance(value, str):
        raise InstructionRefused("invalid_field", "The standing prompt must be text.")
    return normalize_focus(value) if field.level == "focus" else (value if value.strip() else "")


def resolved(store, history, record, owner, actor=None):
    return {key: current(store, field, owner)[0] for key, field in fields(store, history, record, owner, actor).items()}


def cadence_basis(store, history, record, owner, values):
    from grimoire.import_v1.replay_safety import visibility
    from grimoire.scene_responses.library import scene_posts
    conditional = {k for k,v in values.items() if isinstance(v,dict) and v.get("every",1)>1}
    if not history or not conditional:
        return [], {}
    replay = visibility(store, store.read(history.ref), history)
    if replay.accepted is not None and (not replay.qualified or replay.projection_problem):
        return [], dict.fromkeys(conditional, "replay_cadence_unverified")
    _, posts = scene_posts(store, history, owner, record.extra.get("response_players"))
    if replay.qualified:
        posts = [row for row in posts if replay.permits(row["ordinal"])]
    unresolved = any(row["role"] == "unresolved" and row["kind"] == "text" for row in posts)
    return posts, dict.fromkeys(conditional, "cadence_unverified") if unresolved else {}
