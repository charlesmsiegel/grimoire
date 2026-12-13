"""A reviewed V1 chronicle and timeline have their own V2 owner reads."""
import base64
import json
import re
from contextlib import closing

import pytest
from grimoire.app.appapi import AppApi
from grimoire.textapi import ApiRefused
from import_fixtures import CAMPAIGN_ID, Env
from scene_fixtures import MARA, V1_CHAT, say, secure
from test_v1_catalog_browser import browser, serve  # noqa: F401
from test_v1_portrayal_release import run_tagged, tagged  # noqa: F401
from textapi_fixtures import Device
from v1_fixture import CAMPAIGN, SID, tree_digest, write

CHRONICLE = f"{CAMPAIGN}/chronicle.json"
TIMELINE = f"{CAMPAIGN}/timeline.md"
ARGS = {"campaign": CAMPAIGN_ID, "audience": "director"}
ORPHAN = "000--old-quay"
RECAP = {
    SID: {"id": SID, "one_line": "A boat comes alongside.", "summary": "A silver inlet appeared in the fog.",
          "keywords": ["boat", "silver inlet"], "cast": ["characters/mara"], "location": "The headland",
          "date": "Autumn 12", "absorbed": "2026-07-01T00:00:00Z"},
    ORPHAN: {"id": ORPHAN, "one_line": "", "summary": "The crew found a brass compass.",
             "keywords": ["brass", "compass"], "cast": [], "location": "", "date": "", "absorbed": ""},
}
LOG = "# Timeline\r\n\r\n- **Autumn 11** A brass compass vanished.\r\n- A tidal chart was found.\r\n"


def chronicle_source(root):
    write(root, CHRONICLE, json.dumps(RECAP, indent=2))
    write(root, TIMELINE, LOG)


def test_chronicle_native_sources_cannot_be_used_as_user_archive_ids():
    from grimoire.core.identity import ScopeRef, validate_segment
    from grimoire.import_v1._plan import receipt_source
    from grimoire.import_v1.chronicle_records import campaign_index, recap_address

    scope = ScopeRef(CAMPAIGN_ID)
    for kind, ref in (("chronicle", campaign_index("fixture", scope)), ("recap", recap_address("fixture", scope, SID))):
        former_archive_id = kind + "-" + ref.source.split(":")[-1]
        validate_segment(former_archive_id, "archive id")
        assert ref.source != receipt_source(former_archive_id)


def test_director_recaps_and_log_use_tagged_values_after_v1_is_disconnected(tmp_path, tagged):  # noqa: F811
    env = Env(tmp_path)
    with closing(env.store):
        chronicle_source(env.v1)
        compared = run_tagged(tagged, env, """
import json
from grimoire.store import chronicle, search
cid = 'the-drowned-ledger'
rows = chronicle.page(cid, 20)
older = chronicle.page(cid, 1, offset=1)
hits = search.search('brass compass', scope='campaign', root=cid, kinds=('chronicle', 'timeline'))
sid = rows[-1]['id']
assert chronicle.set_line(cid, sid, ' A second boat comes alongside. ', ' Autumn 14 ')
corrected, = chronicle.page(cid, 1)
assert chronicle.set_line(cid, sid, rows[-1]['one_line'], rows[-1]['date'])
print(json.dumps({'rows': rows, 'older': older, 'corrected': corrected, 'search_total': hits['total']}))
""")
        assert compared["search_total"] == 2
        env.rescan()
        before = tree_digest(env.v1)
        plan = env.plan()
        offline = env.v1.rename(tmp_path / "offline")
        plan.apply()
        assert tree_digest(offline) == before
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        result = app.call("chronicle.imported_history", ARGS)
        rows = result["recaps"]
        assert [row["original"] for row in rows] == compared["rows"]
        assert rows[0]["id"] == ORPHAN and rows[0]["chat"] is None
        assert rows[1]["id"] == SID and rows[1]["chat"].startswith(f"campaign:{CAMPAIGN_ID}#chat/")
        older = app.call("chronicle.imported_history", {**ARGS, "limit": 1, "offset": 1})
        assert [row["original"] for row in older["recaps"]] == compared["older"]
        corrected = app.call("chronicle.correct_imported_recap", {**ARGS, "scene": SID, "expected": rows[1]["expected"],
                             "one_line": " A second boat comes alongside. ", "date": " Autumn 14 "})
        assert corrected["current"] == compared["corrected"]
        search = app.call("chronicle.imported_history", {**ARGS, "query": "Brass Compass"})
        assert search["matches"]["total"] == compared["search_total"]
        assert [match["kind"] for match in search["matches"]["rows"]] == ["chronicle", "timeline"]
        assert search["matches"]["rows"][-1]["line"] == 3
        assert app.call("chronicle.imported_history", {**ARGS, "query": '"brass  compass"'})["matches"]["total"] == 2
        assert app.call("chronicle.imported_history", {**ARGS, "query": "not a match"})["matches"]["total"] == 0
        source = app.call("chronicle.imported_original", {**ARGS, "family": "search_timeline_source"})
        assert base64.b64decode(source["original"]) == LOG.encode()


