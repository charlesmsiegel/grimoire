"""Normal import and native Rules page on a temporary installation, with V1 unplugged."""
import json
import re

from review_fixtures import secured
from test_v1_catalog_browser import browser, page_at, serve  # noqa: F401
from v1_fixture import frontmatter, write


def test_selected_pack_opens_in_rules_and_preserves_its_original(tmp_path, browser):
    from playwright.sync_api import expect

    old = tmp_path / "old"
    write(old, "modules/signal/module.md", frontmatter([("name", "Signal book")]))
    write(old, "modules/signal/sheets.json", json.dumps({"sheet_types": {"lamp": {
        "kind": "items", "fields": [{"key": "fuel", "type": "number"}]}}}))
    write(old, "modules/signal/rules/bell.md", "One bell.")
    encoded = b"---\r\nname: Harbor lantern\r\nkeys: light, night\r\ncolor: amber\r\n---\r\nA warm light.\r\n"
    write(old, "modules/signal/content/items/lantern.md", encoded)
    write(old, "modules/signal/content/items/lantern.sheet.json", '{"sheet_type":"lamp","fields":{"fuel":3}}')
    unreadable = b"\xff\x00\r\n"
    write(old, "modules/signal/theme.json", unreadable)
    folder = secured(tmp_path / "new")
    with serve(folder) as address:
        page = page_at(browser, address)
        page.get_by_label("Grimoire 0.2.1 library folder", exact=True).fill(str(old))
        page.get_by_role("button", name="Scan library", exact=True).click()
        page.get_by_role("checkbox", name="Signal book (signal)").check()
        page.get_by_role("button", name="Preview import").click()
        page.get_by_role("button", name="Approve and write").wait_for()
        old.rename(tmp_path / "offline")
        page.get_by_role("button", name="Approve and write").click()
        page.get_by_role("dialog").get_by_role("button", name=re.compile("^Write ")).click()
        page.get_by_role("heading", name="Import report: fixture, run 1").wait_for()
        page.close()
    with serve(folder) as address:
        page = page_at(browser, address)
        page.evaluate("location.hash = '#/rules'")
        page.get_by_role("link", name="Signal book").click()
        page.get_by_role("link", name="rules/bell.md").click()
        field = page.get_by_label("rules/bell.md")
        expect(field).to_have_value("One bell.")
        field.fill("Two bells.")
        page.get_by_role("button", name="Save new revision").click()
        page.get_by_role("link", name="View original").click()
        expect(field).to_have_value("One bell.")
        page.get_by_role("link", name="View current revision").click()
        expect(field).to_have_value("Two bells.")
        page.get_by_role("link", name="Pack files").click()
        page.get_by_role("link", name="content/items/lantern.md").click()
        expect(page.get_by_role("heading", name="Harbor lantern")).to_be_visible()
        expect(page.get_by_text("A warm light.", exact=True)).to_be_visible()
        expect(page.get_by_text("light, night", exact=True)).to_be_visible()
        expect(page.get_by_text("amber", exact=True)).to_be_visible()
        expect(page.get_by_text("lamp", exact=True)).to_be_visible()
        with page.expect_download() as dl:
            page.get_by_role("button", name="Download original file", exact=True).click()
        assert dl.value.path().read_bytes() == encoded
        page.get_by_role("link", name="Pack files").click()
        page.get_by_role("link", name="theme.json", exact=True).click()
        expect(page.get_by_text("This file cannot be displayed as UTF-8.", exact=True)).to_be_visible()
        with page.expect_download() as dl:
            page.get_by_role("button", name="Download original file", exact=True).click()
        assert dl.value.path().read_bytes() == unreadable
        page.get_by_role("link", name="Pack files").click()
        page.get_by_role("link", name="module.md", exact=True).click()
        page.get_by_label("module.md", exact=True).fill("---\nname: Lantern signals\n---\n")
        page.get_by_role("button", name="Save new revision").click()
        page.get_by_role("heading", name="Lantern signals", exact=True).wait_for()
        page.evaluate("location.hash = '#/rules'")
        expect(page.get_by_role("link", name="Lantern signals", exact=True)).to_be_visible()
        page.close()


