"""The reviewed V1 response catalog and editable defaults on a cold authenticated pair."""

import re
from urllib.parse import quote

import pytest

from grimoire.core.identity import SourceRef
from grimoire.import_v1 import read_receipts
from grimoire.import_v1.catalog import Catalog
from grimoire.peersync import transfer
from grimoire.response_lengths.records import original_file
from grimoire.textapi import ApiRefused
from import_fixtures import ARCHIVE, build_two_npc_library
from peersync_helpers import DESKTOP, PHONE, Device, paired, serving
from scene_fixtures import MARA, V1_CHAT, say
from store_helpers import OWNER
from test_v1_catalog_browser import browser, page_at, serve
from textapi_fixtures import Device as AppDevice
from v1_fixture import write


def _pair_sync(home, first, second):
    outgoing, incoming = Device.reopen(home, first), Device.reopen(home, second)
    try:
        with serving(incoming) as server:
            return transfer(outgoing.store, outgoing.authority, second, server.address)
    finally:
        outgoing.close()
        incoming.close()


def test_browser_downloads_an_earlier_approval_when_the_current_receipt_is_absent(tmp_path, browser):
    from grimoire.import_v1._plan import receipt_source
    from grimoire.store.layout import definition_parts
    from image_fixtures import handle
    from import_fixtures import Env
    from scene_fixtures import secure

    env = Env(tmp_path)
    path = "response_presets/tide.md"
    raw = b"---\nname: Earlier tide\nreply_words: 73\n---\n"
    try:
        catalog = Catalog(env.store, home=env.home, environ={})
        for version in (raw, raw.replace(b"Earlier tide", b"Later tide")):
            write(env.v1, path, version)
            inventory = catalog.refresh(env.v1, ARCHIVE)
            catalog.plan(ARCHIVE, inventory["generation"], {"whole_library": True},
                         handle=handle(), owner=OWNER).apply()
        latest = read_receipts(env.store, ARCHIVE).run
        ref = SourceRef(receipt_source(ARCHIVE), "receipt", "runs", f"r{latest}")
        root = env.store.root
        root.joinpath(*definition_parts(ref)).unlink()
        env.v1.rename(tmp_path / "offline")
    finally:
        env.store.close()
    secure(root)
    with serve(root) as url:
        page = browser.new_page()
        try:
            page.goto(url)
            page.get_by_role("heading", name="Your characters").wait_for()
            page.evaluate("location.hash = '#/providers'")
            page.get_by_role("button", name="Choose a V1 archive", exact=True).click()
            page.get_by_label("V1 archive", exact=True).select_option(ARCHIVE)
            page.get_by_text("Response preferences", exact=True).click()
            page.get_by_text("Reviewed response preset originals", exact=True).click()
            page.get_by_label("Import run", exact=True).fill(str(latest - 1))
            page.get_by_role("button", name="Show approved presets", exact=True).click()
            page.get_by_label("Approved preset original", exact=True).select_option(label=path)
            with page.expect_download() as original:
                page.get_by_role("button", name="Download approved preset original", exact=True).click()
            assert original.value.path().read_bytes() == raw
        finally:
            page.close()



