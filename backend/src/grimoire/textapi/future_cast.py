"""Owner preview and compare-and-swap approval of one recovered scene's future cast."""
from dataclasses import replace

from grimoire.scene_responses.schemas import base_schema
from grimoire.history_cast import (
    DECISION_SCHEMA, CastRefused, actor_options, check_turn_cast, controllers, decision, digest, review, verify_identity, witnessed_history,
)
from grimoire.recovered_history import RECOVERED_CHAT_SCHEMA, recovered_chat_to_payload
from .errors import ApiRefused
from .recovered import _required


def _operation(api, args, action):
    with api.store.lock:
        chat, history, current = _required(api, args)
        if base_schema(current.record.schema) != RECOVERED_CHAT_SCHEMA:
            raise ApiRefused("history_review_required", "This chat already uses its regular native cast.")
        view = api.store.load()
        controls = api.runner.sovereignty.load(chat.campaign_id).controls
        try:
            witness = verify_identity(view, history, current)
            original = history
            history = witnessed_history(history, witness)
            approved = decision(history) if history.future is not None else None
            played = check_turn_cast(api.runner.scenes.turns(chat), approved)
            if action == "options":
                return {"slots": [{"slot": a.ref, "role": a.role, "version": a.version, "availability": a.availability}
                                  for a in history.appearances],
                        "actors": actor_options(view, history, api.owner, controls),
                        "reviewed": approved["bindings"] if approved else None}
            bindings, _, basis = review(view, history, api.owner, args.get("bindings"), controls, witness=witness)
            assigned = controllers(bindings, controls)
            prior = []
            if approved:
                same_cast = bindings == approved["bindings"] and assigned == approved["controllers"]
                renewed = witness is not None and witness != approved.get("admission")
                same = same_cast and not renewed and basis == approved["basis"]
                if same:
                    result = {"expected": approved["expected"], "bindings": bindings}
                    if action == "preview":
                        return result
                    if args.get("expected") != approved["expected"]:
                        raise ApiRefused("stale_review", "Review this scene's current cast before applying it.")
                    return {**result, "applied": True}
                if played and not (renewed and same_cast):
                    raise ApiRefused("history_already_played",
                                     "This scene has native turns. Their original cast and authorship are preserved.")
                prior = [*approved["prior"], {key: value for key, value in approved.items() if key != "prior"}]
            revision = api.authority.read_ledger(f"campaigns/{chat.campaign_id}").head
            expected = digest([current.etag, basis, assigned, revision])
            result = {"expected": expected, "bindings": bindings}
            if action == "preview":
                return result
            if args.get("expected") != expected:
                raise ApiRefused("stale_review", "The cast or its local authority changed after preview.")
            future = {"schema": DECISION_SCHEMA, "owner": api.owner, "bindings": bindings, "controllers": assigned,
                      "basis": basis, "expected": expected, "prior": prior}
            if witness:
                future["admission"] = witness
            updated = replace(current.record, payload=recovered_chat_to_payload(replace(original, future=future)))
            txn = api.store.transaction()
            txn.put(updated, current.etag)
            txn.commit(api.owner_handle)
            return {**result, "applied": True}
        except CastRefused as error:
            raise ApiRefused(error.reason, str(error)) from error


def options(api, args):
    return _operation(api, args, "options")


def preview(api, args):
    return _operation(api, args, "preview")


def apply(api, args):
    return _operation(api, args, "apply")


OPS = {"history.cast_options": options, "history.cast_preview": preview, "history.cast_apply": apply}
