"""A withheld V1 post must never be delivered through the imported actor's historical context."""
import json
from dataclasses import replace
from hashlib import sha256

import pytest
from grimoire.app.appapi import AppApi
from grimoire.chats.schemas import KNOWLEDGE_BINDING, knowledge_schema
from grimoire.mediaapi import MediaSyncApi
from grimoire.play.historical_pages import history_record
from grimoire.scene_responses.library import pinned_files
from grimoire.store.layout import definition_parts
from grimoire.textapi import ApiRefused
from import_fixtures import ARCHIVE, CAMPAIGN_ID, SCENE_WITH_SERAPHINE
from scene_fixtures import LABEL_POLICY, MARA, SERAPHINE, V1_CHAT, Table, say
from test_recovered_scene_import import CHAT, IDENTITY
from test_v1_history_knowledge_release import KNOWLEDGE_FILE, document, statement
from test_v1_play_state_wire import library, prompts
from test_variant_frozen_generation import replay_scene
from textapi_fixtures import Device
from v1_fixture import CAMPAIGN, SID


def test_actor_history_honors_a_reviewed_direct_withholding(tmp_path):
    route = "/api/worlds/saltmarch/characters/mara/versions/default/images/avatar"
    scene = SCENE_WITH_SERAPHINE.replace("The door opens.", f"The door opens. I see ![a carved seal]({route}).")
    root = library(tmp_path, **{KNOWLEDGE_FILE: document(statement()), f"{CAMPAIGN}/scenes/{SID}.md": scene})
    with Device(root, [say("Mara waits."), say("Seraphine waits.")]) as device:
        MediaSyncApi(device.api).call("media.save_picture_settings", {"expected": None, "send_images": "on", "send_images_limit": 1})
        device.api.runner.runtime.reads_post_images = lambda route: route.provider_id == "primary"
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        device("post", chat=chat, text="What happened?")
        assert "The door opens." in json.dumps(device.api.runner.inspect_context(V1_CHAT, MARA))
        inspected = json.dumps(device.api.runner.inspect_context(V1_CHAT, SERAPHINE))
        assert "The door opens." not in inspected and "a carved seal" not in inspected
        device("generate", chat=chat, speakers=[str(MARA), str(SERAPHINE)])
        wires = [send.body.decode() for send in device.table.harness.transport.sends]
        mara, = (wire for wire in wires if "You are Mara" in wire)
        seraphine, = (wire for wire in wires if "You are Seraphine" in wire)
        assert "The door opens." in mara and "data:image/jpeg;base64," in mara
        assert "The door opens." not in seraphine
        assert "a carved seal" not in seraphine and "data:image/jpeg;base64," not in seraphine
        assert "Someone waits inside." in seraphine


def suspected_door():
    row = statement(status="suspects")
    row["subject"]["posts"][0]["digest"] = sha256(b"The door opens.").hexdigest()[:16]
    return row


