"""User-authored reference files survive an offline, scoped V1 migration."""
import base64
import json
from contextlib import closing
from dataclasses import replace

import pytest

from grimoire.app.appapi import AppApi
from grimoire.core.identity import SourceRef
from grimoire.import_v1 import Selection
from grimoire.import_v1.catalog import Catalog
from grimoire.scene_material import read_file
from grimoire.store.layout import address_parts
from grimoire.textapi import ApiRefused
from image_fixtures import handle
from import_fixtures import ARCHIVE, CAMPAIGN_ID, Env
from scene_fixtures import secure
from store_helpers import OWNER
from test_v1_catalog_browser import browser, page_at, serve  # noqa: F401
from test_v1_portrayal_release import run_tagged, tagged  # noqa: F401
from textapi_fixtures import DESKTOP, Device, pair_devices, phone_library, serving
from v1_fixture import tree_digest, write

TAGS = "worlds/saltmarch/tags.md"
CALENDAR = "worlds/saltmarch/calendar.json"
STYLE = "styles/fog.md"
PRICES, CHORES = "pricing.json", "chores.json"
ALL = {TAGS, CALENDAR, STYLE, PRICES, CHORES}
READ = "imports.v1_reference_files"
ARGS = {"archive_id": ARCHIVE, "audience": "director", "run": 1}
MARKER = "REJECTED_PRIVATE_TEST_VALUE"
GUIDE = "<script>window.guide = true</script>\n  Late afternoon.\n"


def library(tmp_path):
    env = Env(tmp_path)
    rates = {"prompt_usd_per_1k": "0.2", "completion_usd_per_1k": 0.4}
    calendar = {"primary": {"provider": "gregorian", "region": "", "custom_holidays": [
        {"name": "Signal Day", "month": 1, "day": "2"},
        {"name": "Signal Monday", "month": "1", "weekday": "0", "nth": "2"}]},
        "secondary": {"provider": "hebrew", "anchor": {"native": "5787", "gregorian": "2026-01-01"}},
        "confirmed": True, "stale_after_days": "33", "warn_days": 0}
    write(env.v1, CALENDAR, json.dumps(calendar))
    write(env.v1, TAGS, "---\ncanal: Channel district\nreed: Rushes\n---\n")
    write(env.v1, STYLE, "---\nname: Fog\ndescription: Haze\ntags: fog, mist ,\n---\n\n" + GUIDE)
    write(env.v1, CHORES, json.dumps({"ignored": ["unpriced", CAMPAIGN_ID + ":owed", "cover"]}))
    write(env.v1, PRICES, json.dumps({"": rates, "demo/*": dict(rates, cache_read_usd_per_1k=0),
        "demo/n*": dict(rates, prompt_usd_per_1k=5), "demo/now": dict(rates, completion_usd_per_1k=0)}))
    env.rescan()
    return env


def review(env):
    catalog = Catalog(env.store, home=env.home, environ={})
    result = catalog.refresh(env.v1, ARCHIVE)

    def plan(**selected):
        return catalog.plan(ARCHIVE, result["generation"], selected or {"whole_library": True},
                            handle=handle(), owner=OWNER)
    return plan


def captured(plan):
    return {r["path"] for r in plan.review()["mapping"].get("instruction_sources", ())} & ALL


