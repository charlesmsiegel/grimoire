"""Owner preview and compare-and-swap approval of one recovered scene's future cast."""
from dataclasses import replace

from grimoire.core.identity import LegacyId
from grimoire.history_cast import (
    DECISION_SCHEMA, CastRefused, actor_options, controllers, decision, digest, review,
)
from grimoire.recovered_history import RECOVERED_CHAT_SCHEMA, recovered_chat_to_payload
from grimoire.store import StoreError
from grimoire.store.layout import address_parts
from .errors import ApiRefused
from .recovered import _required


def _verify_reconciliation(api, history, current):
    """Only the reviewed import can clear a historical identity collision on this physical owner."""
    from grimoire.import_v1 import ImportRefused, read_receipts, receipt_source

    source = history.source
    legacy = str(LegacyId(source.archive_id, source.path))
    chat, original = str(history.ref), str(source.original_ref(history.ref))
    try:
        receipts = read_receipts(api.store, source.archive_id)
        owned = api.store.read_source(receipt_source(source.archive_id)).manifest.owner == api.owner
        rows = [row for row in receipts.mapping.get("scenes", ()) if row.get("legacy_id") == legacy or row.get("chat") == chat]
        anchored = rows and all(row.get("legacy_id") == legacy and row.get("chat") == chat and
                                row.get("sha256") == source.sha256 for row in rows)
        cleared = any(row.get("history_status") == "scene_identity_reconciled" and row.get("original") == original
                      for row in rows)
        unedited = history.future is not None or receipts.written.get("/".join(address_parts(history.ref))) == current.etag
        if owned and anchored and cleared and unedited:
            return
    except (ImportRefused, StoreError, ValueError, TypeError, KeyError):
        pass
    raise ApiRefused("history_review_required", "The archive receipt has not verified this scene's unique identity.")


def _operation(api, args, action):
    with api.store.lock:
        chat, history, current = _required(api, args)
        if current.record.schema != RECOVERED_CHAT_SCHEMA:
            raise ApiRefused("history_review_required", "This chat already uses its regular native cast.")
        if history.status == "scene_identity_reconciled":
            _verify_reconciliation(api, history, current)
        view = api.store.load()
        controls = api.runner.sovereignty.load(chat.campaign_id).controls
        try:
            approved = decision(history) if history.future is not None else None
            if action == "options":
                return {"slots": [{"slot": a.ref, "role": a.role, "version": a.version, "availability": a.availability}
                                  for a in history.appearances],
                        "actors": actor_options(view, history, api.owner, controls),
                        "reviewed": approved["bindings"] if approved else None}
            bindings, _, basis = review(view, history, api.owner, args.get("bindings"), controls)
            assigned = controllers(bindings, controls)
            prior = []
            if approved:
                same = (bindings == approved["bindings"] and assigned == approved["controllers"]
                        and basis == approved["basis"])
                if same:
                    result = {"expected": approved["expected"], "bindings": bindings}
                    if action == "preview":
                        return result
                    if args.get("expected") != approved["expected"]:
                        raise ApiRefused("stale_review", "Review this scene's current cast before applying it.")
                    return {**result, "applied": True}
                turns = api.runner.scenes.turns(chat)
                if turns.turns or turns.set_aside or turns.conflicted or not turns.complete:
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
            updated = replace(current.record, payload=recovered_chat_to_payload(replace(history, future=future)))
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