@pytest.mark.parametrize("rows, expected_mara, expected_seraphine", [
    ((statement("groups:unknown"),), False, False),
    ((statement(), {"status": "bad"}), False, False),
    ((suspected_door(),), True, True),
    ((statement(status="suspects"),), True, True),
])
def test_unresolved_authority_checks_suspicion_fingerprints(tmp_path, rows, expected_mara, expected_seraphine):
    root = library(tmp_path, **{KNOWLEDGE_FILE: document(*rows)})
    with Device(root, [say("Mara waits."), say("Seraphine waits.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        device("post", chat=chat, text="What happened?")
        device("generate", chat=chat, speakers=[str(MARA), str(SERAPHINE)])
        mara, = (text for text in prompts(device) if "You are Mara" in text)
        seraphine, = (text for text in prompts(device) if "You are Seraphine" in text)
        assert ("The door opens." in mara) is expected_mara
        assert ("The door opens." in seraphine) is expected_seraphine
        if rows == (suspected_door(),):
            assert "Suspected from a reviewed V1 post: The door opens." in seraphine
            assert seraphine.count("The door opens.") == 1


def test_post_listed_override_withholds_keyless_history(tmp_path):
    scene = SCENE_WITH_SERAPHINE.replace('<!-- grimoire-response {"post_id": "00000000000000000000000000000013"} -->', "")
    root = library(tmp_path, **{KNOWLEDGE_FILE: document(statement()), f"{CAMPAIGN}/scenes/{SID}.md": scene})
    with Device(root, [say("Mara waits."), say("Seraphine waits.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        device("post", chat=chat, text="What happened?")
        device("generate", chat=chat, speakers=[str(MARA), str(SERAPHINE)])
        assert len(prompts(device)) == 2
        assert all("Someone waits inside." not in prompt for prompt in prompts(device))


def test_policy_added_during_connect_prevents_an_old_prompt_dispatch(tmp_path, monkeypatch):
    root = library(tmp_path)
    with Device(root, [say("Mara waits."), say("Seraphine waits.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        device("post", chat=chat, text="What happened?")
        _publish_during_connect(device.table, device.table.harness, monkeypatch)
        result = device("generate", chat=chat, speakers=[str(MARA)])
        assert "knowledge_changed" in json.dumps(result)
        assert prompts(device) == []


def _publish_during_connect(table, harness, monkeypatch):
    connect = harness.transport.connect

    def publish_then_connect(*args, **kwargs):
        current = table.store.read(V1_CHAT)
        binding = {"archive": ARCHIVE, "campaign": CAMPAIGN_ID, "file": None, "pending": "source_unavailable"}
        revised = replace(current.record, schema=knowledge_schema(current.record.schema),
                          extra={**current.record.extra, KNOWLEDGE_BINDING: binding})
        tx = table.store.transaction()
        tx.put(revised, current.etag)
        tx.commit(table.owner)
        return connect(*args, **kwargs)

    monkeypatch.setattr(harness.transport, "connect", publish_then_connect)


def test_action_labelling_checks_visibility_again_before_sending(tmp_path, monkeypatch):
    root = library(tmp_path)
    with Device(root) as device:
        device("continue", chat=str(V1_CHAT))
    with Table(root, policy=LABEL_POLICY, labels=[say('{"factors":[],"stakes":[]}')]) as table:
        table.runner.post(V1_CHAT, table.owner, "*I lift the latch*")
        _publish_during_connect(table, table.labels, monkeypatch)
        label = table.runner.label(V1_CHAT, table.owner)
        assert (label.state, label.reason) == ("refused", "knowledge_changed")
        assert table.labels.prompts() == []


def test_response_evidence_lost_during_connect_prevents_an_old_author_exemption(tmp_path, monkeypatch):
    raw = document(statement("*", key="r-" + "a" * 32, scene=IDENTITY))
    device, _ = replay_scene(tmp_path, [say("Mara waits.")], variant_id="1" * 32, knowledge=raw)
    with device:
        chat = str(CHAT)
        device("continue", chat=chat)
        device("post", chat=chat, text="What happened?")
        store = device.api.store
        current = store.read(CHAT).record
        files = pinned_files(store, history_record(current, CHAT), current, current.owner)
        pin, _ = files[f"{CAMPAIGN}/responses.json"]
        path = store.root.joinpath(*definition_parts(pin))
        transport = device.table.harness.transport
        connect = transport.connect

        def remove_then_connect(*args, **kwargs):
            path.unlink()
            return connect(*args, **kwargs)

        monkeypatch.setattr(transport, "connect", remove_then_connect)
        result = device("generate", chat=chat, speakers=[str(MARA)])
        assert "knowledge_changed" in json.dumps(result)
        assert prompts(device) == []


@pytest.mark.parametrize("source_scene", [IDENTITY, "f" * 32], ids=["same-scene", "campaign-wide"])
def test_unknown_frozen_audience_refuses_before_dispatch_and_original_remains_visible(tmp_path, source_scene):
    raw = document(statement("*", key="r-" + "a" * 32, scene=source_scene))
    screen, group = replay_scene(tmp_path, [say("A new reply.")], knowledge=raw)
    with screen:
        chat = str(CHAT)
        screen("continue", chat=chat)
        for operation in ("responses.reroll", "responses.extend"):
            with pytest.raises(ApiRefused) as refused:
                screen(operation, chat=chat, group=group, variant="one", request_id=operation.replace(".", "-"))
            assert refused.value.reason == "history_visibility_unverified"
        assert prompts(screen) == []
        app = AppApi(screen.api)
        args = {"campaign": CHAT.campaign_id, "audience": "director"}
        ledger = app.call("chronicle.v1_knowledge", args)["ledger"]
        assert ledger["intact"] and ledger["rows"][0]["note"] == "Director ledger canary."
        assert ledger["rows"][0]["reason"] == (None if source_scene == IDENTITY else "knowledge_scene_unverified")
        with pytest.raises(ApiRefused):
            app.call("chronicle.v1_knowledge", {**args, "audience": "table"})


@pytest.mark.parametrize("edited", [False, True], ids=["source-verified", "locally-edited"])
def test_everyone_except_author_requires_the_verified_response_identity(tmp_path, edited):
    raw = document(statement("*", key="r-" + "a" * 32, scene=IDENTITY))
    variant = "1" * 32
    origin, group = replay_scene(tmp_path, [say("Mara waits."), say("Seraphine waits.")], variant_id=variant,
                                 knowledge=raw, seraphine_voice=True)
    with origin:
        chat = str(CHAT)
        if edited:
            choice = origin("responses.compare", chat=chat, group=group)
            candidates = origin("responses.revise", chat=chat, group=group, variant=variant,
                                expected=choice["expected"], content="An edited light.")
            alternate, = (v["id"] for v in candidates["variants"] if v["content"] == "An edited light.")
            selected = origin("responses.activate", chat=chat, group=group, variant=alternate,
                              expected=candidates["expected"])
            assert selected["active"] == alternate
        origin("continue", chat=chat)
        origin("post", chat=chat, text="What happened?")
        origin("generate", chat=chat, speakers=[str(MARA), str(SERAPHINE)])
        mara, = (text for text in prompts(origin) if "You are Mara" in text)
        seraphine, = (text for text in prompts(origin) if "You are Seraphine" in text)
        assert ("A light." in mara) is not edited
        assert all("An edited light." not in text for text in (mara, seraphine))
        assert "A light." not in seraphine