def test_scope_and_offline_released_readers(tmp_path, tagged):  # noqa: F811
    env = library(tmp_path)
    with closing(env.store):
        expected = run_tagged(tagged, env, """
import json, sys
from pathlib import Path
from grimoire.store import pricing, chores, styles, tags, calendars
from grimoire.store.calendars.gregorian import GregorianProvider
world = Path(sys.argv[1]) / "worlds/saltmarch"
for rule in calendars.read_calendar(world)["primary"]["custom_holidays"]:
    GregorianProvider({}).validate_rule(rule)
assert any(x["id"]=="fog" and not x["built_in"] for x in styles.list_styles())
models = ["demo/now", "demo/new", "demo/another", "other"]
table = pricing.read_pricing()
print(json.dumps([tags.read_tags(world), calendars.read_calendar(world), sorted(chores.ignored()),
                  styles.read_style("fog"), table, {k:pricing.rate_for(table,k) for k in models}]))
""")
        before = tree_digest(env.v1)
        files = {p: (env.v1 / p).read_bytes() for p in ALL}
        assert captured(env.plan()) == ALL
        assert captured(env.plan(Selection.proposed(env.manifest))) == {TAGS, CALENDAR}
        plan = review(env)
        assert not captured(plan(campaigns=[CAMPAIGN_ID]))
        assert captured(plan(worlds=["saltmarch"])) == {TAGS, CALENDAR}
        full = plan()
        assert captured(full) == ALL
        assert full.review()["provider_calls"] == 0
        assert not ALL.intersection(row["path"] for row in full.review()["losses"])
        full.apply()
        assert not plan().preview()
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
        catalog = api.call(READ, ARGS)
        refs = {r["path"]: r["edition"] for r in catalog["editions"]}
        assert set(refs) == ALL

        def detail(path, **fields):
            return api.call(READ, {**ARGS, "edition": refs[path], **fields})

        for path in ALL:
            assert base64.b64decode(detail(path, original=True)["original"]) == files[path]
            uses = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": path})["rows"][0]["uses"]
            assert [u["status"] for u in uses] == ["verified", "verified", "pending"]
        assert {r["id"]: r["label"] for r in detail(TAGS)["rows"]} == expected[0]
        assert detail(CALENDAR)["rows"][0] == expected[1]
        assert sorted(r["id"] for r in detail(CHORES)["rows"]) == expected[2]
        assert detail(STYLE)["rows"][0] == expected[3]
        assert {r["id"]: r["rates"] for r in detail(PRICES)["rows"]} == expected[4]
        for model, rates in expected[5].items():
            assert detail(PRICES, model=model, query="nothing")["matched"]["rates"] == rates
        assert detail(TAGS, query="CHANNEL")["total"] == 1
        for fields in ({"audience": "table"}, {"run": 0}, {"archive_id": "other"}, {"edition": "wrong"}):
            with pytest.raises(ApiRefused):
                api.call(READ, {**ARGS, "edition": refs[STYLE], "original": True, **fields})


def test_partial_inputs_never_publish_rejected_json(tmp_path):
    env = library(tmp_path)
    with closing(env.store):
        write(env.v1, PRICES, '{"free":{"prompt_usd_per_1k":0,"completion_usd_per_1k":0},'
              '"bad":{"prompt_usd_per_1k":1,"extra":"' + MARKER + '"},"dup":1,"dup":2}')
        write(env.v1, CHORES, json.dumps({"ignored": ["unpriced", {MARKER: True}, MARKER], MARKER: 1}))
        write(env.v1, CALENDAR, json.dumps({"primary": {"provider": "gregorian", "anchor": {MARKER: MARKER},
              "custom_holidays": [{"name": "Day", "month": 2, "day": 2, "extra": MARKER}]}}))
        plan = review(env)()
        assert {PRICES, CHORES, CALENDAR} <= {r["path"] for r in plan.review()["losses"]}
        assert MARKER not in json.dumps(plan.review())
        plan.apply()
        for row in plan.review()["mapping"]["instruction_sources"]:
            if row["path"] in (PRICES, CHORES, CALENDAR):
                assert MARKER.encode() not in read_file(env.store, SourceRef.parse(row["ref"]), OWNER)
        root = env.store.root
    assert all(MARKER.encode() not in f.read_bytes() for f in root.rglob("*") if f.is_file())
    secure(root)
    with Device(root) as device:
        api = AppApi(device.api)
        refs = {r["path"]: r["edition"] for r in api.call(READ, ARGS)["editions"]}
        for path in (PRICES, CHORES, CALENDAR):
            args = {**ARGS, "edition": refs[path]}
            result = api.call(READ, args)
            assert result["partial"] and MARKER not in json.dumps(result)
            with pytest.raises(ApiRefused):
                api.call(READ, {**args, "original": True})
            if path == PRICES:
                assert api.call(READ, {**args, "model": "free"})["matched"]["rates"]["prompt_usd_per_1k"] == 0
                assert api.call(READ, {**args, "model": "unknown"})["matched"] is None


def test_connection_fields_never_become_reference_files(tmp_path):
    env = library(tmp_path)
    with closing(env.store):
        for path, key in ((STYLE, "api_key"), (TAGS, "openrouter_key")):
            write(env.v1, path, f"---\nname: Example\n{key}: {MARKER}\n{key}: \n---\n")
        plan = review(env)()
        report = plan.review()
        assert captured(plan) == ALL - {STYLE, TAGS}
        assert {STYLE, TAGS} <= {r["path"] for r in report["losses"]}
        assert MARKER not in json.dumps(report)
        plan.apply()
        for row in report["mapping"]["instruction_sources"]:
            assert MARKER.encode() not in read_file(env.store, SourceRef.parse(row["ref"]), OWNER)
        root = env.store.root
    secure(root)
    with Device(root) as device:
        api = AppApi(device.api)
        assert {row["path"] for row in api.call(READ, ARGS)["editions"]} == ALL - {STYLE, TAGS}


