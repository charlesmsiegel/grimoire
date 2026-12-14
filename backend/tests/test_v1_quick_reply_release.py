"""Use the tagged V1 quick-reply reader to prove layer order and hidden actions."""
import base64
import json
import re
from contextlib import closing
from urllib.parse import quote

import pytest
from grimoire.app.appapi import AppApi
from grimoire.textapi import ApiRefused
from import_fixtures import CAMPAIGN_ID, Env
from scene_fixtures import V1_CHAT, say, secure
from test_v1_catalog_browser import browser, serve  # noqa: F401
from test_v1_portrayal_release import run_tagged, tagged  # noqa: F401
from textapi_fixtures import Device
from v1_fixture import CAMPAIGN, tree_digest, write

WORLD_FILE = "worlds/saltmarch/quick_replies.json"
CAMPAIGN_FILE = f"{CAMPAIGN}/quick_replies.json"
CHAT = {"chat": str(V1_CHAT)}
SCOPE = {"scope": f"campaign:{CAMPAIGN_ID}", "audience": "director"}


def speech(id, label, text, mode="insert"):
    return {"id": id, "label": label, "kind": "send", "text": text, "mode": mode}


def quick_reply_source(root):
    world = [
        speech("wait", "Wait", "I wait."),
        speech("hide", "Shutter", "The shutter closes."),
        speech("kept", "Look", "I look around."),
        speech("deferred", "Tell", "I tell the others."),
    ]
    campaign = [
        speech("wait", "Wait at door", "I wait at the door."),
        {"id": "hide", "hidden": True},
        {"id": "kept", "label": "Later action", "kind": "plugin", "arguments": ["Synthetic future field."]},
        {"id": "deferred", "label": "Direct", "kind": "direct", "text": "Synthetic director canary."},
        speech("speak", "Ask", "May we enter?", "send"),
    ]
    for path, replies in ((WORLD_FILE, world), (CAMPAIGN_FILE, campaign)):
        write(root, path, json.dumps({"version": 1, "replies": replies}, indent=2))


def test_quick_reply_source_cannot_be_used_as_a_user_archive_id():
    from grimoire.core.identity import ScopeRef, validate_segment
    from grimoire.import_v1._plan import receipt_source
    from grimoire.import_v1.quick_reply_records import address

    ref = address("fixture", ScopeRef(CAMPAIGN_ID))
    former_archive_id = "quick-" + ref.source.split(":")[-1]
    validate_segment(former_archive_id, "archive id")
    assert ref.source != receipt_source(former_archive_id)


def test_unreadable_optional_quick_reply_destination_keeps_original_and_scene(tmp_path, monkeypatch):
    from grimoire.core.identity import ScopeRef
    from grimoire.import_v1.quick_reply_records import address
    from grimoire.import_v1.quick_reply_view import original
    from grimoire.store.errors import LinkRefused
    from import_fixtures import ARCHIVE
    from store_helpers import OWNER

    env = Env(tmp_path)
    with closing(env.store):
        quick_reply_source(env.v1)
        raw = (env.v1 / CAMPAIGN_FILE).read_bytes()
        source = address(ARCHIVE, ScopeRef(CAMPAIGN_ID)).source
        definition_fits = env.store.definition_fits

        def check(ref):
            if ref.source == source:
                raise LinkRefused("Synthetic linked revision")
            return definition_fits(ref)

        monkeypatch.setattr(env.store, "definition_fits", check)
        env.rescan()
        plan = env.plan()
        review = plan.review()
        assert any(row["reason"] == "quick_replies_unreadable" and row["detail"].endswith(": LinkRefused")
                   for row in review["unresolved"])
        plan.apply()
        saved = next(row for row in review["mapping"]["instruction_sources"] if row["path"] == CAMPAIGN_FILE)
        assert original(env.store, OWNER, str(V1_CHAT.scope), CAMPAIGN_FILE, saved["sha256"]) == raw
        assert env.store.read(V1_CHAT).record.address == V1_CHAT


