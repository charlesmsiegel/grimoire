"""The receiving device opens and edits its campaign dossier after both sources disconnect."""
from contextlib import closing

from grimoire.import_v1.catalog import Catalog
from import_fixtures import ARCHIVE, CAMPAIGN_ID, build_two_npc_library
from peersync_helpers import DESKTOP, PHONE, Device, paired
from store_helpers import OWNER
from grimoire.app.appapi import AppApi
from test_peersync_v1_authored import exchange
from test_v1_catalog_browser import browser, serve  # noqa: F401
from textapi_fixtures import Device as AppDevice
from v1_fixture import CAMPAIGN, write


def test_cold_receiver_edits_from_the_campaign_roster(tmp_path, browser):
    from playwright.sync_api import expect

    desk, phone, _ = paired(tmp_path)
    with closing(desk), closing(phone):
        source = build_two_npc_library(tmp_path / "v1")
        write(source, CAMPAIGN + "/characters/mara/dossier.md", b"Off at sea.\r\n")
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
            page.get_by_text("Campaign dossiers", exact=True).click()
            page.get_by_label("Character dossier").select_option(label="Mara")
            box = page.get_by_role("textbox", name="Campaign dossier", exact=True)
            expect(box).to_have_value("Off at sea.", timeout=30000)
            expect(page.get_by_role("link", name="Download original dossier")).to_be_visible()
            box.fill("Back in port.")
            with page.expect_response(lambda r: r.url.endswith("/api/chronicle.save_campaign_dossier")) as result:
                page.get_by_role("button", name="Save dossier").click()
            assert result.value.ok
        finally:
            page.close()
    (tmp_path / "desk-offline").rename(origin)
    with closing(Device.reopen(tmp_path, DESKTOP)) as desk, closing(Device.reopen(tmp_path, PHONE)) as phone:
        assert exchange(phone, desk).status == "synced"
    with AppDevice(origin) as desk:
        api = AppApi(desk.api)
        args = {"campaign": CAMPAIGN_ID, "audience": "director"}
        actor = next(r["actor"] for r in api.call("chronicle.campaign_dossiers", args)["characters"] if r["name"] == "Mara")
        assert api.call("chronicle.campaign_dossier", {**args, "actor": actor})["text"] == "Back in port."