def test_world_source_edits_a_typed_sheet_after_disconnecting_v1(tmp_path, browser):
    from playwright.sync_api import expect

    old = tmp_path / "old"
    write(old, "worlds/harbor/world.md", frontmatter([("name", "Harbor"), ("module", "signal")]))
    write(old, "modules/signal/module.md", frontmatter([("name", "Signal")]))
    write(old, "modules/signal/sheets.json", json.dumps({
        "groups": {"engine": {"label": "Engine", "fields": [{"key": "speed", "label": "Speed", "type": "number"}]}},
        "sheet_types": {"vessel": {"kind": "items", "groups": ["engine"], "fields": [
            {"key": "berths", "label": "Berths", "type": "dots", "max": 4}], "derived": {"range": "speed * 2"}}}}))
    write(old, "modules/signal/layout.json", json.dumps({"fragments": {"drive": {"group": "engine", "grid": True}},
        "sheet_types": {"vessel": {"row": [{"use": "drive", "title": "Propulsion"},
                                          {"derived": ["range"], "title": "Reach"}]}}}))
    write(old, "modules/signal/theme.json", json.dumps({"colors": {"bg": "#fed", "ink": "#123"},
        "fonts": {"body": "mono"}, "corners": "sharp"}))
    raw = b'{"sheet_type":"vessel","fields":{"speed":4},"gen":"voyage"}'
    write(old, "worlds/harbor/sheets/signal/items--launch.json", raw)
    folder = secured(tmp_path / "new")
    with serve(folder) as address:
        page = page_at(browser, address)
        page.get_by_label("Grimoire 0.2.1 library folder", exact=True).fill(str(old))
        page.get_by_role("button", name="Scan library", exact=True).click()
        page.get_by_role("checkbox", name="Whole library", exact=True).check()
        page.get_by_role("button", name="Preview import").click()
        page.get_by_role("button", name="Approve and write").wait_for()
        old.rename(tmp_path / "unplugged")
        page.get_by_role("button", name="Approve and write").click()
        page.get_by_role("dialog").get_by_role("button", name=re.compile("^Write ")).click()
        page.get_by_role("heading", name="Import report: fixture, run 1").wait_for()
        page.close()
    with serve(folder) as address:
        page = page_at(browser, address)
        page.evaluate("location.hash = '#/sources?source=world%3Aharbor'")
        page.get_by_role("button", name="items / launch (signal)").click(timeout=30000)
        sections = page.get_by_role("heading", name="Propulsion").locator("..")
        expect(sections.get_by_label("Speed", exact=True)).to_be_visible()
        expect(page.get_by_role("heading", name="Reach").locator("..").get_by_text("range = 8")).to_be_visible()
        expect(page.get_by_role("heading", name="Other").locator("..").get_by_label("Berths", exact=True)).to_be_visible()
        expect(page.locator(".rules-sheet-arranged")).to_have_css("background-color", "rgb(255, 238, 221)")
        number = page.get_by_label("Speed", exact=True)
        expect(number).to_have_value("4")
        page.get_by_role("button", name="Berths 3", exact=True).click()
        expect(page.get_by_label("Berths", exact=True)).to_have_value("3")
        expect(page.get_by_role("button", name="Berths 3", exact=True)).to_have_attribute("aria-pressed", "true")
        number.fill("7")
        page.get_by_role("button", name="Save sheet revision").click()
        expect(page.get_by_text("range = 14", exact=True)).to_be_visible(timeout=30000)
        expect(page.get_by_label("Berths", exact=True)).to_have_value("3")
        with page.expect_download() as downloading:
            page.get_by_role("button", name="Download original sheet").click()
        assert downloading.value.path().read_bytes() == raw
        page.get_by_role("button", name="Change rules pack").click()
        page.get_by_label("Rules pack", exact=True).select_option("none")
        page.get_by_role("button", name="Review rules change").click()
        expect(page.get_by_role("link", name="Open bound rules pack")).to_be_visible()
        page.get_by_role("button", name="Apply rules change").click()
        expect(page.get_by_text("Mechanics disabled for this scope.", exact=True)).to_be_visible(timeout=30000)
        page.get_by_role("button", name="Change rules pack").click()
        select = page.get_by_label("Rules pack", exact=True)
        candidate = select.locator("option").filter(has_text="Signal").get_attribute("value")
        select.select_option(candidate)
        page.get_by_role("button", name="Review rules change").click()
        page.get_by_role("button", name="Apply rules change").click()
        expect(page.get_by_role("link", name="Open bound rules pack")).to_be_visible(timeout=30000)
        page.close()


