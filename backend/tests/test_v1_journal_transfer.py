"""Released V1 journal reading through the V2 owner's normal Chronicle operation."""
import base64
import json
import shutil
from contextlib import closing
from dataclasses import replace

import pytest
from grimoire.app.appapi import AppApi
from grimoire.import_v1 import Selection, plan_import, read_receipts
from grimoire.import_v1.file_coverage import receipt_page
from grimoire.textapi import ApiRefused
from import_fixtures import ARCHIVE, CAMPAIGN_ID, Env, build_two_npc_library, reviewed_manifest
from review_fixtures import Desk, secured
from scene_fixtures import MARA, V1_CHAT, say, secure
from store_helpers import OWNER
from test_v1_catalog_browser import browser, serve  # noqa: F401
from test_v1_play_state_wire import prompts, scenario
from test_v1_portrayal_release import run_tagged, tagged  # noqa: F401
from textapi_fixtures import Device
from v1_fixture import CAMPAIGN, SID, tree_digest, write

JOURNAL = f"{CAMPAIGN}/journal.json"
ARGS = {"campaign": CAMPAIGN_ID, "audience": "director"}
ARCHIVE_CANARY = '<script>window.journalRan = true</script> A confidential journal witness.'


def journal_source(root, *, rows=104, extra="", value="A revised harbor duty."):
    entries = [{"id": f"j{i}", "ts": "2026-07-01T00:00:00Z", "kind": "lore", "field": "body",
                "label": f"Harbor duty {i}", "source": "manual", "scene": "" if i % 2 else SID,
                "ref": {"kind": "lore", "id": "harbor-guard"}, "before": value + extra,
                "after": value + extra, "why": "The original writer kept an audit only.", "undo": None}
               for i in range(1, rows + 1)]
    if entries:
        entries[-1]["after"] = ARCHIVE_CANARY + extra
    write(root, JOURNAL, json.dumps({"entries": entries, "seq": rows}, indent=2))


def _library(tmp_path, *, rows=104, extra="", with_reversal=False):
    env = Env(tmp_path)
    with closing(env.store):
        journal_source(env.v1, rows=rows, extra=extra)
        if with_reversal:
            document = json.loads((env.v1 / JOURNAL).read_text(encoding="utf-8"))
            original, reversal = document["entries"][1], document["entries"][-1]
            original["undone"] = {"by": reversal["id"], "ts": reversal["ts"]}
            reversal.update(source="undo", reverted=original["id"])
            document["entries"][-2]["undone"] = {"by": "absent-reversal", "ts": reversal["ts"]}
            write(env.v1, JOURNAL, json.dumps(document, indent=2))
        raw = (env.v1 / JOURNAL).read_bytes()
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    return root, raw


def test_tagged_journal_preserves_its_latest_object_slots_and_reversal(tmp_path, tagged):  # noqa: F811
    env = Env(tmp_path)
    with closing(env.store):
        expected = run_tagged(tagged, env, """
import json, sys
from pathlib import Path
from grimoire.routes.campaigns._sync import get_journal
from grimoire.store import entities, journal, undo
from grimoire.store.campaigns.paths import campaign_root
cid = sys.argv[2]
root = campaign_root(cid)
eid = entities.create_entity(root, "lore", "Harbour law", "The boats pay nothing.")
ref = {"kind": "lore", "id": eid}
target = {"w": "entity", **ref, "field": "body"}
journal.append(cid, [
    {"scene": "", "source": "absorb", "kind": "lore", "ref": ref, "field": "body",
     "label": "Harbour law", "before": "Former text", "after": f"Version {i}", "undo": None}
    for i in range(104)
])
with undo.journalled(cid, target, kind="lore", ref=ref, field="body", label="Harbour law"):
    entities.update_entity(root, "lore", eid, body="The boats pay one coin.")
changed = journal.read(cid)[-1]
reversal = undo.undo(cid, changed["id"])
path = root / "journal.json"
document = json.loads(path.read_text(encoding="utf-8"))
for offset, entry in enumerate(document["entries"][:6]):
    entry["ts"] = f"2026-07-0{6-offset}T00:00:00Z"
document["entries"].insert(7, "this is not a V1 object slot")
document["entries"][20]["after"] = {"malformed": "uses an existing object slot"}
path.write_text(json.dumps(document), encoding="utf-8")
print(json.dumps({"rows": get_journal(cid), "reversal": reversal["id"], "original": changed["id"]}))
""")
        env.rescan()
        before = tree_digest(env.v1)
        reviewed = env.plan()
        offline = env.v1.rename(tmp_path / "offline")
        reviewed.apply()
        assert tree_digest(offline) == before
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        result = AppApi(device.api).call("chronicle.imported_journal", ARGS)
        rows = result["rows"]
        assert len(rows) == len(expected["rows"]) == 100
        assert [row["id"] for row in rows] == [row["id"] for row in expected["rows"]]
        assert rows[0]["id"] == expected["reversal"] and rows[1]["id"] == expected["original"]
        assert rows[0]["reversal_of"] == rows[1]["slot"]
        assert rows[1]["reversed_by"] == rows[0]["slot"]
        assert rows[0]["before"] == "The boats pay one coin."
        assert rows[0]["after"] == "The boats pay nothing."
        assert rows[0]["scene"] == ""
        assert result["object_count"] == 106
        assert result["skipped_positions"] == [8]
        assert any("after" in row["problems"] for row in rows)
        files = read_receipts(device.api.store, ARCHIVE).report["file_coverage"]
        supported, = receipt_page(device.api.store, files, ARCHIVE, OWNER, path=JOURNAL)["rows"]
        coverage = {use["operation"]: use["status"] for use in supported["uses"]}
        assert coverage == {"read_journal": "partial", "read_journal_original": "verified",
                            "link_journal_targets": "pending", "undo_journal_change": "pending"}