def test_director_correction_and_search_use_the_actual_chronicle_page(tmp_path, browser, monkeypatch):  # noqa: F811
    from playwright.sync_api import expect

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "browser-local"))
    env = Env(tmp_path)
    with closing(env.store):
        chronicle_source(env.v1)
        env.rescan()
        plan = env.plan()
        env.v1.rename(tmp_path / "unplugged")
        plan.apply()
        root = env.store.root
    secure(root)
    with serve(root) as url:
        page = browser.new_page()
        try:
            page.goto(url)
            page.get_by_role("heading", name="Your characters").wait_for()
            route = "#/chronicle/" + CAMPAIGN_ID
            page.evaluate("route => location.hash = route", route + "?audience=director")
            expect(page.get_by_role("heading", name="Imported chronicle")).to_be_visible()
            page.get_by_text(RECAP[SID]["one_line"], exact=True).click()
            page.get_by_text("Correct recap", exact=True).last.click()
            page.get_by_role("textbox", name="One-line recap").last.fill(" A second boat comes alongside. ")
            with page.expect_response(lambda response: response.url.endswith("/api/chronicle.correct_imported_recap")) as saved:
                page.get_by_role("button", name="Save recap").last.click()
            assert saved.value.ok
            expect(page.get_by_text("A second boat comes alongside.", exact=True)).to_be_visible()
            page.get_by_role("textbox", name="Find in imported history").fill("brass compass")
            page.get_by_role("button", name="Search imported history").click()
            expect(page.get_by_text("Timeline, line 3", exact=True)).to_be_visible()
            page.get_by_role("button", name="Open recap", exact=True).click()
            result = page.get_by_role("listitem").filter(has=page.get_by_role("button", name="Open recap", exact=True))
            expect(result.get_by_text("Original scene unavailable", exact=True)).to_be_visible()
            page.get_by_role("button", name="Open original timeline.md").click()
            with page.expect_download() as saved_file:
                page.get_by_role("link", name="Download timeline.md").click()
            assert saved_file.value.path().read_bytes() == LOG.encode()
            page.get_by_text("A second boat comes alongside.", exact=True).click()
            page.get_by_role("link", name="Open scene", exact=True).click()
            expect(page).to_have_url(re.compile(r"#/chat/"))
            page.evaluate("route => location.hash = route", route + "?audience=table")
            expect(page.get_by_text("A second boat comes alongside.", exact=True)).to_have_count(0)
        finally:
            page.close()
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        recap = app.call("chronicle.imported_history", ARGS)["recaps"][-1]
        assert recap["current"]["absorbed"] == RECAP[SID]["absorbed"]
        assert recap["current"]["summary"] == RECAP[SID]["summary"]
        with pytest.raises(ApiRefused, match="director"):
            app.call("chronicle.imported_history", {**ARGS, "audience": "table"})


