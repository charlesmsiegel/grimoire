"""An import receipt witnesses one physical identity through a collision and a fresh approval."""
from dataclasses import replace

import pytest

from grimoire.core.authority import DIRECTOR
from grimoire.core.identity import ChatRef
from grimoire.import_v1 import ImportRefused, read_receipts
from grimoire.peersync import transfer
from grimoire.store import StaleWrite
from grimoire.store.envelope import source_document
from grimoire.store.jsonfmt import render
from grimoire.store.layout import manifest_parts
from grimoire.textapi import ApiRefused
from import_fixtures import ARCHIVE, Env
from scene_fixtures import MARA, WINIFRED, secure
from store_helpers import OWNER
from test_import_v1_mapping import WITHOUT_SERAPHINE
from test_recovered_future_cast import control
from test_recovered_scene_import import CAMPAIGN, CHAT, IDENTITY, SCENE, _old_receipt, recovered
from textapi_fixtures import Device, pair_devices, phone_library, serving
from v1_fixture import frontmatter, write

TWIN = f"{CAMPAIGN}/scenes/002--other.md"


def add_twin(env):
    write(env.v1, TWIN, frontmatter([("identity", IDENTITY)], "**You:** A second crossing."))
    env.rescan()


def remove_twin(env):
    (env.v1 / TWIN).unlink()
    env.rescan()


def plan(env, screen):
    return env.plan(WITHOUT_SERAPHINE, grant=screen.table.owner)


def selection(screen, chat):
    opts = screen("history.cast_options", chat=str(chat))
    rows = []
    for slot in opts["slots"]:
        actor = next((a for a in opts["actors"] if a["actor"] in (str(WINIFRED), str(MARA))
                      and a["actor"].endswith("/" + slot["slot"].split("/")[-1])), None)
        role = ("persona" if actor["actor"] == str(WINIFRED) else "character") if actor else None
        rows.append({"slot": slot["slot"], "actor": actor["actor"] if actor else None,
                     "role": role, "pin": actor["pin"] if actor else None})
    return rows


@pytest.mark.parametrize(("file_anchor", "state"), [(False, "approved"), (False, "played"), (True, "edited"),
                                                    (True, "played"), (False, "pending"), (False, "legacy-approved"),
                                                    (False, "direction")])
def test_readmission_requires_new_review_preserving_scene_and_prior_turns(tmp_path, file_anchor, state):
    env = Env(tmp_path)
    if state == "direction":
        raw = (env.v1 / SCENE).read_bytes()
        write(env.v1, SCENE, raw + "\n\n**\u2063Note:** Original direction.".encode())
        env.rescan()
    if file_anchor:
        add_twin(env)
    result = env.plan(WITHOUT_SERAPHINE).apply()
    if state == "legacy-approved":
        _old_receipt(env, result.receipt)
    chat = ChatRef.parse(next(r["chat"] for r in result.review["mapping"]["scenes"] if r["legacy_id"].endswith(SCENE)))
    if file_anchor:
        remove_twin(env)
        env.plan(WITHOUT_SERAPHINE).apply()
    root = env.store.root
    env.store.close()
    secure(root)
    with Device(root) as screen:
        env.store = screen.table.store
        control(screen, WINIFRED, OWNER)
        control(screen, MARA, DIRECTOR)
        rows = selection(screen, chat)
        before = screen("history.cast_preview", chat=str(chat), bindings=rows)
        if state in ("approved", "played", "legacy-approved"):
            screen("history.cast_apply", chat=str(chat), **before)
        if state == "played":
            screen.api.runner.post(chat, screen.table.owner, '"The bell rang."')
        if state == "edited":
            saved = env.store.read(chat)
            tx = env.store.transaction()
            tx.put(replace(saved.record, payload={**saved.record.payload, "label": "The owner's title"}), saved.etag)
            tx.commit(screen.table.owner)
        turns = screen.api.runner.scenes.turns(chat).records()
        add_twin(env)
        plan(env, screen).apply()
        with pytest.raises(ApiRefused):
            screen("history.cast_options", chat=str(chat))
        if state == "direction":
            args = {"chat": str(chat), "page": 1}
            note = screen("history.page", **args, directions=True)["posts"][-1]
            screen("history.edit_direction", **args, ordinal=note["ordinal"], expected=note["revision"], text="My direction.")
        remove_twin(env)
        restore = plan(env, screen)
        assert restore.preview()
        restore.apply()
        assert not plan(env, screen).preview()
        with pytest.raises(ApiRefused):
            screen("continue", chat=str(chat))
        if state == "direction":
            assert screen("history.page", **args, directions=True)["posts"][-1]["text"] == "My direction."
        if state == "edited":
            assert recovered(env, chat).label == "The owner's title"
        shown = screen("open", chat=str(chat))["recovered_history"]
        assert shown["status"] == "scene_identity_reconciled" and not shown["future_reviewed"]
        fresh = screen("history.cast_preview", chat=str(chat), bindings=rows)
        assert fresh != before
        with pytest.raises(ApiRefused, match="current cast|changed after preview"):
            screen("history.cast_apply", chat=str(chat), **before)
        if state == "played":
            changed = [r | {"actor": None, "role": None, "pin": None} if r["actor"] == str(MARA) else r for r in rows]
            with pytest.raises(ApiRefused) as refused:
                screen("history.cast_preview", chat=str(chat), bindings=changed)
            assert refused.value.reason == "history_already_played"
        screen("history.cast_apply", chat=str(chat), **fresh)
        assert screen("open", chat=str(chat))["recovered_history"]["playable"]
        assert screen.api.runner.scenes.turns(chat).records() == turns
        if state in ("approved", "played", "legacy-approved"):
            assert recovered(env, chat).future["prior"][-1]["expected"] == before["expected"]
        if state == "played":
            done = screen.api.runner.pass_turn(chat, screen.table.owner)
            assert done.extras["v1_future_cast"] == before["expected"]
            screen.api.runner.post(chat, screen.table.owner, '"Another bell."')
            assert screen.api.runner.scenes.turns(chat).last.record.extras["v1_future_cast"] == fresh["expected"]


