"""Resolve a saved shortcut and submit it through the same player turn writer."""
from collections.abc import Mapping
from dataclasses import replace

from grimoire.import_v1.quick_reply_view import effective
from grimoire.play.scene import _refuse
from grimoire.store import StoreError


def select(store, owner, chat, shortcut, expected, mode):
    try:
        menu = effective(store, owner, chat)
    except (ValueError, KeyError, TypeError, StoreError, OSError) as error:
        raise _refuse("quick_replies_unavailable", "The reviewed quick-reply layers are unavailable.") from error
    row = next((item for item in menu["replies"] if item["id"] == shortcut), None)
    if row is None or menu["revision"] != expected or row["mode"] != mode:
        raise _refuse("quick_reply_changed", "The quick reply changed. Reopen the scene before using it.")
    return row


def post(runner, chat, by, shortcut, expected, activation):
    with runner.store.lock:
        context = runner._context(chat)
        scene = context.scene
        principal = runner._principal(scene, by)
        claim = {"activation": activation, "principal": principal, "shortcut": shortcut, "revision": expected}
        prior = []
        for stored in (*scene.turns.turns, *scene.turns.set_aside):
            used = stored.record.extras.get("quick_reply")
            if isinstance(used, Mapping) and used.get("activation") == activation:
                if used != claim:
                    raise _refuse("quick_reply_activation_changed", "That activation names a different shortcut.")
                prior.append(stored)
        if len(prior) > 1:
            raise _refuse("quick_reply_activation_conflict", "Resolve the competing versions of that quick reply.")
        if prior:
            return prior[0], False
        row = select(runner.store, runner.owner, chat, shortcut, expected, "send")
        record, _ = runner._unsaved_post(scene, chat, principal, row["text"], "speech", literal_speech=True)
        marked = replace(record, extras={**record.extras, "quick_reply": claim})
        landed = runner._write(marked, None, after=scene.turns.last, cast_revision=scene.future_revision)
        return landed, True