def test_timeline_editions_replace_current_hits_and_retain_previous_originals(tmp_path):
    from hashlib import sha256

    from grimoire.core.identity import ScopeRef
    from grimoire.import_v1.chronicle_view import original, view
    from store_helpers import OWNER

    env = Env(tmp_path)
    scope = ScopeRef(CAMPAIGN_ID)
    second = "# Revised log\n- A brass compass vanished.\n\n- Silver chart.\n"
    with closing(env.store):
        chronicle_source(env.v1)
        env.rescan()
        env.plan().apply()
        for content, expected_line in ((LOG, 3), (second, 2), (LOG, 3)):
            write(env.v1, TIMELINE, content)
            env.rescan()
            env.plan().apply()
            current = view(env.store, OWNER, scope, query="brass compass")
            timeline, = [row for row in current["matches"]["rows"] if row["kind"] == "timeline"]
            assert timeline["line"] == expected_line
            assert timeline["source"]["path"] == TIMELINE
            assert timeline["source"]["sha256"] == sha256(content.encode()).hexdigest()
            assert not env.plan().review()["writes"]
        for content in (LOG, second):
            digest = sha256(content.encode()).hexdigest()
            file, raw = original(env.store, OWNER, scope, "search_timeline_source", edition=digest)
            assert file.sha256 == digest and raw == content.encode()


def test_timeline_pages_fit_a_windows_library_root_longer_than_the_default(tmp_path):
    from grimoire.core.identity import ScopeRef
    from grimoire.import_v1.chronicle_view import view
    from store_helpers import OWNER

    nested = tmp_path / ("x" * max(1, 103 - len(str(tmp_path)) - len("/v2") - 1))
    nested.mkdir()
    env = Env(nested)
    with closing(env.store):
        assert len(str(env.store.root)) >= 103
        chronicle_source(env.v1)
        env.rescan()
        env.plan().apply()
        shown = view(env.store, OWNER, ScopeRef(CAMPAIGN_ID), query="brass compass")
        assert [row["line"] for row in shown["matches"]["rows"] if row["kind"] == "timeline"] == [3]


def test_repeat_review_keeps_a_local_recap_correction_and_approved_scene_link(tmp_path):
    from grimoire.core.identity import ScopeRef
    from grimoire.import_v1.chronicle_view import correct, view
    from image_fixtures import handle
    from store_helpers import OWNER

    env = Env(tmp_path)
    scope = ScopeRef(CAMPAIGN_ID)
    with closing(env.store):
        chronicle_source(env.v1)
        env.rescan()
        env.plan().apply()
        row = view(env.store, OWNER, scope)["recaps"][-1]
        edited = correct(env.store, handle(), OWNER, scope, SID, row["expected"], {"date": " Autumn 14 "})
        assert edited["current"]["date"] == "Autumn 14"
        changed_source = {**RECAP, SID: {**RECAP[SID], "date": "Autumn 15", "summary": "An upstream correction."}}
        write(env.v1, CHRONICLE, json.dumps(changed_source))
        env.rescan()
        plan = env.plan()
        plan.apply()
        current = view(env.store, OWNER, scope)["recaps"][-1]
        assert current == edited
        assert current["chat"] == row["chat"]
        assert any(item["reason"] == "v1_changed" for item in plan.review()["unresolved"])


def test_recap_stays_readable_when_its_original_scene_coordinate_changes(tmp_path):
    from dataclasses import replace

    from grimoire.core.identity import ScopeRef
    from grimoire.import_v1.chronicle_view import view
    from grimoire.play.historical_pages import history_record
    from grimoire.recovered_history import recovered_chat_to_payload
    from grimoire.store.jsonfmt import thaw
    from grimoire.store.layout import address_parts
    from image_fixtures import handle
    from store_helpers import OWNER

    env = Env(tmp_path)
    with closing(env.store):
        chronicle_source(env.v1)
        env.rescan()
        env.plan().apply()
        scope = ScopeRef(CAMPAIGN_ID)
        assert view(env.store, OWNER, scope)["recaps"][-1]["chat"] == str(V1_CHAT)
        stored = env.store.read(V1_CHAT)
        history = history_record(stored.record, V1_CHAT)
        changed = replace(history, source=replace(history.source, sha256="f" * 64))
        payload = thaw(stored.record.payload)
        payload["v1_history"] = recovered_chat_to_payload(changed)
        tx = env.store.transaction()
        tx.put(replace(stored.record, payload=payload), stored.etag)
        tx.commit(handle())
        row = view(env.store, OWNER, scope)["recaps"][-1]
        assert row["chat"] is None
        assert row["current"] == RECAP[SID]
        env.store.root.joinpath(*address_parts(V1_CHAT)).write_bytes(b"broken chat")
        shown = view(env.store, OWNER, scope, query="silver inlet")
        assert shown["unavailable"] == []
        assert shown["matches"]["total"] == 1
        assert shown["matches"]["rows"][0]["chat"] is None


