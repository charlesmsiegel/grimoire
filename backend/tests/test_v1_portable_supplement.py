"""Approved library-only preferences, inert calendar source and private prompt captures."""
import base64
import json
from contextlib import closing

import pytest

from grimoire.app.appapi import AppApi
from grimoire.core.identity import SourceRef
from grimoire.import_v1 import Selection
from grimoire.scene_material import read_file
from grimoire.textapi import ApiRefused
from import_fixtures import ARCHIVE, CAMPAIGN_ID, Env
from scene_fixtures import secure
from store_helpers import OWNER
from test_v1_catalog_browser import browser, page_at, serve  # noqa: F401
from test_v1_portrayal_release import run_tagged, tagged  # noqa: F401
from test_v1_reference_files import ARGS, READ, review
from textapi_fixtures import DESKTOP, Device, pair_devices, phone_library, serving
from v1_fixture import CAMPAIGN, SID, frontmatter, tree_digest, write

CONFIG = "config.md"
CODE = "calendars/fog.py"
ROOT = CAMPAIGN + "/prompts/"
INDEX = ROOT + "index.json"
PROMPT = ROOT + "000001.json"
LOCAL = "LOCAL_ONLY_SYNTHETIC"
PRIVATE = "<script>window.leaked=1</script> Hidden signal"
SETTINGS = {"system_prompt": PRIVATE, "user_label": "Guide", "assistant_label": "Scribe", "default_style_id": "fog",
            "length_blocks": "5", "role_primary_model": "sample", "use_voice_preset": "brief"}
PLUGIN = (b"from grimoire.store.calendars.base import register\r\n"
          b"from grimoire.store.calendars.gregorian import GregorianProvider\r\n"
          b"register('fog', GregorianProvider, 'Fog days')\r\n")
SECTION = {"label": "Earlier", "text": PRIVATE, "tier": "high", "tokens": 5, "trimmed": 0, "dropped": True}


def library(tmp_path):
    env = Env(tmp_path)
    fields = {"inference_format": "2", "inference_retired": "1", **SETTINGS,
              "role_primary_provider": LOCAL, "backup_dir": LOCAL, "active_connection_id": LOCAL}
    write(env.v1, CONFIG, frontmatter(list(fields.items())))
    write(env.v1, CODE, PLUGIN)
    return env


def selected(plan):
    return {r["path"]: r for r in plan.review()["mapping"].get("instruction_sources", ())
            if r["path"] in (CONFIG, CODE, INDEX) or r["path"].startswith(ROOT)}


def test_release_and_disconnected_peer(tmp_path, tagged):  # noqa: F811
    env = library(tmp_path)
    with closing(env.store):
        keys, actual, providers, calls = run_tagged(tagged, env, """
import json, sys
from grimoire.store import config, context, prompt_log
from grimoire.store.calendars.base import list_providers
cid = sys.argv[2]
rows = []
for scene, op in [("001--the-tide-comes-in", ""), ("", "decide"), ("", "tools")]:
    content = context.context_breakdown(cid, scene) if scene else {"sections": [""" + repr(SECTION) + """]}
    key = prompt_log.record(cid, scene, "test", content, "demo", operation=op)
    rows.append([scene, prompt_log.read_entry(cid, key, scene)])
print(json.dumps([config._CONFIG_KEYS, config.read_config(), list_providers(), rows]))
""")
        assert all(actual[k] == v for k, v in SETTINGS.items())
        assert {"id": "fog", "name": "Fog days"} in providers
        assert "scene_focus" in calls[0][1]["prompt_field_statuses"]
        assert any(row.get("entries") for row in calls[0][1]["sections"])
        env.rescan()
        before = tree_digest(env.v1)
        assert not selected(env.plan(Selection.proposed(env.manifest)))
        plan = review(env)
        assert not selected(plan(campaigns=[CAMPAIGN_ID]))
        whole = plan()
        files = selected(whole)
        assert {CONFIG, CODE, INDEX, PROMPT} <= files.keys()
        from grimoire.import_v1.portable_settings import PORTABLE, LOCAL_KEYS
        assert set(keys) == PORTABLE | LOCAL_KEYS and not PORTABLE & LOCAL_KEYS
        report = whole.review()
        assert not files.keys() & {r["path"] for r in report["losses"]}
        assert report["provider_calls"] == 0 and LOCAL not in json.dumps(report) and PRIVATE not in json.dumps(report)
        whole.apply()
        assert not plan().preview()
        assert tree_digest(env.v1) == before
        root = env.store.root
        raw_index = (env.v1 / INDEX).read_bytes()
    env.v1.rename(tmp_path / "offline")
    secure(root)
    phone = phone_library(tmp_path / "phone")
    pair_devices(root, phone)
    with Device(root) as sender, serving(sender) as service:
        with Device(phone, peers={DESKTOP: service.address}) as receiver:
            assert receiver("sync", peer=DESKTOP)["status"] == "synced"
    with Device(phone) as device:
        api = AppApi(device.api)
        refs = {r["path"]: r["edition"] for r in api.call(READ, ARGS)["editions"]}
        assert files.keys() <= refs.keys()
        def download(path, key):
            args = {**ARGS, "edition": refs[path], key: True}
            with pytest.raises(ApiRefused):
                api.call(READ, {**args, "audience": "table"})
            raw = base64.b64decode(api.call(READ, args)[key])
            assert LOCAL.encode() not in raw
            uses = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": path})["rows"][0]["uses"]
            assert any(u["operation"] == "read_reference_" + key and u["status"] == "verified" for u in uses)
            return raw
        assert download(CODE, "original") == PLUGIN
        assert download(INDEX, "original") == raw_index
        assert json.loads(download(CONFIG, "portable"))["settings"] == SETTINGS
        with pytest.raises(ApiRefused):
            download(CONFIG, "original")
        for scene, data in calls:
            path = ROOT + data["id"] + ".json"
            saved = json.loads(download(path, "portable"))
            assert saved["entry"]["scene"] == scene and saved["payload"] == data
            assert download(path, "original") == (tmp_path / "offline" / path).read_bytes()


