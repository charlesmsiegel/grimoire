"""Source-proofed, single-dispatch reroll and Keep writing generation."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict

from grimoire.core.authority import DIRECTOR
from grimoire.core.identity import validate_segment
from grimoire.core.inference import TurnUsageLedger
from grimoire.generation.plan import plan_generation_turn
from grimoire.play.historical_pages import _original_cast
from grimoire.play.tracing import record_calls
from grimoire.providers import request_digest
from grimoire.providers.cancel import CancelToken
from grimoire.history_original import OriginalUnavailable
from grimoire.scene import SceneRefused
from grimoire.scene_instructions.records import InstructionRefused
from grimoire.textapi.errors import ApiRefused
from grimoire.providers.meter import TurnMeter
from grimoire.scene_instructions.records import Field, current, digest, stage
from grimoire.scene_instructions.steering import appended, steering_field
from grimoire.scene_material import read_file
from .library import load_choices, source_files
from .selection import ChoiceRefused, invalidation, project_variant, put_state, read_state
from .regex import Rules
from .rewrites import joined_original, originals


def refusal(reason, message):
    raise ChoiceRefused(reason, message)


def _slot(chat, owner, request_id):
    try:
        validate_segment(request_id, "request_id")
    except ValueError:
        refusal("invalid_field", "Choose a stable generation request ID.")
    return Field("native", str(chat), "response-request", request_id, "owner:" + digest(owner), None)


def cancel_request(api, args):
    chat = api._chat(args)
    request = args.get("request_id")
    slot = _slot(chat, api.owner, request)
    with api.store.lock:
        if api.player != api.owner or api.store.read(chat).record.owner != api.owner:
            refusal("not_owner", "Only the owner may cancel this request.")
        saved, _, _ = current(api.store, slot, api.owner)
        if saved is None:
            refusal("request_unknown", "This request has no accepted reservation.")
        token = api.response_cancels.get(slot.ref)
        if token is None or saved.get("finished"):
            return saved["result"]
        token.cancel()
        return {"request_id":request,"status":"cancelling"}


def _snapshot(store, history, record, rid, part, owner, files):
    key = "resume_snapshot" if part == "resume" else "snapshot"
    pointer = record.get(key + "_ref")
    if pointer:
        if not isinstance(pointer, str) or not re.fullmatch(re.escape(rid) + "/" + part + "-[a-f0-9]{64}\\.json", pointer):
            refusal("snapshot_identity", "The frozen prompt has a different response or phase.")
        path = history.source.path.rsplit("/scenes/",1)[0] + "/response-prompts/" + pointer
        ref = files.get(path)
        if not ref:
            refusal("snapshot_missing", "The selected frozen prompt is unavailable.")
        data = read_file(store, ref, owner)
        if not pointer.endswith(hashlib.sha256(data).hexdigest() + ".json"):
            refusal("snapshot_digest", "The frozen prompt differs from its recorded digest.")
        try:
            value = json.loads(data)
        except (ValueError, RecursionError):
            refusal("snapshot_malformed", "The frozen prompt is unreadable.")
    else:
        value = record.get(key)
    if not isinstance(value, dict) or value.get("version") != 1 or not isinstance(value.get("profiles", {}), dict):
        refusal("historical_context_unavailable", "This reply has no supported frozen context.")
    return value


def _messages(snapshot, mode, partial, guidance, words=None, *, resolve=lambda _: None):
    def build(model, prefill):
        profile = "glm-5.3" if model == "z-ai/glm-5.3" else model
        value = snapshot.get("profiles", {}).get(profile, snapshot.get("unprofiled"))
        if (not isinstance(value, list) or len(value) != 2 or not isinstance(value[0], list) or not value[0]):
            refusal("snapshot_unsupported", "This prompt needs an unsupported historical message or tool.")
        from grimoire.providers.request import tagged_messages
        try:
            messages = tagged_messages(value[0], resolve)
        except ValueError:
            refusal("snapshot_unsupported", "This prompt needs an unsupported historical message or tool.")
        if mode == "extend" and prefill:
            if guidance:
                messages.append(("system", "Direction for the continuation: " + guidance))
            messages.append(("assistant", partial))
            return messages, "prefill"
        if mode == "extend":
            messages.extend((("assistant",partial), ("user","Continue the reply from where it ended. Write only the continuation."
                                                       + (" Aim for " + str(words) + " words." if words else "")
                                                       + ("\nDirection: " + guidance if guidance else ""))))
            return messages, "instruction"
        if guidance:
            messages.append(("system","Direction for this new response: " + guidance))
        return messages, "reroll"
    return build


def _guard(api, history, current_chat, group, posts, mode):
    from grimoire.import_v1._history_publish import local_state
    from grimoire.textapi.response_choices import _witnesses, _writable
    _writable(api, history.ref)
    reason = local_state(api.store, history.ref, {})
    if reason or group["blocked"]:
        refusal(reason or group["blocked"], "The original response is no longer eligible for this operation.")
    record = group["record"]
    members = [i for i,p in enumerate(posts) if p.get("response_id") == group["id"]]
    if not members:
        refusal("response_not_published", "The current scene contains no parts of this reply.")
    if any(p.get("context_changed") for p in (posts[i] for i in members)):
        refusal("context_changed", "The earlier context changed. The frozen input must be reviewed.")
    if mode == "extend" and any(
        post.get("response_id") != group["id"]
        for post in posts[members[0]:]
        if post.get("kind") not in ("roll", "transition", "note")
    ):
        refusal("not_last_response", "Only the trailing reply can be continued.")
    latest = max((str(p["excluded"]) for p in posts[:members[0]] if p.get("excluded")), default="")
    if latest and latest >= str(record.get("created","")):
        refusal("context_excluded", "This frozen prompt may contain a now-excluded post.")
    if history.source.path[:-3] + ".review.json" in source_files(api.store,history,api.owner,current_chat.record):
        refusal("review_pending", "This scene has a pending end-of-scene review.")
    rolls, proposal = _witnesses(api, history)
    if (record.get("mechanically_locked") or any(p.get("kind") == "roll" for p in posts[members[0]:])
            or rolls and not any(p.get("kind") == "roll" for p in posts)):
        refusal("applied_mechanics", "Mechanical outcomes depend on the current reply.")
    if isinstance(proposal, dict) and proposal.get("status") in ("pending","resolving","resolved","declined"):
        refusal("proposal_pending", "Finish the outstanding roll before generating.")
    if any(r.get("status") in ("pending","paused","incomplete") for r in group.get("rounds",{}).values() if isinstance(r,dict)):
        refusal("round_open", "Finish the outstanding round before generating.")
    scene = api.runner.open(history.ref)
    api.runner._ready(scene)
    api.runner._check_now(history.ref, api.owner)
    actor_ref = record.get("actor_ref")
    if actor_ref == "grimoire":
        return scene, None, members
    original = _original_cast(api.store, current_chat.record, history)
    claimed = [actor for actor in original if api.store.read(actor).envelope.payload["v1"]["ref"].replace("/",":",1) == actor_ref]
    if len(claimed) != 1 or claimed[0] not in scene.on_stage or scene.controller(claimed[0]) != DIRECTOR:
        refusal("response_actor_unverified", "The original same-scope speaking character is unavailable or player-controlled.")
    return scene, claimed[0], members


def _joiner(text, mode):
    if mode == "prefill":
        lead = text[:len(text)-len(text.lstrip())]
        return "\n\n" if lead.count("\n") > 1 else "\n" if "\n" in lead else " " if lead else ""
    first = text.strip()[:1]
    return " " if first.islower() or first in ".,;:!?)]}’”" else "\n\n"


def generate(api, args, mode):
    from grimoire.textapi.recovered import _required
    from grimoire.import_v1.replay_safety import dispatch_basis, refusal_frozen
    chat = api._chat(args)
    request = args.get("request_id")
    allowed = {"request_id","group","variant","expected","guidance","chat"}
    if set(args) - allowed:
        refusal("unsupported_override", "These generation overrides are unavailable.")
    slot = _slot(chat, api.owner, request)
    submitted = {k:v for k,v in args.items() if k not in ("chat","request_id")}
    claim_args = {"kind":mode, "arguments":submitted}
    with api.store.lock:
        home = api.store.read(chat)
        if home.record.owner != api.owner or api.owner != api.player:
            refusal("not_owner", "This response belongs to a different owner.")
        _, history, here = _required(api, args)
        refusal_frozen(api.store, here, history)
        replay = dispatch_basis(api.store, chat)
        previous, expected_slot, _ = current(api.store, slot, api.owner)
        if previous is not None:
            if previous["submitted"] != claim_args:
                refusal("request_collision", "This request ID already names a different generation.")
            return previous["result"]
        if args.get("expected",here.etag) != here.etag:
            refusal("changed", "The scene changed after this request was prepared.")
        from grimoire.chats.schemas import knowledge_protected
        from grimoire.import_v1.history_knowledge import POLICY, dispatch_guard, guard_basis

        visibility = guard_basis(api.store, chat)
        if (knowledge_protected(here.record.schema) or here.record.extra.get(POLICY) is not None
                or visibility is not None and visibility[1] is False):
            refusal("history_visibility_unverified", "This saved request cannot be checked against the imported visibility policy.")
        visibility_guard = dispatch_guard(api.store, chat, visibility, replay=replay)
        if api.runtime is None:
            refusal("no_runtime", "No local generation runtime is configured.")
        rid, parent = args.get("group"), args.get("variant")
        if not isinstance(rid,str) or not isinstance(parent,str):
            refusal("invalid_field", "Choose the response and its current candidate.")
        groups, posts = load_choices(api.store, history, here, api.owner)
        group = groups.get(rid)
        trim = group.get("current_edit") if group and group.get("edited") and mode == "extend" else None
        if not group or group.get("kind") != "response" or (group["active"] != parent and (not trim or trim["id"] != parent)):
            refusal("response_changed", "The target response or current candidate differs.")
        candidate = next((v for v in group["variants"] if v["id"] == parent and v.get("status") == "complete"), None)
        if trim and parent == trim["id"]:
            candidate = trim
        if candidate is None:
            refusal("variant_incomplete", "Choose a completed response.")
        scene, actor, members = _guard(api,history,here,group,posts,mode)
        record, guidance = group["record"], args.get("guidance","")
        if not isinstance(guidance,str) or len(guidance) > 2000:
            refusal("invalid_field", "Guidance must be at most 2000 characters.")
        files = source_files(api.store, history, api.owner)
        rules = Rules(api.store, history, here.record, api.owner)
        phase = "primary"
        if mode == "extend" and any(posts[i].get("response_part") for i in members) and (
                record.get("resume_snapshot_ref") or record.get("resume_snapshot")):
            phase = "resume"
        frozen = _snapshot(api.store,history,record,rid,phase,api.owner,files)
        heard = rules.project(posts,"prompt")
        partial = "\n\n".join(heard[i]["content"] for i in (members[-1:] if phase == "resume" else members))
        before = "\n\n".join(posts[i]["content"] for i in members)
        settings = record.get("resume_settings" if phase == "resume" else "settings")
        words = settings.get("words") if isinstance(settings,dict) else None
        if type(words) is not int or words <= 0:
            words = None
        from grimoire.play.heard_pictures import HeardPictures
        pictures = HeardPictures(api.runner, chat, actor)
        resolver = None
        def resolve(url):
            nonlocal resolver
            if resolver is None:
                resolver = pictures.frozen_resolver(posts[members[0]]["ordinal"])
            return resolver(url)
        prepared, modes = api.runtime.prepare_frozen(_messages(frozen,mode,partial,guidance,words,resolve=resolve), pictures)
        plan = plan_generation_turn(chat.campaign_id, "req-" + digest([str(chat),request])[:24],
                                    present=[a.instance_id for a in scene.on_stage], speakers=[actor.instance_id] if actor else [],
                                    controls=scene.controls, director_reply=actor is None, phase=mode, policy=api.runner.policy)
        if len(plan.calls) != 1 or len(prepared) > plan.policy.max_attempts_per_call:
            refusal("budget", "The selected provider operation exceeds the authorized call budget.")
        meter = TurnMeter(TurnUsageLedger(plan))
        claim = {"submitted":claim_args, "actor":str(actor) if actor else "director", "target_etag":here.etag,
                 "frozen":digest(frozen), "phase":phase, "settings_sha256":digest(settings),
                 "attempts":[[r.provider_id,r.model,request_digest(req)] for r,req in prepared.items()],
                 "result":{"request_id":request,"status":"uncertain"}}
        tx = api.store.transaction()
        stage(api.store,tx,slot,api.owner,claim,expected_slot)
        tx.commit(api.owner_handle)
        token = api.response_cancels[slot.ref] = CancelToken()
    def dispatch(route, body):
        with api.store.lock:
            if token.cancelled:
                refusal("cancelled", "Generation was cancelled before dispatch.")
            fresh = api.store.read(chat)
            refusal_frozen(api.store, fresh, history)
            if fresh.etag != here.etag:
                refusal("changed", "The target changed before dispatch.")
            _guard(api, history, fresh, group, posts, mode)
            saved, version, _ = current(api.store,slot,api.owner)
            if saved.get("finished") or saved["submitted"] != claim_args:
                refusal("changed", "This request has already ended.")
            tx = api.store.transaction()
            if not saved.get("dispatched"):
                hints = steering_field(api.store, history, api.owner)
                rows, etag, _ = current(api.store,hints,api.owner)
                stage(api.store,tx,hints,api.owner,appended(rows,guidance,api.clock()),etag)
            updated = {**saved,"dispatched":[*saved.get("dispatched",[]),
                       {"connection":route.provider_id,"model":route.model,"body_sha256":hashlib.sha256(body).hexdigest()}]}
            stage(api.store,tx,slot,api.owner,updated,version)
            tx.commit(api.owner_handle)
    result, refusal_reason = None, None
    refusals = (ApiRefused, ChoiceRefused, SceneRefused, InstructionRefused, OriginalUnavailable)
    try:
        result = api.runtime.send_frozen(meter, plan.calls[0], prepared, dispatch, pictures,
                                         cancel=token, send_guard=visibility_guard)
    except refusals as error:
        refusal_reason = getattr(error, "reason", "source_unavailable")
    finally:
        record_calls(meter)
        with api.store.lock:
            api.response_cancels.pop(slot.ref, None)
    with api.store.lock:
        saved, version, _ = current(api.store,slot,api.owner)
        tx = api.store.transaction()
        answer = {"request_id":request,"status":"failed"}
        if result and result.status == "accepted" and not token.cancelled:
            try:
                _guard(api,history,here,group,posts,mode)
            except refusals as error:
                refusal_reason = getattr(error, "reason", "source_unavailable")
        if token.cancelled or result and result.status == "cancelled":
            answer["status"] = "cancelled"
        elif refusal_reason:
            answer["reason"] = refusal_reason
        elif result.status != "accepted" or not result.reply or not result.reply.strip():
            answer["reason"] = result.refusal_reason or result.status
        elif api.store.read(chat).etag != here.etag:
            answer["reason"] = "changed"
        elif re.search(r"```(?:roll|grimoire[-_]roll)\b", result.reply, re.I):
            answer["reason"] = "extend_roll_refused" if mode == "extend" else "roll_review_required"
        else:
            serving = result.accepted_route
            incoming = result.reply.strip()
            chosen_mode = modes[serving]
            joiner = _joiner(result.reply, chosen_mode)
            stored, fired, _ = rules.run({"role":"assistant","content":incoming,"connection":serving.provider_id}, "store", 0)
            rewrite = (joined_original(originals(api.store,history,api.owner,group,posts),posts,members,joiner,incoming,fired)
                       if mode == "extend" else (incoming,fired) if fired else None)
            joined = before + joiner + stored if mode == "extend" else stored
            variant_id = "v-" + digest([str(chat),request,joined])[:32]
            variant = {"id":variant_id,"parent":parent,"status":"complete","content":joined,"connection":serving.provider_id,
                       "model":serving.model, "made_by":{"kind":mode,"guidance":guidance,"phase":phase,"mode":chosen_mode},
                       "guidance":guidance, "audience":posts[members[-1]].get("audience", {})}
            if words:
                variant["made_by"]["words"] = words
            if rewrite:
                variant["stored_rewrites"] = {rid:{"variant":variant_id,"stored":joined,"original":rewrite[0],"rules":rewrite[1]}}
            if mode == "extend":
                variant.update(extends=parent, handoff=candidate.get("handoff"), mode=chosen_mode)
            project_variant(posts,group,variant)
            state = read_state(api.store,history,here.record)
            revisions = state["edits"].setdefault(rid, [])
            if trim and not any(v["id"] == trim["id"] for v in revisions):
                revisions.append(trim)
            revisions.append(variant)
            state["choices"][rid] = variant_id
            state["invalidation"][rid] = {**invalidation(posts,group,covered=len(posts)), "variant":variant_id,
                                          "tracker_after_last_part":members[-1]}
            put_state(api.store,history,here,state,api.owner_handle,transaction=tx)
            answer = {"request_id":request,"status":"complete","variant":variant_id}
        updated = {**saved, "finished":True, "result":answer,
                   "usage":[{"route":r.route,"outcome":r.outcome,"usage":asdict(r.usage)} for r in (result.attempts if result else ())]}
        stage(api.store,tx,slot,api.owner,updated,version)
        tx.commit(api.owner_handle)
        return answer