@pytest.mark.parametrize("damage", ["rollback", "head_missing", "foreign_owner", "missing_run"])
def test_cast_and_import_share_receipt_head_and_owner_checks(tmp_path, damage):
    env = Env(tmp_path)
    env.plan(WITHOUT_SERAPHINE).apply()
    root = env.store.root
    env.store.close()
    secure(root)
    with Device(root) as screen:
        env.store = screen.table.store
        rows = [{**r, "actor": None, "pin": None, "role": None} for r in selection(screen, CHAT)]
        preview = screen("history.cast_preview", chat=str(CHAT), bindings=rows)
        screen("history.cast_apply", chat=str(CHAT), **preview)
        add_twin(env)
        plan(env, screen).apply()
        source = f"import:{ARCHIVE}"
        manifest = env.store.read_source(source).manifest
        key = "receipt/runs"
        if damage == "missing_run":
            from grimoire.core.identity import SourceRef
            from grimoire.store.layout import address_parts
            root.joinpath(*address_parts(SourceRef(source, "receipt", "runs", "r1"))).unlink()
        elif damage == "foreign_owner":
            manifest = replace(manifest, owner="human:other")
        else:
            heads = dict(manifest.heads)
            if damage == "head_missing":
                del heads[key]
            else:
                heads[key] = "r1"
            manifest = replace(manifest, heads=heads)
        root.joinpath(*manifest_parts(source)).write_bytes(render(source_document(manifest, None)))
        with pytest.raises(ImportRefused):
            read_receipts(env.store, ARCHIVE)
        for op in ("history.cast_options", "continue"):
            with pytest.raises(ApiRefused) as refused:
                screen(op, chat=str(CHAT))
            assert refused.value.reason == "history_review_required"

def test_paired_readmission_revokes_old_approval_and_old_preview_after_another_collision(tmp_path):
    env = Env(tmp_path)
    env.plan(WITHOUT_SERAPHINE).apply()
    folder = env.store.root
    env.store.close()
    secure(folder)
    phone = phone_library(tmp_path / "phone")
    pair_devices(folder, phone)
    with Device(folder) as desk, Device(phone) as remote:
        env.store = desk.table.store
        def sync():
            with serving(remote) as server:
                assert transfer(desk.table.store, desk.table.authority, "phone", server.address).status == "synced"
        rows = [{**r, "actor": None, "role": None, "pin": None} for r in selection(desk, CHAT)]
        preview = desk("history.cast_preview", chat=str(CHAT), bindings=rows)
        desk("history.cast_apply", chat=str(CHAT), **preview)
        sync()
        assert remote("open", chat=str(CHAT))["recovered_history"]["playable"]
        for _ in range(2):
            add_twin(env)
            plan(env, desk).apply()
            sync()
            with pytest.raises(ApiRefused):
                remote("history.cast_options", chat=str(CHAT))
            remove_twin(env)
            plan(env, desk).apply()
            sync()
            assert not remote("open", chat=str(CHAT))["recovered_history"]["playable"]
            with pytest.raises(ApiRefused):
                remote("history.cast_apply", chat=str(CHAT), **preview)
            preview = desk("history.cast_preview", chat=str(CHAT), bindings=rows)
        desk("history.cast_apply", chat=str(CHAT), **preview)
        sync()
    with Device(phone) as cold:
        assert cold("open", chat=str(CHAT))["recovered_history"]["playable"]


def test_receipt_only_readmission_refuses_a_changed_chat_between_preview_and_apply(tmp_path):
    env = Env(tmp_path)
    env.plan(WITHOUT_SERAPHINE).apply()
    folder = env.store.root
    env.store.close()
    secure(folder)
    with Device(folder) as screen:
        env.store = screen.table.store
        rows = [{**r, "actor": None, "role": None, "pin": None} for r in selection(screen, CHAT)]
        preview = screen("history.cast_preview", chat=str(CHAT), bindings=rows)
        screen("history.cast_apply", chat=str(CHAT), **preview)
        add_twin(env)
        plan(env, screen).apply()
        remove_twin(env)
        restore = plan(env, screen)
        earlier = env.store.read(CHAT)
        tx = env.store.transaction()
        tx.put(replace(earlier.record, payload={**earlier.record.payload, "label": "Keep the edit"}), earlier.etag)
        tx.commit(screen.table.owner)
        with pytest.raises(StaleWrite):
            restore.apply()
        with pytest.raises(ApiRefused):
            screen("history.cast_options", chat=str(CHAT))
        plan(env, screen).apply()
        assert not screen("open", chat=str(CHAT))["recovered_history"]["playable"]
        assert selection(screen, CHAT)