def test_tagged_effective_player_shortcuts_open_in_v2_with_the_source_disconnected(tmp_path, tagged):  # noqa: F811
    env = Env(tmp_path)
    with closing(env.store):
        quick_reply_source(env.v1)
        tagged_rows = run_tagged(tagged, env, """
import json
from grimoire.store import quick_replies
print(json.dumps(quick_replies.effective('the-drowned-ledger')))
""")
        assert [row["id"] for row in tagged_rows] == ["wait", "kept", "deferred", "speak"]
        expected = [row for row in tagged_rows if row["kind"] == "send"]
        env.rescan()
        before = tree_digest(env.v1)
        plan = env.plan()
        offline = env.v1.rename(tmp_path / "offline")
        plan.apply()
        assert tree_digest(offline) == before
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        shown = AppApi(device.api).call("play.quick_replies", {"chat": str(V1_CHAT)})
        assert shown["replies"] == expected
        assert shown["revision"]
        assert "Synthetic" not in json.dumps(shown)


def imported_library(tmp_path, *, command=False):
    env = Env(tmp_path)
    with closing(env.store):
        quick_reply_source(env.v1)
        if command:
            path = env.v1 / CAMPAIGN_FILE
            initial = json.loads(path.read_text(encoding="utf-8"))
            initial["replies"][-1]["text"] = "  Grimoire, pause.  "
            write(env.v1, CAMPAIGN_FILE, json.dumps(initial))
        original = (env.v1 / CAMPAIGN_FILE).read_bytes()
        env.rescan()
        plan = env.plan()
        env.v1.rename(tmp_path / "unplugged")
        plan.apply()
        root = env.store.root
    secure(root)
    return root, original


def test_quick_reply_send_is_literal_and_retry_cannot_post_twice(tmp_path):
    root, _ = imported_library(tmp_path, command=True)
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        device("continue", **CHAT)
        menu = app.call("play.quick_replies", CHAT)
        insert = {**CHAT, "expected": menu["revision"], "shortcut": "wait"}
        assert app.call("play.quick_reply_insert", insert)["text"] == "I wait at the door."
        assert not device.table.store.campaign_turns(CAMPAIGN_ID).records
        args = {**CHAT, "expected": menu["revision"], "shortcut": "speak", "activation": "first"}
        sent = app.call("play.quick_reply_send", args)
        assert sent["posted"]
        assert not app.call("play.quick_reply_send", args)["posted"]
        with pytest.raises(ApiRefused) as reused:
            app.call("play.quick_reply_send", {**args, "shortcut": "wait"})
        assert reused.value.reason == "quick_reply_activation_changed"
        turn, = device.api.runner.scenes.turns(V1_CHAT).turns
        assert turn.record.posts[0].kind == "speech"
        assert turn.record.posts[0].text == "Grimoire, pause."
        assert turn.record.extras["quick_reply"]["activation"] == "first"
        assert not device.prompts()


def test_only_the_saved_quick_reply_turn_can_trigger_the_ordinary_reply(tmp_path):
    root, _ = imported_library(tmp_path)
    with Device(root, [say("Welcome.")]) as device:
        app = AppApi(device.api)
        device("continue", **CHAT)
        revision = app.call("play.quick_replies", CHAT)["revision"]
        claim = {**CHAT, "expected": revision, "shortcut": "speak", "activation": "reply"}
        sent = app.call("play.quick_reply_send", claim)
        args = {**CHAT, "turn": sent["turn"], "revision": sent["revision"], "activation": "reply"}
        with pytest.raises(ApiRefused) as wrong:
            app.call("play.quick_reply_answer", {**args, "activation": "different"})
        assert wrong.value.reason == "quick_reply_turn_changed"
        assert not device.prompts()
        app.call("play.quick_reply_answer", args)
        assert len(device.prompts()) == 1
        with pytest.raises(ApiRefused) as stale:
            app.call("play.quick_reply_answer", args)
        assert stale.value.reason == "quick_reply_turn_changed"
        assert len(device.prompts()) == 1


def test_world_binding_change_and_pause_refuse_stale_or_unplayable_send(tmp_path):
    from dataclasses import replace

    from grimoire.store.jsonfmt import thaw

    root, _ = imported_library(tmp_path)
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        device("continue", **CHAT)
        old = app.call("play.quick_replies", CHAT)
        store = device.api.store
        saved = store.read(V1_CHAT.scope)
        contents = thaw(saved.record.payload)
        contents.pop("world")
        transaction = store.transaction()
        transaction.put(replace(saved.record, payload=contents), saved.etag)
        transaction.commit(device.api.owner_handle)
        now = app.call("play.quick_replies", CHAT)
        assert [row["id"] for row in now["replies"]] == ["wait", "speak"]
        assert now["revision"] != old["revision"]
        args = {**CHAT, "shortcut": "speak", "activation": "world", "expected": old["revision"]}
        with pytest.raises(ApiRefused) as changed:
            app.call("play.quick_reply_send", args)
        assert changed.value.reason == "quick_reply_changed"
        device("post", **CHAT, text="I hold the line.")
        device("pause", **CHAT)
        paused = store.campaign_turns(CAMPAIGN_ID).records
        with pytest.raises(ApiRefused) as refused:
            app.call("play.quick_reply_send", {**args, "expected": now["revision"]})
        assert refused.value.reason == "paused"
        assert store.campaign_turns(CAMPAIGN_ID).records == paused
        assert not device.prompts()