def prompt(env, scene=SID, *, extra=None, other=None):
    meta = {"id": "000001", "task": "demo", "ts": "then", "model": "demo",
            "total_tokens": 1, "dropped_tokens": 0, "budget_tokens": 2}
    row = dict(meta, scene=scene)
    write(env.v1, INDEX, json.dumps({"next": 2, "entries": [row, *([dict(row, scene=other)] if other else [])]}))
    write(env.v1, PROMPT, json.dumps({**meta, "sections": [SECTION], **(extra or {})}))


def test_distinct_capture_editions_and_failed_reads(tmp_path, monkeypatch):
    env = library(tmp_path)
    with closing(env.store):
        prompt(env)
        first = review(env)()
        before = selected(first)[PROMPT]["ref"]
        first.apply()
        prompt(env, scene="another-scene")
        next_plan = review(env)()
        assert before != selected(next_plan)[PROMPT]["ref"]
        next_plan.apply()
        root = env.store.root
    secure(root)
    with Device(root) as device:
        api = AppApi(device.api)
        args = {**ARGS, "query": PROMPT, "run": 2}
        versions = api.call(READ, args)["editions"]
        assert len(versions) == 2
        for item in versions:
            selected_args = {**args, "edition": item["edition"], "portable": True}
            result = json.loads(base64.b64decode(api.call(READ, selected_args)["portable"]))
            assert result["entry"]["scene"] == (SID if item["edition"] == before else "another-scene")
            with monkeypatch.context() as m:
                m.setattr("grimoire.import_v1.story_ledgers.held", lambda *_: True)
                with pytest.raises(ApiRefused):
                    api.call(READ, selected_args)
            with pytest.raises(ApiRefused):
                api.call(READ, {**selected_args, "original": True})


def test_untrusted_and_unindexed_content_remains_visible_as_a_gap(tmp_path):
    env = library(tmp_path)
    with closing(env.store):
        prompt(env, other="ambiguous")
        write(env.v1, CODE, 'import os\nAPI_KEY = "' + LOCAL + '"\n')
        write(env.v1, "calendars/other.py", 'settings = {"access_token": "' + LOCAL + '"}')
        write(env.v1, "calendars/_helper.py", "raise AssertionError()")
        write(env.v1, CONFIG, frontmatter([("api_key", LOCAL), ("user_label", "One"), ("user_label", "Two"),
                                           ("unknown_option", LOCAL)]))
        bad = review(env)()
        assert set(selected(bad)) == {CONFIG, INDEX}
        assert {INDEX, PROMPT, CODE} <= {r["path"] for r in bad.review()["losses"]}
        assert LOCAL not in json.dumps(bad.review())
        prompt(env, extra={"diagnostics": {"base_url": LOCAL}, "sampling": {"provider_config": [LOCAL]},
                           "sections": [dict(SECTION, unknown=LOCAL, names={"lease": LOCAL, "connection_id": LOCAL}),
                                        dict(SECTION, text="api_key: " + LOCAL)]})
        write(env.v1, ROOT + "000003.json", json.dumps({"unknown": LOCAL}))
        plan = review(env)()
        report = plan.review()
        assert {PROMPT, CODE, ROOT + "000003.json"} <= {r["path"] for r in report["losses"]}
        assert any(r["reason"] == "prompt_inventory_mismatch" for r in report["unresolved"])
        assert any(r["legacy_id"].endswith(":config.md") for r in report["unresolved"])
        assert LOCAL not in json.dumps(report)
        saved = selected(plan)
        assert saved.keys() == {CONFIG, INDEX, PROMPT}
        plan.apply()
        for row in saved.values():
            raw = read_file(env.store, SourceRef.parse(row["ref"]), OWNER)
            assert LOCAL.encode() not in raw
        root = env.store.root
    secure(root)
    with Device(root) as device:
        api = AppApi(device.api)
        for path in (PROMPT, CONFIG):
            args = {**ARGS, "edition": saved[path]["ref"]}
            with pytest.raises(ApiRefused):
                api.call(READ, {**args, "original": True})
            view = api.call(READ, args)
            assert view["partial"] and LOCAL not in json.dumps(view)
            clean = json.loads(base64.b64decode(api.call(READ, {**args, "portable": True})["portable"]))
            if path == PROMPT:
                assert clean["payload"]["sections"] == [dict(SECTION, names={})]
            else:
                assert clean["settings"] == {"user_label": "Two"}


