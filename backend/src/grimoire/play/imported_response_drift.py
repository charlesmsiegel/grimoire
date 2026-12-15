"""Read historical length metrics from the prompt's verified V1 audience."""

from collections import defaultdict

from grimoire.chats.schemas import replay_protected
from grimoire.history_original import read_original
from grimoire.import_v1._replay_response_proof import accepted_parts
from grimoire.import_v1.history_knowledge import _conflict_free, original_posts, response_author_evidence
from grimoire.import_v1.replay_archive import MARKER as REPLAY_BINDING
from grimoire.import_v1.replay_safety import visibility
from grimoire.response_lengths.drift import observe
from grimoire.scene_material import read_file
from grimoire.scene.transcript import cast_heard
from grimoire.scene_instructions.records import digest
from grimoire.scene_responses.evidence import source_part
from grimoire.scene_responses.library import load_choices, source_files
from grimoire.store import StoreError, StoredDefinition
from grimoire.store.jsonfmt import thaw

from .historical_pages import _original_cast, history_record, story_pages


def _coordinate(part):
    return part["response_id"], part["variant"], part["post_id"], part["response_part"]


def _frozen_basis(store, history, record, rid, owner, files):
    from grimoire.scene_responses.continuation import _snapshot

    try:
        pointer = record.get("snapshot_ref")
        if not pointer and not isinstance(record, dict):
            record = {"snapshot": thaw(record.get("snapshot"))}
        frozen = _snapshot(store, history, record, rid, "primary", owner, files)
        if pointer:
            path = history.source.path.rsplit("/scenes/", 1)[0] + "/response-prompts/" + pointer
            pin = files[path]
            definition = store.check_definition(pin)
            if not isinstance(definition, StoredDefinition) or not _conflict_free(store, history.ref, pin, definition):
                return None
        return digest(frozen)
    except (ValueError, KeyError, TypeError, StoreError, OSError):
        return None


def _part_evidence(post, accepted, canonical, groups):
    if accepted is not None:
        matched = accepted.get(post.source.get("v1_index"))
        if matched is not None:
            part, record, _ = matched
            if part["post_id"] == post.source.get("v1_post_id"):
                return part, record, post.speaker.label
        return None
    part = post.source.get("v1_response")
    matches = canonical[_coordinate(part)] if part else ()
    if len(matches) == 1:
        return part, groups[part["response_id"]]["record"], matches[0].get("speaker")
    return None


def _windows(store, current, history, owner, limits):
    chat = history.ref
    stored = current.record
    if stored.owner != owner or not stored.extra.get("response_files"):
        return {}
    if not response_author_evidence(store, chat, stored, history):
        return {}
    actors = _original_cast(store, stored, history)
    speakers = defaultdict(list, {"grimoire": [None]})
    for actor in actors:
        ref = store.read(actor).envelope.payload["v1"]["ref"]
        speakers[ref.replace("/", ":", 1)].append(actor)
    unique_speakers = {ref: matches[0] for ref, matches in speakers.items()
                       if len(matches) == 1 and matches[0] in limits}
    if not unique_speakers:
        return {}
    files = source_files(store, history, owner, stored)
    canonical = defaultdict(list)
    groups, choices, accepted = {}, None, None
    marked = replay_protected(stored.schema) or stored.extra.get(REPLAY_BINDING) is not None
    replay = visibility(store, current, history) if marked else None
    if replay is not None and replay.accepted is not None:
        if (not replay.qualified or replay.projection_problem or replay.response_file is None
                or replay.response_file != files.get(f"campaigns/{history.source.campaign}/responses.json")):
            return {}
        original = original_posts(read_original(store, chat, history.source, owner))
        accepted = accepted_parts(read_file(store, replay.response_file, owner), history.source, original,
                                  replay.accepted)
    else:
        groups, rows = choices = load_choices(store, history, current, owner)
        for row in rows:
            part = source_part(groups, row, history.source.sha256)
            if part is not None:
                canonical[_coordinate(part)].append(row)
    pages = story_pages(store, chat, phase="prompt", choices=choices) or ()
    frozen = {}
    seen = {actor: [] for actor in limits}
    for page in reversed(pages):
        for post, audience in zip(reversed(page.posts), reversed(page.witnesses), strict=True):
            if not audience:
                continue
            evidence = _part_evidence(post, accepted, canonical, groups)
            if evidence is None:
                continue
            part, record, speaker = evidence
            rid = part["response_id"]
            author = record.get("actor_ref")
            if not isinstance(author, str) or author not in unique_speakers:
                continue
            actor = unique_speakers[author]
            if len(seen[actor]) >= limits[actor] or actor is not None and (actor not in audience or not cast_heard(post)):
                continue
            if (actor is None) != (speaker is None):
                continue
            if rid not in frozen:
                frozen[rid] = _frozen_basis(store, history, record, rid, owner, files)
            if frozen[rid] is not None and post.text is not None:
                identity = digest([str(chat), history.source.sha256, author, _coordinate(part), frozen[rid]])
                seen[actor].append(observe(identity, post.text))
        if all(len(seen[actor]) >= limits[actor] for actor in unique_speakers.values()):
            break
    return {actor: tuple(reversed(items)) for actor, items in seen.items()}


def imported_windows(store, chat, owner, limits):
    """Omit a correction whenever the source-equivalent generated evidence is unavailable."""
    if not limits:
        return {}
    try:
        current = store.read(chat)
        history = history_record(current.record, chat)
        return {} if history is None else _windows(store, current, history, owner, limits)
    except (ValueError, KeyError, TypeError, StoreError, OSError):
        return {}
