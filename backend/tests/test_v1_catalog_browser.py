"""Actual Import page, new browser contexts and two independently opened stores."""
import os
import re
import shutil
import threading
from contextlib import contextmanager

import pytest

from grimoire.app import AppServer
from grimoire.core.identity import SourceRef
from grimoire.import_v1 import read_receipts
from grimoire.store import LibraryStore
from import_fixtures import ARCHIVE, CAMPAIGN_ID, build_two_npc_library
from review_fixtures import secured
from textapi_fixtures import Device
from v1_fixture import frontmatter, write


@contextmanager
def serve(folder, *, steps=(), configure=None):
    with Device(folder, steps) as device:
        if configure is not None:
            configure(device)
        server = AppServer(device.api)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            host, port = server.address
            yield f"http://{host}:{port}/#token={server.token}"
        finally:
            server.close()
            thread.join(10)


@pytest.fixture
def browser(tmp_path, monkeypatch):
    playwright = pytest.importorskip("playwright.sync_api")
    chromium = os.environ.get("CHROMIUM") or shutil.which("chromium")
    if not chromium:
        pytest.skip("Set CHROMIUM to a local Chromium executable")
    profile = tmp_path / "profile"
    profile.mkdir()
    for key in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(key, str(profile))
    for key in ("LOCALAPPDATA", "APPDATA", "XDG_CONFIG_HOME", "XDG_CACHE_HOME"):
        folder = profile / key.lower()
        folder.mkdir()
        monkeypatch.setenv(key, str(folder))
    with playwright.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chromium, headless=True, args=["--no-sandbox"])
        try:
            yield browser
        finally:
            browser.close()


def page_at(browser, url):
    page = browser.new_page()
    page.goto(url)
    page.get_by_role("heading", name="Your characters").wait_for()
    page.evaluate("location.hash = '#/import?tab=v1'")
    page.get_by_label("Archive name", exact=True).fill(ARCHIVE)
    return page


def test_whole_library_imports_standalone_versions_without_a_world(tmp_path, browser):
    v1 = tmp_path / "v1"
    write(v1, "pcs/pilot/pc.md", frontmatter([("name", "Pilot"), ("default_version", "winter")]))
    versions = {"summer": "In the air.", "winter": "On the ground."}
    for version, text in versions.items():
        write(v1, f"pcs/pilot/{version}.md", text)
    folder = secured(tmp_path / "library")
    with serve(folder) as url:
        page = page_at(browser, url)
        page.get_by_label("Grimoire 0.2.1 library folder", exact=True).fill(str(v1))
        page.get_by_role("button", name="Scan library", exact=True).click()
        page.get_by_role("checkbox", name="Whole library", exact=True).check()
        page.get_by_role("button", name="Preview import").click()
        page.get_by_role("button", name="Approve and write").click()
        page.get_by_role("dialog").get_by_role("button", name=re.compile("^Write ")).click()
        page.get_by_role("heading", name="Import report: fixture, run 1").wait_for()
    with LibraryStore.open(folder) as store:
        records = read_receipts(store, ARCHIVE).mapping["definitions"]
        payloads = [store.read(SourceRef.parse(row["ref"])).envelope.payload["v1"] for row in records]
        assert {v["version"]: v["text"] for v in payloads} == versions


def test_catalog_import_page_reopens_after_stop(tmp_path, browser):
    v1 = build_two_npc_library(tmp_path / "v1")
    folder = secured(tmp_path / "library")
    with serve(folder) as url:
        page = page_at(browser, url)
        page.get_by_label("Grimoire 0.2.1 library folder", exact=True).fill(str(v1))
        page.get_by_role("button", name="Scan library", exact=True).click()
        page.get_by_role("heading", name="Saved V1 inventory").wait_for()
        assert page.get_by_role("button", name="Preview import").is_disabled()
        page.close()
    offline = tmp_path / "offline"
    v1.rename(offline)
    with serve(folder) as url:
        page = page_at(browser, url)
        page.get_by_role("button", name="Open saved inventory").click()
        page.get_by_role("heading", name="Saved V1 inventory").wait_for()
        whole = page.get_by_role("checkbox", name="Whole library", exact=True)
        whole.check()
        assert page.get_by_role("button", name="Preview import").is_enabled()
        whole.uncheck()
        page.get_by_role("checkbox", name=re.compile(CAMPAIGN_ID)).check()
        page.get_by_role("button", name="Preview import").click()
        page.get_by_text("The source or private inventory is offline", exact=False).first.wait_for()
        offline.rename(v1)
        page.get_by_role("button", name="Preview import").click()
        page.get_by_text("Parent dependencies for", exact=False).first.wait_for()
        page.get_by_role("button", name="Approve and write").click()
        page.get_by_role("dialog").get_by_role("button", name=re.compile("^Write ")).click()
        page.get_by_role("heading", name="Import report: fixture, run 1").wait_for()
        page.close()
    with serve(folder) as url:
        page = page_at(browser, url)
        page.get_by_role("button", name="Open saved inventory").click()
        page.get_by_text("dependencies only", exact=False).first.wait_for()
        page.get_by_role("button", name="Show the last import report").click()
        page.get_by_role("heading", name="Import report: fixture, run 1").wait_for()
        page.close()