def test_chronicle_browser_pages_downloads_and_displays_imported_markup_as_text(tmp_path, browser):  # noqa: F811
    from playwright.sync_api import expect

    root, raw = _library(tmp_path, with_reversal=True)
    with serve(root) as url:
        page = browser.new_page(accept_downloads=True)
        try:
            page.goto(url)
            page.get_by_role("heading", name="Your characters").wait_for()
            page.evaluate("(campaign) => location.hash = '#/chronicle/' + campaign", CAMPAIGN_ID)
            expect(page.get_by_text("Imported change journal", exact=True)).to_have_count(0)
            page.get_by_text("Director view", exact=True).click()
            page.get_by_text("Imported change journal", exact=True).click()
            panel = page.locator("details").filter(has=page.locator("summary", has_text="Imported change journal")).first
            expect(panel.get_by_text("j104 · Harbor duty 104", exact=True)).to_be_visible()
            expect(panel.get_by_text(ARCHIVE_CANARY, exact=True)).to_be_visible()
            expect(panel.get_by_text("The recorded reversal could not be verified.", exact=True)).to_be_visible()
            expect(panel.get_by_text("Recorded reversed by absent-reversal", exact=False)).to_be_visible()
            assert page.evaluate("typeof window.journalRan") == "undefined"
            panel.get_by_role("button", name="Show original change").click()
            expect(panel.locator('[data-journal-slot="2"]')).to_be_focused()
            panel.get_by_role("button", name="Show recorded reversal").click()
            expect(panel.locator('[data-journal-slot="104"]')).to_be_focused()
            panel.get_by_role("button", name="Older changes").click()
            expect(panel.get_by_text("j4 · Harbor duty 4", exact=True)).to_be_visible()
            expect(panel.get_by_text("j104 · Harbor duty 104", exact=True)).to_have_count(0)
            with page.expect_download() as saved:
                panel.get_by_role("button", name="Download journal.json", exact=False).click()
            assert saved.value.path().read_bytes() == raw
        finally:
            page.close()


def test_lost_native_approval_preserves_independently_reviewed_exact_download(tmp_path):
    from grimoire.core.identity import ScopeRef
    from grimoire.import_v1.journal_records import address, proof_of
    from grimoire.store.layout import definition_parts

    root, raw = _library(tmp_path, rows=2)
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        proof = proof_of(address(ARCHIVE, ScopeRef(CAMPAIGN_ID)))
        manifest = device.api.store.read_source(proof.source).manifest
        pin = proof.at(manifest.heads[f"{proof.kind}/{proof.entity_id}"])
        root.joinpath(*definition_parts(pin)).unlink()
        with pytest.raises(ApiRefused) as refused:
            app.call("chronicle.imported_journal", ARGS)
        assert refused.value.reason == "journal_unavailable"
        edition, = app.call("chronicle.imported_journal_originals", ARGS)["editions"]
        download = app.call("chronicle.imported_journal_original",
                            {**ARGS, "path": edition["path"], "sha256": edition["sha256"]})
        assert base64.b64decode(download["original"]) == raw


