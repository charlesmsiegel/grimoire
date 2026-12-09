"""A successful write is only one part of a usable transfer."""
import hashlib

from grimoire.app.appapi import AppApi
from grimoire.core.identity import TranscriptRef
from grimoire.import_v1.catalog import Catalog
from grimoire.store.layout import address_parts
from image_fixtures import handle
from import_fixtures import ARCHIVE, Env
from scene_fixtures import secure
from store_helpers import OWNER
from test_recovered_scene_import import CHAT, SCENE
from test_v1_catalog_browser import browser, page_at, serve
from textapi_fixtures import DESKTOP, Device, pair_devices, phone_library, serving
from v1_fixture import CAMPAIGN, write


def test_review_and_reopened_receipt_explain_each_scene_operation(tmp_path):
    env = Env(tmp_path)
    raw = (env.v1 / SCENE).read_bytes()
    journal = CAMPAIGN + "/journal.json"
    lore = "worlds/saltmarch/lore/the-salt-pact.md"
    write(env.v1, journal, '{"entries":[]}')
    try:
        catalog = Catalog(env.store, home=env.home, environ={})
        scan = catalog.refresh(env.v1, ARCHIVE)
        plan = catalog.plan(ARCHIVE, scan["generation"], {"whole_library": True}, handle=handle(), owner=OWNER)
        review = plan.review()["file_coverage"]
        assert review[SCENE]["sha256"] == hashlib.sha256(raw).hexdigest()
        uses = review[SCENE]["uses"]
        assert {row["operation"] for row in uses} >= {"read_transcript", "read_original"}
        assert all(row["status"] == "planned" for row in uses if row["operation"] in ("read_transcript", "read_original"))
        assert any(row["status"] == "pending" for row in review[journal]["uses"])
        env.v1.rename(tmp_path / "unplugged")
        plan.apply()
        folder = env.store.root
    finally:
        env.store.close()
    secure(folder)
    phone = phone_library(tmp_path / "phone")
    pair_devices(folder, phone)
    with Device(folder) as sender, serving(sender) as service:
        with Device(phone, peers={DESKTOP: service.address}) as receiver:
            assert receiver("sync", peer=DESKTOP)["status"] == "synced"
    with Device(phone) as device:
        api = AppApi(device.api)
        page = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": SCENE})
        assert page["total"] == 1
        evidence = page["rows"][0]
        assert evidence["path"] == SCENE
        outcomes = {use["operation"]: use["status"] for use in evidence["uses"]}
        assert outcomes["read_transcript"] == outcomes["read_original"] == "verified"
        history = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": journal})
        assert history["rows"][0]["uses"][0]["status"] == "pending"
        evidence = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": lore})
        opened, runtime = evidence["rows"][0]["uses"]
        assert opened["status"] == "verified" and opened["operation"] == "open_authored_revision"
        assert runtime["status"] == "pending" and "earlier-post key matching" in runtime["gates"]
        record = api.call("sources.read", {"ref": opened["ref"]})
        assert "An old agreement." in record["payload"]["entries"][0]["content"]
    phone.joinpath(*address_parts(TranscriptRef(CHAT.campaign_id, CHAT.chat_id, 1))).unlink()
    with Device(phone) as device:
        page = AppApi(device.api).call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": SCENE})
        outcomes = {use["operation"]: use["status"] for use in page["rows"][0]["uses"]}
        assert outcomes == {"read_transcript": "unavailable", "read_original": "verified"}


def test_file_operations_are_visible_before_and_after_apply(tmp_path, browser):
    env = Env(tmp_path)
    folder = env.store.root
    env.store.close()
    secure(folder)
    with serve(folder) as url:
        page = page_at(browser, url)
        page.get_by_label("Grimoire 0.2.1 library folder", exact=True).fill(str(env.v1))
        page.get_by_role("button", name="Scan library", exact=True).click()
        page.get_by_role("checkbox", name="Whole library", exact=True).check()
        page.get_by_role("button", name="Preview import").click()
        page.get_by_text("File coverage", exact=True).click()
        page.get_by_role("button", name="Load file coverage").click()
        page.get_by_text("read transcript (planned)").first.wait_for()
        page.get_by_role("button", name="Approve and write").click()
        page.get_by_role("dialog").get_by_role("button", name="Write ", exact=False).click()
        page.get_by_role("heading", name=f"Import report: {ARCHIVE}, run 1").wait_for()
        page.close()
        page = page_at(browser, url)
        page.get_by_role("button", name="Show the last import report").click()
        page.get_by_text("File coverage", exact=True).click()
        page.get_by_role("button", name="Load file coverage").click()
        page.get_by_text("read transcript (verified)").first.wait_for()
