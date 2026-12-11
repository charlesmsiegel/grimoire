"""Real Chromium transfer, offline gallery, shelf and receiver-side authorship."""
import json
import re
from urllib.parse import quote, urlencode

from import_fixtures import ARCHIVE, CAMPAIGN_ID, MARA_DEFAULT_REF, build_two_npc_library
from grimoire.core.identity import SourceRef
from grimoire.import_v1._authored_records import record_id
from review_fixtures import secured
from scene_fixtures import V1_CHAT
from test_v1_catalog_browser import browser, page_at, serve
from textapi_fixtures import DESKTOP, Device, pair_devices, phone_library, serving
from v1_fixture import BLUE, BLUE_ID, CAMPAIGN, SID, EXPRESSIONS, MARA, NEUTRAL, REV, expression_manifest, placement, sidecar, write


def test_whole_library_art_opens_and_edits_on_a_paired_offline_receiver(tmp_path, browser):
    v1 = build_two_npc_library(tmp_path / "v1")
    scope = f"campaign:{CAMPAIGN_ID}"
    actor = f"{scope}/character/mara"
    write(v1, f"{CAMPAIGN}/characters/mara/assets/default/image-refs/avatar.json", placement(BLUE_ID))
    path = f"assets/image-store/objects/{BLUE_ID[4:6]}/{BLUE_ID}.json"
    write(v1, path, json.dumps({**json.loads(sidecar(BLUE_ID, BLUE)), "description": "Tide pool"}))
    card_path = f"{MARA}/default.json"
    card = json.loads((v1 / card_path).read_text())
    avatar = "/api/worlds/saltmarch/characters/mara/versions/default/images/avatar"
    card["data"]["description"] = f"At sea ![First sight]({avatar}) then ![Second sight]({avatar})."
    write(v1, card_path, json.dumps(card))
    expressions = f"{MARA}/assets/default/expressions"
    sprite = "casual/image-refs/neutral.json"
    write(v1, f"{expressions}/revisions/{REV}/{sprite}", NEUTRAL)
    write(v1, f"{expressions}/manifest.json", expression_manifest(
        {**EXPRESSIONS, "outfits": {"casual": {"label": "Casual", "presentation": {
            "scale": 1.25, "offset_x": 0.2, "offset_y": 0.1, "anchor": "bottom-center"}}}}, {sprite: NEUTRAL}))
    scene = f"{CAMPAIGN}/scenes/{SID}.md"
    body = (v1 / scene).read_text(encoding="utf8")
    body = body.replace("\n---\n", "\nlocation_history: quay,tidewatch-keep\n---\n", 1)
    write(v1, scene, body + f" A ![Ship seal]({avatar}) and ![Ship seal]({avatar}).")
    write(v1, "worlds/saltmarch/locations/tidewatch-keep/assets/default/image-refs/gallery_1.json", placement(BLUE_ID))
    folder = secured(tmp_path / "desk")
    with serve(folder) as url:
        page = page_at(browser, url)
        page.get_by_label("Grimoire 0.2.1 library folder", exact=True).fill(str(v1))
        page.get_by_role("button", name="Scan library", exact=True).click()
        page.get_by_role("checkbox", name="Whole library", exact=True).check()
        page.get_by_role("button", name="Preview import").click()
        page.get_by_role("button", name="Approve and write").wait_for()
        v1.rename(tmp_path / "source-offline")
        page.get_by_role("button", name="Approve and write").click()
        page.get_by_role("dialog").get_by_role("button", name=re.compile("^Write ")).click()
        page.get_by_role("heading", name=f"Import report: {ARCHIVE}, run 1").wait_for()
        page.close()
    phone = phone_library(tmp_path / "phone")
    pair_devices(folder, phone)
    with Device(folder) as sender, serving(sender) as server:
        with Device(phone, peers={DESKTOP: server.address}) as receiver:
            assert receiver("sync", peer=DESKTOP)["status"] == "synced"
    with serve(phone) as url:
        page = browser.new_page()
        page.goto(url)
        page.get_by_role("heading", name="Your characters").wait_for()
        page.evaluate("hash => location.hash = hash", "#/chat/" + quote(str(V1_CHAT), safe=""))
        history = page.get_by_role("link", name="V1 scene history")
        history.wait_for()
        history.click()
        seals = page.get_by_role("img", name="Ship seal", exact=True)
        seals.nth(1).wait_for()
        assert seals.count() == 2 and seals.first.evaluate("img => img.complete && img.naturalWidth > 0")
        stage = page.locator("details").filter(has=page.locator("summary", has_text="Stage")).first
        stage.locator("summary").click()
        stage.get_by_text("Approximate backdrop — tidewatch-keep", exact=True).wait_for()
        backdrop = stage.get_by_role("img", name="tidewatch-keep", exact=True)
        backdrop.wait_for()
        assert backdrop.evaluate("img => img.complete && img.naturalWidth > 0")
        stage.get_by_role("img", name="characters:mara", exact=True).wait_for()
        assert stage.get_by_role("img", name="characters:mara", exact=True).evaluate("img => img.naturalWidth > 0")
        portrait = stage.get_by_role("img", name="characters:mara", exact=True)
        assert portrait.evaluate("img => new DOMMatrix(getComputedStyle(img).transform).a") == 1.25
        hide = stage.locator("fieldset").filter(has_text="characters:mara").get_by_label("Hide actor")
        hide.check()
        with page.expect_response(lambda response: response.url.endswith("/api/history.edit_stage")) as saved_stage:
            stage.get_by_role("button", name="Save presentation").click()
        assert saved_stage.value.ok, saved_stage.value.json()
        page.wait_for_function("() => ![...document.querySelectorAll('details')].find(d => d.querySelector('summary')?.textContent === 'Stage')?.open")
        stage.locator("summary").click()
        assert stage.locator("fieldset").filter(has_text="characters:mara").get_by_label("Hide actor").is_checked()
        with page.expect_response(lambda response: response.url.endswith("/api/history.edit_stage")) as reset:
            stage.get_by_role("button", name="Reset presentation").click()
        assert reset.value.ok
        page.evaluate("ref => location.hash = '#/source/' + encodeURIComponent(ref)", str(MARA_DEFAULT_REF.unpinned()))
        for name in ("First sight", "Second sight"):
            img = page.get_by_role("img", name=name, exact=True)
            img.wait_for()
            assert img.evaluate("img => img.complete && img.naturalWidth > 0")
        greeting = SourceRef(MARA_DEFAULT_REF.source, "scenario", record_id("worlds/saltmarch/greetings/harbour-dawn.md"))
        page.evaluate("ref => location.hash = '#/source/' + encodeURIComponent(ref)", str(greeting))
        greeting_img = page.get_by_role("img", name="Mara", exact=True)
        greeting_img.wait_for()
        assert greeting_img.evaluate("img => img.naturalWidth > 0")
        page.evaluate("hash => location.hash = hash", "#/art?" + urlencode({"scope": scope, "subject": actor}))
        appearance = page.get_by_role("region", name="Outfits and expressions")
        appearance.wait_for()
        appearance.get_by_role("button").first.click()
        appearance.get_by_role("link", name=re.compile("Edit outfits in ")).first.wait_for()
        shelf = page.get_by_role("region", name="World originals")
        shelf.wait_for()
        shelf.locator("img").first.wait_for()
        assert shelf.locator("img").first.evaluate("img => img.complete && img.naturalWidth > 0")
        page.evaluate("hash => location.hash = hash", "#/art?" + urlencode({"scope": scope}))
        page.get_by_text("Tide pool", exact=True).wait_for()
        page.get_by_role("link", name="Edit picture metadata").first.click()
        page.get_by_text("Raw", exact=True).first.click()
        field = page.get_by_label("Payload (JSON)", exact=True)
        payload = json.loads(field.input_value())
        payload["description"] = "Receiver caption"
        field.fill(json.dumps(payload))
        with page.expect_response(lambda response: response.request.method == "POST"
                                  and response.url.endswith("/api/sources.save_raw")) as saved:
            page.get_by_role("button", name="Save raw as version").click()
        result = saved.value.json()
        assert "error" not in result and result.get("ok", True), result
        page.wait_for_function("() => !document.querySelector('textarea')")
        page.close()
    with serve(phone) as url:
        page = browser.new_page()
        page.goto(url)
        page.get_by_role("heading", name="Your characters").wait_for()
        page.evaluate("hash => location.hash = hash", "#/art?" + urlencode({"scope": scope}))
        page.get_by_text("Receiver caption", exact=True).wait_for()
        page.get_by_role("link", name="Original files").click()
        page.get_by_role("button", name="Download").first.wait_for()
        page.evaluate("location.hash = '#/providers'")
        policy = page.get_by_role("region", name="Library post pictures")
        policy.get_by_label("Send witnessed post pictures").check()
        policy.get_by_label("Most pictures per request").fill("2")
        with page.expect_response(lambda r: r.url.endswith("/api/media.save_picture_settings")) as applied:
            policy.get_by_role("button", name="Save picture settings").click()
        assert applied.value.ok
        page.reload()
        assert policy.get_by_label("Send witnessed post pictures").is_checked()
        assert policy.get_by_label("Most pictures per request").input_value() == "2"
        page.close()
