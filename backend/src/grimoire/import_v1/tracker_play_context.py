"""Open the currently selected Tracker witness for an ordinary actor request."""

from collections.abc import Mapping
from dataclasses import dataclass, replace
from hashlib import sha256

from grimoire.chats.schemas import replay_protected
from grimoire.core.identity import InstanceRef, SourceRef
from grimoire.history_original import _index as original_descriptors
from grimoire.history_original import read_original
from grimoire.scene_material import file_descriptors, read_file
from grimoire.scene_responses.evidence import source_part, tracker_keys
from grimoire.scene_responses.library import load_choices, pinned_files, scene_posts
from grimoire.store import StoredDefinition
from grimoire.store.jsonfmt import etag
from grimoire.store.layout import address_parts
from grimoire.textapi import ApiRefused

from ._replay_response_proof import accepted_parts
from ._stage_tracker import _META, _digest
from .history_knowledge import original_posts
from .replay_archive import MARKER as REPLAY_BINDING
from .replay_safety import visibility
from .tracker_history_records import address, head_path, held, record_path
from .tracker_history_view import _UNAVAILABLE, _evidence, _play_body, _read_edition, find_history
from .tracker_layer_view import play_settings
from .tracker_play_projection import TrackerValue, actor_lines, prompt_lines
from .tracker_play_rules import excluded_subjects, native_post_count


@dataclass(frozen=True, slots=True)
class ActorTrackerContext:
    projection: tuple[TrackerValue, ...]
    basis: tuple


def _selected_story(store, history, current, owner):
    record = current.record
    marked = replay_protected(record.schema) or record.extra.get(REPLAY_BINDING) is not None
    replay = visibility(store, current, history) if marked else None
    if replay is None or replay.accepted is None:
        groups, posts = load_choices(store, history, current, owner)
        return groups, posts, None
    if not replay.qualified or replay.projection_problem:
        return None

    marker = record.payload.get("v1_import", {})
    players = record.extra.get("response_players", marker.get("response_players") if isinstance(marker, Mapping) else None)
    _, posts = scene_posts(store, history, owner, players)
    groups = {}
    if replay.response_file is not None:
        original = original_posts(read_original(store, history.ref, history.source, owner))
        accepted = accepted_parts(read_file(store, replay.response_file, owner), history.source, original, replay.accepted)
        groups = {part["response_id"]: {"active": part["variant"], "record": response}
                  for part, response, _ in accepted.values()}
    return groups, posts[:replay.accepted], replay.evidence


def _selected_witness(store, owner, chat):
    identity, receipt, approvals, held_receipt = _evidence(store, owner, chat.scope, chat)
    if held_receipt:
        return None
    history, current = find_history(store, chat)
    coordinate = address(identity["archive"], identity["scope"], history.source.scene_id)
    approved = receipt.get("tracker_play_heads", {}).get(coordinate.source)
    if approved is None:
        return None
    episode, edition = _read_edition(store, owner, identity, approvals, history.source.scene_id, None)
    if str(edition) != approved or episode["missing_rows"] or episode["removed"] or episode["directory"] != "available":
        return None
    story = _selected_story(store, history, current, owner)
    if story is None:
        return None
    groups, posts, replay_proof = story
    keys, owners = tracker_keys(groups, posts)
    hidden = {key for ordinal, key in owners.items() if posts[ordinal].get("excluded")}
    if any(post.get("response_id") and not post.get("excluded") and index not in owners for index, post in enumerate(posts)):
        return None
    for ordinal, key in reversed(keys):
        if key in hidden:
            continue
        item = episode["rows"].get(key)
        if item is None:
            response = key.rsplit("-", 1)[0] + "-"
            if key.startswith("r-") and any(other.startswith(response) for other in episode["rows"]):
                return None
            continue
        index = item.get("index")
        if index and index.get("recorded_status") in ("pending", "failed"):
            continue
        if not index or index.get("recorded_status") != "ok" or not item.get("play_witness"):
            return None
        if key.startswith("r-") and source_part(groups, posts[ordinal], history.source.sha256) is None:
            return None
        return _witness(store, owner, history, current, episode, edition, item, key, posts, ordinal, replay_proof)
    return None


