"""A successful write is only one part of a usable transfer."""
import hashlib
import json

import pytest

from grimoire.app.appapi import AppApi
from grimoire.core.identity import SourceRef, TranscriptRef
from grimoire.history_original import OriginalUnavailable
from grimoire.import_v1.catalog import Catalog
from grimoire.store.layout import address_parts
from grimoire.textapi.errors import ApiRefused
from image_fixtures import handle
from import_fixtures import ARCHIVE, CAMPAIGN_ID, Env
from scene_fixtures import secure
from store_helpers import OWNER
from test_recovered_scene_import import CHAT, SCENE
from test_v1_catalog_browser import browser, page_at, serve
from textapi_fixtures import DESKTOP, Device, pair_devices, phone_library, serving
from v1_fixture import CAMPAIGN, write


def test_original_only_scene_has_no_native_transcript_evidence(tmp_path, monkeypatch):
    from grimoire.import_v1 import _history_publish

    monkeypatch.setattr(_history_publish, "MAX_FILE_BYTES", 8_192)
    env = Env(tmp_path)
    try:
        original = (env.v1 / SCENE).read_bytes().replace(b"I knock on the door.", b"Remark. " * 1200)
        write(env.v1, SCENE, original)
        catalog = Catalog(env.store, home=env.home, environ={})
        scan = catalog.refresh(env.v1, ARCHIVE)
        plan = catalog.plan(ARCHIVE, scan["generation"], {"whole_library": True}, handle=handle(), owner=OWNER)
        report = plan.review()
        assert report["mapping"]["scenes"][0]["history_status"] == "transcript_unrepresentable"
        uses = {use["operation"]: use for use in report["file_coverage"][SCENE]["uses"]}
        assert uses["read_transcript"]["reason"] == "transcript_unrepresentable"
        assert uses["read_original"]["status"] == "planned"
        plan.apply()
        root = env.store.root
    finally:
        env.store.close()
    secure(root)
    with Device(root) as device:
        page = AppApi(device.api).call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": SCENE})
        uses = {use["operation"]: use["status"] for use in page["rows"][0]["uses"]}
        assert uses == {"read_transcript": "pending", "read_original": "verified"}


def test_review_and_reopened_receipt_explain_each_scene_operation(tmp_path):
    env = Env(tmp_path)
    raw = (env.v1 / SCENE).read_bytes()
    journal = CAMPAIGN + "/journal.json"
    lore = "worlds/saltmarch/lore/the-salt-pact.md"
    write(env.v1, journal, '{"entries":[]}')
    weather = CAMPAIGN + "/weather.json"
    write(env.v1, weather, "{}")
    write(env.v1, CAMPAIGN + "/rolls.json", "{}")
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
        assert api.call("imports.v1_receipts", {"archive_id": ARCHIVE})["report"]["transfer"]["partial"]
        gap = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": CAMPAIGN + "/rolls.json"})
        assert {use["operation"]: use["status"] for use in gap["rows"][0]["uses"]} == {
            "read_story_original": "verified", "browse_story_ledger": "pending", "resume_campaign_rolls": "pending"}
        spans = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": weather})
        assert {use["operation"]: use["status"] for use in spans["rows"][0]["uses"]} == {
            "read_story_original": "verified", "browse_story_ledger": "verified", "resume_weather": "pending"}
        page = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": SCENE})
        with pytest.raises(ApiRefused) as stale:
            api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "run": page["run"] + 1, "offset": 20})
        assert (stale.value.reason, stale.value.status) == ("changed", 409)
        with pytest.raises(ApiRefused) as missing:
            api.call("imports.v1_file_coverage", {"archive_id": "missing-archive"})
        assert missing.value.reason == "no_source"
        assert page["total"] == 1
        evidence = page["rows"][0]
        assert evidence["path"] == SCENE
        outcomes = {use["operation"]: use["status"] for use in evidence["uses"]}
        assert outcomes["read_transcript"] == outcomes["read_original"] == "verified"
        history = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": journal})
        assert {use["operation"]: use["status"] for use in history["rows"][0]["uses"]} == {
            "read_journal": "verified",
            "read_journal_original": "verified",
            "link_journal_targets": "pending",
            "undo_journal_change": "pending",
        }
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


