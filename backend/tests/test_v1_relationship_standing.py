"""Tagged V1 through approved current standings and pair history in V2."""
import base64
import json
from contextlib import closing

import pytest
from grimoire.app.appapi import AppApi
from grimoire.core.identity import ScopeRef
from grimoire.import_v1 import read_receipts
from grimoire.import_v1.file_coverage import receipt_page
from grimoire.import_v1.relationship_records import ROW, STANDING as STANDING_FAMILY, standing_ref
from grimoire.import_v1.relationship_view import head, identity
from grimoire.textapi import ApiRefused
from import_fixtures import ARCHIVE, CAMPAIGN_ID, Env, build_two_npc_library
from review_fixtures import Desk, secured
from scene_fixtures import MARA, V1_CHAT, say, secure
from store_helpers import OWNER
from test_v1_catalog_browser import browser, serve  # noqa: F401
from test_v1_portrayal_release import run_tagged, tagged  # noqa: F401
from test_v1_play_state_wire import prompts
from textapi_fixtures import Device
from v1_fixture import CAMPAIGN, SID, tree_digest, write

STANDING = f"{CAMPAIGN}/relationships.json"
HISTORY = f"{CAMPAIGN}/relationship_history.json"
ARGS = {"campaign": CAMPAIGN_ID, "audience": "director"}
A, B = "characters:mara", "pcs:winifred"
CURRENT = {
    "feelings": {f"{A}->{B}": {"trust": 8, "affection": 3, "tension": False, "note": "The pilot keeps a confidence."},
                 f"{B}->{A}": {"trust": 1, "affection": 2, "tension": 4, "note": "The dock needs a lantern."}},
    "bonds": {f"{A}|{B}": {"type": "crew", "since_scene": SID}},
}
CHANGES = {"seq": 2, "entries": [
    {"id": "rh1", "ts": "2026-08-06T00:00:00Z", "scene": SID, "source": "absorb",
     "kind": "feeling", "a": A, "b": B, "label": "Mara to Winifred", "before": "trust 2", "after": "trust 4"},
    {"id": "rh2", "ts": "2026-08-05T00:00:00Z", "scene": SID, "source": "undo", "scene_gone": 1,
     "kind": "feeling", "a": A, "b": B, "label": "Mara to Winifred", "before": "trust 4", "after": "trust 2"},
]}


def relationships_source(root):
    for path, body in ((STANDING, CURRENT), (HISTORY, CHANGES)):
        write(root, path, json.dumps(body, indent=2))


def test_relationship_sources_cannot_be_used_as_user_archive_ids():
    from grimoire.core.identity import validate_segment
    from grimoire.import_v1._plan import receipt_source
    from grimoire.import_v1.relationship_records import family_ref

    scope = ScopeRef(CAMPAIGN_ID)
    for ref in (family_ref(ARCHIVE, scope, STANDING_FAMILY), standing_ref(ARCHIVE, scope, f"{A}->{B}")):
        former_archive_id = "rel-" + ref.source.split(":")[-1]
        validate_segment(former_archive_id, "archive id")
        assert ref.source != receipt_source(former_archive_id)


def _standing(app):
    return app.call("campaign.imported_relationships", ARGS)["standing"]["rows"]


def _edit(app, row, **fields):
    return app.call("campaign.save_imported_relationship", {
        **ARGS, **{key: row[key] for key in ("key", "expected", "a_ref", "b_ref")}, "fields": fields,
    })


def imported_library(tmp_path, *, missing_history_actor=False):
    env = Env(tmp_path)
    with closing(env.store):
        relationships_source(env.v1)
        if missing_history_actor:
            orphan = {**CHANGES["entries"][0], "id": "rh3", "b": "characters:departed"}
            write(env.v1, HISTORY, json.dumps({"seq": 3, "entries": [*CHANGES["entries"], orphan]}))
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    return root


