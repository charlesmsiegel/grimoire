"""Director planning history, compared with the shipped V1 app and reopened offline."""
import base64
import json
from contextlib import closing
from dataclasses import replace

import pytest

from grimoire.app.appapi import AppApi
from grimoire.import_v1 import Selection
from grimoire.import_v1.catalog import Catalog
from grimoire.store.layout import address_parts
from grimoire.core.identity import SourceRef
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

PLOT, IDEAS = CAMPAIGN + "/plot.json", CAMPAIGN + "/scene_ideas.json"
ARGS = {"campaign": CAMPAIGN_ID, "audience": "director"}
READ = "chronicle.imported_story"
DOWNLOAD = "chronicle.imported_story_original"
PRIVATE = "<script>window.privateIdea = 1</script> A hidden plan"


def library(tmp_path):
    env = Env(tmp_path)
    plot = {"key": {"title": "The key", "status": "advanced", "last_scene": SID,
                    "beats": [{"scene": "earlier", "text": PRIVATE}, {"scene": SID, "text": " Last "}]},
            "lost": {"title": "Lost", "status": " Closed ", "last_scene": SID, "beats": []},
            "first": {"status": "open"}}
    ideas = {key: {"title": key.title(), "status": key, "premise": PRIVATE, "cast": [" mara "],
                   "location": "lock", "date": "Spring", "focus": "Wind\nRain", "created": "2026-01-01",
                   "source": "llm", "pcless": True, "used_scene": SID if key == "used" else "",
                   "drivers": [{"ref": "thread:key", "action": "advance"}],
                   "time_anchor": {"ref": "event:night", "relation": "before", "native": "Spring"}}
             for key in ("active", "used", "dismissed")}
    for path, doc in ((PLOT, plot), (IDEAS, ideas)):
        write(env.v1, path, json.dumps(doc, indent=2))
    env.rescan()
    return env


def test_compare_released_projection_and_reopen_on_cold_peer(tmp_path, tagged):  # noqa: F811
    env = library(tmp_path)
    with closing(env.store):
        expected = run_tagged(tagged, env, """
import json, sys
from grimoire.store import plot, scene_ideas
cid = sys.argv[2]
print(json.dumps([plot.open_threads(cid, True), plot.open_threads(cid), scene_ideas.records(cid)]))
""")
        before = tree_digest(env.v1)
        raw = {path: (env.v1 / path).read_bytes() for path in (PLOT, IDEAS)}
        catalog = Catalog(env.store, home=env.home, environ={})
        scan = catalog.refresh(env.v1, ARCHIVE)
        def plan(selection):
            return catalog.plan(ARCHIVE, scan["generation"], selection, handle=handle(), owner=OWNER)
        assert PLOT not in plan({"worlds": ["saltmarch"]}).review()["file_coverage"]
        full = plan({"whole_library": True})
        report = full.review()
        assert not {PLOT, IDEAS}.intersection(r["path"] for r in report["losses"])
        assert report["provider_calls"] == 0
        full.apply()
        assert not plan({"whole_library": True}).preview()
        assert before == tree_digest(env.v1)
        root = env.store.root
    env.v1.rename(tmp_path / "offline")
    secure(root)
    phone = phone_library(tmp_path / "phone")
    pair_devices(root, phone)
    with Device(root) as sender, serving(sender) as service:
        with Device(phone, peers={DESKTOP: service.address}) as receiver:
            assert receiver("sync", peer=DESKTOP)["status"] == "synced"
    with Device(phone) as device:
        api = AppApi(device.api)
        for index, (kind, status, path) in enumerate((("plot", "all", PLOT), ("plot", "open", PLOT),
                                                      ("ideas", "all", IDEAS))):
            result = api.call(READ, {**ARGS, "kind": kind, "status": status})
            assert [{k: v for k, v in row.items() if k != "beats"} for row in result["rows"]] == expected[index]
            if kind == "plot":
                assert result["rows"][1]["beats"][0]["text"] == PRIVATE
            saved = api.call(DOWNLOAD, {**ARGS, "kind": kind, "edition": result["selected"]})
            assert base64.b64decode(saved["original"]) == raw[path]
            evidence = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": path})
            assert [u["status"] for u in evidence["rows"][0]["uses"]] == ["verified", "verified", "pending"]
        assert api.call(READ, {**ARGS, "kind": "ideas", "query": "wind rain", "status": "used"})["total"] == 1


def test_declines_and_private_text(tmp_path):
    env = library(tmp_path)
    with closing(env.store):
        for path in (PLOT, CAMPAIGN + "/scenes/" + SID + ".md", CAMPAIGN + "/appearances.json",
                     "worlds/saltmarch/characters/mara/default.json"):
            plan = env.plan(replace(Selection.proposed(env.manifest), skip=frozenset({f"v1:{ARCHIVE}:{path}"})))
            assert all(row["path"] != PLOT for row in plan.review()["mapping"].get("instruction_sources", ()))
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, [say("A wind blows."), say("The bell rings.")]) as device:
        api = AppApi(device.api)
        for op in (READ, DOWNLOAD):
            with pytest.raises(ApiRefused, match="irector"):
                api.call(op, {**ARGS, "audience": "table", "kind": "plot"})
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        device("post", chat=chat, text="Where are we?")
        device("generate", chat=chat, director=True, speakers=[str(MARA)])
        assert len(prompts(device)) == 2 and all(PRIVATE not in p for p in prompts(device))


