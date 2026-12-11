"""Actual Catalog approval and cold native scene controls on a synthetic library."""
import json
import re
import pytest
from urllib.parse import quote
from import_fixtures import build_two_npc_library
from grimoire.peersync import transfer
from peersync_helpers import DESKTOP, PHONE, Device, paired, serving
from test_recovered_scene_import import CHAT, SCENE, IDENTITY
from test_v1_catalog_browser import browser, page_at, serve
from v1_fixture import CAMPAIGN, SID, frontmatter, write


@pytest.fixture(autouse=True)
def browser_paths(monkeypatch, tmp_path):
    for key in ("APPDATA", "LOCALAPPDATA", "XDG_CACHE_HOME", "XDG_CONFIG_HOME"):
        profile = tmp_path / ("browser-" + key.lower())
        profile.mkdir()
        monkeypatch.setenv(key, str(profile))


def test_catalog_approves_offline_then_cold_browser_reads_and_edits(tmp_path, browser):
    root = build_two_npc_library(tmp_path / "v1")
    rid, pid = "a" * 32, "b" * 32
    marker = json.dumps({"post_id":pid, "response_id":rid})
    write(root, SCENE, frontmatter([("identity",IDENTITY)], "**You:** Listen.\n\n**Mara:** <!-- grimoire-response " + marker + " -->\nA light.\n"))
    write(root, f"{CAMPAIGN}/responses.json", json.dumps({"scenes":{IDENTITY:{"responses":{rid:{
        "id":rid,"speaker":"Mara","actor_ref":"characters:mara","active_variant":"one","variants":[
            {"id":"one","content":"A light.","status":"complete","post_id":pid},
            {"id":"two","content":"A bell.","status":"complete","audience":{"characters/mara":True}}]}}}}}))
    write(root, f"{CAMPAIGN}/scenes/{SID}.steering.json", json.dumps({"entries":[{"text":"Watch the window."}]}))
    desktop, phone, _ = paired(tmp_path)
    desktop.close()
    phone.close()
    with serve(tmp_path / DESKTOP) as url:
        page = page_at(browser, url)
        page.get_by_label("Grimoire 0.2.1 library folder", exact=True).fill(str(root))
        page.get_by_role("button", name="Scan library", exact=True).click()
        page.get_by_role("checkbox", name="Whole library", exact=True).check()
        page.get_by_role("button", name="Preview import", exact=True).click()
        page.get_by_role("button", name="Approve and write").wait_for()
        root.rename(tmp_path / "offline")
        page.get_by_role("button", name="Approve and write").click()
        page.get_by_role("dialog").get_by_role("button", name=re.compile("^Write ")).click()
        page.get_by_role("heading", name="Import report: fixture, run 1").wait_for()
        page.close()

    route = "#/chat/" + quote(str(CHAT), safe="") + "?history=1"
    for reopen, (sender, receiver) in enumerate(((DESKTOP, PHONE), (PHONE, DESKTOP))):
        first, second = Device.reopen(tmp_path, sender), Device.reopen(tmp_path, receiver)
        try:
            with serving(second) as server:
                result = transfer(first.store, first.authority, receiver, server.address)
            assert result.status == "synced", result
        finally:
            first.close()
            second.close()
        with serve(tmp_path / receiver) as url:
            page = browser.new_page()
            page.goto(url)
            page.get_by_role("heading", name="Your characters").wait_for()
            page.evaluate("hash => { location.hash = hash }", route)
            page.get_by_role("button", name="Saved responses").click()
            page.get_by_role("button", name="Compare response 1").click()
            if reopen == 0:
                page.get_by_role("button", name="Use this response").click()
            page.get_by_label("Historical posts").get_by_text("A bell.", exact=True).wait_for()
            page.get_by_role("button", name="Review scene ending").click()
            page.get_by_text("Watch the window.", exact=True).wait_for()
            if reopen == 0:
                page.get_by_label("Scene summary").fill("The bell was heard.")
                with page.expect_response(lambda reply: reply.url.endswith("/api/scene.end_save")) as saved:
                    page.get_by_role("button", name="Save scene summary").click()
                assert saved.value.ok, saved.value.text()
            else:
                assert page.get_by_label("Scene summary").input_value() == "The bell was heard."
            page.close()