def test_journal_is_owner_only_and_stays_out_of_both_provider_requests(tmp_path):
    root, _ = _library(tmp_path, rows=2)
    with Device(root, [say("The wind gusts."), say("A lamp flickers.")]) as device:
        app = AppApi(device.api)
        args = {"chat": str(V1_CHAT)}
        with pytest.raises(ApiRefused) as refused:
            app.call("chronicle.imported_journal", {**ARGS, "audience": "table"})
        assert refused.value.reason == "director_only"
        assert ARCHIVE_CANARY in app.call("chronicle.imported_journal", ARGS)["rows"][0]["after"]
        assert "chat" not in app.call("chronicle.imported_journal", ARGS)["rows"][0]
        assert not prompts(device)
        device("continue", **args)
        scenario(device, args["chat"])
        device("post", **args, text="Can we enter the quay?")
        device("generate", **args, director=True, speakers=[str(MARA)])
        first, second = prompts(device)
        assert all(ARCHIVE_CANARY not in message and "Harbor duty" not in message for message in (first, second))


def test_reviewed_refresh_reopens_archives_and_refuses_a_stale_current_page(tmp_path):
    source = build_two_npc_library(tmp_path / "v1")
    journal_source(source, value="First reviewed text.")
    raw_a = (source / JOURNAL).read_bytes()
    root = secured(tmp_path / "v2")

    def apply(*, skip=None):
        before = tree_digest(source)
        with Desk(root, home=tmp_path) as desk:
            manifest = reviewed_manifest(source, root, tmp_path)
            selection = replace(Selection.proposed(manifest), skip=frozenset((skip,)) if skip else frozenset())
            handle = desk.authority.handle_for(OWNER, trusted=True)
            plan_import(desk.store, source, manifest, selection=selection, handle=handle, owner=OWNER,
                        home=tmp_path, environ={}).apply()
        assert tree_digest(source) == before

    apply()
    with Device(root, runtime=False) as device:
        initial = AppApi(device.api).call("chronicle.imported_journal", ARGS)
    journal_source(source, rows=102, value="Second reviewed text.")
    apply(skip=f"v1:{ARCHIVE}:{CAMPAIGN}/scenes/{SID}.md")
    with Device(root, runtime=False) as device:
        assert AppApi(device.api).call("chronicle.imported_journal", ARGS)["selected"] == initial["selected"]
    apply()
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        current = app.call("chronicle.imported_journal", ARGS)
        assert current["object_count"] == 102
        with pytest.raises(ApiRefused) as refused:
            app.call("chronicle.imported_journal", {**ARGS, "offset": initial["next_offset"], "expected": initial["expected"]})
        assert refused.value.reason == "journal_unavailable"
        archive = app.call("chronicle.imported_journal", {**ARGS, "edition": initial["selected"], "offset": 100})
        assert archive["object_count"] == 104 and [row["slot"] for row in archive["rows"]] == [4, 3, 2, 1]
    (source / JOURNAL).unlink()
    apply()
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        retired = app.call("chronicle.imported_journal", ARGS)
        assert retired["removed"] and "rows" not in retired
        assert len(retired["editions"]) == 2
        archived = app.call("chronicle.imported_journal", {**ARGS, "edition": initial["selected"]})
        assert archived["selected"] == initial["selected"] and archived["object_count"] == 104
        exact = app.call("chronicle.imported_journal_original",
                         {**ARGS, "path": JOURNAL, "sha256": initial["selected"]["sha256"]})
        assert base64.b64decode(exact["original"]) == raw_a
    write(source, JOURNAL, raw_a)
    apply()
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        restored = app.call("chronicle.imported_journal", ARGS)
        assert restored["selected"] == initial["selected"] and len(restored["editions"]) == 2


def test_reversal_census_includes_placeholders_and_honors_reciprocal_order():
    from grimoire.import_v1.journal_records import read
    from grimoire.import_v1.journal_view import _reversal_links
    from grimoire.store.jsonfmt import MAX_FILE_BYTES

    original = {"id": "j1", "source": "manual", "undone": {"by": "j2", "ts": "recorded"}}
    reversal = {"id": "j2", "source": "undo", "reverted": "j1"}
    retired = {"id": "j3", "undo": {"target": {"w": "membership", "kind": "groups", "retired": True}}}
    relocating = {"id": "j4", "undo": {"target": {"w": "membership", "kind": "groups", "relocating": {}}}}

    def parse(entries):
        return read(json.dumps({"entries": entries, "seq": 0}).encode("utf-8"))

    normal, edition = parse([original, reversal, retired, relocating])
    assert edition["high_water"] == 4 and edition["sequence"] == 0
    assert _reversal_links(normal, edition, []) == ({2: 1}, {1: 2})
    assert [row["offer"] for row in normal[2:]] == ["retired", "relocating"]
    assert _reversal_links(normal, edition, [(4, 4)]) == ({}, {})
    for invalid in ([reversal, original], [original, {**reversal, "source": "manual"}],
                    [original, {**reversal, "reverted": "j9"}], [original],
                    [{**original, "undone": {"by": "j1"}, "source": "undo", "reverted": "j1"}]):
        rows, current = parse(invalid)
        assert _reversal_links(rows, current, []) == ({}, {})
    oversized = {"id": "j2", "before": "x" * MAX_FILE_BYTES}
    rows, current = parse([original, reversal, oversized])
    assert rows[-1]["slot"] == 3 and rows[-1]["id"] == "j2" and rows[-1]["problems"] == ["unrepresentable", "repeated_id"]
    assert _reversal_links(rows, current, []) == ({}, {})
    rows, current = parse([{"id": "old?", "undone": {"by": "later\ud800"}, "ref": {"kind": 1}},
                           {"id": "later?", "source": "undo", "reverted": "old\ud800"}])
    assert rows[0]["undone"]["by"] == "later?" and rows[1]["reverted"] == "old?"
    assert rows[0]["problems"] == ["ref", "undone"] and rows[1]["problems"] == ["reverted"]
    assert _reversal_links(rows, current, []) == ({}, {})


