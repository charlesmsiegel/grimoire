"""Owner-reviewed voice judgements for the qualified, on-stage NPCs of one imported scene."""
from collections.abc import Mapping
from dataclasses import asdict, replace

from grimoire.chats import scope_from_payload, scope_to_payload
from grimoire.core.identity import ChatRef, ScopeRef, SourceRef
from grimoire.generation.portrayal import clipped_anchor
from grimoire.import_v1.portrayal_sidecars import (
    FieldEvidence, addressable, anchor_fingerprint, content_id, guidance, policy_for_scope, stage_drift,
)
from grimoire.import_v1.voice import v1_voice_texts
from grimoire.scene import render, table_lines
from grimoire.textapi import ApiRefused


def _chat(args):
    if args.get("audience") != "director":
        raise ApiRefused("director_only", "Open the director's scene review.")
    try:
        return ChatRef.parse(args.get("chat"))
    except ValueError:
        raise ApiRefused("invalid_field", "Select a chat.") from None


def _review(ctx, args):
    from grimoire.play.scene import _readable, _stage_ok

    chat = _chat(args)
    context = ctx.runner._context(chat)
    scene = context.scene
    _readable(scene)
    _stage_ok(scene)
    evidence = FieldEvidence(ctx.store)
    transcript = render(table_lines(scene.records, scene.names, before=scene.imported, as_heard=True))
    actors = []
    for actor, voice in ctx.runner._speakers(context, None):
        ref = voice.actor_revision
        if ref is None:
            continue
        texts = v1_voice_texts(context.captured.snapshot.definition(ref))
        if not texts or not addressable(scene, texts.speaker):
            continue
        try:
            anchor = guidance(ctx.store, ctx.handle, ctx.owner, ref, "voice_anchor", chat.campaign_id, evidence=evidence)
            drift = guidance(ctx.store, ctx.handle, ctx.owner, ref, "voice_drift", chat.campaign_id, evidence=evidence)
        except ApiRefused:
            continue
        if not anchor["effective"]:
            continue
        row = {"actor": str(actor), "ref": str(ref), "name": texts.speaker,
               "anchor": clipped_anchor(anchor["effective"]), "prior": drift["local"],
               "fingerprint": anchor_fingerprint(" ".join(anchor["effective"].split()), anchor["nonce"]),
               "before_fingerprint": drift["fingerprint"], "live": drift["live"]}
        row["proof"] = content_id([str(chat), row, anchor["etag"], drift["etag"], str(actor),
                                   [str(a) for a in scene.on_stage], transcript])
        actors.append(row)
    return {"chat": str(chat), "actors": actors}, transcript


def review(ctx, args):
    with ctx.store.read_pass():
        return _review(ctx, args)[0]


def save(ctx, args):
    decisions = args.get("decisions")
    if not isinstance(decisions, list) or not decisions or any(not isinstance(d, Mapping) for d in decisions):
        raise ApiRefused("invalid_field", "Select the scene judgements to save.")
    with ctx.store.read_pass():
        current, _ = _review(ctx, args)
        campaign = ChatRef.parse(current["chat"]).campaign_id
        rows = {r["actor"]: r for r in current["actors"]}
        tx = ctx.store.transaction()
        changed = 0
        for decision in decisions:
            actor = decision.get("actor")
            row = rows.pop(actor, None) if isinstance(actor, str) else None
            if not row or not row["fingerprint"] or decision.get("proof") != row["proof"]:
                raise ApiRefused("changed", "The scene, anchor or prior voice note changed. Review it again.")
            verdict = decision.get("verdict")
            if verdict == "not_enough":
                continue
            if verdict == "in_voice":
                note, fingerprint = "", ""
            elif verdict == "drift":
                note = decision.get("note")
                if not isinstance(note, str) or not note.strip() or len(note) > 1000:
                    raise ApiRefused("invalid_field", "Write a correction of 1 to 1000 characters.")
                note, fingerprint = note.strip(), row["fingerprint"]
            else:
                raise ApiRefused("invalid_field", "Choose a voice verdict.")
            if (row["prior"], row["before_fingerprint"]) != (note, fingerprint):
                stage_drift(ctx.store, tx, ctx.owner, SourceRef.parse(row["ref"]), campaign,
                            note=note, fingerprint=fingerprint)
                changed += 1
        if changed:
            tx.commit(ctx.handle)
        return {"changed": changed}


def layout(ctx, args, *, save=False):
    chat = _chat(args)
    ctx.store.read(chat)
    ref = ScopeRef(chat.campaign_id)
    stored = ctx.store.read(ref)
    scope = scope_from_payload(ref, stored.record.schema, stored.record.payload)
    policy = policy_for_scope(scope, ctx.runner.portrayal_policy)
    if save:
        values = args.get("settings")
        if not isinstance(values, dict) or set(values) != set(asdict(policy)):
            raise ApiRefused("invalid_field", "Choose each voice and cast setting.")
        try:
            policy = replace(policy, **values)
        except ValueError as error:
            raise ApiRefused("invalid_field", str(error)) from None
        if args.get("expected") != stored.etag:
            raise ApiRefused("changed", "The campaign changed. Reopen its portrayal settings.")
        scope = replace(scope, extras={**scope.extras, "portrayal_layout": asdict(policy)})
        tx = ctx.store.transaction()
        tx.put(replace(stored.record, payload=scope_to_payload(scope)), stored.etag)
        tx.commit(ctx.handle)
        stored = ctx.store.read(ref)
    return {"settings": asdict(policy), "etag": stored.etag}


OPS = {"drift_review": review, "drift_save": save, "portrayal_layout": layout,
       "save_portrayal_layout": lambda ctx, args: layout(ctx, args, save=True)}