def test_chronicle_above_the_native_file_limit_still_reads_independent_rows():
    from grimoire.import_v1.chronicle_records import read_recaps
    from grimoire.store.jsonfmt import MAX_FILE_BYTES

    raw = json.dumps(RECAP).encode()
    rows, rejected = read_recaps(b" " * MAX_FILE_BYTES + raw)
    assert rows == RECAP
    assert rejected == {}


def test_repeated_recap_coordinates_do_not_hide_an_unrelated_recap(tmp_path):
    from grimoire.core.identity import ScopeRef
    from grimoire.import_v1.chronicle_view import original, view
    from store_helpers import OWNER

    env = Env(tmp_path)
    scope = ScopeRef(CAMPAIGN_ID)
    duplicated = (json.dumps(RECAP)[:-1] + ", " + json.dumps({SID: RECAP[SID]})[1:]).encode()
    with closing(env.store):
        chronicle_source(env.v1)
        (env.v1 / CHRONICLE).write_bytes(duplicated)
        env.rescan()
        plan = env.plan()
        plan.apply()
        assert any(row["reason"] == "chronicle_scene_id_repeated" for row in plan.review()["unresolved"])
        result = view(env.store, OWNER, scope, query="brass compass")
        assert [row["id"] for row in result["recaps"]] == [ORPHAN]
        assert original(env.store, OWNER, scope, "chronicle_source")[1] == duplicated


def test_unrepresentable_recap_values_leave_the_valid_recap_and_timeline_usable(tmp_path):
    from grimoire.core.identity import ScopeRef
    from grimoire.import_v1.chronicle_view import original, view
    from store_helpers import OWNER

    env = Env(tmp_path)
    scope = ScopeRef(CAMPAIGN_ID)
    bad = {**RECAP, SID: {**RECAP[SID], "extra": float("nan")},
           "another": {"id": "another", "summary": "\ud800"}, "\ud800": {"id": "\ud800"}}
    malformed = json.dumps(bad).encode()
    with closing(env.store):
        chronicle_source(env.v1)
        (env.v1 / CHRONICLE).write_bytes(malformed)
        env.rescan()
        plan = env.plan()
        plan.apply()
        failures = [row for row in plan.review()["unresolved"] if row["reason"] == "chronicle_fields_unreadable"]
        assert len(failures) == 3
        current = view(env.store, OWNER, scope, query="brass compass")
        assert [row["id"] for row in current["recaps"]] == [ORPHAN]
        assert current["matches"]["total"] == 2
        assert original(env.store, OWNER, scope, "chronicle_source")[1] == malformed


def test_adding_a_chronicle_to_a_played_v2_scene_preserves_history_and_turn_files(tmp_path):
    from grimoire.import_v1 import plan_import
    from grimoire.store.layout import address_parts
    from store_helpers import OWNER

    env = Env(tmp_path)
    with closing(env.store):
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, [say("The watch responds.")]) as device:
        app = AppApi(device.api)
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        device("post", chat=chat, text="I call from the quay.")
        device("generate", chat=chat, speakers=[str(MARA)])
        store = device.api.store
        records = set(store.chat_transcript(V1_CHAT).records) | set(store.campaign_turns(CAMPAIGN_ID).records)
        snapshot = {ref: store.read_exact("/".join(address_parts(ref))) for ref in records}
        assert snapshot and all(value is not None for value in snapshot.values())
        chronicle_source(env.v1)
        inventory = env.rescan()
        plan = plan_import(store, env.v1, inventory, handle=device.api.owner_handle, owner=OWNER,
                           home=env.home, environ={})
        plan.apply()
        row = app.call("chronicle.imported_history", ARGS)["recaps"][-1]
        assert row["chat"] == chat
        app.call("chronicle.correct_imported_recap",
                 {**ARGS, "scene": SID, "expected": row["expected"], "one_line": "The watch returns."})
        assert snapshot == {ref: store.read_exact("/".join(address_parts(ref))) for ref in records}
        assert set(store.chat_transcript(V1_CHAT).records) | set(store.campaign_turns(CAMPAIGN_ID).records) == records


