"""Explicitly quoted and reserved actor critiques. Drafts carry no authority to write a voice note."""
from dataclasses import replace
import json
import re

from grimoire.core.identity import ChatRef, InstanceRef, SourceRef
from grimoire.core.inference import InferencePolicy, OptionalRequest, TurnUsageLedger, plan_turn
from grimoire.import_v1.portrayal_sidecars import content_id
from grimoire.providers.meter import TurnMeter
from grimoire.store import RecordEnvelope, SourceManifest, StoredDefinition
from grimoire.store.jsonfmt import thaw
from grimoire.sync.errors import NoDeviceIdentity
from grimoire.sync.identity import device_of
from grimoire.textapi import ApiRefused

from .play_drift import _chat, _review

SCHEMA = "grimoire.voice-check/1"


def _request_id(args):
    rid = args.get("request_id")
    if not isinstance(rid, str) or not re.fullmatch("[0-9a-f]{32}", rid):
        raise ApiRefused("invalid_field", "A voice check needs its request identity.")
    return rid


def _target(ctx, args, rid):
    from . import providers
    from .prep.preparation import _estimate

    result, transcript = _review(ctx, args)
    row = next((r for r in result["actors"] if r["actor"] == args.get("actor")), None)
    if not row or row["proof"] != args.get("proof"):
        raise ApiRefused("changed", "The actor, scene or voice standard changed. Review it again.")
    models = providers.table(ctx.api)
    models.call("models", {})
    if ctx.runner.runtime is None:
        raise ApiRefused("not_configured", "Choose a model connection for a voice check.")
    current = row["prior"] if row["live"] else ""
    messages = (("system", "Judge only the named actor's expression against the supplied voice anchor. "
                 "Respond with one JSON object containing verdict and note. Verdict is drift, in_voice, or not_enough. "
                 "For drift, provide a one- or two-sentence corrective. Insufficient dialogue warrants not_enough."),
                ("user", f"Actor: {row['name']}\nVoice anchor:\n{row['anchor']}\nCurrent correction:\n{current}\n"
                 f"Table transcript:\n{transcript}"))
    offer = ctx.runner.runtime.critique_offer(messages)
    config = models.config
    if config is not None and (config.model, config.endpoint.provider_id) == (offer["model"], offer["provider"]):
        config = replace(config, max_output_tokens=offer["max_output_tokens"], fallbacks=(), attempts=1)
    else:
        config = None
    estimate = _estimate(config, messages)
    offer.update(input_tokens=estimate["prompt_tokens"], input_tokens_at_most=estimate["prompt_tokens_at_most"],
                 cost_at_most=estimate["cost_at_most"], cost_state=estimate["cost_state"])
    try:
        device = device_of(ctx.store)
    except NoDeviceIdentity:
        device = content_id(str(ctx.store.root))
    offer["approval"] = content_id([device, rid, result["chat"], row["actor"], row["proof"], offer])
    return row, messages, offer


def quote(ctx, args):
    with ctx.store.read_pass():
        return _target(ctx, args, _request_id(args))[2]


def _record(ctx, ref, manifest, expected, data):
    pin = ref.at("r-" + content_id(data)[:24])
    tx = ctx.store.transaction()
    tx.put(RecordEnvelope(pin, data, owner=ctx.owner, extra={"schema": SCHEMA}), None)
    tx.put(replace(manifest, heads={"review/request": pin.revision}), expected)
    tx.commit(ctx.handle)


def _finding(reply):
    if not isinstance(reply, str) or len(reply) > 4096:
        return {"verdict": "unknown", "note": ""}
    try:
        finding = json.loads(reply)
    except (ValueError, RecursionError):
        finding = None
    if not isinstance(finding, dict):
        return {"verdict": "unknown", "note": ""}
    verdict, note = finding.get("verdict"), finding.get("note")
    if verdict == "drift" and isinstance(note, str) and note.strip() and len(note) <= 1000:
        return {"verdict": verdict, "note": note.strip()}
    return {"verdict": verdict if verdict in ("in_voice", "not_enough") else "unknown", "note": ""}


def judge(ctx, args):
    with ctx.store.read_pass():
        chat = str(_chat(args))
        rid = _request_id(args)
        ref = SourceRef("guidance:review:" + rid, "review", "request")
        source = ctx.store.check_source(ref.source)
        marker = {"role": "scene_voice_check", "request_id": rid}
        if source != "missing_source":
            if isinstance(source, str) or source.manifest.extra.get("portrayal") != marker or source.manifest.owner != ctx.owner:
                raise ApiRefused("changed", "The voice check's reservation cannot be verified.")
            existing = ctx.store.check_definition(ref)
            if (not isinstance(existing, StoredDefinition) or existing.envelope.owner != ctx.owner or
                    existing.envelope.extra.get("schema") != SCHEMA):
                raise ApiRefused("changed", "The voice check's reservation cannot be verified.")
            prior = existing.envelope.payload
            if (existing.ref.revision != "r-" + content_id(prior)[:24] or prior.get("chat") != chat or
                    prior.get("actor") != args.get("actor") or prior.get("proof") != args.get("proof") or
                    not prior.get("approval") or prior["approval"] != args.get("approval")):
                raise ApiRefused("changed", "This request identity belongs to another approval.")
            if prior.get("status") != "finished":
                raise ApiRefused("already_reserved", "This check was reserved. A second call needs a new approval.")
            return thaw(prior["draft"])
        row, messages, offer = _target(ctx, args, rid)
        if args.get("approval") != offer["approval"]:
            raise ApiRefused("approval_required", "Approve the exact model, call and token budget.")
        manifest = SourceManifest(ref.source, ctx.owner, "Scene voice check", extra={"portrayal": marker})
        receipt = {"approval": offer["approval"], "chat": args["chat"], "actor": row["actor"],
                   "proof": row["proof"], "budget": offer, "status": "reserved"}
        _record(ctx, ref, manifest, None, receipt)
        reserved = ctx.store.check_source(ref.source)
        actor = InstanceRef.parse(row["actor"]).instance_id
        plan = plan_turn(ChatRef.parse(args["chat"]).campaign_id, rid, present_actor_ids=[actor],
                         optional_requests=[OptionalRequest("critique", actor, "voice drift review")],
                         policy=InferencePolicy({"critique": 1}, max_attempts_per_call=1))
        meter = TurnMeter(TurnUsageLedger(plan))
        result = ctx.runner.runtime.issue_critique(meter, plan.calls[0], messages, offer["wire_digest"])
        draft = {**_finding(result.reply), "actor": row["actor"], "proof": row["proof"], "status": result.status}
        _record(ctx, ref, reserved.manifest, reserved.etag, {**receipt, "status": "finished", "draft": draft})
        return draft


OPS = {"drift_quote": quote, "drift_judge": judge}