def test_missing_and_duplicate_ids_remain_visible_as_pending_journal_evidence(tmp_path):
    env = Env(tmp_path)
    with closing(env.store):
        entries = [
            {"label": "No old identifier"},
            {"id": "j1", "source": "manual", "label": "Original change", "undone": {"by": "j2", "ts": "Recorded time"}},
            {"id": "j2", "source": "undo", "reverted": "j1"},
            {"id": "j2", "source": "manual", "label": "Reused identifier"},
            {"id": "j3", "source": "undo"},
            {"id": "j4", "source": "undo", "reverted": ""},
        ]
        write(env.v1, JOURNAL, json.dumps({"entries": entries, "seq": 2}))
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        shown = app.call("chronicle.imported_journal", ARGS)
        rows = {row["slot"]: row for row in shown["rows"]}
        assert rows[1]["problems"] == ["id"]
        assert rows[3]["problems"] == rows[4]["problems"] == ["repeated_id"]
        assert rows[2]["undone"]["by"] == "j2" and rows[3]["reverted"] == "j1"
        assert rows[2]["reversal_unverified"] and rows[3]["reversal_unverified"]
        assert rows[5]["reversal_unverified"] and rows[6]["reversal_unverified"]
        assert all(row["reversed_by"] is None and row["reversal_of"] is None for row in rows.values())
        receipt = read_receipts(device.api.store, ARCHIVE)
        row, = receipt_page(device.api.store, receipt.report["file_coverage"], ARCHIVE, OWNER, path=JOURNAL)["rows"]
        assert {use["operation"]: use["status"] for use in row["uses"]}["read_journal"] == "partial"


def test_scoped_journals_remain_distinct_under_the_same_display_name_and_case_alias(tmp_path, tagged):  # noqa: F811
    root = tmp_path / ("x" * max(1, 103 - len(str(tmp_path)) - len("/v2") - 1))
    root.mkdir()
    env = Env(root)
    other = "other-harbour"
    alias = f"{CAMPAIGN}/Journal.JSON"
    with closing(env.store):
        assert len(str(env.store.root)) >= 103
        shutil.copytree(env.v1 / CAMPAIGN, env.v1 / f"campaigns/{other}")
        journal_source(env.v1, rows=2)
        tmp = (env.v1 / JOURNAL).rename(env.v1 / f"{JOURNAL}.tmp")
        tmp.rename(env.v1 / alias)
        sibling = f"campaigns/{other}/journal.json"
        write(env.v1, sibling, json.dumps({"seq": 1, "entries": [
            {"id": "j1", "label": "Other harbour only", "before": "The gate was closed.", "after": "The gate is open."},
        ]}))
        tagged_alias = run_tagged(tagged, env, """
import json, sys
from grimoire.store import journal
print(json.dumps(bool(journal.read(sys.argv[2]))))
""")
        env.rescan()
        observed = next(row for row in env.manifest["entries"] if row["path"] == alias)
        assert bool(observed.get("flat_lower_alias")) is tagged_alias
        env.plan().apply()
        destination = env.store.root
    secure(destination)
    with Device(destination, runtime=False) as device:
        app = AppApi(device.api)
        main = app.call("chronicle.imported_journal", ARGS)
        assert main["available"] is tagged_alias
        if tagged_alias:
            assert main["selected"]["path"] == alias and len(main["rows"]) == 2
        separate = app.call("chronicle.imported_journal", {**ARGS, "campaign": other})
        assert separate["rows"][0]["label"] == "Other harbour only"
        with pytest.raises(ApiRefused) as refused:
            app.call("chronicle.imported_journal_original",
                     {**ARGS, "path": sibling, "sha256": separate["selected"]["sha256"]})
        assert refused.value.reason == "journal_original_unavailable"
