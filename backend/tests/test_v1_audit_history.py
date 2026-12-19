"""V1 write-back evidence and sheet snapshots, independent of current records."""
import base64
import json
from contextlib import closing
from dataclasses import replace

import pytest

from grimoire.app.appapi import AppApi
from grimoire.import_v1 import Selection
from grimoire.import_v1.catalog import Catalog
from grimoire.import_v1.story_ledgers import decode
from grimoire.textapi import ApiRefused
from image_fixtures import handle
from import_fixtures import ARCHIVE, CAMPAIGN_ID, Env
from scene_fixtures import MARA, V1_CHAT, say, secure
from store_helpers import OWNER
from test_v1_catalog_browser import browser, serve  # noqa: F401
from test_v1_play_state_wire import prompts, scenario
from test_v1_portrayal_release import run_tagged, tagged  # noqa: F401
from textapi_fixtures import DESKTOP, Device, pair_devices, phone_library, serving
from v1_fixture import CAMPAIGN, SID, tree_digest, write

ARGS = {"campaign": CAMPAIGN_ID, "audience": "director"}
READ = "chronicle.imported_story"
DOWNLOAD = "chronicle.imported_story_original"
QUOTE = "<script>window.historicalQuote = true</script> cold wind"
STAMP = 1728888888888888889
PATHS = {name: f"{CAMPAIGN}/{name}.json" for name in ("changes", "provenance", "sheet_baselines")}


def library(tmp_path):
    env = Env(tmp_path)
    citation = {"scene": SID, "quote": QUOTE, "speaker": "Unknown", "authority": "player",
                "band": "review", "recorded": "2026-10-01T16:00:00Z", "certainty": 0}
    baseline = {"module": "lantern", "schema": {"hash": "a" * 64, "mtime": STAMP}, "sheets": {}}
    sheets = {"characters--nobody": {"gen": None, "sheet_type": "hero",
                                     "fields": {"wind": [1, True, None, {"large": STAMP + 8}], "luck": 0}},
              "pcs--former": {"sheet_type": "npc", "gen": "old", "fields": {}}}
    docs = {
        "changes": {"characters/nobody": {"scene": SID, "fields": [
            {"field": "body", "label": "Body", "before": "  old\ntext  ", "after": ""},
            {"field": "voice", "label": "Voice", "before": "", "after": "Quieter"}]}},
        "provenance": {"characters/nobody#": citation, "lore/bell#body": dict(citation, certainty=None)},
        "sheet_baselines": {SID: dict(baseline, sheets=sheets), "empty": baseline},
    }
    for kind, data in docs.items():
        write(env.v1, PATHS[kind], json.dumps(data, indent=2))
    env.rescan()
    return env


