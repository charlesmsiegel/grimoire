"""Read each scripted provider's real requests for a scene played from an imported V1 campaign."""
import json

import pytest

from grimoire.app.appapi import AppApi
from grimoire.context import Budget
from grimoire.import_v1.catalog import Catalog
from image_fixtures import handle
from import_fixtures import ARCHIVE, CAMPAIGN_ID, Env
from scene_fixtures import SERAPHINE_CARD, SERAPHINE_DIR, V1_CHAT, hide_response_budget, say, secure
from store_helpers import OWNER
from textapi_fixtures import Device
from v1_fixture import CAMPAIGN, SID, card, frontmatter, sha, write


def test_both_protocols_send_the_authored_correction_last_after_optional_planning():
    from grimoire.generation.presentation import with_suggestion
    from grimoire.providers import ModelRequest, ProviderEndpoint, request_body

    prompt = (("system", "Portray Mara."), ("user", "The player spoke."), ("system", "Lengthen each vowel."))
    messages = with_suggestion(prompt, "Pause first.")
    assert messages[-1] == prompt[-1]
    request = ModelRequest.from_generation_messages(messages, 42)
    for protocol in ("openai_chat", "anthropic_messages"):
        provider = ProviderEndpoint("primary", "https://example.com/v1", protocol=protocol)
        body = json.loads(request_body(request, provider, "model"))
        sent = body["messages"]
        assert sent[-1]["content"].endswith("Lengthen each vowel.")
        assert sent[-1]["role"] == ("system" if protocol == "openai_chat" else "user")
        assert "Pause first." in "\n".join(m["content"] for m in sent)
        assert "Lengthen each vowel." not in json.dumps(body["messages"][:-1])


def test_image_request_binds_both_the_picture_and_final_correction():
    from dataclasses import replace

    from grimoire.providers import ChatMessage, ModelRequest, ProviderEndpoint, RouteChoice, request_body
    from grimoire.providers.post_images import PostImages
    from grimoire.providers.request import PostImage, request_digest
    from v1_fixture import RED

    picture = PostImage("chat", "post", "image", "table")
    prompt = (("system", "Portray Mara."), ChatMessage("user", "We can see it.", (picture,)),
              ("system", "Lengthen each vowel."))
    request = ModelRequest.from_generation_messages(prompt, 42)
    provider = ProviderEndpoint("primary", "https://example.com/v1", protocol="openai_chat")
    lowered, count = PostImages(lambda _: 1, lambda _: ("image/png", RED)).messages(
        request, RouteChoice("primary", "model"))
    assert count == 1
    sent = json.loads(request_body(request, provider, "model", messages=lowered))["messages"]
    assert sent[:-1] == lowered and sent[1]["content"][1]["type"] == "image_url"
    assert sent[-1] == {"role": "system", "content": "Lengthen each vowel."}
    without_picture = ModelRequest.from_generation_messages(
        (prompt[0], replace(prompt[1], images=()), prompt[-1]), 42)
    assert request_digest(request) != request_digest(without_picture)
    assert request_digest(request) != request_digest(replace(request, post_history_direction="Slow down."))