@pytest.mark.parametrize(("whole", "use_overrides"), [(True, False), (True, True), (False, True)],
                         ids=["whole-unmapped", "whole-mapped", "campaign-with-parent"])
def test_catalog_review_reopens_with_its_destination_choices(tmp_path, browser, whole, use_overrides):
    v1 = tmp_path / "v1"
    write(v1, "config.md", frontmatter([("inference_format", "2")]))
    write(v1, "worlds/Old_Coast/world.md", frontmatter([("name", "Old Coast")]))
    write(v1, "campaigns/Old_Voyage/campaign.md",
          frontmatter([("name", "Old Voyage"), ("world", "Old_Coast"), ("world_copy", "overlay")]))
    if not whole:
        write(v1, "worlds/spare/world.md", frontmatter([("name", "Spare")]))
        write(v1, "campaigns/spare-trip/campaign.md", frontmatter([("world", "spare"), ("world_copy", "overlay")]))
    folder = secured(tmp_path / "library")
    targets = {"Old_Coast": "world:old-coast", "Old_Voyage": "old-voyage"}
    with serve(folder) as url:
        page = page_at(browser, url)
        page.get_by_label("Grimoire 0.2.1 library folder", exact=True).fill(str(v1))
        page.get_by_role("button", name="Scan library", exact=True).click()
        if whole:
            page.get_by_role("checkbox", name="Whole library", exact=True).check()
        else:
            # Switch campaigns after entering a destination for the first campaign's parent.
            spare = page.get_by_role("checkbox", name=re.compile(r"\(spare-trip\)"))
            spare.check()
            spare_world = page.get_by_role("checkbox", name=re.compile(r"\(spare\)")).locator("xpath=../..")
            spare_world.locator("summary").click()
            spare_world.get_by_label("Destination ID for spare", exact=True).fill("world:unused")
            spare.uncheck()
            page.get_by_role("checkbox", name=re.compile(r"\(Old_Voyage\)")).check()
        if use_overrides:
            for old_id, new_id in targets.items():
                row = page.get_by_role("checkbox", name=re.compile(re.escape(f"({old_id})"))).locator("xpath=../..")
                row.locator("summary").click()
                row.get_by_label(f"Destination ID for {old_id}", exact=True).fill(new_id)
        page.get_by_role("button", name="Preview import").click()
        page.get_by_role("button", name="Approve and write").click()
        page.get_by_role("dialog").get_by_role("button", name=re.compile("^Write ")).click()
        page.get_by_role("heading", name="Import report: fixture, run 1").wait_for()
        page.close()
    with serve(folder) as url:
        page = page_at(browser, url)
        page.get_by_role("button", name="Open saved inventory").click()
        page.get_by_role("heading", name="Saved V1 inventory").wait_for()
        for old_id in targets:
            row = page.get_by_role("checkbox", name=re.compile(re.escape(f"({old_id})"))).locator("xpath=../..")
            status = "reviewed complete" if use_overrides else "reviewed with omissions"
            if not whole and old_id == "Old_Coast":
                status = "dependencies only"
            assert status + ", run 1" in row.locator("small").inner_text()
        page.close()
    with LibraryStore.open(folder) as store:
        source = store.check_source("world:old-coast")
        if use_overrides:
            assert source.manifest.title == "Old Coast"
        else:
            assert source == "missing_source"
        assert store.campaign_presence("old-voyage") == ("present" if use_overrides else "absent")
        assert store.check_source("world:unused") == "missing_source"