def test_edit_uses_current_control_and_preserves_unspecified_source_values(tmp_path):
    root = imported_library(tmp_path)
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        device("continue", chat=str(V1_CHAT))
        feeling, opposite, bond = _standing(app)
        assert [row["editable"] for row in (feeling, opposite, bond)] == [True, False, False]
        assert _edit(app, feeling, note="Leave the harbor quietly.") == {"saved": True}
        revised, _, _ = _standing(app)
        assert revised["note"] == "Leave the harbor quietly."
        with pytest.raises(ApiRefused, match="changed"):
            _edit(app, feeling, note="Stale.")
        scope = ScopeRef(CAMPAIGN_ID)
        record, _ = head(device.api.store, standing_ref(ARCHIVE, scope, feeling["key"]), ROW, OWNER,
                         {**identity(ARCHIVE, scope, CAMPAIGN_ID, STANDING_FAMILY), "key": feeling["key"]})
        assert record["standing"]["values"]["trust"] == 8 and record["standing"]["values"]["tension"] is False
        with pytest.raises(ApiRefused) as refused:
            _edit(app, bond, type="Dock watch")
        assert refused.value.reason == "relationship_control"
        device.api.runner.seat_player(V1_CHAT, device.api.owner_handle, MARA, "human:visitor")
        with pytest.raises(ApiRefused) as refused:
            _edit(app, revised, note="Control changed.")
        assert refused.value.reason == "relationship_control"
        assert _standing(app)[0]["note"] == "Leave the harbor quietly."
        with pytest.raises(ApiRefused) as refused:
            app.call("campaign.imported_relationships", {**ARGS, "audience": "player"})
        assert refused.value.reason == "director_only"


def test_campaign_director_panel_edits_filters_and_downloads(tmp_path, browser):  # noqa: F811
    from playwright.sync_api import expect

    root = imported_library(tmp_path, missing_history_actor=True)
    with Device(root, runtime=False) as device:
        device("continue", chat=str(V1_CHAT))
    with serve(root) as url:
        page = browser.new_page(accept_downloads=True)
        try:
            page.goto(url)
            page.get_by_role("heading", name="Your characters").wait_for()
            page.evaluate("(campaign) => location.hash = '#/campaign/' + campaign", CAMPAIGN_ID)
            expect(page.get_by_text("Imported relationships", exact=True)).to_have_count(0)
            page.get_by_text("Director view", exact=True).click()
            page.get_by_text("Imported relationships", exact=True).click()
            panel = page.locator("details").filter(has=page.locator("summary", has_text="Imported relationships")).first
            expect(panel.get_by_text("Directed feeling", exact=True)).to_have_count(2)
            expect(panel.locator('ol li[value="3"]').get_by_text("An original actor is unavailable.")).to_be_visible()
            expect(panel.locator('ol li[value="3"]').get_by_text("V1 row 3 · ", exact=False)).to_be_visible()
            panel.get_by_text("Edit standing", exact=True).click()
            panel.get_by_label("Note", exact=True).fill("Keep watch from the stair.")
            panel.get_by_role("button", name="Save standing", exact=True).click()
            expect(panel.get_by_text("Note · Keep watch from the stair.", exact=True)).to_be_visible()
            panel.get_by_label("First history actor").select_option(A)
            panel.get_by_label("Second history actor").select_option(B)
            panel.get_by_role("button", name="Filter history").click()
            expect(panel.get_by_role("button", name="Show all history")).to_be_visible()
            expect(panel.locator('ol li[value="3"]')).to_have_count(0)
            expect(panel.get_by_text("V1 row 2 · ", exact=False)).to_be_visible()
            expect(panel.get_by_text(SID + " · Deleted V1 scene", exact=True)).to_be_visible()
            with page.expect_download() as event:
                panel.get_by_role("button", name="Download relationships.json · Current", exact=True).click()
            assert event.value.path().read_bytes() == json.dumps(CURRENT, indent=2).encode("utf-8")
        finally:
            page.close()