def _witness(store, owner, history, current, episode, edition, item, key, posts, ordinal, replay_proof):
    snapshot = SourceRef.parse(item["snapshot"])
    play = SourceRef.parse(item["play_witness"])
    story_paths = _story_dependencies(store, owner, history, current.record, ordinary=replay_proof is None)
    paths = (record_path(edition), record_path(snapshot), record_path(play),
             "/".join(address_parts(history.ref)), *story_paths)
    if held(store, head_path(edition), paths):
        return None
    witness, values, _ = _play_body(store, owner, edition, episode, item, key)
    proof = witness["proof"]
    if proof.get("post_id") != posts[ordinal].get("post_id") or proof.get("prefix") != _prefix(posts, ordinal):
        return None
    roster = {row["actor"]: row.get("source") for row in current.record.payload["roster"]}
    return ((episode["archive"], episode["campaign"]), witness, values, len(posts), roster,
            (str(edition), str(play), current.etag, paths, replay_proof))


def _story_dependencies(store, owner, history, record, *, ordinary):
    origin = history.source
    original = origin.original_ref(history.ref)
    yield record_path(original)
    for part in original_descriptors(store, history.ref, origin, owner):
        yield record_path(SourceRef.parse(part["ref"]))
    # A qualified Replay witness already checks its approved response and linked evidence.
    if not ordinary:
        return
    if "response_state" in record.extra:
        yield record_path(SourceRef.parse(record.extra["response_state"]))
    response = f"campaigns/{origin.campaign}/responses.json"
    alternate = origin.path[:-3] + ".alts.json"
    for path, (pin, _) in pinned_files(store, history, record, owner).items():
        if path in (response, alternate):
            yield record_path(pin)
            for part in file_descriptors(pin, store.check_definition(pin).envelope):
                yield record_path(SourceRef.parse(part["ref"]))


def _prefix(posts, ordinal):
    prefix = sha256()
    for post in posts[:ordinal + 1]:
        message = {key: post[key] for key in (*_META, "role", "speaker") if key in post and post[key] is not None}
        message["content"] = post["content"]
        prefix.update(_digest(message).encode("ascii"))
    return prefix.hexdigest()



def checked_subject(store, owner, archive, campaign, ref, entry, bindings):
    """Verify the currently bound source edition and its consent evidence for an imported subject."""
    instance = InstanceRef.parse(entry["instance"])
    base = SourceRef.parse(entry["base"])
    if bindings.get(str(instance)) != str(base):
        return None
    path = "/".join(address_parts(instance))
    if held(store, path, (record_path(base),)) or not isinstance(store.check_definition(base), StoredDefinition):
        return None
    current = store.read(instance).envelope
    origin = current.payload.get("v1", {})
    if (current.owner != owner or not isinstance(origin, Mapping)
            or current.payload.get("source") != str(base)
            or origin.get("ref") != ref.replace(":", "/", 1)
            or origin.get("legacy_id") != f"v1:{archive}:campaigns/{campaign}/appearances.json"):
        return None
    return base, path


def context(store, owner, scene, actor, *, limit=2_400):
    try:
        with store.read_pass():
            selected = _selected_witness(store, owner, scene.chat)
            if selected is not None:
                return _actor_context(store, owner, scene, actor, selected, limit=limit)
    except (ApiRefused, *_UNAVAILABLE):
        return None