def test_owner_edits_and_downloads_keep_the_reviewed_original_and_stale_actions_refuse(tmp_path):
    from grimoire.import_v1.quick_reply_view import QuickRepliesUnavailable, original as reviewed_original
    from import_fixtures import ARCHIVE
    from store_helpers import OWNER

    root, original = imported_library(tmp_path)
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        device("continue", **CHAT)
        before = app.call("play.quick_replies", CHAT)
        owner = app.call("quick_replies.read", SCOPE)
        assert owner["editable"]
        assert owner["inherited"][1]["id"] == "hide"
        future, = [row for row in owner["replies"] if row.get("kind") == "plugin"]
        file, = owner["editions"]
        raw = app.call("quick_replies.original", {**SCOPE, "path": file["path"], "sha256": file["sha256"]})
        assert base64.b64decode(raw["original"]) == original
        assert reviewed_original(device.api.store, OWNER, SCOPE["scope"], file["path"], file["sha256"],
                                 expected_archive=ARCHIVE) == original
        with pytest.raises(QuickRepliesUnavailable):
            reviewed_original(device.api.store, OWNER, SCOPE["scope"], file["path"], file["sha256"],
                              expected_archive="archive-with-the-same-file")
        replies = [row for row in owner["replies"] if row["id"] not in ("kept", "hide", "wait")]
        changed = app.call("quick_replies.save", {**SCOPE, "expected": owner["expected"], "replies": replies})
        assert future in changed["replies"]
        after = app.call("play.quick_replies", CHAT)
        assert [row["id"] for row in after["replies"]] == ["wait", "hide", "kept", "speak"]
        with pytest.raises(ApiRefused, match="changed"):
            app.call("play.quick_reply_insert", {**CHAT, "expected": before["revision"], "shortcut": "wait"})
        with pytest.raises(ApiRefused, match="changed"):
            app.call("play.quick_reply_send", {**CHAT, "expected": before["revision"],
                                              "shortcut": "speak", "activation": "stale"})
        with pytest.raises(ApiRefused, match="changed"):
            app.call("quick_replies.save", {**SCOPE, "expected": owner["expected"], "replies": replies})
        with pytest.raises(ApiRefused) as table:
            app.call("quick_replies.read", {**SCOPE, "audience": "table"})
        assert table.value.reason == "not_authorized"
        assert not device.table.store.campaign_turns(CAMPAIGN_ID).records
        assert not device.prompts()