@pytest.mark.parametrize("chronicle_date", (False, True))
def test_current_standing_and_ordered_pair_history_open_with_v1_disconnected(tmp_path, tagged, chronicle_date):  # noqa: F811
    env = Env(tmp_path)
    with closing(env.store):
        relationships_source(env.v1)
        if chronicle_date:
            write(env.v1, f"{CAMPAIGN}/chronicle.json",
                  json.dumps({SID: {"id": SID, "one_line": "The gate opens.", "date": "Autumn 12"}}))
        else:
            scene = f"{CAMPAIGN}/scenes/{SID}.md"
            text = (env.v1 / scene).read_text(encoding="utf-8")
            write(env.v1, scene, text.replace("---\n", "---\ntime_history: 2024-03-04T08:12\n", 1))
            write(env.v1, f"{CAMPAIGN}/calendar.json", json.dumps({"primary": {"provider": "gregorian"}}))
        compared = run_tagged(tagged, env, """
import json
from grimoire.routes.campaigns._ledger import _ledger_relationships, get_relationship_history
from grimoire.store.context import macros
cid = 'the-drowned-ledger'
print(json.dumps({'standing': _ledger_relationships(cid),
                  'history': get_relationship_history(cid, 'characters:mara', 'pcs:winifred'),
                  'scene_date': macros.expand_macros("{{date}}", {}, cid, "001--the-tide-comes-in")}))
""")
        assert compared["standing"][0]["trust"] == 5
        assert compared["standing"][0]["tension"] == 0
        expected = {path: (env.v1 / path).read_bytes() for path in (STANDING, HISTORY)}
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
        result = app.call("campaign.imported_relationships", {**ARGS, "a": A, "b": B})
        standing = result["standing"]["rows"]
        assert [{key: row[key] for key in ("id", "kind", "trust", "affection", "tension", "note", "type", "since_scene")}
                for row in standing] == [
                    {key: row[key] for key in ("id", "kind", "trust", "affection", "tension", "note", "type", "since_scene")}
                    for row in compared["standing"]]
        changes = result["history"]["rows"]
        assert [(row["id"], row["ts"], row["before"], row["after"]) for row in changes] == [
            (row["id"], row["ts"], row["before"], row["after"]) for row in reversed(CHANGES["entries"])]
        assert compared["history"][0]["scene"]["title"] == SID and changes[0]["scene_gone"] and changes[0]["chat"] is None
        expected_date = compared["history"][1]["scene"]["date"] if chronicle_date else compared["scene_date"]
        assert expected_date and changes[1]["chat"] == str(V1_CHAT) and changes[1]["scene_date"] == expected_date
        assert changes[0]["scene_date"] is None and changes[1]["ts"] != changes[1]["scene_date"]
        if chronicle_date:
            recap, = app.call("chronicle.imported_history", ARGS)["recaps"]
            app.call("chronicle.correct_imported_recap", {**ARGS, "scene": SID, "expected": recap["expected"],
                                                       "date": "Autumn 13"})
            corrected = app.call("campaign.imported_relationships", ARGS)["history"]["rows"][1]
            assert corrected["scene_date"] == "Autumn 13" and corrected["ts"] == changes[1]["ts"]
        assert standing[-1]["since_chat"] is None
        for file in result["editions"]:
            raw = app.call("campaign.imported_relationship_original",
                           {**ARGS, "path": file["path"], "sha256": file["sha256"]})
            assert base64.b64decode(raw["original"]) == expected[file["path"]]
        store = device.api.store
        files = read_receipts(store, ARCHIVE).report["file_coverage"]
        for path, native in ((STANDING, "read_relationship_standing"), (HISTORY, "read_relationship_history")):
            coverage, = receipt_page(store, files, ARCHIVE, OWNER, path=path)["rows"]
            states = {use["operation"]: use["status"] for use in coverage["uses"]}
            assert states[native] == states["read_relationship_original"] == "verified"
            assert states["use_relationships_in_play"] == states["undo_relationship_changes"] == "pending"