def has_current_actor_context(runner, owner, chat, selected):
    """Check the same cast, control, Stage and projection that ordinary Actor context uses."""
    from grimoire.core import ControlAssignment
    from grimoire.generation import npc_messages
    from grimoire.play.adjudicate import check_decided
    from grimoire.play.boundaries import check_presented
    from grimoire.play.response_lengths import generation_options
    from grimoire.play.scene import _room, _table_audience, _table_known, next_take_number
    from grimoire.runtime.runtime import NpcTrackerRequest
    from grimoire.scene import SceneRefused

    try:
        with runner.store.read_pass():
            actual = runner._context(chat)
            current = actual
            scene = current.scene
            runner._ready(scene)
            # Preview Continue's ordinary defaults without granting control, including partial seating.
            defaults = tuple(ControlAssignment(change.campaign_id, change.actor_id, change.controller_id)
                             for change in runner._unseated_controls(current, owner))
            unseated = {assignment.actor_id for assignment in defaults}
            if defaults:
                scene = replace(scene, controls=(*scene.controls, *defaults))
                current = replace(current, scene=scene)
            check_presented(runner, chat, _table_audience(scene, owner), complete=_table_known(scene))
            runner._generation_cast(current)
            check_decided(runner, scene.pending)
            next_take_number(scene.pending)
            recorded = runner._checked_decisions(actual, scene.pending, scene.records, verify_durable=True)
            ledger, _ = runner._knowledge(chat)
            if ledger.quarantined or ledger.problems:
                return False
            speakers = runner._speakers(current, None)
            options = generation_options(
                runner.store, chat, runner.store.read(chat).record.owner, {}, opening=False,
                speakers=tuple(actor for actor, _ in speakers), turns=scene.records,
                current_turns=lambda: scene.records, budget=runner.budget.max_tokens)
            guidance = options.get("response_guidance")
            for actor, voice in speakers:
                prospective = actor.instance_id in unseated
                if prospective and runner.secrets:
                    continue
                try:
                    _room(scene, actor)
                    projection = _actor_context(runner.store, owner, scene, actor, selected, limit=2_400)
                    if projection is None:
                        continue
                    # Estimate with the ordinary brief. Without a seat, leave consolidated memory
                    # unread until the Director has the actual authority to open it.
                    brief = runner._actor_assembly(current, actor, voice, scene.records, ledger,
                                                   recorded=recorded.get(actor),
                                                   read_memory=not prospective, response_guidance=guidance)["brief"]
                    lines, restricted = prompt_lines(projection.projection, brief, runner.secrets)
                    if lines:
                        request = NpcTrackerRequest(lines, restricted, (), runner.budget.max_tokens, None)
                        standing = brief.standing.budget if brief.standing else None
                        messages = npc_messages(brief)
                        if guidance is not None:
                            messages = guidance(messages, brief)
                        if request.messages(messages, standing) is not None:
                            return True
                except (ApiRefused, SceneRefused, *_UNAVAILABLE):
                    continue
            return False
    except (SceneRefused, ApiRefused, *_UNAVAILABLE):
        return False


def _actor_context(store, owner, scene, actor, selected, *, limit):
    from grimoire.play.scene import _perceived

    (archive, campaign), witness, snapshot, count, bindings, basis = selected
    fields, layers = play_settings(store, owner, archive, scene.chat)
    if not fields:
        return None
    roster, viewer, perceived = {}, None, set()
    cast = frozenset(scene.on_stage)
    sight = frozenset(_perceived(scene, actor))
    revisions = {}
    for ref, entry in witness["actors"].items():
        instance = InstanceRef.parse(entry["instance"])
        if instance not in cast:
            continue
        proof = checked_subject(store, owner, archive, campaign, ref, entry, bindings)
        if proof is None:
            continue
        base, path = proof
        if scene.portrayals.get(instance) != base:
            continue
        revisions[path] = etag(store.read_exact(path))
        if instance == actor:
            viewer = ref
        roster[ref] = scene.names.get(instance, "")
        if instance in sight:
            perceived.add(ref)
    if viewer is None:
        return None
    native = native_post_count(scene.records)
    excluded = excluded_subjects(witness["rules"], count + native)
    lines = actor_lines(snapshot, witness, fields, viewer=viewer, roster=roster, perceived=perceived,
                        excluded=excluded, limit=limit)
    if not lines:
        return None
    return ActorTrackerContext(lines, (*basis, layers, revisions, count + native, tuple(scene.cast), scene.future_revision))