def test_approved_evidence_on_paired_device(tmp_path, tagged):  # noqa: F811
    env = library(tmp_path)
    with closing(env.store):
        changes, citations, baselines = run_tagged(tagged, env, """
import json, sys
from grimoire.store import changes, provenance
from grimoire.store.audit.baselines import read_baselines
cid = sys.argv[2]
print(json.dumps([changes.read(cid), provenance.read(cid), read_baselines(cid)]))
""")
        raw = {kind: (env.v1 / path).read_bytes() for kind, path in PATHS.items()}
        before = tree_digest(env.v1)
        catalog = Catalog(env.store, home=env.home, environ={})
        inventory = catalog.refresh(env.v1, ARCHIVE)

        def plan():
            return catalog.plan(ARCHIVE, inventory["generation"], {"whole_library": True}, handle=handle(), owner=OWNER)

        full = plan()
        assert full.review()["provider_calls"] == 0
        assert set(PATHS.values()).isdisjoint(r["path"] for r in full.review()["losses"])
        full.apply()
        assert not plan().preview()
        assert before == tree_digest(env.v1)
        root = env.store.root
    env.v1.rename(tmp_path / "unplugged")
    secure(root)
    phone = phone_library(tmp_path / "phone")
    pair_devices(root, phone)
    with Device(root) as sender, serving(sender) as service:
        with Device(phone, peers={DESKTOP: service.address}) as receiver:
            assert receiver("sync", peer=DESKTOP)["status"] == "synced"
    with Device(phone) as device:
        api = AppApi(device.api)
        rows = {}
        for kind, path in PATHS.items():
            args = {**ARGS, "kind": kind}
            result = api.call(READ, args)
            rows[kind] = result["rows"]
            assert not result["issues"]
            args["edition"] = result["selected"]
            assert base64.b64decode(api.call(DOWNLOAD, args)["original"]) == raw[kind]
            evidence = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": path})
            assert [u["status"] for u in evidence["rows"][0]["uses"]] == ["verified", "verified", "pending"]
            for op in (READ, DOWNLOAD):
                with pytest.raises(ApiRefused, match="irector"):
                    api.call(op, {**args, "audience": "table"})
        for kind, expected in (("changes", changes), ("provenance", citations)):
            assert {r["id"]: {k: v for k, v in r.items() if k not in ("id", "status")}
                    for r in rows[kind]} == expected
        rebuilt = {}
        for row in rows["sheet_baselines"]:
            scene = rebuilt.setdefault(row["scene"], {"module": row["module"],
                "schema": {"mtime": int(row["mtime"]), "hash": row["hash"]}, "sheets": {}})
            if row["status"] == "sheet":
                scene["sheets"][row["id"]] = {"gen": row["gen"], "sheet_type": row["sheet_type"],
                                                "fields": {f["key"]: json.loads(f["value"]) for f in row["fields"]}}
        assert rebuilt == baselines
        assert api.call(READ, {**ARGS, "kind": "sheet_baselines", "query": str(STAMP + 8)})["total"] == 1


def test_bad_evidence_holds_coverage_and_keeps_healthy_fields(tmp_path):
    env = library(tmp_path)
    with closing(env.store):
        good = '{"field":"x","label":"First","before":"then","after":"now"}'
        damaged = '{"a/b":{"scene":"s","fields":[' + good + ',{"field":"x","field":"y"},1e400]}}'
        write(env.v1, PATHS["changes"], damaged)
        env.rescan()
        plan = env.plan()
        assert any(r["path"] == PATHS["changes"] for r in plan.review()["losses"])
        plan.apply()
        root = env.store.root
    secure(root)
    with Device(root) as device:
        api = AppApi(device.api)
        result = api.call(READ, {**ARGS, "kind": "changes"})
        assert result["issues"] and result["rows"][0]["fields"] == [json.loads(good)]
        evidence = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": PATHS["changes"]})
        assert [u["status"] for u in evidence["rows"][0]["uses"]] == ["verified", "pending", "pending"]
        saved = api.call(DOWNLOAD, {**ARGS, "kind": "changes", "edition": result["selected"]})
        assert base64.b64decode(saved["original"]) == damaged.encode()


def test_baseline_nested_ambiguity_and_unknown_shapes():
    data = br'''{"scene":{"module":"m","schema":{"hash":"bad","mtime":9007199254740993},"sheets":{
        "pcs--a":{"sheet_type":"hero","fields":{"one":false,"two":{"x":1,"x":2},"three":"\ud800",
        "four":1e400,"five":[],"six":1,"six":2}},"pcs--b":false}},"s":{},"s":{}}'''
    rows, issues = decode("sheet_baselines", data)
    assert issues and len(rows) == 1
    assert rows[0]["fields"] == [{"key": "one", "value": "false"}, {"key": "five", "value": "[]"}]
    for family in ("record_changes", "field_citations", "sheet_baselines"):
        assert decode(family, b'{"a":{"unsupported":true}}')[1]
        with pytest.raises(ValueError):
            decode(family, b"[]")