def test_director_browser(tmp_path, browser):  # noqa: F811
    env = library(tmp_path)
    with closing(env.store):
        env.plan().apply()
        root = env.store.root
    secure(root)
    with serve(root) as url:
        page = browser.new_page(accept_downloads=True)
        page.goto(url)
        page.get_by_role("heading", name="Your characters").wait_for()
        page.evaluate("(id) => location.hash = '#/chronicle/' + id", CAMPAIGN_ID)
        page.get_by_text("Director view", exact=True).click()
        page.get_by_text("Imported plot threads and scene ideas", exact=True).click()
        page.get_by_text("The key", exact=True).wait_for()
        page.get_by_role("button", name="Scene ideas", exact=True).click()
        page.get_by_text(PRIVATE, exact=True).first.wait_for()
        assert page.evaluate("typeof window.privateIdea") == "undefined"
        with page.expect_download() as download:
            page.get_by_role("button", name="Download scene_ideas.json").click()
        assert download.value.path().read_bytes() == (env.v1 / IDEAS).read_bytes()
        page.close()


def test_preserve_malformed_editions_and_healthy_siblings(tmp_path):
    env = library(tmp_path)
    duplicate = b'{"idea":{},"idea":{}}'
    with closing(env.store):
        write(env.v1, IDEAS, duplicate)
        write(env.v1, PLOT, '{"broken":null,"ok":{"title":"Signal"},"third":{"beats":[1]}}')
        env.rescan()
        plan = env.plan()
        assert {"malformed_story_records", "unreadable_story_ledger"} <= {
            row["reason"] for row in plan.review()["unresolved"]}
        assert {PLOT, IDEAS} <= {row["path"] for row in plan.review()["losses"]}
        plan.apply()
        assert not env.plan().preview()
        root = env.store.root
    secure(root)
    with Device(root) as device:
        api = AppApi(device.api)
        result = api.call(READ, {**ARGS, "kind": "plot"})
        assert result["issues"] == [1, 3]
        assert [row["title"] for row in result["rows"]] == ["Signal", "third"]
        unreadable = api.call(READ, {**ARGS, "kind": "ideas"})
        assert unreadable["unreadable"]
        original = api.call(DOWNLOAD, {**ARGS, "kind": "ideas", "edition": unreadable["selected"]})
        assert base64.b64decode(original["original"]) == duplicate


def test_multiple_editions_use_exact_receipted_pins_and_refuse_damaged_bytes(tmp_path):
    env = library(tmp_path)
    with closing(env.store):
        catalog = Catalog(env.store, home=env.home, environ={})
        def review():
            scan = catalog.refresh(env.v1, ARCHIVE)
            return catalog.plan(ARCHIVE, scan["generation"], {"whole_library": True}, handle=handle(), owner=OWNER)
        plan = review()
        first = next(s["ref"] for s in plan.review()["mapping"]["instruction_sources"] if s["path"] == PLOT)
        plan.apply()
        write(env.v1, PLOT, json.dumps({str(i): {"title": f"New {i}"} for i in range(24)}))
        review().apply()
        assert not review().preview()
        root = env.store.root
        chunk = env.store.read(SourceRef.parse(first)).envelope.payload["chunks"][0]["ref"]
        damaged = root.joinpath(*address_parts(SourceRef.parse(chunk)))
    secure(root)
    args = {**ARGS, "kind": "plot"}
    with Device(root) as device:
        api = AppApi(device.api)
        options = api.call(READ, args)
        assert not options["selected"] and len(options["editions"]) == 2
        second, = [row["edition"] for row in options["editions"] if row["edition"] != first]
        assert api.call(READ, {**args, "edition": first, "status": "closed"})["rows"][0]["id"] == "lost"
        assert len(api.call(READ, {**args, "edition": second, "offset": 20})["rows"]) == 4
        with pytest.raises(ApiRefused):
            api.call(DOWNLOAD, {**args, "edition": first, "kind": "ideas"})
    damaged.write_bytes(b"damaged")
    with Device(root) as device:
        api = AppApi(device.api)
        for op in (READ, DOWNLOAD):
            with pytest.raises(ApiRefused):
                api.call(op, {**args, "edition": first})
        assert api.call(READ, {**args, "edition": second})["total"] == 24


def test_case_variant_requires_a_witness_and_respects_lowercase_skip(tmp_path):
    env = library(tmp_path)
    with closing(env.store):
        alias = CAMPAIGN + "/PLOT.JSON"
        (env.v1 / PLOT).rename(env.v1 / alias)
        env.rescan()
        rows = env.plan().review()["mapping"]["instruction_sources"]
        assert any(s["path"] == alias for s in rows) == (env.v1 / PLOT).exists()
        selection = replace(Selection.proposed(env.manifest), skip=frozenset({f"v1:{ARCHIVE}:{PLOT}"}))
        skipped = env.plan(selection).review()
        assert not any(s["path"] == alias for s in skipped["mapping"]["instruction_sources"])