def test_an_echoed_private_direction_is_screened_before_display_or_another_actor_call(tmp_path):
    env = Env(tmp_path)
    write(env.v1, "worlds/saltmarch/characters/mara/voice_anchor.md", "A slow cadence.")
    write(env.v1, CAMPAIGN + "/characters/mara/voice_drift.md", "Quiet undertow.")
    env.rescan()
    env.plan().apply()
    root = env.store.root
    env.store.close()
    secure(root)
    with Device(root, [say("Quiet undertow.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        device("post", chat=chat, text="Where next?")
        result = device("generate", chat=chat)
        assert "Quiet undertow." not in json.dumps(result)
        assert "copied_guidance" in json.dumps(result)


@pytest.mark.parametrize("layout", ["default", "disabled", "shed", "pinned"])
def test_anchorless_authored_examples_obey_their_own_layout(tmp_path, layout):
    from scene_fixtures import SERAPHINE_EXAMPLE, v1_library

    root = v1_library(tmp_path)
    with Device(root, [say("Three."), say("Evening.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        app = AppApi(device.api)
        args = {"chat": chat, "audience": "director"}
        shown = app.call("play.portrayal_layout", args)
        values = {**shown["settings"], "examples_enabled": layout != "disabled", "examples_pinned": layout == "pinned"}
        app.call("play.save_portrayal_layout", {**args, "settings": values, "expected": shown["etag"]})
        if layout in ("shed", "pinned"):
            hide_response_budget(device, chat)
            device.api.runner.budget = Budget(24)
        device("post", chat=chat, text="Who is watching?")
        device("generate", chat=chat)
        prompts = ["\n".join(m["content"] for m in json.loads(send.body)["messages"])
                   for send in device.table.harness.transport.sends]
        sera, = (p for p in prompts if "You are Seraphine" in p)
        assert "# Voice — how they sound" not in sera
        included = layout in ("default", "pinned")
        assert ("# Voice — example dialogue" in sera) == included
        assert sera.count(SERAPHINE_EXAMPLE) == int(included)
        assert ("Only the lamplighter, Winifred." in sera) == included
        assert all(SERAPHINE_EXAMPLE not in p for p in prompts if p != sera)


@pytest.mark.parametrize("layout", ["default", "disabled", "shed", "pinned"])
def test_each_actor_receives_only_its_own_anchor_at_the_provider(tmp_path, layout):
    env = Env(tmp_path)
    for root in (SERAPHINE_DIR, f"{CAMPAIGN}/characters/seraphine"):
        write(env.v1, root + "/default.json", SERAPHINE_CARD)
    appearances = json.loads((env.v1 / CAMPAIGN / "appearances.json").read_text(encoding="utf-8"))
    appearances["characters/seraphine"]["base"] = sha(SERAPHINE_CARD)
    write(env.v1, f"{CAMPAIGN}/appearances.json", json.dumps(appearances))
    write(env.v1, SERAPHINE_DIR + "/voice_anchor.md",
          "Speak to {{USER}} in lantern rhythms. {{Random:steady}}/{{roll:4d6kh3t1}}/{{unrecognized}} "
          "{{char}} at {{time}} on {{weekday}}, {{date}}.")
    scene_path = f"{CAMPAIGN}/scenes/{SID}.md"
    scene_text = (env.v1 / scene_path).read_text(encoding="utf-8")
    write(env.v1, scene_path, scene_text.replace("---\n", "---\ntime_history: 2024-02-01,2024-03-04T08:12\n", 1))
    write(env.v1, "worlds/saltmarch/characters/mara/voice_anchor.md", "Count in three quiet beats.")
    write(env.v1, CAMPAIGN + "/characters/mara/voice_drift.md", "Return to clipped sentences.")
    write(env.v1, CAMPAIGN + "/characters/seraphine/voice_drift.md", "---\nanchor: retired\n---\nRetired canary.")
    catalog = Catalog(env.store, home=env.home, environ={})
    scan = catalog.refresh(env.v1, ARCHIVE)
    plan = catalog.plan(ARCHIVE, scan["generation"], {"whole_library": True}, handle=handle(), owner=OWNER)
    env.v1.rename(tmp_path / "offline")
    plan.apply()
    root = env.store.root
    env.store.close()
    secure(root)
    with Device(root, [say("Three."), say("Evening.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        if layout != "default":
            api = AppApi(device.api)
            args = {"chat": chat, "audience": "director"}
            shown = api.call("play.portrayal_layout", args)
            values = {**shown["settings"], "anchor_enabled": layout != "disabled", "anchor_pinned": layout == "pinned"}
            api.call("play.save_portrayal_layout", {**args, "expected": shown["etag"], "settings": values})
            if layout in ("shed", "pinned"):
                hide_response_budget(device, chat)
                device.api.runner.budget = Budget(24)
        device("post", chat=chat, text="Who is watching?")
        device("generate", chat=chat)
        messages = [json.loads(send.body)["messages"] for send in device.table.harness.transport.sends]
        assert len(messages) == 2
        prompts = ["\n".join(m["content"] for m in request) for request in messages]
        mara, sera = sorted(prompts, key=lambda p: "You are Seraphine" in p)
        assert "lantern rhythms" not in mara and "three quiet beats" not in sera
        assert ("Count in three quiet beats." in mara) == (layout in ("pinned", "default"))
        assert ("Speak to Winifred in lantern rhythms." in sera) == (layout in ("pinned", "default"))
        if layout in ("pinned", "default"):
            assert "steady/3/ {{char}} at 08:12 on Monday, 4 March 2024." in sera
            assert "{{Random:" not in sera and "{{roll:" not in sera and "{{unrecognized}}" not in sera
        assert ("# Voice — example dialogue" in sera) == (layout in ("default", "disabled"))
        if layout == "default":
            assert sera.index("# Voice — how they sound") < sera.index("# Voice — example dialogue")
        last = next(request[-1] for request in messages if "You are Mara" in request[0]["content"])
        assert last["role"] == "system" and "Return to clipped sentences." in last["content"]
        assert "Retired canary." not in mara + sera and "Return to clipped sentences." not in sera


@pytest.mark.parametrize("dismissed", [False, True])
def test_offscene_character_directory_reaches_only_the_director(tmp_path, dismissed):
    env = Env(tmp_path)
    for world, text in (("saltmarch", "Tends the northern lamp."), ("realm", "Foreign world canary.")):
        folder = f"worlds/{world}/characters/corin"
        write(env.v1, folder + "/character.md", frontmatter([("name", "Corin"), ("default_version", "default")]))
        write(env.v1, folder + "/default.json", card("Corin"))
        write(env.v1, folder + "/older.json", card("Corin the Elder"))
        write(env.v1, folder + "/tagline.md", text)
    for aid in ("kora", "zeph"):
        folder = "worlds/saltmarch/characters/" + aid
        write(env.v1, folder + "/character.md", frontmatter([("name", aid.title()), ("default_version", "default")]))
        write(env.v1, folder + "/default.json", card(aid.title()))
        write(env.v1, folder + "/tagline.md", "The lantern of " + aid + ".")
    mara = json.loads(card("Mara"))
    mara["data"]["description"] = "Mara asks Zeph which lanterns are lit."
    edited = json.dumps(mara)
    for folder in ("worlds/saltmarch/characters/mara", CAMPAIGN + "/characters/mara"):
        write(env.v1, folder + "/default.json", edited)
    appearances = json.loads((env.v1 / CAMPAIGN / "appearances.json").read_text(encoding="utf-8"))
    appearances["characters/mara"]["base"] = sha(edited)
    appearances["characters/beaconkeeper"] = {"base": sha(card("Beaconkeeper")), "presence": {}, "role": "npc",
                                            "scenes": ["elsewhere"], "version": "default"}
    for folder in ("worlds/saltmarch/characters/beaconkeeper", CAMPAIGN + "/characters/beaconkeeper"):
        write(env.v1, folder + "/character.md", frontmatter([("name", "Beaconkeeper"), ("default_version", "default")]))
        write(env.v1, folder + "/default.json", card("Beaconkeeper"))
    write(env.v1, CAMPAIGN + "/characters/beaconkeeper/dossier.md", "The eastern lighthouse is her post.")
    write(env.v1, CAMPAIGN + "/characters/mara/dossier.md", "On-stage dossier canary.")
    write(env.v1, CAMPAIGN + "/appearances.json", json.dumps(appearances))
    write(env.v1, "worlds/saltmarch/characters/mara/tagline.md", "Seated actor canary.")
    if dismissed:
        path = f"{CAMPAIGN}/scenes/{SID}.md"
        content = (env.v1 / path).read_text(encoding="utf-8")
        write(env.v1, path, content.replace("---\n", "---\ndismissed: zeph\n", 1))
    env.rescan()
    plan = env.plan()
    env.v1.rename(tmp_path / "source-unplugged")
    plan.apply()
    root = env.store.root
    env.store.close()
    secure(root)
    with Device(root, [say("Steady."), say("The fog lifts.")]) as device:
        app = AppApi(device.api)
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        etag = app.call("sources.create_source", {"source": "world:prop", "title": "Prop library"})["manifest_etag"]
        scenario = app.call("sources.create", {"source": "world:prop", "kind": "scenario", "expected": etag,
                            "fields": {"title": "Fog", "premise": "Fog rolls in."}})
        app.call("play.add_card", {"chat": chat, "ref": scenario["ref"], "role": "scenario"})
        args = {"chat": chat, "audience": "director"}
        layout = app.call("play.portrayal_layout", args)
        app.call("play.save_portrayal_layout", {**args, "expected": layout["etag"],
                 "settings": {**layout["settings"], "offscene_known_limit": 2}})
        scene = device("post", chat=chat, text="What is ahead?")
        actor = next(a["actor"] for a in scene["cast"] if a["name"] == "Mara")
        device("generate", chat=chat, director=True, speakers=[actor])
        sends = [json.loads(send.body)["messages"] for send in device.table.harness.transport.sends]
        assert len(sends) == 2
        speaker, director = ("\n".join(m["content"] for m in messages) for messages in sends)
        assert "Tends the northern lamp." in director and "Corin" in director and "older" in director
        assert "Tends the northern lamp." not in speaker
        assert "The eastern lighthouse is her post." in director
        assert "The eastern lighthouse is her post." not in speaker
        assert "On-stage dossier canary." not in director + speaker
        assert "Foreign world canary." not in director and "Seated actor canary." not in director
        kept, omitted = ("kora", "zeph") if dismissed else ("zeph", "kora")
        assert f"The lantern of {omitted}." not in director
        assert director.index("Tends the northern lamp.") < director.index(f"The lantern of {kept}.")
