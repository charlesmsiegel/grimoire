"""Approved device import and offline provider switching through the served production shell."""
import json
import threading
from contextlib import contextmanager

from grimoire.app import AppServer
from grimoire.app.adapters import providers
from grimoire.testing.providers import ScriptedTransport
from review_fixtures import secured
from test_v1_catalog_browser import browser, page_at  # noqa: F401 (shared isolated Chromium fixture)
from textapi_fixtures import Device
from v1_fixture import frontmatter, write


class MemoryVault(dict):
    def put(self, slot, value):
        self[slot] = value


@contextmanager
def serve(folder, settings, vault, transport):
    with Device(folder, runtime=False) as device:
        providers.configure(device.api, settings, vault=vault, transport=transport, environ={})
        server = AppServer(device.api)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            host, port = server.address
            yield f"http://{host}:{port}/#token={server.token}"
        finally:
            server.close()
            thread.join(10)


def test_import_providers_then_switch_after_restart_with_archive_offline(tmp_path, browser):
    from playwright.sync_api import expect

    source = tmp_path / "v1"
    folder = secured(tmp_path / "library")
    settings = tmp_path / "device" / "model.json"
    settings.parent.mkdir()
    settings.write_text(json.dumps({"provider_id": "local", "base_url": "http://127.0.0.1:8100/v1",
                                    "model": "previous"}), encoding="utf-8")
    before = settings.read_bytes()
    vault, transport = MemoryVault(), ScriptedTransport([])
    amber, blue = "synthetic-only-amber-key", "synthetic-only-blue-key"
    write(source, "config.md", frontmatter([("inference_format", "2"), ("role_primary_provider", "amber"),
          ("role_primary_model", "amber-story"), ("role_fast_provider", "blue"), ("role_fast_model", "blue-quick")]))
    write(source, "worlds/harbor/world.md", frontmatter([("name", "Harbor")]))
    for name, kind, address, key in (
        ("Amber", "anthropic", "https://amber.invalid/gateway", amber),
        ("Blue", "openai_compatible", "https://blue.invalid/v1", blue),
        ("Subscription", "claude", "", ""),
    ):
        write(source, f"llm_connections/{name.lower()}.md", frontmatter([
            ("name", name), ("kind", kind), ("base_url", address or "''"), ("api_key", key or "''")]))

    with serve(folder, settings, vault, transport) as url:
        page = page_at(browser, url)
        page.get_by_label("Grimoire 0.2.1 library folder", exact=True).fill(str(source))
        with page.expect_response("**/api/imports.v1_catalog_refresh") as scan:
            page.get_by_role("button", name="Scan library", exact=True).click()
        assert scan.value.ok, scan.value.json().get("error")
        page.get_by_role("heading", name="Saved V1 inventory").wait_for()
        page.close()

    with serve(folder, settings, vault, transport) as url:
        page = page_at(browser, url)
        page.get_by_role("button", name="Open saved inventory").click()
        panel = page.get_by_role("region", name="Provider connections")
        include = panel.get_by_role("checkbox", name="Include saved keys on this device")
        expect(include).to_be_checked()
        review = panel.get_by_role("button", name="Review provider connections")
        approve = panel.get_by_role("button", name="Import reviewed connections")
        review.click()
        expect(panel).to_contain_text("https://amber.invalid/gateway/v1")
        expect(panel).to_contain_text("https://blue.invalid/v1")
        expect(panel).to_contain_text("Subscription")
        expect(approve).to_be_enabled()
        include.uncheck()
        expect(approve).to_have_count(0)
        review.click()
        expect(panel).to_contain_text("Connections only")
        approve.click()
        expect(panel).to_contain_text("Keys saved: 0")
        assert not vault and settings.read_bytes() == before
        include.check()
        review.click()
        expect(panel).to_contain_text("Device credential store")
        expect(panel).not_to_contain_text(amber)
        expect(panel).not_to_contain_text(blue)
        approve.click()
        expect(panel).to_contain_text("Keys saved: 2")
        assert set(vault.values()) == {amber, blue}
        assert settings.read_bytes() == before
        panel.get_by_role("link", name="Choose a provider and model").click()
        saved = page.get_by_role("region", name="Saved provider connections")
        picker = saved.get_by_label("Saved connection", exact=True)
        picker.select_option(label="Amber")
        expect(saved.get_by_label("Connection model")).to_have_value("amber-story")
        saved.get_by_role("button", name="Use this provider and model").click()
        status = page.get_by_role("region", name="Model status")
        expect(status).to_contain_text("Generating with amber-story")
        expect(status).to_contain_text("Amber")
        expect(status).to_contain_text("Device credential store")
        page.close()

    source.rename(tmp_path / "offline")
    with serve(folder, settings, vault, transport) as url:
        page = browser.new_page()
        page.goto(url)
        page.get_by_role("heading", name="Your characters").wait_for()
        page.evaluate("location.hash = '#/providers'")
        status = page.get_by_role("region", name="Model status")
        expect(status).to_contain_text("Generating with amber-story")
        saved = page.get_by_role("region", name="Saved provider connections")
        saved.get_by_label("Saved connection", exact=True).select_option(label="Blue")
        expect(saved.get_by_label("Connection model")).to_have_value("blue-quick")
        saved.get_by_label("Connection model").fill("blue-custom")
        saved.get_by_role("button", name="Use this provider and model").click()
        expect(status).to_contain_text("Generating with blue-custom")
        expect(status).to_contain_text("Blue")
        assert json.loads(settings.read_text(encoding="utf-8"))["base_url"] == "https://blue.invalid/v1"
        page.close()
    assert not transport.sends and not transport.connects
