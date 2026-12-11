"""A cold paired device opens, edits and returns an imported character's state from the campaign page."""
from contextlib import closing

from grimoire.app.appapi import AppApi
from grimoire.import_v1.catalog import Catalog
from import_fixtures import ARCHIVE, CAMPAIGN_ID, build_two_npc_library
from peersync_helpers import DESKTOP, PHONE, Device, paired
from scene_fixtures import MARA
from store_helpers import OWNER
from test_peersync_v1_authored import exchange
from test_v1_catalog_browser import browser, serve  # noqa: F401
from textapi_fixtures import Device as AppDevice
from v1_fixture import CAMPAIGN, write


def test_cold_receiver_edits_state_from_the_campaign_page(tmp_path, browser):
    from playwright.sync_api import expect

    desk, phone, _ = paired(tmp_path)
    with closing(desk), closing(phone):
        source = build_two_npc_library(tmp_path / "v1")
        write(source, CAMPAIGN + "/characters/mara/state.md",
              b"---\nupdated: 2026-01-02T03:04:05Z\n---\n## Current state\nAt the gate.\n\n## Knows\nThe ledger is forged.\n")
        home = tmp_path / "catalog"
        home.mkdir()
        catalog = Catalog(desk.store, home=home, environ={})
        scan = catalog.refresh(source, ARCHIVE)
        plan = catalog.plan(ARCHIVE, scan["generation"], {"whole_library": True}, handle=desk.handle, owner=OWNER)
        source.rename(tmp_path / "source-offline")
        plan.apply()
        assert exchange(desk, phone).status == "synced"
    origin = tmp_path / DESKTOP
    origin.rename(tmp_path / "desk-offline")
    with serve(tmp_path / PHONE) as url:
        page = browser.new_page()
        try:
            page.goto(url)
            page.get_by_role("heading", name="Your characters").wait_for()
            page.evaluate("key => location.hash = '#/campaign/' + key + '?audience=director'", CAMPAIGN_ID)
            page.get_by_text("Character state", exact=True).click()
            page.get_by_label("Character", exact=True).select_option(label="Mara")
            expect(page.get_by_role("textbox", name="Current state", exact=True)).to_have_value("At the gate.", timeout=30000)
            knows = page.get_by_role("textbox", name="Knows", exact=True)
            expect(knows).to_have_value("The ledger is forged.")
            expect(page.get_by_text("Last updated in V1: 2026-01-02T03:04:05Z")).to_be_visible()
            expect(page.get_by_role("link", name="Download original state")).to_be_visible()
            expect(page.get_by_role("checkbox", name="Use in play")).to_be_checked()
            knows.fill("The ledger is forged, and she kept a copy.")
            with page.expect_response(lambda r: r.url.endswith("/api/chronicle.save_campaign_state")) as result:
                page.get_by_role("button", name="Save state").click()
            assert result.value.ok
        finally:
            page.close()
    (tmp_path / "desk-offline").rename(origin)
    with closing(Device.reopen(tmp_path, DESKTOP)) as desk, closing(Device.reopen(tmp_path, PHONE)) as phone:
        assert exchange(phone, desk).status == "synced"
    with AppDevice(origin) as desk:
        shown = AppApi(desk.api).call("chronicle.campaign_state", {"campaign": CAMPAIGN_ID, "audience": "director",
                                                                    "actor": str(MARA)})
        assert shown["knows"] == "The ledger is forged, and she kept a copy." and shown["current_state"] == "At the gate."