def test_same_scene_id_maps_to_each_campaigns_own_history(tmp_path):
    from shutil import copytree

    from grimoire.core.identity import ChatRef, ScopeRef
    from grimoire.import_v1.chronicle_view import view
    from store_helpers import OWNER

    env = Env(tmp_path)
    with closing(env.store):
        chronicle_source(env.v1)
        other = "the-flooded-quay"
        copytree(env.v1 / CAMPAIGN, env.v1 / "campaigns" / other)
        env.rescan()
        env.plan().apply()
        for campaign in (CAMPAIGN_ID, other):
            scope = ScopeRef(campaign)
            shown = view(env.store, OWNER, scope)
            row, = [row for row in shown["recaps"] if row["id"] == SID]
            assert ChatRef.parse(row["chat"]).scope == scope


def test_changed_chronicle_source_requires_review_and_malformed_rows_stay_isolated(tmp_path):
    from grimoire.core.identity import ScopeRef
    from grimoire.import_v1.chronicle_view import original, view
    from grimoire.migrate_v1 import ManifestMismatch
    from store_helpers import OWNER

    env = Env(tmp_path)
    scope = ScopeRef(CAMPAIGN_ID)
    with closing(env.store):
        chronicle_source(env.v1)
        env.rescan()
        before = env.v2()
        malformed = {**RECAP, SID: {**RECAP[SID], "id": "different-scene"}}
        write(env.v1, CHRONICLE, json.dumps(malformed))
        with pytest.raises(ManifestMismatch):
            env.plan()
        assert env.v2() == before
        invalid_timeline = b"- A line with invalid UTF-8 \xff\n"
        (env.v1 / TIMELINE).write_bytes(invalid_timeline)
        env.rescan()
        reviewed = env.plan()
        reviewed.apply()
        issues = {row["reason"] for row in reviewed.review()["unresolved"]}
        assert {"chronicle_scene_id_unverified", "timeline_unreadable"} <= issues
        shown = view(env.store, OWNER, scope)
        assert [row["id"] for row in shown["recaps"]] == [ORPHAN]
        assert shown["timeline_source"] is None
        assert original(env.store, OWNER, scope, "search_timeline_source")[1] == invalid_timeline


def test_scoped_decline_does_not_import_shared_chronicle_text_or_originals(tmp_path):
    from dataclasses import replace

    from grimoire.core.identity import ScopeRef
    from grimoire.import_v1 import Selection
    from grimoire.import_v1.chronicle_view import view
    from import_fixtures import ARCHIVE
    from store_helpers import OWNER

    env = Env(tmp_path)
    with closing(env.store):
        chronicle_source(env.v1)
        env.rescan()
        skip = frozenset({f"v1:{ARCHIVE}:{CAMPAIGN}/scenes/{SID}.md"})
        chosen = replace(Selection.proposed(env.manifest), skip=skip)
        plan = env.plan(chosen)
        planned = plan.review()
        assert not planned["mapping"].get("chronicle_admissions")
        assert not any(row["path"] in (CHRONICLE, TIMELINE) for row in planned["mapping"].get("instruction_sources", ()))
        plan.apply()
        assert view(env.store, OWNER, ScopeRef(CAMPAIGN_ID)) is None
        assert sum(item["reason"] == "whole_file_excluded_by_selection" for item in planned["unresolved"]) == 2