def test_literal_response_preset_names_download_and_apply_on_cold_peer(tmp_path, browser):
    from playwright.sync_api import expect

    from grimoire.app.appapi import AppApi
    from import_fixtures import CAMPAIGN_ID, Env
    from scene_fixtures import secure
    from test_v1_play_state_wire import prompts, scenario
    from textapi_fixtures import pair_devices, phone_library, serving as app_serving

    env = Env(tmp_path)
    names = ("Quiet\u200bNight", "QuietNight")
    contents = (b"---\nreply_words: 62\nparagraphs: 1\n---\n",
                b"---\nreply_words: 93\nparagraphs: 4\n---\n")
    try:
        for name, data in zip(names, contents, strict=True):
            write(env.v1, f"response_presets/{name}.md", data)
        write(env.v1, "config.md", f"---\nresponse_preset: {names[0]}\n---\n")
        root = env.store.root
    finally:
        env.store.close()
    secure(root)
    phone = phone_library(tmp_path / "receiver")
    pair_devices(root, phone)
    with serve(root) as url:
        page = page_at(browser, url)
        try:
            page.evaluate("""() => {
                const click = HTMLAnchorElement.prototype.click;
                HTMLAnchorElement.prototype.click = function () {
                    if (this.hasAttribute("download")) window.responseDownloadName = this.download;
                    return click.call(this);
                };
            }""")
            page.get_by_label("Grimoire 0.2.1 library folder", exact=True).fill(str(env.v1))
            page.get_by_role("button", name="Scan library", exact=True).click()
            page.get_by_role("checkbox", name="Whole library", exact=True).check()
            page.get_by_role("button", name="Preview import", exact=True).click()
            page.get_by_role("button", name="Approve and write").wait_for()
            env.v1.rename(tmp_path / "offline")
            page.get_by_role("button", name="Approve and write").click()
            page.get_by_role("dialog").get_by_role("button", name=re.compile(r"^Write ")).click()
            page.get_by_role("heading", name=f"Import report: {ARCHIVE}, run 1").wait_for()
            page.evaluate("location.hash = '#/providers'")
            page.get_by_role("button", name="Choose a V1 archive").click()
            page.get_by_label("V1 archive", exact=True).select_option(ARCHIVE)
            page.get_by_text("Response preferences", exact=True).click()
            picker = page.get_by_label("Inspect a response preset", exact=True)
            labels = (r"response_presets/Quiet\u{200B}Night.md", "response_presets/QuietNight.md")
            page.evaluate("""key => {
                const read = window.fetch.bind(window);
                let held = false;
                window.fetch = async (...args) => {
                    const response = await read(...args);
                    const body = JSON.parse(args[1]?.body || "{}");
                    if (!held && response.url.endsWith("/api/response_lengths.read") && body.preset?.key === key) {
                        held = true;
                        await new Promise(resolve => {
                            window.releasePresetRead = resolve;
                            document.documentElement.setAttribute("data-preset-read-held", "");
                        });
                        const json = response.json.bind(response);
                        response.json = async () => {
                            const result = await json();
                            setTimeout(() => document.documentElement.setAttribute("data-preset-read-handled", ""), 0);
                            return result;
                        };
                    }
                    return response;
                };
            }""", f"response_presets/{names[0]}.md")
            picker.select_option(label=labels[0])
            page.locator("html[data-preset-read-held]").wait_for(state="attached")
            picker.select_option(label=labels[1])
            expect(page.get_by_label("Reply words", exact=True)).to_have_value("93")
            page.evaluate("window.releasePresetRead()")
            page.locator("html[data-preset-read-handled]").wait_for(state="attached")
            expect(page.get_by_label("Preset name", exact=True)).to_have_value(names[1])
            with page.expect_download() as kept:
                page.get_by_role("button", name="Download original preset", exact=True).click()
            assert kept.value.path().read_bytes() == contents[1]
            for index, label in enumerate(labels):
                picker.select_option(label=label)
                page.get_by_label("Reply words", exact=True).wait_for()
                expect(page.get_by_label("Preset name", exact=True)).to_have_value(names[index])
                with page.expect_download() as saved:
                    page.get_by_role("button", name="Download original preset", exact=True).click()
                assert page.evaluate("window.responseDownloadName") == f"{names[index]}.md"
                assert saved.value.path().read_bytes() == contents[index]
            page.get_by_label("Response preset", exact=True).select_option(label=labels[0])
            page.get_by_role("button", name="Review response preferences", exact=True).click()
            dialog = page.get_by_role("dialog")
            dialog.get_by_text(labels[0], exact=False).wait_for()
            dialog.get_by_role("button", name="Save reviewed changes", exact=True).click()
            dialog.wait_for(state="hidden")
            page.get_by_label("Response preset", exact=True).wait_for()
        finally:
            page.evaluate("window.releasePresetRead?.()")
            page.close()

    with AppDevice(root, runtime=False) as desktop, app_serving(desktop) as server:
        with AppDevice(phone, [say("Mara listens.")], peers={DESKTOP: server.address}) as receiver:
            assert receiver("sync", peer=DESKTOP)["status"] == "synced"
            api = AppApi(receiver.api)
            scope = {"scope": f"campaign:{CAMPAIGN_ID}"}
            targets = api.call("response_lengths.read", scope)["targets"]
            assert targets["continuation"]["words"]["count"] == 62
            assert targets["continuation"]["paragraphs"]["count"] == 1
            chat = str(V1_CHAT)
            receiver("continue", chat=chat)
            scenario(receiver, chat)
            receiver("post", chat=chat, text="What do you see?")
            receiver("generate", chat=chat, speakers=[str(MARA)])
            request, = prompts(receiver)
            assert "At most 62 words and 1 paragraph." in request
            assert "At most 93 words" not in request