def test_file_report_requires_the_current_transcript_projection(tmp_path):
    env = Env(tmp_path)
    rules = f"{CAMPAIGN}/regex.json"
    write(env.v1, rules, json.dumps({"rules": [{
        "id": "door", "pattern": "The door opens", "replacement": "A bell sounds",
    }]}))
    catalog = Catalog(env.store, home=env.home, environ={})
    scan = catalog.refresh(env.v1, ARCHIVE)
    result = catalog.plan(ARCHIVE, scan["generation"], {"campaigns": [CAMPAIGN_ID]},
                          handle=handle(), owner=OWNER).apply()
    pins = result.review["mapping"]["instruction_sources"]
    descriptor = SourceRef.parse(next(row["ref"] for row in pins if row["path"] == rules))
    folder = env.store.root
    env.store.close()
    env.v1.rename(tmp_path / "offline")
    secure(folder)

    def outcomes(device):
        report = AppApi(device.api).call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": SCENE})
        return {use["operation"]: use["status"] for use in report["rows"][0]["uses"]}

    with Device(folder) as device:
        page = device("history.page", chat=str(CHAT), page=1)
        assert any("A bell sounds." in post["text"] for post in page["posts"])
        assert outcomes(device) == {"read_transcript": "verified", "read_original": "verified"}
    folder.joinpath(*address_parts(descriptor)).unlink()
    with Device(folder) as device:
        with pytest.raises(OriginalUnavailable, match="original file is missing"):
            device("history.page", chat=str(CHAT), page=1)
        assert outcomes(device) == {"read_transcript": "unavailable", "read_original": "verified"}


def test_file_operations_are_visible_before_and_after_apply(tmp_path, browser):
    env = Env(tmp_path)
    write(env.v1, CAMPAIGN + "/plot.json", "{}")
    folder = env.store.root
    env.store.close()
    secure(folder)
    with serve(folder) as url:
        page = page_at(browser, url)
        page.get_by_label("Grimoire 0.2.1 library folder", exact=True).fill(str(env.v1))
        page.get_by_role("button", name="Scan library", exact=True).click()
        page.get_by_role("checkbox", name="Whole library", exact=True).check()
        page.get_by_role("button", name="Preview import").click()
        page.get_by_text("Partial transfer", exact=True).wait_for()
        page.get_by_text("File coverage", exact=True).click()
        page.get_by_role("button", name="Load file coverage").click()
        page.get_by_text("read transcript (planned)").first.wait_for()
        page.get_by_text("browse story ledger (planned)", exact=True).first.wait_for()
        page.get_by_role("button", name="Approve and write").click()
        page.get_by_role("dialog").get_by_role("button", name="Write ", exact=False).click()
        page.get_by_role("heading", name=f"Import report: {ARCHIVE}, run 1").wait_for()
        page.close()
        page = page_at(browser, url)
        page.get_by_role("button", name="Show the last import report").click()
        page.get_by_text("Partial transfer", exact=True).wait_for()
        page.get_by_text("File coverage", exact=True).click()
        page.get_by_role("button", name="Load file coverage").click()
        page.get_by_text("read transcript (verified)").first.wait_for()
        page.get_by_text("browse story ledger (verified)", exact=True).first.wait_for()
        page.get_by_role("button", name="Open saved inventory").click()
        page.get_by_role("checkbox", name="Whole library", exact=True).check()
        page.get_by_role("button", name="Preview import").click()
        page.get_by_text("No changes to write", exact=True).wait_for()
        page.get_by_text("Partial transfer", exact=True).wait_for()
        page.get_by_text("File coverage", exact=True).click()
        page.get_by_role("button", name="Load file coverage").click()
        page.get_by_text("advance plot threads (pending", exact=False).first.wait_for()


def test_reselecting_an_owner_retires_missing_source_rows(tmp_path):
    env = Env(tmp_path)
    journal = CAMPAIGN + "/journal.json"
    write(env.v1, journal, '{"entries":[]}')
    try:
        catalog = Catalog(env.store, home=env.home, environ={})

        def plan(selection):
            inventory = catalog.refresh(env.v1, ARCHIVE)
            return catalog.plan(ARCHIVE, inventory["generation"], selection, handle=handle(), owner=OWNER)

        plan({"whole_library": True}).apply()
        (env.v1 / journal).unlink()
        assert journal in plan({"worlds": ["saltmarch"]}).review()["file_coverage"]
        full = plan({"whole_library": True})
        assert journal not in full.review()["file_coverage"]
        full.apply()
        assert full.receipt is not None
    finally:
        env.store.close()
