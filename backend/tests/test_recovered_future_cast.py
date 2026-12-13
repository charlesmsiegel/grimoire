"""A reviewed future cast uses existing local control and never seats a historical appearance."""
import pytest

from grimoire.core.authority import DIRECTOR
from grimoire.ledgers import ControlChange
from grimoire.peersync import transfer
from grimoire.scene import SceneRefused
from grimoire.textapi import ApiRefused
from import_fixtures import Env
from scene_fixtures import MARA, V1_CHAT, WINIFRED, secure
from store_helpers import OWNER
from test_import_v1_mapping import WITHOUT_SERAPHINE
from textapi_fixtures import Device, pair_devices, phone_library, serving


def imported(tmp):
    env = Env(tmp)
    env.plan(WITHOUT_SERAPHINE).apply()
    env.store.close()
    secure(tmp / "v2")
    return tmp / "v2"


def control(device, actor, principal):
    device.api.runner.sovereignty.record(actor.campaign_id, ControlChange(actor.campaign_id, actor.instance_id,
                                                                         principal), device.table.owner)


def choices(device):
    opts = device("history.cast_options", chat=str(V1_CHAT))
    rows = []
    for slot in opts["slots"]:
        target = next((a for a in opts["actors"] if a["actor"] in (str(WINIFRED), str(MARA)) and
                       a["actor"].endswith("/" + slot["slot"].split("/")[-1])), None)
        role = ("persona" if target["actor"] == str(WINIFRED) else "character") if target else None
        rows.append({"slot": slot["slot"], "actor": target["actor"] if target else None, "role": role,
                     "pin": target["pin"] if target else None})
    assert {row["actor"] for row in rows} >= {None, str(MARA), str(WINIFRED)}
    return rows


def test_cast_review_checks_each_local_controller_and_exact_preview_before_play(tmp_path):
    with Device(imported(tmp_path)) as desk:
        def call(op, **args):
            return desk("history.cast_" + op, chat=str(V1_CHAT), **args)
        bindings = choices(desk)
        with pytest.raises(ApiRefused) as unassigned:
            call("preview", bindings=bindings)
        assert unassigned.value.reason == "history_control_changed"
        control(desk, WINIFRED, OWNER)
        control(desk, MARA, DIRECTOR)
        preview = call("preview", bindings=bindings)
        control(desk, MARA, None)
        control(desk, MARA, DIRECTOR)
        with pytest.raises(ApiRefused) as stale:
            call("apply", **preview)
        assert stale.value.reason == "stale_review"
        preview = call("preview", bindings=bindings)
        approval = call("apply", **preview)
        assert approval["applied"] and call("apply", **preview) == approval
        state = desk.api.runner.sovereignty.load(V1_CHAT.campaign_id)
        assert desk.api.quick.continue_chat(V1_CHAT, desk.table.owner).opening is None
        scene = desk.api.runner.read_scene(V1_CHAT)
        assert set(scene.cast) == {MARA, WINIFRED} and not scene.records
        assert desk.api.runner.sovereignty.load(V1_CHAT.campaign_id) == state
        assert not desk.prompts()
        control(desk, MARA, OWNER)
        with pytest.raises(SceneRefused) as drift:
            desk.api.runner.post(V1_CHAT, desk.table.owner, '"Read the dial."')
        assert drift.value.reason == "history_control_changed"
        assert not desk.table.runner.scenes.turns(V1_CHAT).records()


def test_adding_visibility_preserves_an_approved_repaired_cast(tmp_path):
    from grimoire.chats.schemas import knowledge_protected
    from grimoire.import_v1 import plan_import
    from import_fixtures import reviewed_manifest
    from test_v1_history_knowledge_release import KNOWLEDGE_FILE, document, statement
    from v1_fixture import write

    folder = imported(tmp_path)
    with Device(folder) as desk:
        chat = str(V1_CHAT)
        control(desk, WINIFRED, OWNER)
        control(desk, MARA, DIRECTOR)
        reviewed = choices(desk)
        preview = desk("history.cast_preview", chat=chat, bindings=reviewed)
        desk("history.cast_apply", chat=chat, **preview)
        assert desk.api.quick.continue_chat(V1_CHAT, desk.table.owner).opening is None
        before = desk.api.store.read(V1_CHAT).record.payload["future"]
        source, home = tmp_path / "v1", tmp_path / "home"
        write(source, KNOWLEDGE_FILE, document(statement()))
        manifest = reviewed_manifest(source, folder, home)
        plan_import(desk.api.store, source, manifest, handle=desk.table.owner, owner=OWNER,
                    selection=WITHOUT_SERAPHINE, home=home, environ={}).apply()
        record = desk.api.store.read(V1_CHAT).record
        assert knowledge_protected(record.schema) and record.payload["future"] == before
        assert desk("history.cast_options", chat=chat)["reviewed"] == reviewed
        assert desk.api.quick.continue_chat(V1_CHAT, desk.table.owner).opening is None


