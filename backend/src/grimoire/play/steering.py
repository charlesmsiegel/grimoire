"""Explicit owner steering for one director call. Only an already-written take can claim a request."""
from __future__ import annotations

import hashlib
import json

from grimoire.core.inference import InferenceStage
from grimoire.play.scene import _scenario_text
from grimoire.scene import SceneRefused, turn_id
from grimoire.scene.model import AuthoredDirection


def target(runner, context, by):
    scene = context.scene
    owner = runner._principal(scene, by)
    if owner not in runner.authority.owners or context.view.chats[scene.chat].record.owner != owner:
        raise SceneRefused("not_owner", "Only this chat's owner can direct a turn.")
    runner._ready(scene)
    if runner.runtime is None:
        raise SceneRefused("no_runtime", "Configure a provider before directing a turn.")
    if not runner.policy.cap_for(InferenceStage.DIRECTOR_GENERATION):
        raise SceneRefused("director_declined", "The current inference budget allows no director reply.")
    if not _scenario_text(context):
        raise SceneRefused("no_scenario", "A director reply needs a bound scenario or premise.")
    if scene.pending is not None and scene.pending.takes:
        raise SceneRefused("direction_pending", "Finish or pass the current take before directing a new one.")
    if scene.pending is None:
        number = scene.last.number + 1 if scene.last else 1
        tid = turn_id(scene.chat, number, runner.scenes.tag_for(scene.turns, number))
    else:
        tid = scene.pending.turn_id
    basis = [str(scene.chat), tid, runner.scenes.device(), context.captured.chat_etag, context.captured.scope_etag,
             scene.turns.last.etag if scene.turns.last else None]
    expected = hashlib.sha256(json.dumps(basis).encode()).hexdigest()
    return {"turn": tid, "expected": expected}


def prior(runner, chat, request):
    turns = runner.scenes.turns(chat)
    if not turns.complete or turns.conflicted or turns.fork:
        raise SceneRefused("turns_unreadable", "Resolve the scene's turn history before directing a generation.")
    for stored in (*turns.turns, *turns.set_aside):
        previous = stored.record.direction
        if previous is None or previous.request_id != request.request_id:
            continue
        if previous != request:
            raise SceneRefused("direction_mismatch", "This request ID already belongs to different instructions.")
        take = stored.record.takes[previous.take - 1]
        state = take.state
        if state == "running":
            state = "pending_or_uncertain"
        elif state == "proposed" and not take.lines:
            call = next(c for c in take.calls if c.stage == InferenceStage.DIRECTOR_GENERATION)
            uncertain = call.reason in ("network", "timeout", "truncated", "bad_response") and any(
                a.outcome != "not_sent" for a in call.attempts)
            state = "failed_or_uncertain" if uncertain else "failed"
        return {"turn": previous.turn, "request_id": previous.request_id, "state": state, "take": previous.take,
                "revision": previous.revision}
    return None


def direct(runner, chat, by, *, turn, expected, request_id, text):
    with runner.store.lock:
        if (not runner.authority.issued(by) or not by.trusted or by.principal not in runner.authority.owners
                or runner.store.read(chat).record.owner != by.principal):
            raise SceneRefused("not_owner", "Only this chat's owner can direct a turn.")
        request = AuthoredDirection(request_id, turn, expected, text, by.principal)
        recorded = prior(runner, chat, request)
        if recorded is not None:
            return recorded
        context = runner._context(chat)
        if target(runner, context, by) != {"turn": turn, "expected": expected}:
            raise SceneRefused("stale_direction", "The selected turn changed. Review the new target.")
    try:
        runner.generate(chat, by, speakers=(), director=True, _direction=request)
    except SceneRefused:
        # A concurrent submission can win the publication of the running take.
        with runner.store.lock:
            recorded = prior(runner, chat, request)
        if recorded is None:
            raise
        return recorded
    return prior(runner, chat, request)