def test_questionable_refs_keep_readable_evidence_and_healthy_siblings():
    sheet = {"sheet_type": "mage", "fields": {"will": 2}}
    scene = {"module": "m", "schema": {"hash": "a" * 64, "mtime": 1},
             "sheets": {"fake--../bad": sheet, "characters--ok": sheet}}
    rows, issues = decode("sheet_baselines", json.dumps({"recorded": scene}).encode())
    assert len(rows) == 2 and issues == ["record 1 sheet 1"]
    citation = {"quote": QUOTE, "authority": "", "band": "", "speaker": "", "recorded": "then",
                "certainty": None}
    citations = {"a/b#": dict(citation, scene=" "), "a/c#": dict(citation, scene="ok"), "a/d#": citation}
    rows, issues = decode("field_citations", json.dumps(citations).encode())
    assert [r["quote"] for r in rows] == [QUOTE] * 3
    assert issues == ["record 1", "record 3"]


def test_excluded_sources_and_no_prompt_use(tmp_path):
    env = library(tmp_path)
    with closing(env.store):
        for placement in ("characters/mara/assets/default/image-refs/avatar.json",
                          "locations/quay/assets/default/image-refs/gallery_1.json"):
            selection = replace(Selection.proposed(env.manifest),
                                skip=frozenset({f"v1:{ARCHIVE}:{CAMPAIGN}/{placement}"}))
            sources = env.plan(selection).review()["mapping"].get("instruction_sources", ())
            assert set(PATHS.values()).issubset(r["path"] for r in sources)
        for path in (CAMPAIGN + "/scenes/" + SID + ".md", CAMPAIGN + "/appearances.json",
                     CAMPAIGN + "/sheets/characters--nobody.json", CAMPAIGN + "/lore/bell.md"):
            selection = replace(Selection.proposed(env.manifest), skip=frozenset({f"v1:{ARCHIVE}:{path}"}))
            sources = env.plan(selection).review()["mapping"].get("instruction_sources", ())
            assert set(PATHS.values()).isdisjoint(r["path"] for r in sources)
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, [say("A wind blows."), say("The bell rings.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        device("post", chat=chat, text="Where are we?")
        device("generate", chat=chat, director=True, speakers=[str(MARA)])
        assert len(prompts(device)) == 2 and all(QUOTE not in p and str(STAMP) not in p for p in prompts(device))


def test_audit_browser(tmp_path, browser):  # noqa: F811
    env = library(tmp_path)
    with closing(env.store):
        env.plan().apply()
        root = env.store.root
    secure(root)
    with serve(root) as url:
        page = browser.new_page()
        page.goto(url)
        page.get_by_role("heading", name="Your characters").wait_for()
        page.evaluate("(id) => location.hash = '#/chronicle/' + id", CAMPAIGN_ID)
        page.get_by_text("Director view", exact=True).click()
        page.get_by_text("Imported V1 planning and campaign history", exact=True).click()
        page.get_by_role("button", name="Record changes", exact=True).click()
        page.get_by_text("Quieter", exact=True).wait_for()
        assert page.locator("pre").filter(has_text="old").first.text_content() == "  old\ntext  "
        page.get_by_text("Empty text", exact=True).first.wait_for()
        page.get_by_role("button", name="Field citations").click()
        page.get_by_text("characters/nobody#", exact=True).wait_for()
        page.get_by_text(QUOTE, exact=True).first.wait_for()
        assert page.evaluate("typeof window.historicalQuote") == "undefined"
        page.get_by_text("Certainty 0", exact=True).wait_for()
        page.get_by_text("Certainty Unknown", exact=True).wait_for()
        page.get_by_role("button", name="Scene-start sheets").click()
        page.get_by_text(str(STAMP), exact=False).first.wait_for()
        page.get_by_text(str(STAMP + 8), exact=False).wait_for()
        page.get_by_text("Generation Unrecorded", exact=True).wait_for()
        page.close()