def test_paired_cast_is_portable_and_only_equivalent_local_control_plays(tmp_path):
    folder = imported(tmp_path)
    phone = phone_library(tmp_path / "phone")
    pair_devices(folder, phone)
    with Device(folder) as desk, Device(phone) as receiver:
        control(desk, WINIFRED, OWNER)
        control(desk, MARA, DIRECTOR)
        rows = choices(desk)
        preview = desk("history.cast_preview", chat=str(V1_CHAT), bindings=rows)
        desk("history.cast_apply", chat=str(V1_CHAT), **preview)
        with serving(receiver) as server:
            assert transfer(desk.table.store, desk.table.authority, "phone", server.address).status == "synced"
    with Device(phone) as receiver:
        assert receiver("history.cast_options", chat=str(V1_CHAT))["reviewed"] == rows
        assert receiver("history.page", chat=str(V1_CHAT), page=1)["posts"]
        with pytest.raises(ApiRefused) as refused:
            receiver("continue", chat=str(V1_CHAT))
        assert refused.value.reason == "history_control_changed"
        assert not receiver.api.runner.sovereignty.load(V1_CHAT.campaign_id).controls
        control(receiver, MARA, DIRECTOR)
        control(receiver, WINIFRED, OWNER)
        assert receiver.api.quick.continue_chat(V1_CHAT, receiver.table.owner).opening is None
        receiver.api.runner.post(V1_CHAT, receiver.table.owner, '"Read the dial."')
        assert len(receiver.api.runner.read_scene(V1_CHAT).records) == 1
        assert not receiver.prompts()


def test_owner_can_review_new_cast_before_play_and_retains_prior_decision(tmp_path):
    with Device(imported(tmp_path)) as device:
        control(device, WINIFRED, OWNER)
        control(device, MARA, DIRECTOR)
        rows = choices(device)
        def review(bindings):
            return device("history.cast_preview", chat=str(V1_CHAT), bindings=bindings)
        def apply(preview):
            return device("history.cast_apply", chat=str(V1_CHAT), **preview)
        original = review(rows)
        apply(original)
        changed = [r | {"actor": None, "role": None, "pin": None} if r["actor"] == str(MARA) else r for r in rows]
        with pytest.raises(ApiRefused) as stale:
            apply({"bindings": changed, "expected": original["expected"]})
        assert stale.value.reason == "stale_review"
        revised = review(changed)
        apply(revised)
        payload = device.table.store.read(V1_CHAT).record.payload
        assert payload["future"]["prior"][0]["expected"] == original["expected"]
        assert device("history.cast_options", chat=str(V1_CHAT))["reviewed"] == changed
        with pytest.raises(ApiRefused) as old:
            apply(original)
        assert old.value.reason == "stale_review"
        device.api.runner.post(V1_CHAT, device.table.owner, '"I can see the sign."')
        with pytest.raises(ApiRefused) as played:
            review(rows)
        assert played.value.reason == "history_already_played"


def test_foreign_duplicate_and_stale_actor_bindings_cannot_approve_a_scene(tmp_path):
    from dataclasses import replace
    from grimoire.core.identity import InstanceRef
    with Device(imported(tmp_path)) as device:
        control(device, WINIFRED, OWNER)
        control(device, MARA, DIRECTOR)
        rows = choices(device)
        def preview(chosen):
            return device("history.cast_preview", chat=str(V1_CHAT), bindings=chosen)
        nonempty = [row for row in rows if row["actor"]]
        chosen = nonempty[0]
        other = nonempty[1]

        for replacement in (chosen | {"actor": str(InstanceRef("elsewhere", "character", "mara"))},
                            chosen | {"pin": "world:elsewhere/character/mara@r1"},
                            chosen | {"role": "prop"},
                            other | {"slot": chosen["slot"]}):
            with pytest.raises(ApiRefused):
                preview([replacement if row == chosen else row for row in rows])
        with pytest.raises(ApiRefused):
            preview(rows[:-1])
        reviewed = preview(rows)
        stored = device.table.store.read(MARA)
        changed = replace(stored.envelope, payload={**stored.envelope.payload, "local_name": "Revised stage name"})
        tx = device.table.store.transaction()
        tx.put(changed, stored.etag)
        tx.commit(device.table.owner)
        with pytest.raises(ApiRefused) as stale:
            device("history.cast_apply", chat=str(V1_CHAT), **reviewed)
        assert stale.value.reason == "stale_review"
        assert device.table.store.read(V1_CHAT).record.payload["future"] is None
        assert not device.prompts()


def test_changed_source_links_invalidate_the_specific_reviewed_cast(tmp_path):
    from dataclasses import replace
    from grimoire.core.identity import SourceRef

    with Device(imported(tmp_path)) as device:
        control(device, WINIFRED, OWNER)
        control(device, MARA, DIRECTOR)
        rows = choices(device)
        reviewed = device("history.cast_preview", chat=str(V1_CHAT), bindings=rows)
        pin = SourceRef.parse(next(r["pin"] for r in rows if r["actor"] == str(MARA)))
        stored = device.table.store.read_source(pin.source)
        original = stored.manifest
        assert original.links
        changed = replace(original, links=())
        tx = device.table.store.transaction()
        tx.put(changed, stored.etag)
        tx.commit(device.table.owner)
        with pytest.raises(ApiRefused) as refusal:
            device("history.cast_apply", chat=str(V1_CHAT), **reviewed)
        assert refusal.value.reason == "stale_review"


