"""The imported visibility ledger opens through the real Campaign hub."""
from grimoire.import_v1.catalog import Catalog
from image_fixtures import handle
from import_fixtures import ARCHIVE, CAMPAIGN_ID, Env
from scene_fixtures import secure
from store_helpers import OWNER
from test_v1_catalog_browser import browser, serve  # noqa: F401
from test_v1_history_knowledge_release import KNOWLEDGE_FILE, document, statement
from v1_fixture import write


def test_director_can_inspect_and_download_visibility_without_v1(tmp_path, browser, monkeypatch):  # noqa: F811
    from playwright.sync_api import expect

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "browser-local"))
    raw = document(statement(), statement("groups:unknown"), statement(status="knows")).encode()
    env = Env(tmp_path)
    write(env.v1, KNOWLEDGE_FILE, raw)
    catalog = Catalog(env.store, home=env.home, environ={})
    generation = catalog.refresh(env.v1, ARCHIVE)["generation"]
    plan = catalog.plan(ARCHIVE, generation, {"whole_library": True}, handle=handle(), owner=OWNER)
    env.v1.rename(tmp_path / "offline")
    plan.apply()
    root = env.store.root
    env.store.close()
    secure(root)
    with serve(root) as url:
        page = browser.new_page()
        try:
            page.goto(url)
            page.get_by_role("heading", name="Your characters").wait_for()
            route = "#/campaign/" + CAMPAIGN_ID
            page.evaluate("route => location.hash = route", route + "?audience=director")
            title = page.get_by_text("Imported visibility statements", exact=True)
            title.click()
            expect(page.get_by_text("Withholding carried", exact=False)).to_be_visible()
            expect(page.get_by_text("Pending review", exact=False)).to_have_count(2)
            expect(page.get_by_text("Director ledger canary.", exact=True)).to_have_count(3)
            with page.expect_download() as download:
                page.get_by_role("link", name="Download original knowledge.json").click()
            assert download.value.path().read_bytes() == raw
            page.evaluate("route => location.hash = route", route + "?audience=table")
            expect(title).to_have_count(0)
            expect(page.get_by_text("Director ledger canary.", exact=True)).to_have_count(0)
        finally:
            page.close()
