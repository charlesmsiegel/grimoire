"""The actual Import and Chat pages recover a V1 scene with a missing locked actor."""
import re
from urllib.parse import quote

from import_fixtures import build_two_npc_library
from review_fixtures import secured
from scene_fixtures import V1_CHAT
from test_v1_catalog_browser import browser, page_at, serve  # noqa: F401 -- isolated Chromium fixture
from v1_fixture import CAMPAIGN, SID, frontmatter


def test_whole_library_preview_and_cold_owner_history(tmp_path, browser):
    source = build_two_npc_library(tmp_path / "oracle")
    (source / CAMPAIGN / "pcs/winifred/default.md").unlink()
    relative = f"{CAMPAIGN}/scenes/{SID}.md"
    original = frontmatter([("title", "Evening crossing"), ("identity", "0" * 31 + "1")],
                           "A private preamble.\n\n**You:** Count the lanterns.\n\n**\u2063Note:** Slow the crossing.")
    (source / relative).write_bytes(original.encode("utf-8"))
    library = secured(tmp_path / "destination")
    with serve(library) as url:
        page = page_at(browser, url)
        page.get_by_label("Grimoire 0.2.1 library folder", exact=True).fill(str(source))
        page.get_by_role("button", name="Scan library", exact=True).click()
        page.get_by_role("checkbox", name="Whole library", exact=True).check()
        page.get_by_role("button", name="Preview import").click()
        page.get_by_role("button", name="Approve and write").click()
        page.get_by_role("dialog").get_by_role("button", name=re.compile("^Write ")).click()
        page.get_by_role("heading", name="Import report: fixture, run 1").wait_for()
        page.close()
    source.rename(tmp_path / "disconnected")
    with serve(library) as url:
        page = page_at(browser, url)
        page.evaluate("(route) => { location.hash = route; }", "#/chat/" + quote(str(V1_CHAT), safe=""))
        page.get_by_role("heading", name="Evening crossing").wait_for()
        page.get_by_text("Count the lanterns.", exact=True).wait_for()
        assert not page.get_by_text("Slow the crossing.", exact=True).is_visible()
        page.get_by_label("Show stage directions").check()
        page.get_by_text("Slow the crossing.", exact=True).wait_for()
        page.get_by_role("button", name="Edit stage direction").click()
        page.get_by_label("Stage direction", exact=True).fill("Let the ferry stop.")
        page.get_by_role("button", name="Save direction").click()
        page.get_by_text("Let the ferry stop.", exact=True).wait_for()
        with page.expect_download() as downloading:
            page.get_by_role("button", name="Save original Markdown").click()
        downloaded = downloading.value
        assert downloaded.suggested_filename == SID + ".md"
        assert downloaded.path().read_bytes() == original.encode("utf-8")
        page.close()


def test_review_cast_and_return_to_play(tmp_path, browser):
    from grimoire.core.authority import DIRECTOR
    from scene_fixtures import MARA, WINIFRED
    from store_helpers import OWNER
    from test_recovered_future_cast import choices, control, imported
    from textapi_fixtures import Device

    library = imported(tmp_path)
    with Device(library) as owner:
        control(owner, WINIFRED, OWNER)
        control(owner, MARA, DIRECTOR)
        bindings = choices(owner)
    with serve(library) as url:
        page = page_at(browser, url)
        page.set_default_timeout(8000)
        page.evaluate("(route) => { location.hash = route; }", "#/chat/" + quote(str(V1_CHAT), safe=""))
        page.get_by_role("button", name="Choose future cast").click()
        for binding in bindings:
            slot = page.get_by_label(binding["slot"], exact=False)
            if binding["actor"]:
                option = slot.locator("option").filter(has_text=f" / {binding['role']} / {binding['actor']} / ")
                slot.select_option(value=option.get_attribute("value"))
            else:
                slot.select_option(value="absent")
        page.get_by_role("button", name="Preview future cast").click()
        page.get_by_role("button", name="Approve future cast").click()
        page.get_by_role("link", name="Return to play").click()
        page.get_by_role("link", name="V1 scene history").wait_for()
        page.get_by_role("link", name="V1 scene history").click()
        page.get_by_role("button", name="View future cast").wait_for()
        page.close()
    with Device(library) as reopened:
        assert reopened("history.cast_options", chat=str(V1_CHAT))["reviewed"] == bindings
        assert reopened("open", chat=str(V1_CHAT))["turns"] == []



def test_direct_one_recovered_turn_in_the_browser(tmp_path, browser):
    from scene_fixtures import say
    from test_recovered_future_cast import imported
    from test_turn_direction import approve
    from textapi_fixtures import Device

    folder = imported(tmp_path)
    with Device(folder) as organizer:
        approve(organizer)
    reply = "The blue shutters open."
    direction = "Follow the bird to the water."
    with serve(folder, steps=[say(reply)]) as url:
        page = page_at(browser, url)
        page.set_default_timeout(30_000)
        page.evaluate("(route) => { location.hash = route; }", "#/chat/" + quote(str(V1_CHAT), safe=""))
        page.get_by_role("link", name="V1 scene history").wait_for()
        page.get_by_text("Direct one turn", exact=True).click()
        page.locator(".chat-composer textarea").fill('"I watch the gull."')
        page.get_by_label("Direction for this turn").fill(direction)
        with page.expect_response("**/api/play.direct_target", timeout=60_000) as target:
            page.get_by_role("button", name="Post and review direction").click()
        assert target.value.ok, target.value.text()
        button = page.get_by_role("button", name="Ask director for this turn")
        button.wait_for()
        assert not page.get_by_text(reply, exact=True).is_visible()
        with page.expect_response("**/api/play.direct", timeout=60_000) as directed:
            button.click()
        assert directed.value.ok, directed.value.text()
        page.get_by_text(reply, exact=True).first.wait_for()
        page.close()
    with Device(folder) as reader:
        turns = reader.table.runner.scenes.turns(V1_CHAT)
        assert len(turns.turns) == 1
        turn = turns.last.record
        assert turn.direction.text == direction
        assert len(turn.takes) == 1 and len(turn.takes[0].calls) == 1
        assert direction not in str(reader("open", chat=str(V1_CHAT)))