def test_real_director_editor_and_player_composer_keep_draft_boundaries(tmp_path, browser):  # noqa: F811
    from playwright.sync_api import expect

    from image_fixtures import PNG

    root, original = imported_library(tmp_path, command=True)
    with serve(root, steps=[say("Good evening.")]) as url:
        page = browser.new_page()
        try:
            page.goto(url)
            page.get_by_role("heading", name="Your characters").wait_for()
            hub = f"#/campaign/{CAMPAIGN_ID}?audience=director"
            page.evaluate("route => location.hash = route", hub)
            page.get_by_text("Quick replies", exact=True).click()
            page.get_by_text("Wait at door", exact=True).click()
            page.get_by_role("textbox", name="Shortcut text").first.fill("I wait for the watch.")
            page.get_by_role("button", name="Save quick replies").click()
            expect(page.get_by_text("Quick replies saved.")).to_be_visible()
            page.get_by_role("button", name=re.compile(r"^Open quick_replies\.json")).click()
            with page.expect_download() as download:
                page.get_by_role("link", name="Download quick_replies.json").click()
            assert download.value.path().read_bytes() == original
            chat_route = "#/chat/" + quote(str(V1_CHAT), safe="")
            page.evaluate("route => location.hash = route", chat_route)
            toolbar = page.get_by_role("toolbar", name="Quick replies")
            insert = toolbar.get_by_role("button", name="Wait at door")
            ask = toolbar.get_by_role("button", name="Ask")
            ask.wait_for(state="visible")
            expect(ask).to_be_disabled()
            page.get_by_role("button", name="Take your seat").click()
            expect(ask).to_be_enabled()
            draft = page.get_by_role("textbox", name="Playing Winifred")
            modes = page.get_by_role("group", name="How to read it")
            speech_mode = modes.get_by_role("button", name="Speech")
            action_mode = modes.get_by_role("button", name="Action")
            insert.click()
            expect(draft).to_have_value("I wait for the watch.")
            expect(speech_mode).to_have_attribute("aria-pressed", "true")
            insert.click()
            expect(draft).to_have_value("I wait for the watch.\n\nI wait for the watch.")
            kept_draft = draft.input_value()
            insert_endpoint = "**/api/play.quick_reply_insert"

            def change_draft_while_waiting(route):
                answer = route.fetch()
                action_mode.click()
                draft.fill("A temporary draft")
                speech_mode.click()
                draft.fill(kept_draft)
                route.fulfill(response=answer)

            page.route(insert_endpoint, change_draft_while_waiting, times=1)
            insert.click()
            expect(page.get_by_text("The draft changed while the shortcut was checked.")).to_be_visible()
            expect(draft).to_have_value(kept_draft)
            action_mode.click()
            draft.fill("Clear the rope")
            page.get_by_label("Image to attach").set_input_files(
                {"name": "quay.png", "mimeType": "image/png", "buffer": PNG})
            attachment = page.get_by_text("Attached to your next post: quay.png", exact=True)
            expect(attachment).to_be_visible()
            insert.click()
            expect(page.get_by_text("Finish the current draft before inserting a speech shortcut.")).to_be_visible()
            expect(draft).to_have_value("Clear the rope")
            with page.expect_response(lambda item: item.url.endswith("/api/play.quick_reply_send")) as posted:
                ask.click()
            assert posted.value.ok
            expect(page.get_by_text("Grimoire, pause.", exact=True)).to_be_visible()
            expect(draft).to_have_value("Clear the rope")
            expect(action_mode).to_have_attribute("aria-pressed", "true")
            expect(attachment).to_be_visible()
        finally:
            page.close()


def test_browser_refuses_a_hidden_insert_and_drops_a_result_after_leaving_the_chat(tmp_path, browser, monkeypatch):  # noqa: F811
    from playwright.sync_api import expect
    import test_v1_catalog_browser

    root, _ = imported_library(tmp_path)
    insert_route = "**/api/play.quick_reply_insert"
    serving_apis = []

    def owner_device(folder, steps):
        device = Device(folder, steps)
        serving_apis.append(AppApi(device.api))
        return device

    monkeypatch.setattr(test_v1_catalog_browser, "Device", owner_device)
    with serve(root) as url:
        page = browser.new_page()
        try:
            page.goto(url)
            page.get_by_role("heading", name="Your characters").wait_for()
            chat_route = "#/chat/" + quote(str(V1_CHAT), safe="")
            page.evaluate("route => location.hash = route", chat_route)
            buttons = page.get_by_role("toolbar", name="Quick replies")
            draft = page.get_by_role("textbox", name="Playing Winifred")

            def hide_before_validation(route):
                owner_app, = serving_apis
                old = owner_app.call("quick_replies.read", SCOPE)
                kept = [row for row in old["replies"] if row["id"] not in ("wait", "kept")]
                owner_app.call("quick_replies.save", {**SCOPE, "expected": old["expected"],
                                                     "replies": [*kept, {"id": "wait", "hidden": True}]})
                route.continue_()

            page.route(insert_route, hide_before_validation, times=1)
            buttons.get_by_role("button", name="Wait at door").click()
            expect(page.get_by_text("The quick reply changed.", exact=False)).to_be_visible()
            expect(draft).to_have_value("")

            def leave_while_waiting(route):
                answer = route.fetch()
                page.evaluate("location.hash = '#/home'")
                route.fulfill(response=answer)

            page.route(insert_route, leave_while_waiting, times=1)
            buttons.get_by_role("button", name="Look").click()
            expect(page).to_have_url(re.compile(r"#/home"))
            page.evaluate("route => location.hash = route", chat_route)
            expect(draft).to_have_value("")
        finally:
            page.close()