def test_checked_editions_and_stale_runs(tmp_path, monkeypatch):
    env = library(tmp_path)
    with closing(env.store):
        first = review(env)()
        style = next(r for r in first.review()["mapping"]["instruction_sources"] if r["path"] == STYLE)
        first.apply()
        write(env.v1, STYLE, "Another guide")
        review(env)().apply()
        assert not review(env)().preview()
        root = env.store.root
        damaged = root.joinpath(*address_parts(SourceRef.parse(style["ref"])))
    secure(root)
    with Device(root) as device:
        api = AppApi(device.api)
        with pytest.raises(ApiRefused):
            api.call(READ, ARGS)
        args = {**ARGS, "run": 2, "query": "fog.md"}
        versions = api.call(READ, args)["editions"]
        assert len(versions) == 2
        with monkeypatch.context() as m:
            m.setattr("grimoire.import_v1.story_ledgers.held", lambda store, path: path.endswith(damaged.name))
            with pytest.raises(ApiRefused):
                api.call(READ, {**args, "edition": style["ref"], "original": True})
        other, = [r["edition"] for r in versions if r["edition"] != style["ref"]]
    damaged.write_bytes(b"damaged")
    with Device(root) as device:
        api = AppApi(device.api)
        with pytest.raises(ApiRefused):
            api.call(READ, {**args, "edition": style["ref"]})
        assert api.call(READ, {**args, "edition": other, "query": ""})["rows"][0]["body"] == "Another guide"


def test_alias_skip_and_damaged_refresh(tmp_path):
    env = library(tmp_path)
    with closing(env.store):
        env.plan().apply()
        alias = "worlds/saltmarch/TAGS.MD"
        (env.v1 / TAGS).rename(env.v1 / alias)
        write(env.v1, PRICES, "{")
        refused = "styles/f\u200bog.md"
        write(env.v1, refused, "Unrepresentable name")
        env.rescan()
        reviewed = env.plan().review()
        assert {"path": refused, "reason": "legacy_id_refused"} in reviewed["unresolved"]
        assert any(row["path"] == STYLE for row in reviewed["mapping"]["instruction_sources"])
        assert any(row["path"] == alias for row in reviewed["mapping"]["instruction_sources"]) == (env.v1 / TAGS).exists()
        assert reviewed["file_coverage"][PRICES]["uses"] == [
            {"operation": "use_custom_prices", "reason": "transfer_pending", "status": "pending"}]
        selected = replace(Selection.proposed(env.manifest), skip=frozenset({f"v1:{ARCHIVE}:{TAGS}"}))
        assert not any(row["path"] == alias for row in env.plan(selected).review()["mapping"]["instruction_sources"])


def test_price_limit_and_pagination(tmp_path):
    env = library(tmp_path)
    with closing(env.store):
        rates = {"prompt_usd_per_1k": 0, "completion_usd_per_1k": 0}
        write(env.v1, PRICES, json.dumps({"invalid": {}, **{f"row{i}": rates for i in range(501)}}))
        for i in range(21):
            write(env.v1, f"styles/guide{i:02}.md", "Body")
        review(env)().apply()
        root = env.store.root
    secure(root)
    with Device(root) as device:
        api = AppApi(device.api)
        last = api.call(READ, {**ARGS, "offset": 20, "query": "guide"})
        assert last["total"] == 21 and last["editions"][0]["path"] == "styles/guide20.md"
        item, = api.call(READ, {**ARGS, "query": PRICES})["editions"]
        args = {**ARGS, "edition": item["edition"]}
        page = api.call(READ, {**args, "offset": 480, "model": "row500"})
        assert page["total"] == 500 and page["matched"] is None and page["partial"]
        assert {r["id"] for r in page["rows"]} == {f"row{i}" for i in range(480, 500)}


def test_reference_browser(tmp_path, browser):  # noqa: F811
    env = library(tmp_path)
    with closing(env.store):
        review(env)().apply()
        root = env.store.root
    secure(root)
    with serve(root) as url:
        page = page_at(browser, url)
        page.get_by_role("button", name="Show the last import report").click()
        page.get_by_text("Imported library and world files", exact=True).click()
        page.get_by_role("button", name=STYLE).click()
        page.get_by_text("Late afternoon.", exact=False).first.wait_for()
        assert page.evaluate("typeof window.guide") == "undefined"
        with page.expect_download() as download:
            page.get_by_role("button", name="Download original", exact=True).click()
        assert download.value.path().read_bytes() == (env.v1 / STYLE).read_bytes()
        page.get_by_role("button", name=PRICES).click()
        page.get_by_label("V1 model name").fill("demo/new")
        page.get_by_role("button", name="Look up rates").click()
        page.get_by_text("Matched demo/n*", exact=True).wait_for()
        page.get_by_role("button", name=CALENDAR).click()
        page.get_by_text("Warnings disabled", exact=False).wait_for()
        page.close()