def test_campaign_ui_rolls_an_imported_check_from_the_director_view(tmp_path, browser):
    import json
    from playwright.sync_api import expect
    from grimoire.import_v1 import read_receipts
    from grimoire.store import LibraryStore
    from import_fixtures import CAMPAIGN_ID, build_two_npc_library
    from v1_fixture import CAMPAIGN

    old = build_two_npc_library(tmp_path / "old")
    world = "worlds/saltmarch/world.md"
    header = (old / world).read_text(encoding="utf-8")
    write(old, world, header.replace("---\n", "---\nmodule: pool-basic\n", 1))
    write(old, f"{CAMPAIGN}/sheets/characters--mara.json", json.dumps({
        "sheet_type":"medium", "fields":{"vigor":2, "brawl":1}}))
    folder = secured(tmp_path / "library")
    with serve(folder) as address:
        page = page_at(browser, address)
        page.get_by_label("Grimoire 0.2.1 library folder", exact=True).fill(str(old))
        page.get_by_role("button", name="Scan library", exact=True).click()
        page.get_by_role("checkbox", name="Whole library", exact=True).check()
        page.get_by_role("button", name="Preview import").click()
        page.get_by_role("button", name="Approve and write").wait_for()
        old.rename(tmp_path / "offline")
        page.get_by_role("button", name="Approve and write").click()
        page.get_by_role("dialog").get_by_role("button", name=re.compile("^Write ")).click()
        page.get_by_role("heading", name="Import report: fixture, run 1").wait_for(timeout=60000)
        page.close()
    with LibraryStore.open(folder) as store:
        chat = read_receipts(store, "fixture").mapping["scenes"][0]["chat"]
    with serve(folder) as address:
        page = page_at(browser, address)
        page.evaluate("ref => location.hash = '#/chat/' + encodeURIComponent(ref)", chat)
        page.get_by_text("I knock on the door.", exact=True).first.wait_for()
        seat = page.get_by_role("button", name="Take your seat")
        seat.click()
        expect(seat).not_to_be_visible(timeout=30000)
        page.evaluate("cid => location.hash = '#/rules/'+cid+'?audience=director'", CAMPAIGN_ID)
        page.get_by_label("Imported check", exact=True).select_option("brawl", timeout=30000)
        page.get_by_role("button", name="Review imported check").click()
        expect(page.get_by_text("3d10 t6", exact=True)).to_be_visible(timeout=20000)
        page.get_by_role("button", name="Roll Vigor + Brawl").click()
        expect(page.get_by_role("heading", name="Imported check results")).to_be_visible(timeout=45000)
        page.reload()
        expect(page.get_by_role("heading", name="Imported check results")).to_be_visible(timeout=45000)
        page.evaluate("cid => location.hash = '#/campaign/'+cid+'?audience=director'", CAMPAIGN_ID)
        page.get_by_role("button", name="characters / mara", exact=True).click()
        page.get_by_label("Creation spends").fill('{"attributes":{"wits":2}, "abilities":{"occult":1}}')
        page.get_by_role("button", name="Review creation").click()
        page.get_by_role("button", name="Apply creation").click()
        expect(page.get_by_label("Wits", exact=True)).to_have_value("2", timeout=45000)
        page.get_by_label("Field to advance").select_option("wits")
        page.get_by_role("button", name="Review advancement").click()
        expect(page.get_by_text("Cost: 9 xp", exact=True)).to_be_visible(timeout=45000)
        page.get_by_role("button", name="Apply advancement").click()
        expect(page.get_by_label("Wits", exact=True)).to_have_value("3", timeout=45000)
        page.close()