def test_pair_filters_before_recent_limit_and_reports_ambiguous_history(tmp_path, tagged):  # noqa: F811
    env = Env(tmp_path)
    with closing(env.store):
        relationships_source(env.v1)
        rows = [
            {**CHANGES["entries"][0], "id": f"change-{i}", "a": B if i % 2 else A,
             "b": A if i % 2 else B, "after": f"strength {i}"}
            for i in range(214)
        ]
        rows += [{**CHANGES["entries"][1], "id": f"other-{i}", "b": "characters:departed"} for i in range(204)]
        rows += [{**rows[0], "id": "reused"}, {**rows[1], "id": "reused"}, {"id": "malformed"}]
        write(env.v1, HISTORY, json.dumps({"seq": 420, "entries": rows[:-1]}))
        compared = run_tagged(tagged, env, """
import json
from grimoire.routes.campaigns._ledger import get_relationship_history
print(json.dumps(get_relationship_history('the-drowned-ledger', 'pcs:winifred', 'characters:mara')))
""")
        write(env.v1, HISTORY, json.dumps({"seq": 420, "entries": rows}))
        reversed_bond = CURRENT["bonds"][f"{A}|{B}"]
        write(env.v1, STANDING, json.dumps({**CURRENT, "bonds": {f"{A}|{B}": reversed_bond, f"{B}|{A}": reversed_bond}}))
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        result = app.call("campaign.imported_relationships", {**ARGS, "a": B, "b": A})
        assert len(result["standing"]["rows"]) == 2
        assert "relationship_pair_ambiguous" in result["standing"]["unresolved"].values()
        assert [row["id"] for row in result["history"]["rows"]] == [row["id"] for row in compared]
        first, second = result["history"]["rows"][:2]
        assert first["position"] == len(rows) - 1 and second["position"] == len(rows) - 2
        assert first["repeated_id"] and second["repeated_id"] and first["chat"] is second["chat"] is None
        assert result["history"]["unresolved"][str(len(rows))] == "relationship_history_row_unverified"
        all_recent = app.call("campaign.imported_relationships", ARGS)["history"]["rows"]
        assert all_recent[-1]["b_name"] == "departed" and all_recent[-1]["b_ref"] is None
        with pytest.raises(ApiRefused) as refused:
            app.call("campaign.imported_relationships", {**ARGS, "a": B})
        assert refused.value.reason == "invalid_field"


def test_case_aliases_follow_the_tagged_lookup_and_keep_original_spelling(tmp_path, tagged):  # noqa: F811
    env = Env(tmp_path)
    with closing(env.store):
        relationships_source(env.v1)
        alias_paths = {STANDING: CAMPAIGN + "/Relationships.JSON", HISTORY: CAMPAIGN + "/Relationship_History.JSON"}
        for ordinary, alias in alias_paths.items():
            hop = (env.v1 / ordinary).rename(env.v1 / (ordinary + ".temp"))
            hop.rename(env.v1 / alias)
        expected = run_tagged(tagged, env, """
import json
from grimoire.store import relationships, relationship_history
cid = "the-drowned-ledger"
print(json.dumps({"standing": bool(relationships.read(cid).get("feelings")),
                  "history": bool(relationship_history.read(cid))}))
""")
        env.rescan()
        paths = {entry["path"]: entry for entry in env.manifest["entries"]}
        assert bool(paths[alias_paths[STANDING]].get("flat_lower_alias")) is expected["standing"]
        assert bool(paths[alias_paths[HISTORY]].get("flat_lower_alias")) is expected["history"]
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        shown = app.call("campaign.imported_relationships", ARGS)
        assert bool(shown.get("standing")) is expected["standing"]
        assert bool(shown.get("history")) is expected["history"]
        for edition in shown["editions"]:
            path = edition["path"]
            assert path in alias_paths.values()
            raw = app.call("campaign.imported_relationship_original", {**ARGS, "path": path, "sha256": edition["sha256"]})
            assert base64.b64decode(raw["original"]) == (env.v1 / path).read_bytes()


def test_unattested_casefold_lookalike_does_not_keep_prior_standing_active(tmp_path, tagged):  # noqa: F811
    env = Env(tmp_path)
    alias = CAMPAIGN + "/relationſhips.json"
    with closing(env.store):
        relationships_source(env.v1)
        env.rescan()
        env.plan().apply()
        (env.v1 / STANDING).rename(env.v1 / alias)
        effective = run_tagged(tagged, env, """
import json
from grimoire.store import relationships
print(json.dumps(bool(relationships.read("the-drowned-ledger").get("feelings"))))
""")
        env.rescan()
        result = env.plan().apply().review
        root = env.store.root
        if not effective:
            assert any(item["reason"] == "relationship_source_removed" for item in result["unresolved"])
    secure(root)
    with Device(root, runtime=False) as device:
        result = AppApi(device.api).call("campaign.imported_relationships", ARGS)
        assert result["standing"]["upstream_removed"] is not effective
        assert (alias in {edition["path"] for edition in result["editions"]}) is effective
        assert all(row["removed_upstream"] is not effective for row in result["standing"]["rows"])


