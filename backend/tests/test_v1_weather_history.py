"""Reopen campaign weather overrides without running V1's in-place repair."""
import base64
import json
import shutil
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
WEATHER, CLIMATE = CAMPAIGN + "/weather.json", CAMPAIGN + "/climate.json"
PRIVATE = "<script>window.storm = true</script> Wild coast"


def library(tmp_path):
    env = Env(tmp_path)
    base = {"from": "a", "from_fixed": [-2, 4], "to": None, "to_fixed": None, "seq": 1, "set_at": "then",
            "source": "manual", "id": "base", "tiebreak": "base", "condition": "rain", "note": PRIVATE}
    data = {"_default": [dict(base, wind="gale")], "quay": [
        dict(base, source="extractor", id="fog", seq=90, condition="fog", temperature="warm"),
        dict(base, id="i", from_fixed=[-1, 0], to_fixed=[-1, 2], condition="ice", suppress=["wind"])],
        "moor": [dict(base, condition="mist", tiebreak="kept"),
                 dict(base, id="dup", condition="dust"), dict(base, id="dup", condition="snow"),
                 {"from_fixed": [-3, 0], "wind": "calm"}, {"from_fixed": [-3, 0], "wind": "calm"}]}
    write(env.v1, WEATHER, json.dumps(data))
    write(env.v1, CLIMATE, '{"default_climate":"temperate-interior"}')
    env.rescan()
    return env


def test_released_resolution_repaired_only_on_v1_copy(tmp_path, tagged):  # noqa: F811
    env = library(tmp_path)
    with closing(env.store):
        original = env.v1
        before = tree_digest(original)
        env.v1 = shutil.copytree(original, tmp_path / "v1-reader")
        climate, spans, winners = run_tagged(tagged, env, """
import json, sys
from grimoire.store import campaign_climate
from grimoire.store.weather import overrides
cid=sys.argv[2]
data=overrides.read(cid)
results=[]
for location in ('quay','moor',''):
    for ordinal in (-7,-6,-5,-4,-3,0):
        axes={}
        for axis in overrides.AXES:
            got=overrides.winner(data, location, ordinal, axis)
            axes[axis]=[got[0],got[1]["id"],got[1].get(axis)] if got else None
        results.append([location,ordinal,axes])
print(json.dumps([campaign_climate.read_default(cid),data,results]))
""")
        assert (env.v1 / WEATHER).read_bytes() != (original / WEATHER).read_bytes()
        env.v1 = original
        raw = {p: (original / p).read_bytes() for p in (CLIMATE, WEATHER)}
        catalog = Catalog(env.store, home=env.home, environ={})
        scan = catalog.refresh(original, ARCHIVE)

        def plan():
            return catalog.plan(ARCHIVE, scan["generation"], {"whole_library": True}, handle=handle(), owner=OWNER)

        full = plan()
        report = full.review()
        assert report["provider_calls"] == 0
        assert CLIMATE not in [r["path"] for r in report["losses"]]
        assert WEATHER in [r["path"] for r in report["losses"]]  # Repaired IDs require review.
        full.apply()
        assert before == tree_digest(original) and not plan().preview()
        root = env.store.root
    original.rename(tmp_path / "offline")
    secure(root)
    phone = phone_library(tmp_path / "phone")
    pair_devices(root, phone)
    with Device(root) as sender, serving(sender) as service:
        with Device(phone, peers={DESKTOP: service.address}) as receiver:
            assert receiver("sync", peer=DESKTOP)["status"] == "synced"
    with Device(phone) as device:
        api = AppApi(device.api)
        for kind, path in (("climate", CLIMATE), ("weather", WEATHER)):
            args = {**ARGS, "kind": kind}
            result = api.call(READ, args)
            args["edition"] = result["selected"]
            assert base64.b64decode(api.call(DOWNLOAD, args)["original"]) == raw[path]
            evidence = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": path})
            assert [u["status"] for u in evidence["rows"][0]["uses"]] == [
                "verified", "pending" if kind == "weather" else "verified", "pending"]
            for op in (READ, DOWNLOAD):
                with pytest.raises(ApiRefused, match="irector"):
                    api.call(op, {**args, "audience": "table"})
            if kind == "climate":
                assert result["rows"][0]["id"] == climate
            else:
                assert result["issues"]
                assert {k: [{field: value for field, value in r.items() if field not in ("location", "status")}
                            for r in result["rows"] if r["location"] == k] for k in spans} == spans
        for location, ordinal, axes in winners:
            day, index = divmod(ordinal, 5)
            block = ("dawn", "morning", "afternoon", "evening", "night")[index]
            result = api.call(READ, dict(args, location=location, day=day, block=block, query="no results", offset=20))
            assert not result["rows"]
            assert {axis: [r["mode"], r["id"], r.get("value")] if r else None
                    for axis, r in result["weather"].items()} == axes
        for bad in ({"day": 1}, {"block": "night"}, {"day": False, "block": "night"},
                    {"day": 0, "block": "late"}, {"day": 1, "block": "night", "location": []}):
            with pytest.raises(ApiRefused):
                api.call(READ, {**args, **bad})