def test_preview_edit_download_and_cold_paired_response_presets(tmp_path, browser):
    from test_v1_play_state_wire import prompts, scenario

    source = build_two_npc_library(tmp_path / "v1")
    preset_path = "response_presets/tide.md"
    raw = (b"---\r\nname: Tide preset\r\nlength_preset: brisk\r\nreply_words: 619\r\nblocks: 8\r\nparagraphs: 0\r\n"
           b"style_id: harbour\r\n---\r\n")
    write(source, preset_path, raw)
    desktop, phone, _ = paired(tmp_path)
    desktop.close()
    phone.close()
    with serve(tmp_path / DESKTOP) as url:
        page = page_at(browser, url)
        page.get_by_label("Grimoire 0.2.1 library folder", exact=True).fill(str(source))
        page.get_by_role("button", name="Scan library", exact=True).click()
        page.get_by_role("checkbox", name="Whole library", exact=True).check()
        page.get_by_role("button", name="Preview import", exact=True).click()
        page.get_by_role("button", name="Approve and write").wait_for()
        source.rename(tmp_path / "disconnected")
        page.get_by_role("button", name="Approve and write").click()
        page.get_by_role("dialog").get_by_role("button", name=re.compile("^Write ")).click()
        page.get_by_role("heading", name=f"Import report: {ARCHIVE}, run 1").wait_for()
        page.evaluate("location.hash = '#/providers'")
        page.get_by_role("heading", name="Models and costs", exact=True).wait_for()
        archive_button = page.get_by_role("button", name="Choose a V1 archive")
        archive_button.or_(page.get_by_role("alert")).first.wait_for()
        assert archive_button.is_visible(), page.locator("main").inner_text()
        archive_button.click()
        page.get_by_label("V1 archive", exact=True).select_option(ARCHIVE)
        page.get_by_text("Response preferences", exact=True).click()
        page.get_by_label("Inspect a response preset").select_option(label=preset_path)
        page.get_by_label("Preset name").fill("Adjusted tide")
        page.get_by_role("button", name="Review preset edits").click()
        page.get_by_role("dialog").get_by_role("button", name="Save reviewed changes").click()
        page.get_by_label("Preset name").wait_for()
        assert page.get_by_label("Preset name").input_value() == "Adjusted tide"
        assert page.get_by_label("Length shape", exact=True).input_value() == "brisk"
        assert page.get_by_label("Reply words", exact=True).input_value() == "619"
        assert page.get_by_label("Blocks", exact=True).input_value() == "8"
        assert page.get_by_label("Paragraphs", exact=True).input_value() == "0"
        with page.expect_download() as requested:
            page.get_by_role("button", name="Download original preset").click()
        downloaded = tmp_path / "downloaded.md"
        requested.value.save_as(downloaded)
        assert downloaded.read_bytes() == raw
        page.get_by_label("Response preset", exact=True).select_option(label=preset_path)
        page.get_by_role("button", name="Review response preferences").click()
        page.get_by_role("dialog").get_by_role("button", name="Save reviewed changes").click()
        page.get_by_text("Current 300 · global · legacy", exact=True).wait_for()
        page.get_by_label("Inspect a response preset").select_option(label=preset_path)
        page.get_by_label("Length shape", exact=True).select_option("")
        assert page.get_by_label("Reply words", exact=True).input_value() == "619"
        page.get_by_label("Reply words", exact=True).fill("81")
        page.get_by_role("button", name="Review preset edits").click()
        page.get_by_role("dialog").get_by_role("button", name="Save reviewed changes").click()
        page.get_by_text("Current 81 · global · legacy", exact=True).wait_for()
        page.close()

    assert _pair_sync(tmp_path, DESKTOP, PHONE).status == "synced"
    with AppDevice(tmp_path / PHONE, [say("Mara listens."), say("The fog lifts.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        device("post", chat=chat, text="What happens on the quay?")
        device("generate", chat=chat, speakers=[str(MARA)], director=True)
        actor, director = prompts(device)
        assert all("At most 81 words" in request for request in (actor, director))
    with serve(tmp_path / PHONE) as url:
        page = browser.new_page()
        page.goto(url)
        page.get_by_role("heading", name="Your characters").wait_for()
        route = "#/chat/" + quote(str(V1_CHAT), safe="") + "?history=1"
        page.evaluate("route => { location.hash = route; }", route)
        page.get_by_text("Response preferences", exact=True).click()
        page.get_by_text("Current 81 · global · legacy", exact=True).wait_for()
        page.get_by_label("Continuation words", exact=True).fill("33")
        page.get_by_role("button", name="Review response preferences").click()
        page.get_by_role("dialog").get_by_role("button", name="Save reviewed changes").click()
        page.get_by_text("Current 33 · scene · override", exact=True).wait_for()
        page.close()

    assert _pair_sync(tmp_path, PHONE, DESKTOP).status == "synced"
    desktop = Device.reopen(tmp_path, DESKTOP)
    try:
        from grimoire.response_lengths.library import imported_preferences

        receipt = read_receipts(desktop.store, ARCHIVE)
        head = next(row for row in receipt.mapping["response_length_heads"] if row["scope"] == f"library:{ARCHIVE}")
        definition = desktop.store.check_definition(SourceRef.parse(head["ref"])).envelope
        preset = desktop.store.check_definition(SourceRef.parse(definition.payload["presets"][0]["ref"])).envelope
        assert desktop.store.check_definition(original_file(ARCHIVE, preset.payload["source"]).pin).envelope
        assert imported_preferences(desktop.store, V1_CHAT, OWNER).targets.continuation.words.count == 33
    finally:
        desktop.close()


@pytest.mark.parametrize("on_preset", [False, True])
def test_paired_conflicting_scope_or_preset_holds_the_approved_provider_request(tmp_path, on_preset):
    source = build_two_npc_library(tmp_path / "v1")
    write(source, "config.md", "---\nresponse_preset: tide\n---\n")
    preset_path = "response_presets/tide.md"
    write(source, preset_path, "---\nname: Tide\nreply_words: 77\n---\n")
    desktop, phone, _ = paired(tmp_path)
    try:
        home = tmp_path / "review"
        home.mkdir()
        catalog = Catalog(desktop.store, home=home, environ={})
        found = catalog.refresh(source, ARCHIVE)
        plan = catalog.plan(ARCHIVE, found["generation"], {"whole_library": True}, handle=desktop.handle, owner=OWNER)
        source.rename(tmp_path / "disconnected")
        plan.apply()
    finally:
        desktop.close()
        phone.close()
    assert _pair_sync(tmp_path, DESKTOP, PHONE).status == "synced"
    args = {"scope": f"library:{ARCHIVE}", "preset": {"archive": ARCHIVE, "key": preset_path}} if on_preset else {
        "scope": str(V1_CHAT)}
    for name, count in ((DESKTOP, 38), (PHONE, 46)):
        with AppDevice(tmp_path / name) as device:
            before = device("response_lengths.read", **args)
            edits = {"name": "Tide", "description": "", "named_length": "", "explicit": {"reply_words": count}} if on_preset else {
                "response_continuation_words": count}
            plan = device("response_lengths.preview", **args, edits=edits, expected=before["expected"])
            device("response_lengths.apply", **args, edits=edits, expected=plan["expected"], digest=plan["digest"])
    paired_result = _pair_sync(tmp_path, DESKTOP, PHONE)
    assert paired_result.status == "conflicts" and len(paired_result.conflicts) == 1
    for name in (DESKTOP, PHONE):
        with AppDevice(tmp_path / name, [say("The provider must receive no stale request.")]) as device:
            conflict = device("response_lengths.read", **args)["conflict"]
            observed = [row["value"]["explicit"]["reply_words"] if on_preset else row["value"]["response_continuation_words"]
                        for row in conflict["versions"]]
            assert set(observed) == {38, 46}
            device("continue", chat=str(V1_CHAT))
            device("post", chat=str(V1_CHAT), text="Where is the ship?")
            with pytest.raises(ApiRefused) as refused:
                device("generate", chat=str(V1_CHAT), speakers=[str(MARA)])
            assert refused.value.reason == "response_lengths_conflict" and not device.prompts()



@pytest.mark.parametrize("competing", ("plain", "inherit"))
def test_paired_response_preset_conflict_shows_distinct_literal_filename_choices(tmp_path, browser, competing):
    source = build_two_npc_library(tmp_path / "v1")
    paths = ("response_presets/Quiet\u200bNight.md", "response_presets/QuietNight.md")
    for path, words in zip(paths, (62, 93), strict=True):
        write(source, path, f"---\nreply_words: {words}\n---\n")
    desktop, phone, _ = paired(tmp_path)
    try:
        home = tmp_path / "review"
        home.mkdir()
        catalog = Catalog(desktop.store, home=home, environ={})
        reviewed = catalog.refresh(source, ARCHIVE)
        catalog.plan(ARCHIVE, reviewed["generation"], {"whole_library": True},
                     handle=desktop.handle, owner=OWNER).apply()
        source.rename(tmp_path / "offline")
    finally:
        desktop.close()
        phone.close()
    assert _pair_sync(tmp_path, DESKTOP, PHONE).status == "synced"

    args = {"scope": f"library:{ARCHIVE}"}
    candidates = (paths[0], paths[1] if competing == "plain" else None)
    for name, path in zip((DESKTOP, PHONE), candidates, strict=True):
        with AppDevice(tmp_path / name, runtime=False) as device:
            before = device("response_lengths.read", **args)
            edits = {"preset_choice": {"archive": ARCHIVE, "key": path} if path is not None else None}
            plan = device("response_lengths.preview", **args, edits=edits, expected=before["expected"])
            device("response_lengths.apply", **args, edits=edits, expected=plan["expected"], digest=plan["digest"])
    pair = _pair_sync(tmp_path, DESKTOP, PHONE)
    assert pair.status == "conflicts" and len(pair.conflicts) == 1
    with AppDevice(tmp_path / PHONE, runtime=False) as device:
        conflict = device("response_lengths.read", **args)["conflict"]
        selected = [row["value"]["preset_choice"] for row in conflict["versions"]]
        assert {choice["key"] if choice is not None else None for choice in selected} == set(candidates)

    with serve(tmp_path / PHONE) as url:
        page = browser.new_page()
        try:
            page.goto(url)
            page.get_by_role("heading", name="Your characters").wait_for()
            page.evaluate("location.hash = '#/providers'")
            page.get_by_role("button", name="Choose a V1 archive").click()
            page.get_by_label("V1 archive", exact=True).select_option(ARCHIVE)
            page.get_by_text("Response preferences", exact=True).click()
            heading = page.get_by_role("heading", name="Competing response preference edits", exact=True)
            heading.wait_for()
            versions = heading.locator("..").get_by_role("listitem").all_text_contents()
            assert len(versions) == 2
            assert any(r"response_presets/Quiet\u{200B}Night.md" in version for version in versions)
            other_label = paths[1] if competing == "plain" else "Preset inherits from source"
            assert any(other_label in version for version in versions)
            assert all("\u200b" not in version for version in versions)
        finally:
            page.close()


def test_prepared_scope_edit_cannot_advance_past_a_held_native_revision(tmp_path, browser):
    import json

    from grimoire.response_lengths.editing import read_scope
    from grimoire.store.layout import address_parts, manifest_parts

    source = build_two_npc_library(tmp_path / "v1")
    desktop, phone, _ = paired(tmp_path)
    try:
        home = tmp_path / "review"
        home.mkdir()
        catalog = Catalog(desktop.store, home=home, environ={})
        current = catalog.refresh(source, ARCHIVE)
        catalog.plan(ARCHIVE, current["generation"], {"whole_library": True}, handle=desktop.handle, owner=OWNER).apply()
        source.rename(tmp_path / "offline")
    finally:
        desktop.close()
        phone.close()
    args = {"scope": str(V1_CHAT)}
    with AppDevice(tmp_path / DESKTOP) as device:
        before = device("response_lengths.read", **args)
        edits = {"response_continuation_words": 47}
        plan = device("response_lengths.preview", **args, edits=edits, expected=before["expected"])
        device("response_lengths.apply", **args, edits=edits, expected=plan["expected"], digest=plan["digest"])
    assert _pair_sync(tmp_path, DESKTOP, PHONE).status == "synced"
    edits = {"response_continuation_words": 52}
    with AppDevice(tmp_path / PHONE) as device:
        before = device("response_lengths.read", **args)
        plan = device("response_lengths.preview", **args, edits=edits, expected=before["expected"])
        state = read_scope(device.api.store, OWNER, V1_CHAT)
        parts = address_parts(state.definition)
        approved = device.api.store.read_exact("/".join(parts))
        manifest = "/".join(manifest_parts(state.field.ref.source))
        selection = device.api.store.read_exact(manifest)
    change = json.loads(approved)
    change["name"] = "An alternative revision"
    (tmp_path / DESKTOP).joinpath(*parts).write_text(json.dumps(change), encoding="utf-8")
    assert _pair_sync(tmp_path, DESKTOP, PHONE).status == "conflicts"
    with AppDevice(tmp_path / PHONE, [say("The provider must receive no request.")]) as device:
        assert device("response_lengths.read", **args)["issue"] == "response_lengths_conflict"
        with pytest.raises(ApiRefused) as blocked:
            device("response_lengths.apply", **args, edits=edits, expected=plan["expected"], digest=plan["digest"])
        assert blocked.value.reason == "response_lengths_conflict"
        assert device.api.store.read_exact(manifest) == selection
        assert device.api.store.read_exact("/".join(parts)) == approved
        device("continue", chat=str(V1_CHAT))
        device("post", chat=str(V1_CHAT), text="Where is the ship?")
        with pytest.raises(ApiRefused) as refused:
            device("generate", chat=str(V1_CHAT), speakers=[str(MARA)])
        assert refused.value.reason == "response_lengths_conflict" and not device.prompts()
    with serve(tmp_path / PHONE) as url:
        page = browser.new_page()
        try:
            page.goto(url)
            page.get_by_role("heading", name="Your characters").wait_for()
            route = "#/chat/" + quote(str(V1_CHAT), safe="") + "?history=1"
            page.evaluate("route => { location.hash = route; }", route)
            page.get_by_text("Response preferences", exact=True).click()
            page.get_by_role("link", name="View conflicts in Devices and sync", exact=True).wait_for()
            assert page.get_by_label("Inspect a response preset").is_visible()
            assert not page.get_by_role("button", name="Review response preferences", exact=True).is_visible()
        finally:
            page.close()


def test_quick_reply_send_validates_then_consumes_the_visible_response_length(tmp_path, browser):
    from playwright.sync_api import expect
    from test_v1_quick_reply_release import imported_library

    root, _ = imported_library(tmp_path)
    with serve(root, steps=[say("Welcome from the quay.")]) as url:
        page = browser.new_page()
        page.goto(url)
        page.get_by_role("heading", name="Your characters").wait_for()
        route = "#/chat/" + quote(str(V1_CHAT), safe="")
        page.evaluate("route => { location.hash = route; }", route)
        page.get_by_role("button", name="Take your seat").click()
        page.get_by_text("Response length for this turn", exact=True).click()
        words = page.get_by_label("Word limit", exact=True)
        quick = page.get_by_role("toolbar", name="Quick replies").get_by_role("button", name="Ask", exact=True)
        submissions = []
        page.on("request", lambda request: submissions.append(request)
                if request.url.endswith("/api/play.quick_reply_send") else None)
        words.fill("0")
        quick.click()
        expect(page.get_by_role("alert").filter(has_text="The word limit must be a positive whole number.")).to_be_visible()
        assert not submissions and words.input_value() == "0"
        words.fill("27")
        with page.expect_request("**/api/play.quick_reply_answer") as answer:
            quick.click()
        assert answer.value.post_data_json["response"] == {"response_continuation_words": "27"}
        assert len(submissions) == 1 and submissions[0].post_data_json["response"] == answer.value.post_data_json["response"]
        expect(words).to_have_value("")
        page.get_by_text("Welcome from the quay.", exact=True).wait_for()
        page.close()


def test_redirect_validates_before_withdrawing_and_reuses_the_length_in_generation(tmp_path, browser):
    from playwright.sync_api import expect
    from test_v1_quick_reply_release import imported_library

    root, _ = imported_library(tmp_path)
    with serve(root, steps=[say("Welcome from the quay."), say("You may board.")]) as url:
        page = browser.new_page()
        try:
            page.goto(url)
            page.get_by_role("heading", name="Your characters").wait_for()
            page.evaluate("route => { location.hash = route; }", "#/chat/" + quote(str(V1_CHAT), safe=""))
            page.get_by_role("button", name="Take your seat").click()
            page.get_by_role("toolbar", name="Quick replies").get_by_role("button", name="Ask", exact=True).click()
            page.get_by_text("Welcome from the quay.", exact=True).wait_for()
            page.get_by_text("Response length for this turn", exact=True).click()
            words = page.get_by_label("Word limit", exact=True)
            page.get_by_role("button", name="Redirect…", exact=True).click()
            direction = page.get_by_label("How should it change", exact=True)
            direction.fill("Give permission.")
            redirect = page.get_by_role("button", name="Redirect", exact=True)
            withdrawals = []
            page.on("request", lambda request: withdrawals.append(request)
                    if request.url.endswith("/api/play.withdraw") else None)
            words.fill("0")
            redirect.click()
            expect(page.get_by_role("alert").filter(has_text="positive whole number")).to_be_visible()
            expect(direction).to_have_value("Give permission.")
            expect(page.get_by_text("Welcome from the quay.", exact=True)).to_be_visible()
            assert not withdrawals
            words.fill("19")
            with page.expect_request("**/api/generate") as generated:
                redirect.click()
            args = {"response_continuation_words": "19"}
            assert generated.value.post_data_json["response"] == args
            assert withdrawals[0].post_data_json["response"] == args
            page.get_by_text("You may board.", exact=True).wait_for()
            expect(words).to_have_value("")
        finally:
            page.close()


def test_shared_turn_validates_before_posting_and_reuses_the_length_in_generation(tmp_path, browser, monkeypatch):
    from contextlib import nullcontext
    from playwright.sync_api import expect
    from table_fixtures import BOB, played
    import test_v1_catalog_browser

    with played(tmp_path, [say("We have a berth for you.")]) as table:
        chat = str(table.chat)
        for name, player, text in (("Anya Rook", OWNER, "We enter together."),
                                   ("Tamsin Hale", BOB, "I carry the lantern.")):
            table("draft", chat=chat, actor=table.cast[name], by=player, text=text)
        monkeypatch.setattr(test_v1_catalog_browser, "Device", lambda *_: nullcontext(table))
        with serve(tmp_path) as url:
            page = browser.new_page()
            try:
                page.goto(url)
                page.get_by_role("heading", name="Your characters").wait_for()
                page.evaluate("route => { location.hash = route; }", "#/chat/" + quote(chat, safe=""))
                page.get_by_role("button", name="Review the turn").click()
                page.get_by_text("Response length for this turn", exact=True).click()
                words = page.get_by_label("Word limit", exact=True)
                post = page.get_by_role("button", name="Post this turn", exact=True)
                submitted = []
                page.on("request", lambda request: submitted.append(request)
                        if request.url.endswith("/api/table.submit") else None)
                before = len(table("open", chat=chat)["turns"])
                words.fill("0")
                post.click()
                expect(page.get_by_role("alert").filter(has_text="positive whole number")).to_be_visible()
                live = table("open", chat=chat)
                assert not submitted and len(live["drafts"]) == 2 and len(live["turns"]) == before
                words.fill("32")
                with page.expect_request("**/api/generate") as generated:
                    post.click()
                args = {"response_continuation_words": "32"}
                assert generated.value.post_data_json["response"] == args
                assert submitted[0].post_data_json["response"] == args
                page.get_by_text("We have a berth for you.", exact=True).wait_for()
                expect(words).to_have_value("")
            finally:
                page.close()



def test_switching_archive_discards_the_pending_response_preference_review(tmp_path, browser):
    from playwright.sync_api import expect

    from image_fixtures import handle
    from import_fixtures import Env
    from scene_fixtures import secure

    env = Env(tmp_path)
    second = tmp_path / "second-v1"
    write(second, "pcs/second-courier/pc.md", "---\nname: Second Courier\n---\n")
    write(env.v1, "config.md", "---\nresponse_opening_words: 71\n---\n")
    write(second, "config.md", "---\nresponse_opening_words: 109\n---\n")
    try:
        catalog = Catalog(env.store, home=env.home, environ={})
        for archive, source in ((ARCHIVE, env.v1), ("second", second)):
            inventory = catalog.refresh(source, archive)
            catalog.plan(archive, inventory["generation"], {"whole_library": True},
                         handle=handle(), owner=OWNER).apply()
        root = env.store.root
        env.v1.rename(tmp_path / "first-offline")
        second.rename(tmp_path / "second-offline")
    finally:
        env.store.close()
    secure(root)
    with serve(root) as url:
        page = page_at(browser, url)
        try:
            page.evaluate("location.hash = '#/providers'")
            page.get_by_role("button", name="Choose a V1 archive", exact=True).click()
            picker = page.get_by_label("V1 archive", exact=True)
            picker.select_option(ARCHIVE)
            page.get_by_text("Response preferences", exact=True).click()
            opening = page.get_by_label("Opening words", exact=True)
            expect(opening).to_have_value("")
            expect(page.get_by_text(re.compile(r"^Current 71\b"))).to_be_visible()
            page.evaluate("""() => {
                const fetchResponse = window.fetch.bind(window);
                let held = false;
                window.fetch = async (...args) => {
                    const response = await fetchResponse(...args);
                    if (!held && response.ok && response.url.endsWith("/api/response_lengths.preview")) {
                        held = true;
                        await new Promise(resolve => {
                            window.releaseArchiveReview = resolve;
                            document.documentElement.setAttribute("data-archive-review-held", "");
                        });
                        const json = response.json.bind(response);
                        response.json = async () => {
                            const value = await json();
                            setTimeout(() => document.documentElement.setAttribute("data-archive-review-handled", ""), 0);
                            return value;
                        };
                    }
                    return response;
                };
            }""")
            opening.fill("83")
            review = page.get_by_role("button", name="Review response preferences", exact=True)
            review.click()
            page.locator("html[data-archive-review-held]").wait_for(state="attached")
            picker.select_option("second")
            page.get_by_text("Response preferences", exact=True).click()
            expect(opening).to_have_value("")
            expect(page.get_by_text(re.compile(r"^Current 109\b"))).to_be_visible()
            page.evaluate("window.releaseArchiveReview()")
            page.locator("html[data-archive-review-handled]").wait_for(state="attached")
            dialog = page.get_by_role("dialog")
            expect(dialog).to_have_count(0)
            opening.fill("117")
            review.click()
            dialog.get_by_role("button", name="Save reviewed changes", exact=True).click()
            expect(dialog).to_have_count(0)
            expect(opening).to_have_value("117")
            picker.select_option(ARCHIVE)
            page.get_by_text("Response preferences", exact=True).click()
            expect(opening).to_have_value("")
            expect(page.get_by_text(re.compile(r"^Current 71\b"))).to_be_visible()
        finally:
            page.evaluate("window.releaseArchiveReview?.()")
            page.close()
