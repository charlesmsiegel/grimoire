"""Use the actual character sheet and Start Chat picker with the V1 folder disconnected."""
from urllib.parse import quote

import pytest

from grimoire.import_v1.catalog import Catalog
from image_fixtures import handle
from import_fixtures import ARCHIVE, Env, MARA_DEFAULT_REF
from scene_fixtures import secure
from store_helpers import OWNER
from test_v1_catalog_browser import browser, serve  # noqa: F401


@pytest.fixture(autouse=True)
def browser_download_profile(tmp_path, monkeypatch):
    # Windows records downloaded attachments in the browser's local application profile.
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "browser-local"))


def test_character_tagline_edit_reaches_the_start_chat_picker(tmp_path, browser):
    from playwright.sync_api import expect

    env = Env(tmp_path)
    (env.v1 / "worlds/saltmarch/characters/mara/tagline.md").write_bytes(b"Watch the tide.\r\n")
    catalog = Catalog(env.store, home=env.home, environ={})
    scan = catalog.refresh(env.v1, ARCHIVE)
    plan = catalog.plan(ARCHIVE, scan["generation"], {"worlds": ["saltmarch"]}, handle=handle(), owner=OWNER)
    env.v1.rename(tmp_path / "offline")
    plan.apply()
    root = env.store.root
    env.store.close()
    secure(root)
    with serve(root) as address:
        page = browser.new_page()
        try:
            page.goto(address)
            page.get_by_role("heading", name="Your characters").wait_for()
            ref = str(MARA_DEFAULT_REF.unpinned())
            page.evaluate("route => location.hash = route", "#/source/" + quote(ref, safe="") + "?tab=edit")
            tag = page.get_by_role("textbox", name="Tagline", exact=True)
            expect(tag).to_have_value("Watch the tide.", timeout=30000)
            anchor = page.get_by_role("textbox", name="Voice anchor", exact=True)
            anchor.fill("Hear the harbor bell.")
            with page.expect_response(lambda r: r.url.endswith("/api/sources.save_guidance")) as saved_anchor:
                page.get_by_role("button", name="Save voice anchor").click()
            assert saved_anchor.value.ok
            page.reload()
            expect(anchor).to_have_value("Hear the harbor bell.", timeout=30000)
            tag.fill("Watch for sails.")
            with page.expect_response(lambda r: r.url.endswith("/api/sources.save_guidance")) as saved:
                page.get_by_role("button", name="Save tagline").click()
            assert saved.value.ok
            expect(page.get_by_text("Tagline · local", exact=True)).to_be_visible()
            page.evaluate("location.hash = '#/start'")
            expect(page.locator("button[data-ref]").filter(has_text="Watch for sails.").first).to_be_visible(timeout=30000)
            page.evaluate("location.hash = '#/import?tab=v1'")
            page.get_by_label("Archive name", exact=True).fill(ARCHIVE)
            page.get_by_role("button", name="Show the last import report").click()
            receipt = page.locator("details").filter(has=page.locator("summary", has_text="Portrayal guidance")).last
            receipt.locator("summary").first.click(timeout=8000)
            item = receipt.locator("li").filter(has_text="worlds/saltmarch/characters/mara/tagline.md")
            expect(item).to_contain_text("active · authored text")
            item.get_by_role("button", name="Open original").click()
            with page.expect_download() as transfer:
                item.get_by_role("link", name="Download", exact=False).click()
            assert transfer.value.path().read_bytes() == b"Watch the tide.\r\n"
        finally:
            page.close()


def test_owner_can_cancel_a_judged_draft_before_saving_a_scene_note(tmp_path, browser, monkeypatch):
    import json
    from playwright.sync_api import expect
    import test_v1_catalog_browser as server_fixture
    from scene_fixtures import say, V1_CHAT
    from textapi_fixtures import Device

    env = Env(tmp_path)
    (env.v1 / "worlds/saltmarch/characters/mara/voice_anchor.md").write_text("Use true names.", encoding="utf-8")
    env.rescan()
    plan = env.plan()
    env.v1.rename(tmp_path / "offline")
    plan.apply()
    root = env.store.root
    env.store.close()
    secure(root)
    with Device(root) as device:
        device("continue", chat=str(V1_CHAT))
    devices = []
    def scripted(folder, steps):
        device = Device(folder, [say(json.dumps({"verdict": "drift", "note": "Name the wind."}))])
        devices.append(device)
        return device
    monkeypatch.setattr(server_fixture, "Device", scripted)
    with serve(root) as address:
        page = browser.new_page(viewport={"width": 1500, "height": 1000})
        try:
            page.goto(address)
            page.get_by_role("heading", name="Your characters").wait_for()
            page.evaluate("route => location.hash = route", "#/chat/" + quote(str(V1_CHAT), safe=""))
            page.get_by_role("button", name="Details", exact=True).click(timeout=30000)
            review = page.get_by_role("button", name="Open director review")
            with page.expect_response(lambda r: r.url.endswith("/api/play.drift_review")) as opened:
                review.click()
            assert "Mara" in opened.value.text()
            page.get_by_role("button", name="Preview model check for Mara").click(timeout=30000)
            page.get_by_role("button", name="Approve one model check").click(timeout=30000)
            page.get_by_role("button", name="Use this draft").click(timeout=30000)
            note = page.get_by_role("textbox", name="Correction for Mara")
            expect(note).to_have_value("Name the wind.")
            page.get_by_role("button", name="Cancel review").click()
            review.click()
            expect(note).to_have_value("", timeout=30000)
            page.get_by_role("combobox", name="Voice verdict for Mara").select_option("drift")
            note.fill("Give the river a name.")
            page.get_by_role("button", name="Save selected judgements").click()
            expect(page.get_by_text("Selected judgements saved.")).to_be_visible(timeout=30000)
            review.click()
            expect(note).to_have_value("Give the river a name.", timeout=30000)
            assert len(devices[0].table.harness.transport.sends) == 1
        finally:
            page.close()