def test_malformed_weather_keeps_siblings():
    good = {"id": "ok", "from_fixed": [0, 1], "to_fixed": None, "note": "", "source": "manual",
            "condition": "clear", "seq": 7, "tiebreak": "ok", "set_at": "today", "from": "then"}
    assert not decode("weather_history", json.dumps({"a": [good]}).encode())[1]
    invalid = br'{"id":"x","id":"y"},{"from_fixed":[true,1]},{"note":"\ud800"},{"seq":1e400}'
    rows, issues = decode("weather_history", b'{"a":[' + json.dumps(good).encode() + b',' + invalid + b'],"b":{}}')
    assert len(issues) >= 5 and [r["id"] for r in rows] == ["ok"]
    assert decode("campaign_climate", b'{"default_climate":[] }')[1]
    assert decode("campaign_climate", b'{"default_climate":"a","default_climate":"b"}')[1]


def test_noncanonical_block_positions_still_cover_the_released_ordinals():
    from grimoire.import_v1.weather_history import preview

    data = {"_default": [{"id": "day", "from_fixed": [0, 5], "to_fixed": [2, -1], "condition": "rain"},
                         {"id": "night", "from_fixed": [1, -1], "to_fixed": [0, 5], "wind": "calm"}]}
    rows, issues = decode("weather_history", json.dumps(data).encode())
    assert issues and len(rows) == 2
    assert rows[0]["from_fixed"] == [1, 0] and rows[0]["to_fixed"] == [1, 4]
    assert preview(rows, 0, "night", "")["wind"]["value"] == "calm"
    assert preview(rows, 1, "dawn", "")["wind"] is None
    assert preview(rows, 1, "afternoon", "")["condition"]["value"] == "rain"
    assert preview(rows, 1, "night", "")["condition"] is None


def test_location_and_scene_exclusions(tmp_path):
    env = library(tmp_path)
    with closing(env.store):
        for parent in ("worlds/saltmarch", CAMPAIGN):
            image = f"{parent}/locations/quay/assets/default/image-refs/gallery_1.json"
            selection = replace(Selection.proposed(env.manifest), skip=frozenset({f"v1:{ARCHIVE}:{image}"}))
            sources = env.plan(selection).review()["mapping"].get("instruction_sources", ())
            assert any(r["path"] == WEATHER for r in sources)
        for path in ("worlds/saltmarch/locations/quay.md", CAMPAIGN + "/locations/quay.md",
                     CAMPAIGN + "/scenes/" + SID + ".md", CAMPAIGN + "/appearances.json"):
            selection = replace(Selection.proposed(env.manifest), worlds={"saltmarch": "world:renamed"},
                                skip=frozenset({f"v1:{ARCHIVE}:{path}"}))
            sources = env.plan(selection).review()["mapping"].get("instruction_sources", ())
            assert not any(r["path"] == WEATHER for r in sources)
            assert any(r["path"] == CLIMATE for r in sources) == ("/locations/" in path)
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, [say("A wind blows."), say("The bell rings.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        device("post", chat=chat, text="Where are we?")
        device("generate", chat=chat, director=True, speakers=[str(MARA)])
        assert len(prompts(device)) == 2 and all(PRIVATE not in p for p in prompts(device))


def test_weather_precedence_and_numeric_precision(tmp_path):
    env = library(tmp_path)
    base = {"from_fixed": [-2**55 - 1, 0], "source": "manual", "seq": 2**55 + 1, "note": "", "set_at": "b",
            "tiebreak": "tie", "condition": "rain"}
    rows = [dict(base, id="winner"), dict(base, id="later", condition="snow"),
            dict(base, id="earlier", set_at="a", condition="sun"),
            dict(base, id="low", seq=2**55, set_at="c", condition="gloom")]
    with closing(env.store):
        write(env.v1, WEATHER, json.dumps({"_default": rows}))
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root) as device:
        result = AppApi(device.api).call(READ, {**ARGS, "kind": "weather", "day": 0, "block": "dawn"})
        assert result["weather"]["condition"]["id"] == "winner"
        assert result["rows"][0]["seq"] == str(base["seq"])
        assert result["rows"][0]["from_fixed"][0] == str(base["from_fixed"][0])


def test_weather_browser(tmp_path, browser):  # noqa: F811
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
        page.get_by_role("button", name="Campaign climate").click()
        page.get_by_text("temperate-interior", exact=True).wait_for()
        page.get_by_role("button", name="Weather overrides").click()
        page.get_by_text(PRIVATE, exact=False).first.wait_for()
        assert page.evaluate("typeof window.storm") == "undefined"
        page.get_by_label("V1 fixed day").fill("-1")
        page.get_by_label("V1 weather block").select_option("morning")
        page.get_by_label("V1 location ID").fill("quay")
        page.get_by_role("button", name="Filter history").click()
        page.get_by_text("condition · ice · i", exact=True).wait_for()
        page.get_by_text("wind · suppressed · i", exact=True).wait_for()
        page.close()
