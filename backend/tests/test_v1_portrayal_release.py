"""Run the shipped V1 readers in a separate interpreter against the same invented characters."""
import io
import json
import os
from pathlib import Path
import subprocess
import zipfile

import pytest

from grimoire.app.appapi import AppApi
from grimoire.import_v1.catalog import Catalog
from image_fixtures import handle
from import_fixtures import ARCHIVE, CAMPAIGN_ID, Env, MARA_DEFAULT_REF
from store_helpers import OWNER
from textapi_fixtures import Device
from v1_fixture import CAMPAIGN

RELEASE = "e4c4ec4abacd0beb87fc9f1cdd06e6787d5a88ce"
REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def tagged(tmp_path_factory):
    python = os.environ.get("GRIMOIRE_V021_PYTHON")
    if not python:
        pytest.skip("Set GRIMOIRE_V021_PYTHON to the interpreter with V1 dependencies.")
    build = tmp_path_factory.mktemp("released")
    blob = subprocess.check_output(["git", "archive", "--format=zip", RELEASE, "--", "backend/src/grimoire", "templates"], cwd=REPO)
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        archive.extractall(build)
    return python, build / "backend/src"


def run_tagged(tagged, env, body):
    python, src = tagged
    variables = {**os.environ, "PYTHONPATH": str(src), "GRIMOIRE_HOME": str(env.v1), "HOME": str(env.home),
                 "USERPROFILE": str(env.home), "LOCALAPPDATA": str(env.home / "local")}
    process = subprocess.run([python, "-B", "-c", body, str(env.v1), CAMPAIGN_ID], cwd=env.home, env=variables,
                             capture_output=True, encoding="utf-8", timeout=90)
    assert process.returncode == 0, process.stderr
    return json.loads(process.stdout)


def test_tagline_resolution_matches_released_world_and_campaign_readers(tagged, tmp_path):
    env = Env(tmp_path)
    (env.v1 / "worlds/saltmarch/characters/mara/tagline.md").write_bytes("  Écoute.\r\n".encode())
    (env.v1 / CAMPAIGN / "characters/mara/tagline.md").write_bytes(b"\r\n")
    expected = run_tagged(tagged, env, """
import json, sys
from pathlib import Path
from grimoire.store import taglines, overlay
source = Path(sys.argv[1])
print(json.dumps([taglines.read(source / "worlds/saltmarch", "mara"), overlay.tagline(sys.argv[2], "mara")]))
""")
    catalog = Catalog(env.store, home=env.home, environ={})
    offer = catalog.refresh(env.v1, ARCHIVE)
    plan = catalog.plan(ARCHIVE, offer["generation"], {"whole_library": True}, handle=handle(), owner=OWNER)
    env.v1.rename(tmp_path / "unplugged")
    plan.apply()
    root = env.store.root
    env.store.close()
    with Device(root) as device:
        app = AppApi(device.api)
        base = {"ref": str(MARA_DEFAULT_REF), "field": "tagline"}
        assert [app.call("sources.guidance", args)["effective"] for args in
                (base, {**base, "campaign": CAMPAIGN_ID})] == expected


def test_inherited_anchor_edits_match_the_tagged_overlay(tagged, tmp_path):
    import shutil
    from scene_fixtures import secure

    env = Env(tmp_path)
    path = "worlds/saltmarch/characters/mara/voice_anchor.md"
    (env.v1 / path).write_bytes(b"---\r\nid: seed\r\n---\r\nSlow and clear.\r\n")
    clone = shutil.copytree(env.v1, tmp_path / "released-library")
    original = env.v1
    env.v1 = clone
    expected = run_tagged(tagged, env, """
import sys, json
from grimoire.store import overlay
cid = sys.argv[2]
out = []
for text in ("Slow\u0020\u0020and clear.", "", "Slow and clear."):
    overlay.set_voice_anchor(cid, "mara", text)
    record = overlay.voice_anchor_record(cid, "mara")
    nonce = record["id"]
    out.append([record["text"], record["disabled"], nonce if nonce in ("", "seed") else "new"])
print(json.dumps(out))
""")
    env.v1 = original
    env.rescan()
    env.plan().apply()
    root = env.store.root
    env.store.close()
    secure(root)
    with Device(root) as device:
        api = AppApi(device.api)
        args = {"ref": str(MARA_DEFAULT_REF), "field": "voice_anchor", "campaign": CAMPAIGN_ID}
        actual = []
        for text in ("Slow  and clear.", "", "Slow and clear."):
            state = api.call("sources.guidance", args)
            saved = api.call("sources.save_guidance", {**args, "expected": state["etag"], "text": text})
            nonce = saved["nonce"]
            actual.append([saved["effective"], saved["origin"] == "disabled", nonce if nonce in ("", "seed") else "new"])
        assert actual == expected