def test_missing_campaign_layer_withholds_inheritance_but_verified_absence_allows_it(tmp_path):
    from grimoire.import_v1.quick_reply_records import address
    from grimoire.import_v1.quick_reply_view import effective
    from grimoire.store.layout import manifest_parts
    from import_fixtures import ARCHIVE
    from store_helpers import OWNER

    env = Env(tmp_path)
    with closing(env.store):
        quick_reply_source(env.v1)
        (env.v1 / CAMPAIGN_FILE).unlink()
        env.rescan()
        env.plan().apply()
        present = effective(env.store, OWNER, V1_CHAT)
        assert [row["id"] for row in present["replies"]] == ["wait", "hide", "kept", "deferred"]
        env.store.root.joinpath(*manifest_parts(address(ARCHIVE, V1_CHAT.scope).source)).unlink()
        missing = effective(env.store, OWNER, V1_CHAT)
        assert missing["replies"] == []
        assert missing["campaign_status"] == "unavailable"


def test_campaign_selection_waits_for_the_world_review_and_keeps_local_replies(tmp_path):
    from grimoire.import_v1.catalog import Catalog
    from grimoire.import_v1.quick_reply_view import effective
    from image_fixtures import handle
    from import_fixtures import ARCHIVE
    from store_helpers import OWNER

    env = Env(tmp_path)
    with closing(env.store):
        quick_reply_source(env.v1)
        catalog = Catalog(env.store, home=env.home, environ={})
        inventory = catalog.refresh(env.v1, ARCHIVE)
        options = {"handle": handle(), "owner": OWNER}
        campaign = catalog.plan(ARCHIVE, inventory["generation"], {"campaigns": [CAMPAIGN_ID]}, **options)
        campaign.apply()
        view = effective(env.store, OWNER, V1_CHAT)
        assert [row["id"] for row in view["replies"]] == ["wait", "speak"]
        assert view["world_status"] == "unreviewed"
        assert not any(row["path"] == WORLD_FILE for row in campaign.review()["mapping"]["instruction_sources"])
        parent = catalog.plan(ARCHIVE, inventory["generation"], {"worlds": ["saltmarch"]}, **options)
        parent.apply()
        view = effective(env.store, OWNER, V1_CHAT)
        assert view["world_status"] is None
        assert [row["id"] for row in view["replies"]] == ["wait", "kept", "speak"]


def test_worldless_campaign_salvages_independent_entries_and_does_not_inherit(tmp_path, tagged):  # noqa: F811
    from grimoire.import_v1.quick_reply_view import effective
    from store_helpers import OWNER

    env = Env(tmp_path)
    with closing(env.store):
        quick_reply_source(env.v1)
        path = env.v1 / CAMPAIGN / "campaign.md"
        text = path.read_text(encoding="utf-8")
        path.write_text(re.sub(r"(?m)^world:.*\n", "", text), encoding="utf-8")
        replies = [{"id": "broken", "label": "Broken", "kind": "send"},
                   speech("local", "Local only", "The bell rings.")]
        write(env.v1, CAMPAIGN_FILE, json.dumps({"version": 1, "replies": replies}))
        expected = run_tagged(tagged, env, """
import json
from grimoire.store import quick_replies
print(json.dumps(quick_replies.effective('the-drowned-ledger')))
""")
        assert expected == replies[1:]
        env.rescan()
        plan = env.plan()
        plan.apply()
        assert effective(env.store, OWNER, V1_CHAT)["replies"] == expected
        assert any(row["reason"] == "unreadable_quick_reply" for row in plan.review()["unresolved"])


def test_case_variant_quick_reply_layer_matches_native_v1_lookup(tmp_path, tagged):  # noqa: F811
    from grimoire.import_v1.quick_reply_view import effective, original
    from import_fixtures import ARCHIVE
    from store_helpers import OWNER

    env = Env(tmp_path)
    with closing(env.store):
        quick_reply_source(env.v1)
        canonical = env.v1 / CAMPAIGN_FILE
        archive_path = f"{CAMPAIGN}/Quick_Replies.json"
        alias = canonical.rename(env.v1 / archive_path)
        expected = run_tagged(tagged, env, """
import json
from grimoire.store import quick_replies
print(json.dumps(quick_replies.effective('the-drowned-ledger')))
""")
        env.rescan()
        plan = env.plan()
        plan.apply()
        shown = effective(env.store, OWNER, V1_CHAT)
        if canonical.exists():
            assert shown["replies"] == [item for item in expected if item["kind"] == "send"]
        else:
            assert [item["id"] for item in expected] == ["wait", "hide", "kept", "deferred"]
            assert shown["campaign_status"] is None
            assert shown["replies"] == expected
            assert any(row["reason"] == "quick_replies_spelling_not_read" for row in plan.review()["unresolved"])
        saved, = [row for row in plan.review()["mapping"]["instruction_sources"] if row["path"] == archive_path]
        assert original(env.store, OWNER, str(V1_CHAT.scope), archive_path, saved["sha256"]) == alias.read_bytes()