def test_preservation_browser(tmp_path, browser):  # noqa: F811
    env = library(tmp_path)
    with closing(env.store):
        prompt(env)
        review(env)().apply()
        root = env.store.root
    secure(root)
    with serve(root) as url:
        page = page_at(browser, url)
        page.get_by_role("button", name="Show the last import report").click()
        page.get_by_text("Imported library and world files", exact=True).click()
        page.get_by_role("button", name=CONFIG, exact=True).click()
        page.get_by_text("Hidden signal", exact=False).first.wait_for()
        assert page.evaluate("typeof window.leaked") == "undefined"
        with page.expect_download() as download:
            page.get_by_role("button", name="Download portable JSON").click()
        assert json.loads(download.value.path().read_bytes())["settings"] == SETTINGS
        page.get_by_role("button", name=CODE, exact=True).click()
        with page.expect_download() as download:
            page.get_by_role("button", name="Download original", exact=True).click()
        assert download.value.suggested_filename.endswith(".py.txt")
        assert download.value.path().read_bytes() == PLUGIN
        page.close()


def test_inspector_sources_and_local_declarations():
    from grimoire.import_v1.portable_settings import settings, sensitive
    from grimoire.import_v1.prompt_archive import payload
    for key in ("token", "SECRET_KEY", "active_connection_id", "campaign_root", "OPENROUTER_API_KEY"):
        assert sensitive(f'{key} = "{LOCAL}"')
    assert settings(b"---\nuser_label: Guide\n---") == ({"user_label": "Guide"}, False)
    section = dict(SECTION, entries=[{"ref": "items:bell", "priority": 1, "level": 0, "keep": True,
                                      "reason": {"type": "owner", "owner": "characters:jo"}}],
                   names={"characters:jo": "Jo"}, notes=[dict(level=1, name="Post", every=2, depth=2, tokens=1)],
                   history={"coverage": {"verdict": "good", "tiers": [1]},
                            "epistemic": {"perspective": "narrator", "decided": True,
                                          "names": {"characters:jo": "Jo"},
                                          "items": [{"header": {"title": "Earlier"}, "stood": True,
                                                     "known_to": ["characters:jo"], "suspected_by": [],
                                                     "by_ref": {"characters:jo": {"0": ["known", "seen"], "summary": []}},
                                                     "slices": [{"part": "summary", "access": "known",
                                                                 "posts": [], "basis": [], "keys": [{
                                                                     "key": "earlier", "part": "summary", "variant": "",
                                                                     "digest": "abc", "shown": "text"}]}]}]},
                            "plan": {"plans": [{"needs_history": True, "scopes": ["same"], "max_scenes": 2}]},
                            "items": [{"ranks": [{"round": 1, "rank": 1, "signal": "lexical"}]}]})
    doc = dict(id="1", model="demo", ts="now", task="test", total_tokens=3, dropped_tokens=1, budget_tokens=5,
               sections=[section])
    assert payload(json.dumps(doc).encode(), "1") == (doc, False)
    section["history"]["hidden"] = LOCAL
    section["names"]["campaign_root"] = LOCAL
    saved, partial = payload(json.dumps(doc).encode(), "1")
    assert partial and LOCAL not in json.dumps(saved)
    assert saved["sections"][0]["history"]["coverage"]["tiers"] == [1]
    assert saved["sections"][0]["names"] == {"characters:jo": "Jo"}


def test_malformed_or_ambiguous_listing_never_authorizes_payload(tmp_path):
    env = library(tmp_path)
    with closing(env.store):
        prompt(env)
        item = json.loads((env.v1 / INDEX).read_bytes())["entries"][0]
        invalid = dict(item, operation={})
        for rows in ([invalid], [item, invalid]):
            write(env.v1, INDEX, json.dumps({"entries": rows}))
            plan = review(env)()
            assert PROMPT not in selected(plan)
            assert PROMPT in {r["path"] for r in plan.review()["losses"]}
        for counter in ("legacy", None, float("inf")):
            write(env.v1, INDEX, json.dumps({"next": counter, "entries": [item]}))
            assert PROMPT not in selected(review(env)())
        for values in ({}, {"next": "2"}):
            write(env.v1, INDEX, json.dumps({**values, "entries": [item]}))
            assert PROMPT in selected(review(env)())
