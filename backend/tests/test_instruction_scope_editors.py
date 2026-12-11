"""A world and its campaign use the same independent native field edits as a reopened scene."""
import json
import pytest
from import_fixtures import Env, CAMPAIGN_ID
from scene_fixtures import MARA, say, secure
from test_recovered_scene_import import CHAT
from textapi_fixtures import Device
from v1_fixture import CAMPAIGN, write


def test_world_and_campaign_owner_controls_change_the_next_scene_call(tmp_path):
    env = Env(tmp_path)
    write(env.v1,"worlds/saltmarch/default_prompt.md","A world rule.")
    write(env.v1,f"{CAMPAIGN}/default_prompt.md","A campaign rule.")
    env.rescan()
    env.plan().apply()
    dest = env.store.root
    env.store.close()
    env.v1.rename(tmp_path / "offline")
    secure(dest)
    with Device(dest,[say("The tide turns.")]) as screen:
        world = {"source":"world:saltmarch", "level":"world_default"}
        campaign = {"campaign":CAMPAIGN_ID, "level":"campaign_default"}
        for target, initial, edited in ((world,"A world rule.","Towns ring bells."),(campaign,"A campaign rule.","Keep time.")):
            opened = screen("instructions.scope_read",**target)
            assert opened["value"] == initial
            screen("instructions.scope_save",**target,expected=opened["expected"],value=edited)
        assert screen("instructions.read",chat=str(CHAT))["fields"]["world_default"]["value"] == "Towns ring bells."
        screen("continue",chat=str(CHAT))
        screen("generate",chat=str(CHAT),speakers=[str(MARA)])
        wire = json.loads(screen.table.harness.transport.sends[0].body)["messages"]
        assert "Towns ring bells." in wire[0]["content"] and "Keep time." in wire[0]["content"]


def test_new_chat_in_the_selected_campaign_inherits_its_effective_defaults(tmp_path):
    from grimoire.chats import Launch
    from grimoire.core.identity import ScopeRef
    from grimoire.scene_responses.schemas import PLAYABLE_CHOICES
    env = Env(tmp_path)
    write(env.v1,"worlds/saltmarch/default_prompt.md","Ships use the tide.")
    env.rescan()
    env.plan().apply()
    dest = env.store.root
    env.store.close()
    secure(dest)
    with Device(dest,[say("A wave breaks.")]) as screen:
        chat = screen.api.chats.start_chat(Launch("premise", premise="Ships at dawn."), scope=ScopeRef(CAMPAIGN_ID)).commit().chat
        assert screen.table.store.read(chat).record.schema == PLAYABLE_CHOICES
        screen("continue",chat=str(chat))
        screen("generate",chat=str(chat),speakers=[],director=True)
        assert "Ships use the tide." in screen.prompts()[0]
        other = screen.api.chats.start_chat(Launch("premise", premise="A distant tower.")).commit().chat
        assert screen.table.store.read(other).record.schema != PLAYABLE_CHOICES


def test_first_scoped_edit_fences_an_existing_sibling_and_keeps_other_campaigns_independent(tmp_path):
    from grimoire.chats import Launch
    from grimoire.core.identity import ScopeRef
    from grimoire.scene_responses.schemas import PLAYABLE_CHOICES
    env=Env(tmp_path)
    env.plan().apply()
    dest=env.store.root
    env.store.close()
    secure(dest)
    with Device(dest,[say("The bell answers.")]) as screen:
        chat=screen.api.chats.start_chat(Launch("premise",premise="A harbor bell."),scope=ScopeRef(CAMPAIGN_ID)).commit().chat
        other=screen.api.chats.start_chat(Launch("premise",premise="Distant hills.")).commit().chat
        assert screen.table.store.read(chat).record.schema != PLAYABLE_CHOICES
        target={"campaign":CAMPAIGN_ID,"level":"campaign_default"}
        empty=screen("instructions.scope_read",**target)
        screen("instructions.scope_save",**target,expected=empty["expected"],value="Count the bells.")
        assert screen.table.store.read(chat).record.schema == PLAYABLE_CHOICES
        assert screen.table.store.read(other).record.schema != PLAYABLE_CHOICES
        screen("continue",chat=str(chat))
        screen("generate",chat=str(chat),speakers=[],director=True)
        assert "Count the bells." in screen.prompts()[0]


def test_new_scene_with_verified_imported_actor_inherits_its_own_note(tmp_path):
    from grimoire.chats import Launch
    from grimoire.core.identity import ScopeRef
    from import_fixtures import MARA_DEFAULT_REF
    env = Env(tmp_path)
    write(env.v1,f"{CAMPAIGN}/authors_notes.json",json.dumps({"campaign":{"text":"Keep watch."},
                      "characters":{"characters:mara":{"text":"Mara counts birds."},"characters:other":{"text":"Private other."}}}))
    env.rescan()
    env.plan().apply()
    dest=env.store.root
    env.store.close()
    secure(dest)
    with Device(dest,[say("A bird.")]) as screen:
        chat=screen.api.chats.start_chat(Launch("premise",premise="Ships at dawn."),scope=ScopeRef(CAMPAIGN_ID),
                                         actors=[(MARA_DEFAULT_REF,MARA)]).commit().chat
        screen("continue",chat=str(chat))
        screen("generate",chat=str(chat),speakers=[str(MARA)])
        wire=json.loads(screen.table.harness.transport.sends[0].body)["messages"]
        assert "Keep watch." in str(wire) and "Mara counts birds." in str(wire)
        assert "Private other." not in str(wire)