def test_large_legacy_set_is_examined_at_its_native_size_and_preserves_more_than_50_rows(tmp_path):
    from grimoire.import_v1.quick_reply_view import effective
    from grimoire.store.jsonfmt import MAX_FILE_BYTES
    from store_helpers import OWNER

    env = Env(tmp_path)
    shortcuts = [speech(f"reply-{i}", f"Reply {i}", "I look at the quay.") for i in range(51)]
    raw = json.dumps({"version": 1, "replies": shortcuts}).encode() + b" " * MAX_FILE_BYTES
    with closing(env.store):
        write(env.v1, CAMPAIGN_FILE, raw)
        env.rescan()
        plan = env.plan()
        plan.apply()
        assert effective(env.store, OWNER, V1_CHAT)["replies"] == shortcuts
        assert not any(item["reason"] == "unreadable_quick_replies" for item in plan.review()["unresolved"])


def test_ambiguous_and_unrepresentable_rows_preserve_valid_siblings_and_raw_source(tmp_path, tagged):  # noqa: F811
    from grimoire.import_v1.quick_reply_view import effective, original
    from grimoire.store.jsonfmt import MAX_FILE_BYTES
    from import_fixtures import ARCHIVE
    from store_helpers import OWNER

    env = Env(tmp_path)
    known = speech("local", "Local reply", "I look at the quay.")
    long_roll = {"id": "wait", "kind": "roll", "label": "Saved roll", "notation": "d6" + " " * MAX_FILE_BYTES + "+1"}
    raw = ('{"version":1,"replies":[' + json.dumps(known) + ','
           '{"id":"hide","hidden":false,"hidden":true},'
           + json.dumps(long_roll) + ','
           '{"id":"repeated","kind":"plugin","arguments":{"note":"one","note":"two"}},'
           '{"id":"unreadable","kind":"plugin","value":NaN}]}').encode()
    with closing(env.store):
        quick_reply_source(env.v1)
        write(env.v1, CAMPAIGN_FILE, raw)
        expected = run_tagged(tagged, env, """
import json
from grimoire.store import quick_replies
print(json.dumps([row for row in quick_replies.effective('the-drowned-ledger') if row["kind"] == "send"]))
""")
        assert expected[-1] == known
        assert [row["id"] for row in expected] == ["kept", "deferred", "local"]
        env.rescan()
        plan = env.plan()
        plan.apply()
        assert effective(env.store, OWNER, V1_CHAT)["replies"] == expected
        reasons = [row["reason"] for row in plan.review()["unresolved"]]
        assert reasons.count("unreadable_quick_reply") == 1
        assert reasons.count("quick_reply_too_large") == 1
        assert reasons.count("quick_reply_fields_repeated") == 2
        row, = [item for item in plan.review()["mapping"]["instruction_sources"] if item["path"] == CAMPAIGN_FILE]
        assert original(env.store, OWNER, str(V1_CHAT.scope), CAMPAIGN_FILE, row["sha256"]) == raw
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        shown = app.call("quick_replies.read", SCOPE)
        assert shown["reserved"] == ["unreadable"]
        assert shown["masks"] == ["wait"]
        entries = [reply for reply in shown["replies"] if reply.get("kind") != "plugin"]
        with pytest.raises(ApiRefused, match="already reserves"):
            app.call("quick_replies.save", {**SCOPE, "expected": shown["expected"],
                                           "replies": [*entries, speech("unreadable", "Reuse", "No.")]})


