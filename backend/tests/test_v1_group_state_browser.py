"""The imported Group state editor works on a cold paired library."""
from contextlib import closing

from grimoire.app.appapi import AppApi
from grimoire.import_v1.catalog import Catalog
from import_fixtures import ARCHIVE, CAMPAIGN_ID, build_two_npc_library
from peersync_helpers import DESKTOP, PHONE, Device, paired
from store_helpers import OWNER
from test_peersync_v1_authored import exchange
from test_v1_catalog_browser import browser, serve  # noqa: F401
from test_v1_group_state_release import ARGS, RAW, add_groups
from textapi_fixtures import Device as AppDevice


def test_group_state_is_editable_on_a_cold_peer(tmp_path, browser):  # noqa: F811
    import base64

    from playwright.sync_api import expect

    desk, phone, _ = paired(tmp_path)
    with closing(desk), closing(phone):
        source = build_two_npc_library(tmp_path / "v1")
        add_groups(source)
        home = tmp_path / "catalog"
        home.mkdir()
        catalog = Catalog(desk.store, home=home, environ={})
        generation = catalog.refresh(source, ARCHIVE)["generation"]
        plan = catalog.plan(ARCHIVE, generation, {"whole_library": True}, handle=desk.handle, owner=OWNER)
        source.rename(tmp_path / "unplugged")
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
            page.get_by_text("Group state", exact=True).click()
            page.get_by_label("Group", exact=True).select_option(label="Tide Wardens")
            goals = page.get_by_role("textbox", name="Goals", exact=True)
            expect(goals).to_have_value("Keep the sea gate closed.")
            expect(page.get_by_role("textbox", name="Secrets", exact=True)).to_have_value("Synthetic secret canary.")
            expect(page.get_by_role("link", name="Download original group state")).to_be_visible()
            goals.fill("Find another ship.")
            with page.expect_response(lambda r: r.url.endswith("/api/chronicle.save_group_state")) as result:
                page.get_by_role("button", name="Save group state").click()
            assert result.value.ok
        finally:
            page.close()

    (tmp_path / "desk-offline").rename(origin)
    with closing(Device.reopen(tmp_path, DESKTOP)) as desk, closing(Device.reopen(tmp_path, PHONE)) as phone:
        assert exchange(phone, desk).status == "synced"
    with AppDevice(origin) as desk:
        app = AppApi(desk.api)
        group = next(r for r in app.call("chronicle.group_states", ARGS)["groups"] if r["id"] == "tide-wardens")
        state = app.call("chronicle.group_state", {**ARGS, "group": group["ref"]})
        assert state["goals"] == "Find another ship."
        assert base64.b64decode(state["original"]) == RAW