def test_director_chronicle_text_stays_out_of_actor_recall_and_provider_wire(tmp_path):
    from test_v1_play_state_wire import prompts

    env = Env(tmp_path)
    with closing(env.store):
        chronicle_source(env.v1)
        env.rescan()
        plan = env.plan()
        env.v1.rename(tmp_path / "offline")
        plan.apply()
        root = env.store.root
    secure(root)
    with Device(root, [say("Mara waits.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        device("post", chat=chat, text="What happened?")
        inspected = json.dumps(device.api.runner.inspect_context(V1_CHAT, MARA))
        device("generate", chat=chat, speakers=[str(MARA)])
        sent, = prompts(device)
        review = json.dumps(AppApi(device.api).call("table.review", {"chat": chat}))
        for context in (inspected, sent):
            assert "The door opens." in context
        for context in (inspected, sent, review):
            assert "A silver inlet appeared in the fog." not in context
            assert "A brass compass vanished." not in context


def test_case_variant_keeps_its_exact_original_and_native_recaps(tmp_path):
    from grimoire.core.identity import ScopeRef
    from grimoire.import_v1.chronicle_view import original, view
    from store_helpers import OWNER

    env = Env(tmp_path)
    name = f"{CAMPAIGN}/Chronicle.JSON"
    content = json.dumps(RECAP)
    scope = ScopeRef(CAMPAIGN_ID)
    with closing(env.store):
        write(env.v1, name, content)
        env.rescan()
        env.plan().apply()
        assert view(env.store, OWNER, scope)["recap_total"] == 2
        source, raw = original(env.store, OWNER, scope, "chronicle_source")
        assert source.path == name and raw == content.encode()


def test_a_removed_v1_file_and_a_missing_recap_head_leave_other_history_readable(tmp_path):
    from dataclasses import replace

    from grimoire.core.identity import ScopeRef
    from grimoire.import_v1.chronicle_records import recap_address
    from grimoire.import_v1.chronicle_view import view
    from image_fixtures import handle
    from import_fixtures import ARCHIVE
    from store_helpers import OWNER

    env = Env(tmp_path)
    scope = ScopeRef(CAMPAIGN_ID)
    with closing(env.store):
        chronicle_source(env.v1)
        env.rescan()
        env.plan().apply()
        (env.v1 / CHRONICLE).unlink()
        env.rescan()
        updated = env.plan()
        assert {"legacy_id": f"v1:{ARCHIVE}:{CHRONICLE}", "reason": "chronicle_source_removed"} in updated.review()["unresolved"]
        updated.apply()
        assert view(env.store, OWNER, scope)["recap_total"] == 2

        stored = env.store.read_source(recap_address(ARCHIVE, scope, SID).source)
        transaction = env.store.transaction()
        transaction.put(replace(stored.manifest, heads={}), stored.etag)
        transaction.commit(handle())
        current = view(env.store, OWNER, scope, query="brass compass")
        assert current["unavailable"] == [SID]
        assert [row["id"] for row in current["recaps"]] == [ORPHAN]
        assert current["matches"]["total"] == 2


@pytest.mark.parametrize("missing_receipt_only", (False, True))
def test_a_missing_campaign_admission_leaves_the_reviewed_originals_downloadable(tmp_path, missing_receipt_only):
    from dataclasses import replace

    from grimoire.core.identity import ScopeRef
    from grimoire.import_v1.chronicle_records import campaign_index
    from grimoire.import_v1.chronicle_view import original, view
    from image_fixtures import handle
    from import_fixtures import ARCHIVE
    from store_helpers import OWNER

    env = Env(tmp_path)
    scope = ScopeRef(CAMPAIGN_ID)
    with closing(env.store):
        chronicle_source(env.v1)
        env.rescan()
        env.plan().apply()
        stored = env.store.read_source(campaign_index(ARCHIVE, scope).source)
        transaction = env.store.transaction()
        remaining = {key: value for key, value in stored.manifest.heads.items()
                     if missing_receipt_only and key != "admission-receipt/receipt"}
        transaction.put(replace(stored.manifest, heads=remaining), stored.etag)
        transaction.commit(handle())
        shown = view(env.store, OWNER, scope)
        assert shown["unavailable"] == ["current chronicle admission"]
        assert shown["recaps"] == []
        assert {row["path"] for row in shown["editions"]} == {CHRONICLE, TIMELINE}
        _, raw = original(env.store, OWNER, scope, "search_timeline_source")
        assert raw == LOG.encode()