def test_hide_pruning_waits_for_the_verified_parent_layer(tmp_path):
    from grimoire.import_v1.quick_reply_records import address
    from grimoire.store.layout import manifest_parts
    from import_fixtures import ARCHIVE, SALTMARCH

    root, _ = imported_library(tmp_path)
    world_head = root.joinpath(*manifest_parts(address(ARCHIVE, SALTMARCH).source))
    hidden = tmp_path / "world-head.json"
    world_head.rename(hidden)
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        prior = app.call("quick_replies.read", SCOPE)
        assert prior["world_status"] == "unavailable"
        replies = [row for row in prior["replies"] if row["id"] != "kept"] + [{"id": "absent", "hidden": True}]
        missing = app.call("quick_replies.save", {**SCOPE, "expected": prior["expected"], "replies": replies})
        assert {"hide", "absent"} == {row["id"] for row in missing["replies"] if row.get("hidden")}
    hidden.rename(world_head)
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        current = app.call("quick_replies.read", SCOPE)
        replies = [row for row in current["replies"] if row["id"] != "kept"]
        restored = app.call("quick_replies.save", {**SCOPE, "expected": current["expected"], "replies": replies})
        assert {"hide"} == {row["id"] for row in restored["replies"] if row.get("hidden")}
        assert "hide" not in [row["id"] for row in app.call("play.quick_replies", CHAT)["replies"]]


def test_review_and_repeat_import_report_separate_native_use_and_custody(tmp_path):
    from grimoire.import_v1 import plan_import, read_receipts
    from grimoire.import_v1.file_coverage import receipt_page
    from import_fixtures import ARCHIVE
    from store_helpers import OWNER

    env = Env(tmp_path)
    with closing(env.store):
        quick_reply_source(env.v1)
        inventory = env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        store, handle = device.api.store, device.api.owner_handle
        receipt = read_receipts(store, ARCHIVE)
        shown = receipt_page(store, receipt.report["file_coverage"], ARCHIVE, OWNER, path=CAMPAIGN_FILE)
        uses = {item["operation"]: item["status"] for item in shown["rows"][0]["uses"]}
        assert uses == {"read_quick_reply_original": "verified", "open_quick_replies": "verified",
                        "run_deferred_quick_replies": "pending"}
        app = AppApi(device.api)
        owner = app.call("quick_replies.read", SCOPE)
        kept = [row for row in owner["replies"] if row["id"] not in ("speak", "kept")]
        edited = app.call("quick_replies.save", {**SCOPE, "expected": owner["expected"], "replies": kept})
        updated = {"version": 1, "replies": [speech("speak", "Restored?", "An upstream edit.", "send")]}
        write(env.v1, CAMPAIGN_FILE, json.dumps(updated))
        inventory = env.rescan()
        retry = plan_import(store, env.v1, inventory, handle=handle, owner=OWNER, home=env.home, environ={})
        retry.apply()
        current = app.call("quick_replies.read", SCOPE)
        assert edited["replies"] == current["replies"]
        assert len(current["editions"]) == 2
        assert "speak" not in [row["id"] for row in app.call("play.quick_replies", CHAT)["replies"]]
        assert any(row["reason"] == "v1_changed" for row in retry.review()["unresolved"])