def test_history_does_not_link_a_duplicate_scene_claim_even_if_it_remains_readable(tmp_path):
    env = Env(tmp_path)
    with closing(env.store):
        relationships_source(env.v1)
        scene = env.v1 / f"{CAMPAIGN}/scenes/{SID}.md"
        write(env.v1, f"{CAMPAIGN}/scenes/reused-identity.md", scene.read_bytes())
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        shown = AppApi(device.api).call("campaign.imported_relationships", ARGS)
        assert len(shown["history"]["rows"]) == 2
        assert all(row["chat"] is None for row in shown["history"]["rows"])


def test_refresh_keeps_local_standing_and_existing_play_and_reselects_prior_edition(tmp_path):
    v1 = build_two_npc_library(tmp_path / "v1")
    root = secured(tmp_path / "library")

    def apply():
        before = tree_digest(v1)
        with Desk(root, home=tmp_path) as desk:
            inventory = desk("v1.catalog_refresh", archive_id=ARCHIVE, source=str(v1))
            preview = desk("v1.catalog_preview", archive_id=ARCHIVE, generation=inventory["generation"],
                           selection={"whole_library": True})
            desk("proposal.apply", proposal=preview["proposal"], digest=preview["digest"])
        assert tree_digest(v1) == before

    apply()
    with Device(root, [say("Wind blows past the quay.")]) as device:
        chat = {"chat": str(V1_CHAT)}
        device("continue", **chat)
        device("post", **chat, text="I wait for the ferry.")
        generated = device("generate", **chat, speakers=[str(MARA)])
        device("keep", **chat, take=1, turn=generated["turns"][-1]["turn"])
    before = {path.relative_to(root): path.read_bytes()
              for path in root.glob("campaigns/**/chats/**/*.json")}
    assert before
    relationships_source(v1)
    apply()
    with Device(root, [say("It is late.")]) as device:
        chat = {"chat": str(V1_CHAT)}
        app = AppApi(device.api)
        _edit(app, _standing(app)[0], note="An offline owner correction.")
        device("post", **chat, text="I greet Mara.")
        device("generate", **chat, speakers=[str(MARA)])
        captured, = prompts(device)
        assert "An offline owner correction." not in captured
    assert all((root / path).read_bytes() == raw for path, raw in before.items())

    write(v1, STANDING, json.dumps({**CURRENT, "feelings": {
        **CURRENT["feelings"], f"{A}->{B}": {"trust": 0, "note": "Changed upstream."},
    }}))
    write(v1, HISTORY, json.dumps({"seq": 2, "entries": CHANGES["entries"][:1]}))
    apply()
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        shown = app.call("campaign.imported_relationships", ARGS)
        assert shown["standing"]["rows"][0]["note"] == "An offline owner correction."
        assert [row["id"] for row in shown["history"]["rows"]] == ["rh1"]
    relationships_source(v1)
    apply()
    with Device(root, runtime=False) as device:
        shown = AppApi(device.api).call("campaign.imported_relationships", ARGS)
        assert shown["standing"]["rows"][0]["note"] == "An offline owner correction."
        assert [row["id"] for row in shown["history"]["rows"]] == ["rh2", "rh1"]
        assert len(shown["editions"]) == 4
        assert shown["history"]["rows"][1]["chat"] == str(V1_CHAT)

    (v1 / STANDING).unlink()
    (v1 / HISTORY).unlink()
    scene = (v1 / f"{CAMPAIGN}/scenes/{SID}.md").read_bytes()
    write(v1, f"{CAMPAIGN}/scenes/reused-identity.md", scene)
    apply()
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        shown = app.call("campaign.imported_relationships", ARGS)
        assert shown["standing"]["upstream_removed"] and shown["history"]["upstream_removed"]
        assert all(row["removed_upstream"] and not row["editable"] for row in shown["standing"]["rows"])
        assert len(shown["editions"]) == 4
        assert [row["id"] for row in shown["history"]["rows"]] == ["rh2", "rh1"]
        assert all(row["chat"] is None and row["scene_title"] is None for row in shown["history"]["rows"])
        receipt = read_receipts(device.api.store, ARCHIVE)
        assert receipt.report["scene_identities"][str(V1_CHAT)]["unique"] is False
