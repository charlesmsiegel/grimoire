"""An inactive saved take can leave the switcher without losing the scene's steering."""
import json
import os
from shutil import copytree
import subprocess
from urllib.parse import quote

import pytest

from grimoire.textapi import ApiRefused
from import_fixtures import Env
from scene_fixtures import say, secure
from test_recovered_scene_import import CHAT, IDENTITY, SCENE
from test_variant_frozen_generation import replay_scene
from test_v1_catalog_browser import browser, serve
from test_v1_collection_release import released
from textapi_fixtures import DESKTOP, PHONE, Device, pair_devices, phone_library, serving
from v1_fixture import CAMPAIGN, SID, frontmatter, write


def test_directed_reroll_retires_on_cold_peer_without_rewriting_steering(tmp_path, browser):
    screen, rid = replay_scene(tmp_path, [say("The mast shifts.")])
    folder = screen.api.store.root
    chat = {"chat": str(CHAT)}
    group = {**chat, "group": rid}
    with screen:
        screen("continue", **chat)
        hint = "Look at the mast."
        result = screen("responses.reroll", **group, variant="one", request_id="mast", guidance=hint)
        vid = result["variant"]
        generated = screen("responses.compare", **group)
        assert generated["active"] == vid
        with pytest.raises(ApiRefused, match="current"):
            screen("responses.retire", **group, variant=vid, expected=generated["expected"])
        selected = screen("responses.activate", **group, variant="one", expected=generated["expected"])
        with pytest.raises(ApiRefused, match="changed"):
            screen("responses.retire", **group, variant=vid, expected=generated["expected"])
        assert vid in {v["id"] for v in selected["variants"]}
        assert len(screen.prompts()) == 1
    phone = phone_library(tmp_path / "phone")
    pair_devices(folder, phone)
    with Device(folder) as sender, serving(sender) as server:
        with Device(phone, peers={DESKTOP: server.address}) as receiver:
            assert receiver("sync", peer=DESKTOP)["status"] == "synced"
            assert receiver.prompts() == sender.prompts() == []
    with serve(phone) as address:
        page = browser.new_page()
        page.goto(address)
        page.get_by_role("heading", name="Your characters").wait_for()
        page.evaluate("route => location.hash = route", "#/chat/" + quote(str(CHAT), safe="") + "?history=1")
        page.get_by_role("button", name="Saved responses").click()
        page.get_by_role("button", name="Compare response 1").click()
        with page.expect_response(lambda reply: reply.url.endswith("/api/responses.retire")) as retirement:
            page.get_by_role("button", name="Retire alternate").click()
        assert retirement.value.ok, retirement.value.text()
        page.close()
    with Device(phone) as receiver:
        remaining = receiver("responses.compare", **group)
        assert remaining["active"] == "one" and [v["id"] for v in remaining["variants"]] == ["one"]
        with pytest.raises(ApiRefused):
            receiver("responses.activate", **group, variant=vid, expected=remaining["expected"])
        ending = receiver("scene.end_review", **chat)
        assert ending["steering"] == [hint]
        assert receiver("history.page", **chat)["posts"][-1]["text"] == "A light."
        assert receiver.prompts() == []
    with Device(phone) as receiver, serving(receiver) as server:
        with Device(folder, peers={PHONE: server.address}) as sender:
            assert sender("sync", peer=PHONE)["status"] == "synced"
    with Device(folder) as sender:
        assert sender("responses.compare", **group)["variants"] == remaining["variants"]
        assert sender("scene.end_review", **chat)["steering"] == [hint]
        assert sender.prompts() == []


def test_released_alternate_route_retires_the_oldest_and_keeps_its_scene_steering(tmp_path, released):
    python, sources = released
    env = Env(tmp_path)
    hint = "Follow the oldest chart."
    runs = [{"guidance": hint if n == 0 else "", "segments": [{"speaker": "Mara", "content": f"Chart {n}."}]}
            for n in range(8)]
    def transcript(reply):
        return frontmatter([("identity", IDENTITY)], f"**You:** Which chart?\n\n**Mara:** {reply}\n")
    write(env.v1, SCENE, transcript("Chart 7."))
    alts = f"{CAMPAIGN}/scenes/{SID}.alts.json"
    raw = json.dumps({"anchor": 1, "runs": runs}).encode()
    write(env.v1, alts, raw)
    write(env.v1, f"{CAMPAIGN}/scenes/{SID}.steering.json", json.dumps({"v": 1, "entries": [{"text": hint}]}))
    old = copytree(env.v1, tmp_path / "tagged-copy")
    # The released route trims the oldest inactive candidate when a ninth take lands.
    write(old, SCENE, transcript("The new chart."))
    try:
        env.rescan()
        plan = env.plan()
        env.v1.rename(tmp_path / "offline")
        plan.apply()
        folder = env.store.root
    finally:
        env.store.close()
    account = tmp_path / "tagged-account"
    account.mkdir()
    driver = """
import json, os, sys
from pathlib import Path
from grimoire.store import proclock, steering
from grimoire.routes.scenes._alternates import get_scene_alternates
proclock._user_home = lambda: Path(os.environ["HOME"])
cid, sid = sys.argv[1:]
print(json.dumps([get_scene_alternates(cid, sid), steering.texts(cid, sid)]))
"""
    variables = {**os.environ, "PYTHONPATH": str(sources), "GRIMOIRE_HOME": str(old),
                 "HOME": str(account), "USERPROFILE": str(account), "LOCALAPPDATA": str(account / "local")}
    tagged = subprocess.run([python, "-B", "-c", driver, CAMPAIGN.split("/")[-1], SID],
                            cwd=account, env=variables, text=True, capture_output=True, timeout=90)
    assert tagged.returncode == 0, tagged.stderr
    route, steering = json.loads(tagged.stdout)
    expected = [v["id"] for v in route["alternates"]]
    assert [v["preview"] for v in route["alternates"]] == [f"Chart {n}." for n in range(1, 8)] + ["The new chart."]
    secure(folder)
    with Device(folder) as screen:
        chat = {"chat": str(CHAT)}
        group = {**chat, "group": "legacy"}
        before = screen("responses.compare", **group)
        oldest = before["variants"][0]["id"]
        revised = screen("responses.revise", **group, variant=before["active"], part=0,
                         content="The new chart.", expected=before["expected"])
        current = revised["variants"][-1]["id"]
        selected = screen("responses.activate", **group, variant=current, expected=revised["expected"])
        view = screen("responses.retire", **group, variant=oldest, expected=selected["expected"])
        assert [v["id"] for v in view["variants"][:-1]] == expected[:-1]
        assert oldest not in {v["id"] for v in view["variants"]}
        assert view["active"] == current and route["active"] == 7
        assert screen("history.page", **chat)["posts"][-1]["text"] == route["alternates"][route["active"]]["preview"]
        assert screen("scene.end_review", **chat)["steering"] == steering == [hint]
        assert screen.prompts() == []