@pytest.mark.parametrize("outcome", ("clean", "conflicting-sets", "forked-chat"))
def test_paired_receiver_can_play_and_edit_its_reviewed_set_offline(tmp_path, outcome):
    from grimoire.import_v1.catalog import Catalog
    from import_fixtures import ARCHIVE, build_two_npc_library
    from peersync_helpers import DESKTOP, PHONE, Device as PairDevice, paired
    from store_helpers import OWNER
    from test_peersync_v1_authored import exchange

    desktop, phone, _ = paired(tmp_path)
    with closing(desktop), closing(phone):
        v1 = build_two_npc_library(tmp_path / "v1")
        quick_reply_source(v1)
        home = tmp_path / "review"
        home.mkdir()
        catalog = Catalog(desktop.store, home=home, environ={})
        inventory = catalog.refresh(v1, ARCHIVE)
        plan = catalog.plan(ARCHIVE, inventory["generation"], {"whole_library": True}, handle=desktop.handle, owner=OWNER)
        v1.rename(tmp_path / "offline")
        plan.apply()
        assert exchange(desktop, phone).status == "synced"
    with Device(tmp_path / PHONE, runtime=False) as receiver:
        receiver("continue", **CHAT)
        app = AppApi(receiver.api)
        menu = app.call("play.quick_replies", CHAT)
        accepted = app.call("play.quick_reply_send", {**CHAT, "expected": menu["revision"], "shortcut": "speak",
                                                     "activation": "phone"})
        assert accepted["posted"]
        edited = app.call("quick_replies.read", SCOPE)
        changes = [row for row in edited["replies"] if row["id"] != "kept"]
        changes[0]["label"] = "Wait on the phone"
        app.call("quick_replies.save", {**SCOPE, "expected": edited["expected"], "replies": changes})
    if outcome != "clean":
        with Device(tmp_path / DESKTOP, runtime=False) as desktop:
            app = AppApi(desktop.api)
            if outcome == "conflicting-sets":
                shown = app.call("quick_replies.read", SCOPE)
                changes = [row for row in shown["replies"] if row["id"] != "kept"]
                changes[0]["label"] = "Wait on the desktop"
                app.call("quick_replies.save", {**SCOPE, "expected": shown["expected"], "replies": changes})
            else:
                desktop("continue", **CHAT)
                desktop("post", **CHAT, text="The crew pulls up the plank.")
    with closing(PairDevice.reopen(tmp_path, DESKTOP)) as desktop, closing(PairDevice.reopen(tmp_path, PHONE)) as phone:
        report = exchange(desktop, phone)
        if outcome != "conflicting-sets":
            assert report.status == "synced"
    with Device(tmp_path / DESKTOP, runtime=False) as desktop:
        app = AppApi(desktop.api)
        menu = app.call("play.quick_replies", CHAT)
        if outcome == "conflicting-sets":
            assert menu["campaign_status"] == "conflicted" and menu["replies"] == []
            assert not app.call("quick_replies.read", SCOPE)["editable"]
        else:
            assert menu["replies"][0]["label"] == "Wait on the phone"
        if outcome == "forked-chat":
            with pytest.raises(ApiRefused) as refused:
                app.call("play.quick_reply_send", {**CHAT, "expected": menu["revision"], "shortcut": "speak",
                                                  "activation": "fork"})
            assert refused.value.reason == "turn_fork"
            assert not desktop.prompts()
            return
        turn, = desktop.api.runner.scenes.turns(V1_CHAT).turns
        assert turn.record.posts[0].text == "May we enter?"


def test_interrupted_quick_reply_publication_recovers_only_the_approved_set(tmp_path, monkeypatch):
    from pathlib import Path

    from grimoire.import_v1 import read_receipts
    from grimoire.import_v1.quick_reply_records import address
    from grimoire.import_v1.quick_reply_view import effective
    from grimoire.store import LibraryStore, PendingRecovery
    from grimoire.store.layout import manifest_parts
    from import_fixtures import ARCHIVE, build_two_npc_library
    from review_fixtures import Desk, secured
    from store_helpers import OWNER

    v1 = build_two_npc_library(tmp_path / "v1")
    quick_reply_source(v1)
    before = tree_digest(v1)
    root = secured(tmp_path / "lib")
    layer = root.joinpath(*manifest_parts(address(ARCHIVE, V1_CHAT.scope).source))
    with Desk(root, home=tmp_path) as desk:
        inventory = desk("v1.catalog_refresh", archive_id=ARCHIVE, source=str(v1))
        review = desk("v1.catalog_preview", archive_id=ARCHIVE, generation=inventory["generation"],
                      selection={"whole_library": True})
        approval = {"proposal": review["proposal"], "digest": review["digest"]}
        operations = desk.store._access.ops
        replace = operations.replace

        class Interrupted(BaseException):
            pass

        def interrupt(source, destination):
            replace(source, destination)
            if Path(source).name.startswith("rec") and Path(destination) == layer:
                raise Interrupted

        monkeypatch.setattr(operations, "replace", interrupt)
        with pytest.raises(Interrupted):
            desk("proposal.apply", **approval)
        with LibraryStore.open(root, writable=False) as reader, pytest.raises(PendingRecovery):
            effective(reader, OWNER, V1_CHAT)
    with Desk(root, home=tmp_path) as desk:
        status = desk("v1.status", operation_id=approval["proposal"])
        assert status["state"] == "applied"
        assert desk("proposal.apply", **approval)["result"]["receipt"] == status["receipt"]
        assert read_receipts(desk.store, ARCHIVE).run == 1
        assert [row["id"] for row in effective(desk.store, OWNER, V1_CHAT)["replies"]] == ["wait", "kept", "speak"]
    assert tree_digest(v1) == before