def test_concurrent_rereview_fences_a_first_post_built_for_the_previous_cast(tmp_path, monkeypatch):
    with Device(imported(tmp_path)) as device:
        control(device, WINIFRED, OWNER)
        control(device, MARA, DIRECTOR)
        rows = choices(device)
        def approve(chosen):
            preview = device("history.cast_preview", chat=str(V1_CHAT), bindings=chosen)
            device("history.cast_apply", chat=str(V1_CHAT), **preview)
        approve(rows)
        runner = device.api.runner
        original = runner._unsaved_post
        def raced(*args, **kwargs):
            result = original(*args, **kwargs)
            approve([dict(slot=r["slot"], role=None, actor=None, pin=None) for r in rows])
            return result
        monkeypatch.setattr(runner, "_unsaved_post", raced)
        with pytest.raises(SceneRefused) as refused:
            runner.post(V1_CHAT, device.table.owner, '"Look at the shore."')
        assert refused.value.reason == "history_cast_changed"
        assert not runner.scenes.turns(V1_CHAT).records()


def test_cast_approval_refuses_a_scene_identity_copied_to_another_chat(tmp_path):
    from dataclasses import replace
    from grimoire.core.identity import ChatRef
    from grimoire.recovered_history import recovered_chat_from_payload, recovered_chat_to_payload
    with Device(imported(tmp_path)) as device:
        control(device, WINIFRED, OWNER)
        control(device, MARA, DIRECTOR)
        rows = choices(device)
        env = device.table.store.read(V1_CHAT).record
        history = recovered_chat_from_payload(V1_CHAT, env.schema, env.payload)
        other = ChatRef(V1_CHAT.campaign_id, "namesake")
        forged = replace(history, ref=other)
        tx = device.table.store.transaction()
        tx.put(replace(env, address=other, payload=recovered_chat_to_payload(forged)), None)
        tx.commit(device.table.owner)
        with pytest.raises(ApiRefused) as refused:
            device("history.cast_preview", chat=str(other), bindings=rows)
        assert refused.value.reason == "history_review_required"
        assert not device.prompts()

@pytest.mark.parametrize("restored", ["pending", "earlier_roster"])
def test_restore_chat_backup_preserves_roster_of_existing_native_turn(tmp_path, restored):
    from shutil import copyfile
    from grimoire.store.layout import address_parts

    root = imported(tmp_path)
    chat_file = root.joinpath(*address_parts(V1_CHAT))
    pending = tmp_path / "before-review.json"
    earlier = tmp_path / "first-review.json"
    matching = tmp_path / "played-review.json"
    copyfile(chat_file, pending)
    with Device(root) as desk:
        control(desk, WINIFRED, OWNER)
        control(desk, MARA, DIRECTOR)
        original = choices(desk)
        partial = [r | {"actor": None, "role": None, "pin": None} if r["actor"] == str(MARA) else r
                   for r in original]
        for rows, backup in ((partial, earlier), (original, matching)):
            preview = desk("history.cast_preview", chat=str(V1_CHAT), bindings=rows)
            desk("history.cast_apply", chat=str(V1_CHAT), **preview)
            copyfile(chat_file, backup)
        desk.api.runner.post(V1_CHAT, desk.table.owner, '"The bell is ringing."')
        played = desk.api.runner.scenes.turns(V1_CHAT).last
        assert played.record.extras["v1_future_cast"] == preview["expected"]

    copyfile(pending if restored == "pending" else earlier, chat_file)
    with Device(root) as desk:
        state = desk("open", chat=str(V1_CHAT))
        assert not state["recovered_history"]["playable"]
        assert any(p["code"] == "history_cast_reconciliation_required" and "restore" in p["detail"].lower()
                   for p in state["problems"])
        for op in ("options", "preview", "apply"):
            with pytest.raises(ApiRefused) as refused:
                desk("history.cast_" + op, chat=str(V1_CHAT), bindings=partial, expected=preview["expected"])
            assert refused.value.reason == "history_cast_reconciliation_required"
        assert desk.api.runner.scenes.turns(V1_CHAT).last.etag == played.etag

    copyfile(matching, chat_file)
    with Device(root) as desk:
        assert desk("history.cast_options", chat=str(V1_CHAT))["reviewed"] == original
        assert desk("continue", chat=str(V1_CHAT))["recovered_history"]["playable"]
        assert desk.api.runner.scenes.turns(V1_CHAT).last.etag == played.etag
        assert desk.api.runner.pass_turn(V1_CHAT, desk.table.owner).extras["v1_future_cast"] == preview["expected"]