def test_anchorless_tagged_and_native_messages_choose_the_same_whole_exchanges(tagged, tmp_path):
    import shutil
    from scene_fixtures import SERAPHINE_CARD, SERAPHINE_DIR, V1_CHAT, say, secure
    from v1_fixture import sha, write

    env = Env(tmp_path)
    card = json.loads(SERAPHINE_CARD)
    samples = ["Oversized exchange. " * 185, "Second exchange.", "Third exchange.",
               "Fourth exchange.", "Lantern and reef exchange."]
    card["data"]["mes_example"] = "\n".join("<START>\n{{char}}: " + s for s in samples)
    encoded = json.dumps(card)
    for root in (SERAPHINE_DIR, f"{CAMPAIGN}/characters/seraphine"):
        write(env.v1, root + "/default.json", encoded)
    appearances = json.loads((env.v1 / CAMPAIGN / "appearances.json").read_text(encoding="utf-8"))
    appearances["characters/seraphine"]["base"] = sha(encoded)
    write(env.v1, f"{CAMPAIGN}/appearances.json", json.dumps(appearances))
    question = "Where are the lantern and reef?"
    native_source = env.v1
    env.v1 = shutil.copytree(native_source, tmp_path / "tagged-library")
    tagged_messages = run_tagged(tagged, env, """
import sys, json
from grimoire.store.context import assemble
from grimoire.store import scenes
cid, sid = sys.argv[2], "001--the-tide-comes-in"
scenes.append_message(cid, sid, "user", "Where are the lantern and reef?")
print(json.dumps(list(assemble.compose_turn(cid, sid, actor_ref="characters:seraphine", describe=False)[0])))
""")
    env.v1 = native_source
    env.rescan()
    env.plan().apply()
    root = env.store.root
    env.store.close()
    secure(root)
    with Device(root, [say("Three."), say("Evening.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        device("post", chat=chat, text=question)
        device("generate", chat=chat)
        native = next(json.loads(s.body)["messages"] for s in device.table.harness.transport.sends
                      if "You are Seraphine" in json.loads(s.body)["messages"][0]["content"])
    for messages in (tagged_messages, native):
        sent = "\n".join(m["content"] for m in messages)
        assert [sent.count(s.strip()) for s in samples[1:]] == [1, 1, 0, 1]
        assert "Oversized exchange." not in sent


@pytest.mark.parametrize(("flag", "seated", "players"), [
    ("true", False, "Captain Sera, Winifred"), ("false", False, "{{user}}"), ("true", True, "Winifred"),
])
def test_player_reference_and_final_correction_match_the_tagged_wire(tagged, tmp_path, flag, seated, players):
    from scene_fixtures import V1_CHAT, say, secure
    from v1_fixture import SID, card, write

    env = Env(tmp_path)
    path = f"{CAMPAIGN}/scenes/{SID}.md"
    scene = (env.v1 / path).read_text(encoding="utf-8")
    write(env.v1, path, scene.replace("---\n", f"---\npcless: {flag}\ndismissed: noddy\n", 1))
    appearances = json.loads((env.v1 / CAMPAIGN / "appearances.json").read_text(encoding="utf-8"))
    appears = appearances["characters/seraphine"]
    appears.update(role="player", scenes=[], presence={})
    write(env.v1, CAMPAIGN + "/characters/seraphine/default.json", card("Captain Sera"))
    if not seated:
        appearances["pcs/winifred"].update(scenes=[], presence={})
    write(env.v1, CAMPAIGN + "/appearances.json", json.dumps(appearances))
    write(env.v1, "worlds/saltmarch/characters/mara/voice_anchor.md", "Speak quietly to {{user}} in this place.")
    raw_note = "Address {{user}} as {{random:Captain}}."
    write(env.v1, CAMPAIGN + "/characters/mara/voice_drift.md", raw_note)
    tagged_request = run_tagged(tagged, env, """
import sys, json
from grimoire.store.context import assemble
cid, sid = sys.argv[2], "001--the-tide-comes-in"
print(json.dumps(list(assemble.compose_turn(cid, sid, actor_ref="characters:mara", describe=False)[0])))
""")
    expected_anchor = f"Speak quietly to {players} in this place."
    expected_note = f"Address {players} as Captain."
    assert expected_anchor in str(tagged_request) and expected_note in str(tagged_request)
    env.rescan()
    plan = env.plan()
    env.v1.rename(tmp_path / "offline")
    plan.apply()
    root = env.store.root
    env.store.close()
    secure(root)
    with Device(root, [say(expected_note)]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        before = device.api.runner.open(V1_CHAT)
        assert "Captain Sera" not in before.names.values()
        if seated:
            device("post", chat=chat, text="Evening.")
        assert bool(before.players) == seated
        result = device("generate", chat=chat)
        request, = [json.loads(s.body)["messages"] for s in device.table.harness.transport.sends]
        assert any(expected_anchor in m["content"] for m in request)
        assert expected_note in request[-1]["content"] and "{{random:" not in request[-1]["content"]
        assert "copied_guidance" in json.dumps(result)
        after = device.api.runner.open(V1_CHAT)
        assert before.cast == after.cast and before.controls == after.controls
        review = AppApi(device.api).call("sources.guidance", {"ref": str(MARA_DEFAULT_REF), "field": "voice_drift",
                                                             "campaign": CAMPAIGN_ID})
        assert review["local"] == raw_note


def test_released_assembly_and_director_directory_read_the_selected_files(tagged, tmp_path):
    from grimoire.generation.portrayal import clipped_anchor, examples
    from v1_fixture import card, frontmatter, write

    env = Env(tmp_path)
    anchor = "Speak to {{user}}. " * 37 + "\n\n" + "Continue. " * 100
    write(env.v1, "worlds/saltmarch/characters/mara/voice_anchor.md", anchor)
    write(env.v1, "worlds/saltmarch/characters/seraphine/voice_anchor.md", "Use a silver cadence.")
    write(env.v1, CAMPAIGN + "/characters/mara/voice_drift.md", "Remember the rising intonation.")
    folder = "worlds/saltmarch/characters/corin"
    write(env.v1, folder + "/character.md", frontmatter([("name", "Corin"), ("default_version", "default")]))
    write(env.v1, folder + "/default.json", card("Corin"))
    write(env.v1, folder + "/tagline.md", "Maps the reef.")
    expected = run_tagged(tagged, env, """
import json, sys
from pathlib import Path
from grimoire.store import overlay, voice_anchors
from grimoire.store.context import assemble, actor, cast
cid = sys.argv[2]
sid = "001--the-tide-comes-in"
root = Path(sys.argv[1]) / "campaigns" / cid
present, known = cast._cast_directory_data(root, cid, sid)
messages = assemble.build_messages(cid, sid)
per_actor = {aid: str(list(assemble.compose_turn(cid, sid, actor_ref="characters:" + aid, describe=False)[0]))
             for aid in ("mara", "seraphine")}
anchor = overlay.voice_anchor(cid, "mara")
sample = "<START>\\nHello.\\n<START>\\nThe lantern flickers.\\n<START>\\nWhere now?\\n<START>\\nBeyond the reef."
print(json.dumps({"anchor": voice_anchors.effective(anchor), "examples": actor.select_examples(sample, 3000, "lantern reef"),
                  "known": known, "voices": {a: ["Continue." in p or "Speak to " in p, "Use a silver cadence." in p]
                                             for a, p in per_actor.items()},
                  "group_voices": ["Speak to " in str(list(messages)), "Use a silver cadence." in str(list(messages))],
                  "has_correction": any("Remember the rising intonation." in str(m) for m in messages)}))
""")
    sample = "<START>\nHello.\n<START>\nThe lantern flickers.\n<START>\nWhere now?\n<START>\nBeyond the reef."
    assert clipped_anchor(anchor) == expected["anchor"]
    assert examples(sample, "lantern reef") == expected["examples"]
    assert expected["has_correction"]
    assert expected["voices"] == {"mara": [True, False], "seraphine": [False, True]}
    assert expected["group_voices"] == [True, True]
    assert any(row["name"] == "Corin" and row["tagline"] == "Maps the reef." for row in expected["known"])


@pytest.mark.parametrize(("provider", "native"), [("gregorian", "2024-03-04T08:12"),
                                                 ("hebrew", "5784-Adar2-01T8:00"),
                                                 ("unavailable", "Ninthday")])
def test_scene_macros_match_the_tagged_prompt_reader(tagged, tmp_path, provider, native):
    from grimoire.generation.portrayal_macros import expand, scene_datetime
    from v1_fixture import SID, write

    env = Env(tmp_path)
    path = f"{CAMPAIGN}/scenes/{SID}.md"
    scene = (env.v1 / path).read_text(encoding="utf-8")
    write(env.v1, path, scene.replace("---\n", "---\ntime_history: " + native + "\n", 1))
    write(env.v1, f"{CAMPAIGN}/calendar.json", json.dumps({"primary": {"provider": provider}}))
    text = "{{uSeR}}/{{char}} {{random:steady}} {{roll:5d6dl1t1}} {{roll:bad}} {{unknown}} {{date}} {{weekday}} {{time}}"
    write(env.v1, "worlds/saltmarch/characters/mara/voice_anchor.md", text)
    result = run_tagged(tagged, env, """
import json, sys
from grimoire.store import overlay
from grimoire.store.context import macros
cid, sid = sys.argv[2], "001--the-tide-comes-in"
anchor = overlay.voice_anchor(cid, "mara")
print(json.dumps([macros.expand_macros(anchor, {"{{user}}": player}, cid, sid) for player in ("", "Winifred")]))
""")
    assert result == [expand(text, player, scene_datetime(provider, native)) for player in ("", "Winifred")]


def test_shipped_world_bundle_and_character_pack_agree_on_their_own_contents(tagged, tmp_path):
    from v1_fixture import card, frontmatter, write

    env = Env(tmp_path)
    world = "worlds/pines"
    actor = world + "/characters/ash"
    write(env.v1, world + "/world.md", frontmatter([("name", "Pines")]))
    write(env.v1, actor + "/character.md", frontmatter([("name", "Ash"), ("default_version", "default")]))
    write(env.v1, actor + "/default.json", card("Ash"))
    anchor = b"---\r\nid: ash\r\n---\r\nEven cadence.\r\n"
    write(env.v1, actor + "/voice_anchor.md", anchor)
    write(env.v1, actor + "/tagline.md", "Keeps the gate.")
    packed = run_tagged(tagged, env, """
import base64, json, zipfile
from pathlib import Path
from grimoire.store import world_bundle
from grimoire.store.expression_library import character_pack, contracts
world_bundle.write_bundle("pines", Path("world.zip"))
character_pack.export(contracts.ExpressionActorTarget("world", "pines", "characters", "ash"), Path("actor.zip"))
with zipfile.ZipFile("world.zip") as world, zipfile.ZipFile("actor.zip") as actor:
    print(json.dumps({"world": {p.rsplit("/", 1)[-1]: base64.b64encode(world.read(p)).decode()
                                for p in world.namelist() if p.endswith(("tagline.md", "voice_anchor.md"))},
                      "actor": sorted(p for p in actor.namelist() if p.startswith("actor/"))}))
""")
    assert packed["actor"] == ["actor/character.md", "actor/default.json"]
    catalog = Catalog(env.store, home=env.home, environ={})
    scan = catalog.refresh(env.v1, ARCHIVE)
    plan = catalog.plan(ARCHIVE, scan["generation"], {"worlds": ["pines"]}, handle=handle(), owner=OWNER)
    env.v1.rename(tmp_path / "unplugged")
    rows = plan.apply().review["mapping"]["portrayal_sidecars"]
    root = env.store.root
    env.store.close()
    with Device(root) as device:
        app = AppApi(device.api)
        actual = {}
        for row in rows:
            raw = app.call("sources.guidance_original", {"ref": row["ref"], "legacy_id": row["legacy_id"]})
            actual[row["legacy_id"].rsplit("/", 1)[-1]] = raw["bytes"]
        assert actual == packed["world"]
