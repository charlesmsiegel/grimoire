"""Released sampler catalog, selection precedence and the V2 Models entry point."""

import base64
import json
import re
from contextlib import closing
from hashlib import sha256

from grimoire.app.appapi import AppApi
from grimoire.app.adapters import providers
from grimoire.textapi import ApiRefused

import pytest

from import_fixtures import ARCHIVE, CAMPAIGN_ID, Env
from scene_fixtures import secure
from test_v1_catalog_browser import browser, serve  # noqa: F401
from test_v1_portrayal_release import run_tagged, tagged  # noqa: F401
from textapi_fixtures import Device
from v1_fixture import CAMPAIGN, tree_digest, write


def test_released_catalog_keeps_the_named_none_and_a_known_empty_preset(tmp_path, tagged):  # noqa: F811
    env = Env(tmp_path)
    with closing(env.store):
        raw = b'{"name":"None","params":{"temperature":0,"top_p":0.85,"new_knob":17},"notes":"Synthetic note","source":"Synthetic setup"}\n'
        other = b'{"name":"Quiet empty","params":"bad shape"}\n'
        write(env.v1, "sampler_presets/none.json", raw)
        write(env.v1, "sampler_presets/empty.json", other)
        write(env.v1, "sampler_presets/broken.json", "{")
        expected = run_tagged(tagged, env, """
import json
from grimoire.store import sampler_presets, routing
from grimoire.store.inference.cascade import preset_for

route = next(row for row in routing.ROUTES if row.key == 'scene')
known = sampler_presets.exists
common = {'preset_scene': 'none'}
def choice(selected):
    return preset_for(route, None, campaign={'preset_scene': selected}, glob=common, known=known)
print(json.dumps({'rows': sampler_presets.list_presets(), 'empty': choice('empty'), 'missing': choice('missing'),
                  'clear': choice(sampler_presets.PRESET_CLEAR)}))
""")
        assert expected["empty"] == ["empty", "campaign"]
        assert expected["missing"] == ["none", "global"]
        assert expected["clear"] == ["", "campaign"]
        env.rescan()
        source = tree_digest(env.v1)
        env.plan().apply()
        offlined = env.v1.rename(tmp_path / "offline")
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        response = api.call("providers.sampler_presets", {"archive_id": ARCHIVE})
        rows = {row["id"]: row for row in response["presets"]}
        for row in expected["rows"]:
            assert rows[row["id"]]["source"] == row
        assert rows["empty"]["disposition"] == "known_empty" and rows["broken"]["disposition"] == "source_unreadable"
        for name, data in (("none", raw), ("empty", other)):
            saved = api.call("providers.sampler_preset_original", {"archive_id": ARCHIVE,
                             "path": f"sampler_presets/{name}.json", "sha256": sha256(data).hexdigest()})
            assert base64.b64decode(saved["data"]) == data
        coverage, = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": "sampler_presets/none.json"})["rows"]
        assert {use["operation"]: use["status"] for use in coverage["uses"]} == {
            "read_sampler_original": "verified", "open_sampler_preset": "verified",
            "apply_scene_temperature": "pending", "apply_other_sampling_controls": "pending",
            "apply_non_scene_sampling_routes": "pending", "review_sampler_scene_scope": "pending",
        }
    assert tree_digest(offlined) == source


def test_inventory_keeps_only_sampling_lookup_coordinates_from_settings(tmp_path):
    env = Env(tmp_path)
    with closing(env.store):
        write(env.v1, "config.md", "---\ninference_format: 2\ninference_retired: 1\npreset_scene: missing-global\n"
              "private_token: DO-NOT-COPY-SYNTHETIC-VALUE\n---\n")
        path = f"{CAMPAIGN}/campaign.md"
        original = (env.v1 / path).read_text(encoding="utf-8")
        write(env.v1, path, original.replace("---\n", "---\ninference_format: 2\ninference_retired: 1\n"
                                             "preset_scene: missing-campaign\n", 1))
        manifest = env.rescan()
        assert manifest["scene_sampling"]["global"] == {"format": "2", "retired": True, "scene": "missing-global"}
        assert manifest["scene_sampling"]["campaigns"][CAMPAIGN_ID] == {
            "format": "2", "retired": True, "scene": "missing-campaign",
        }
        assert "DO-NOT-COPY-SYNTHETIC-VALUE" not in json.dumps(manifest)


def test_models_page_corrects_a_preset_and_downloads_the_original(tmp_path, browser):  # noqa: F811
    env = Env(tmp_path)
    raw = b'{"name":"Watch at dusk","notes":"Written in V1","params":{"temperature":2}}\n'
    with closing(env.store):
        write(env.v1, "sampler_presets/watch.json", raw)
        env.rescan()
        env.plan().apply()
        env.v1.rename(tmp_path / "unavailable-source")
        root = env.store.root
    secure(root)
    with serve(root) as url:
        page = browser.new_page(accept_downloads=True)
        try:
            page.goto(url)
            page.get_by_role("heading", name="Your characters").wait_for()
            page.evaluate("location.hash = '#/providers'")
            page.get_by_text("Imported scene sampling presets", exact=True).click()
            page.get_by_text("Watch at dusk", exact=True).wait_for()
            page.get_by_text("Correct sampling preset", exact=True).click()
            page.get_by_label("Preset name", exact=True).fill("Harbor watch")
            page.get_by_label("Preset notes", exact=True).fill("Reviewed in V2")
            page.get_by_role("button", name="Preview preset correction").click()
            apply = page.get_by_role("button", name="Apply reviewed preset correction")
            apply.click()
            apply.wait_for(state="detached")
            entry = page.get_by_role("list", name="Sampling presets").get_by_role("listitem").filter(has_text="Harbor watch")
            entry.get_by_text("Reviewed in V2", exact=True).wait_for()
            entry.get_by_text("Original preset editions", exact=True).click()
            with page.expect_download() as saved:
                entry.get_by_role("button", name="Download watch.json", exact=False).click()
            assert saved.value.path().read_bytes() == raw
        finally:
            page.close()
    with Device(root, runtime=False) as device:
        rows = AppApi(device.api).call("providers.sampler_presets", {"archive_id": ARCHIVE})["presets"]
        row, = rows
        assert row["current"]["name"] == "Harbor watch"
        assert row["source"]["name"] == "Watch at dusk"


def test_pending_sampler_review_keeps_the_rendered_archive_and_scope(tmp_path, browser):
    from playwright.sync_api import expect

    from grimoire.import_v1 import plan_import
    from grimoire.migrate_v1 import render_json, scan
    from image_fixtures import handle
    from import_fixtures import CLOCK
    from store_helpers import OWNER
    from v1_fixture import frontmatter

    env = Env(tmp_path)
    second = tmp_path / "second-v1"
    with closing(env.store):
        write(env.v1, "sampler_presets/home.json", '{"name":"First preset","params":{"temperature":0.3}}')
        env.rescan()
        env.plan().apply()
        write(second, "pcs/courier/pc.md", frontmatter([("name", "Courier"), ("default_version", "default")]))
        write(second, "sampler_presets/home.json", '{"name":"Second preset","params":{"temperature":0.7}}')
        root = env.store.root
        manifest = scan(second, archive_id="second", destination=root, home=env.home, environ={}).manifest
        plan_import(env.store, second, json.loads(render_json(manifest)), handle=handle(), owner=OWNER,
                    clock=lambda: CLOCK, home=env.home, environ={}).apply()
        env.v1.rename(tmp_path / "first-offline")
        second.rename(tmp_path / "second-offline")
    secure(root)
    with serve(root) as url:
        page = browser.new_page()
        try:
            page.add_init_script("""
                const fetchOriginal = window.fetch.bind(window);
                window.fetch = async (...args) => {
                    const reply = await fetchOriginal(...args);
                    if (reply.url.endsWith("/api/providers.sampler_preset_plan") && !window.releaseSamplerPlan) {
                        await new Promise(resolve => { window.releaseSamplerPlan = resolve; });
                    }
                    return reply;
                };
            """)
            page.goto(url)
            page.get_by_role("heading", name="Your characters").wait_for()
            page.evaluate("location.hash = '#/providers'")
            page.get_by_text("Imported scene sampling presets", exact=True).click()
            expect(page.get_by_text("First preset", exact=True)).to_be_visible()
            page.get_by_text("Correct sampling preset", exact=True).click()
            page.get_by_label("Preset name", exact=True).fill("Renamed first preset")
            page.get_by_role("button", name="Preview preset correction", exact=True).click()
            page.wait_for_function("() => typeof window.releaseSamplerPlan === 'function'")
            archive = page.get_by_label("Imported archive", exact=True)
            scope = page.get_by_label("Preset scope", exact=True)
            archive.select_option("second")
            scope.select_option(CAMPAIGN_ID)
            expect(archive).to_have_value(ARCHIVE)
            expect(scope).to_have_value("")
            page.evaluate("window.releaseSamplerPlan()")
            apply = page.get_by_role("button", name="Apply reviewed preset correction", exact=True)
            expect(apply).to_be_enabled()
            archive.select_option("second")
            expect(archive).to_have_value("second")
            expect(page.get_by_text("Second preset", exact=True)).to_be_visible()
            expect(apply).to_have_count(0)
        finally:
            page.evaluate("window.releaseSamplerPlan?.()")
            page.close()
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        for archive_id, name in ((ARCHIVE, "First preset"), ("second", "Second preset")):
            row, = app.call("providers.sampler_presets", {"archive_id": archive_id})["presets"]
            assert (row.get("current") or row["source"])["name"] == name


def test_unselected_format_character_preset_has_distinct_review_labels_and_exact_bytes(tmp_path, tagged, browser):
    from playwright.sync_api import expect

    env = Env(tmp_path)
    joined = "river\u200ctide"
    raw = {"rivertide": b'{"params":{"temperature":0.4}}\n', joined: b'{"params":{"temperature":0.7}}\n'}
    with closing(env.store):
        for name, contents in raw.items():
            write(env.v1, f"sampler_presets/{name}.json", contents)
        released = run_tagged(tagged, env, """
import json
from grimoire.store import sampler_presets
print(json.dumps({row["id"]: sampler_presets.read_preset(row["id"]) for row in sampler_presets.list_presets()}))
""")
        assert {name: row["name"] for name, row in released.items()} == {name: name for name in raw}
        env.rescan()
        source = tree_digest(env.v1)
        env.plan().apply()
        offline = env.v1.rename(tmp_path / "offline")
        assert tree_digest(offline) == source
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        args = {"archive_id": ARCHIVE}
        rows = api.call("providers.sampler_presets", args)["presets"]
        assert {row["id"]: row["source"] for row in rows} == released
        for name in raw:
            coverage, = api.call("imports.v1_file_coverage", {**args, "path": f"sampler_presets/{name}.json"})["rows"]
            uses = {item["operation"]: item["status"] for item in coverage["uses"]}
            assert uses["open_sampler_preset"] == uses["read_sampler_original"] == "verified"
    with serve(root) as url:
        page = browser.new_page(accept_downloads=True)
        try:
            page.add_init_script("""
                const click = HTMLAnchorElement.prototype.click;
                HTMLAnchorElement.prototype.click = function () {
                    if (this.hasAttribute("download")) window.samplerDownloadName = this.download;
                    return click.call(this);
                };
            """)
            page.goto(url)
            page.get_by_role("heading", name="Your characters").wait_for()
            page.evaluate("location.hash = '#/providers'")
            page.get_by_text("Imported scene sampling presets", exact=True).click()
            for name, label in (("rivertide", "rivertide"), (joined, "river\\u{200C}tide")):
                entry = page.get_by_role("list", name="Sampling presets").get_by_role("listitem").filter(
                    has=page.get_by_text(label, exact=True))
                entry.get_by_text("Original preset editions", exact=True).click()
                with page.expect_download() as save:
                    entry.get_by_role("button", name=f"Download {label}.json", exact=False).click()
                assert page.evaluate("window.samplerDownloadName") == f"{name}.json"
                assert save.value.path().read_bytes() == raw[name]
            label = "river\\u{200C}tide"
            page.get_by_role("button", name=f"Review using {label} for this scope", exact=True).click()
            expect(page.get_by_text(f"Use {label}", exact=True)).to_be_visible()
            page.get_by_role("button", name="Apply reviewed scene sampling choice", exact=True).click()
            expect(page.get_by_text(f"Selected scene preset: {label}", exact=True)).to_be_visible()
        finally:
            page.close()



def test_sampler_import_diagnostics_distinguish_format_character_filenames(tmp_path, browser):
    from test_v1_catalog_browser import page_at

    env = Env(tmp_path)
    with closing(env.store):
        for name in ("rivertide", "river\u200ctide"):
            write(env.v1, f"sampler_presets/{name}.json", '{"params":{"temperature":"bad"}}')
        root = env.store.root
    secure(root)
    with serve(root) as url:
        page = page_at(browser, url)
        try:
            page.get_by_label("Grimoire 0.2.1 library folder", exact=True).fill(str(env.v1))
            page.get_by_role("button", name="Scan library", exact=True).click()
            page.get_by_role("checkbox", name="Whole library", exact=True).check()
            page.get_by_role("button", name="Preview import", exact=True).click()

            def check_diagnostics(region):
                issues = region.locator("details.import-rows").filter(
                    has=page.get_by_text(re.compile(r"^Unresolved \(\d+\)$")))
                issues.locator("summary").click()
                rows = issues.get_by_role("listitem").filter(has_text="sampler_invalid_control").all_text_contents()
                assert len(rows) == 2
                assert sum("sampler_presets/rivertide.json" in row for row in rows) == 1
                assert sum(r"sampler_presets/river\u{200C}tide.json" in row for row in rows) == 1
                assert all("\u200c" not in row for row in rows)

            check_diagnostics(page.get_by_role("region", name="Proposed write"))
            page.get_by_role("button", name="Approve and write").click()
            page.get_by_role("dialog").get_by_role("button", name=re.compile(r"^Write ")).click()
            page.get_by_role("heading", name=f"Import report: {ARCHIVE}, run 1").wait_for()
            check_diagnostics(page.get_by_role("region", name=f"Import report: {ARCHIVE}, run"))
        finally:
            page.close()



def test_saved_sampler_receipt_distinguishes_declined_format_character_filename(tmp_path, browser):
    from dataclasses import replace

    from grimoire.import_v1 import Selection, read_receipts
    from test_v1_catalog_browser import page_at

    env = Env(tmp_path)
    names = ("rivertide", "river\u200ctide")
    with closing(env.store):
        for name in names:
            write(env.v1, f"sampler_presets/{name}.json", '{"params":{"temperature":0.7}}')
        write(env.v1, "config.md", f"---\npreset_scene: {names[1]}\nrole_primary_preset: {names[0]}\n---\n")
        env.rescan()
        skipped = frozenset(f"v1:{ARCHIVE}:sampler_presets/{name}.json" for name in names)
        selection = replace(Selection.proposed(env.manifest), skip=skipped)
        env.plan(selection).apply()
        assert set(read_receipts(env.store, ARCHIVE).report["skipped"]) == skipped
        env.v1.rename(tmp_path / "offline")
        root = env.store.root
    secure(root)
    with serve(root) as url:
        page = page_at(browser, url)
        try:
            page.get_by_role("button", name="Show the last import report", exact=True).click()
            report = page.get_by_role("region", name=f"Import report: {ARCHIVE}, run")
            entries = report.locator("details.import-rows").filter(has=page.get_by_text("Skipped (2)", exact=True))
            entries.locator("summary").click()
            assert set(entries.get_by_role("listitem").all_text_contents()) == {
                f"v1:{ARCHIVE}:sampler_presets/rivertide.json",
                rf"v1:{ARCHIVE}:sampler_presets/river\u{{200C}}tide.json",
            }
        finally:
            page.close()


def test_browser_sets_changes_and_clears_temperature_for_an_empty_v1_preset(tmp_path, browser):  # noqa: F811
    from grimoire.testing.providers import ScriptedTransport
    from scene_fixtures import MARA, V1_CHAT, say
    from test_v1_play_state_wire import library, scenario

    root = library(tmp_path, **{"sampler_presets/plain.json": '{"name":"Plain","params":{}}'})
    transport = ScriptedTransport([say("Mara listens."), say("Mara nods."), say("Mara waits.")], peer_loopback=True)
    chat = str(V1_CHAT)
    opened = []

    def setup(device):
        opened.append(device)
        providers.configure(device.api, tmp_path / "device" / "model.json", environ={}, transport=transport)
        api = AppApi(device.api)
        saved = api.call("providers.save_models", {"expected": None, "settings": {
            "provider_id": "local", "base_url": "http://127.0.0.1:2360/v1", "model": "model-a"}})
        api.call("providers.sampler_capability_save", {"model": "model-a", "limits": [0, 2], "expected": saved["etag"]})
        device("continue", chat=chat)
        scenario(device, chat)

    with serve(root, configure=setup) as url:
        page = browser.new_page()
        try:
            page.goto(url)
            page.get_by_role("heading", name="Your characters").wait_for()
            page.evaluate("location.hash = '#/providers'")
            page.get_by_text("Imported scene sampling presets", exact=True).click()
            page.get_by_role("button", name="Review using Plain for this scope").click()
            select = page.get_by_role("button", name="Apply reviewed scene sampling choice")
            select.click()
            select.wait_for(state="detached")
            device, = opened
            for value in (2, 0.5, None):
                page.get_by_text("Correct sampling preset", exact=True).click()
                form = page.get_by_label("Native temperature", exact=True)
                form.select_option("clear" if value is None else "value")
                if value is not None:
                    page.get_by_label("Temperature", exact=True).fill(str(value))
                page.get_by_role("button", name="Preview preset correction").click()
                apply = page.get_by_role("button", name="Apply reviewed preset correction")
                apply.click()
                apply.wait_for(state="detached")
                device("post", chat=chat, text="What do you see by the pier?")
                take = device("generate", chat=chat, speakers=[str(MARA)])
                sent = json.loads(transport.sends[-1].body)
                assert sent.get("temperature") == value
                device("keep", chat=chat, turn=take["state"]["open_turn"], take=1)
        finally:
            page.close()


def test_device_temperature_range_is_exact_and_removed_when_the_model_or_endpoint_changes(tmp_path):
    env = Env(tmp_path)
    with closing(env.store):
        env.plan().apply()
        root = env.store.root
    secure(root)
    path = tmp_path / "model.json"
    settings = {"provider_id": "synthetic", "base_url": "http://127.0.0.1:2351/v1", "model": "first",
                "fallbacks": ["second"], "attempts": 2}
    with Device(root, runtime=False) as device:
        providers.configure(device.api, path, environ={})
        api = AppApi(device.api)
        api.call("providers.save_models", {"settings": settings, "expected": None})
        view = api.call("providers.sampler_capabilities")
        assert [row["limits"] for row in view["models"]] == [None, None]
        with pytest.raises(ApiRefused) as out_of_range:
            api.call("providers.sampler_capability_save", {"model": "first", "limits": [2, 1], "expected": view["expected"]})
        assert out_of_range.value.reason == "invalid_temperature_range"
        view = api.call("providers.sampler_capability_save", {"model": "first", "limits": [0, 2], "expected": view["expected"]})
        assert [row["limits"] for row in view["models"]] == [[0, 2], None]
        api.call("providers.save_models", {"settings": {**settings, "max_output_tokens": 350}, "expected": view["expected"]})
        view = api.call("providers.sampler_capabilities")
        assert [row["limits"] for row in view["models"]] == [[0, 2], None]
        api.call("providers.save_models", {"settings": {**settings, "base_url": "http://127.0.0.1:2352/v1"},
                                         "expected": view["expected"]})
        assert [row["limits"] for row in api.call("providers.sampler_capabilities")["models"]] == [None, None]
    with Device(root, runtime=False) as device:
        providers.configure(device.api, path, environ={})
        view = AppApi(device.api).call("providers.sampler_capabilities")
        assert [row["limits"] for row in view["models"]] == [None, None]


@pytest.mark.parametrize(("override", "expected", "origin"), [
    ("missing", "verification_pending", "global"),
    ("empty", "absent", "campaign"),
    ("broken", "source_unavailable", "campaign"),
    ("\u2063none", "cleared", "campaign"),
])
def test_campaign_selection_retains_tagged_route_scope_and_absence(tmp_path, tagged, override, expected, origin):  # noqa: F811
    env = Env(tmp_path)
    with closing(env.store):
        write(env.v1, "config.md", "---\ninference_format: 2\ninference_retired: 1\npreset_scene: none\n---\n")
        campaign = f"{CAMPAIGN}/campaign.md"
        original = (env.v1 / campaign).read_text(encoding="utf-8")
        write(env.v1, campaign, original.replace("---\n", "---\ninference_format: 2\ninference_retired: 1\n"
                                               f"preset_scene: {override}\n", 1))
        write(env.v1, "sampler_presets/none.json", '{"params":{"temperature":0}}')
        write(env.v1, "sampler_presets/empty.json", '{"params":"bad shape"}')
        write(env.v1, "sampler_presets/broken.json", "{")
        released = run_tagged(tagged, env, f"""
import json
from grimoire.store import routing, sampler_presets
from grimoire.store.inference.cascade import preset_for

route = next(row for row in routing.ROUTES if row.key == 'scene')
print(json.dumps(preset_for(route, None, campaign={{'preset_scene': {override!r}}}, glob={{'preset_scene': 'none'}},
                            known=sampler_presets.exists)))
""")
        assert released[1] == ("global" if override == "broken" else origin)
        env.rescan()
        source = tree_digest(env.v1)
        env.plan().apply()
        offlined = env.v1.rename(tmp_path / "offline")
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        seen = api.call("providers.sampler_presets", {"archive_id": ARCHIVE, "campaign": CAMPAIGN_ID})
        assert seen["selection"] == {"status": expected, "origin": origin, "preset": override if override == "broken" else released[0] or None}
        assert api.call("providers.sampler_archives")["archives"][0]["campaigns"] == [CAMPAIGN_ID]
    assert tree_digest(offlined) == source


@pytest.mark.parametrize(("original_name", "requested"), (("Watch", "watch"), ("Äther", "äther"),
                                                           ("Straße", "STRASSE")))
def test_campaign_lookup_uses_the_spelling_reached_by_the_released_reader(tmp_path, tagged, original_name, requested):  # noqa: F811
    env = Env(tmp_path)
    with closing(env.store):
        write(env.v1, "config.md", f"---\ninference_format: 2\ninference_retired: 1\npreset_scene: {requested}\n---\n")
        campaign = f"{CAMPAIGN}/campaign.md"
        header = (env.v1 / campaign).read_text(encoding="utf-8")
        write(env.v1, campaign, header.replace("---\n", "---\ninference_format: 2\ninference_retired: 1\n", 1))
        write(env.v1, f"sampler_presets/{original_name}.json", '{"name":"Watch","params":{"temperature":0.9}}')
        effective = run_tagged(tagged, env, f"""
import json
from grimoire.store.sampler_presets import read_preset
print(json.dumps({{"found": read_preset({requested!r}) is not None}}))
""")["found"]
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        shown = api.call("providers.sampler_presets", {"archive_id": ARCHIVE, "campaign": CAMPAIGN_ID})
        assert shown["presets"][0]["source"]["name"] == "Watch"
        assert shown["selection"]["preset"] == (requested if effective else None)


def test_distinct_case_sampler_files_keep_independent_release_lookups(tmp_path, tagged):
    env = Env(tmp_path)
    with closing(env.store):
        lower, upper = "sampler_presets/watch.json", "sampler_presets/Watch.json"
        write(env.v1, lower, '{"name":"Lower watch","params":{"temperature":0.4}}')
        write(env.v1, upper, '{"name":"Upper watch","params":{"temperature":0.8}}')
        if (env.v1 / lower).samefile(env.v1 / upper):
            pytest.skip("This source filesystem does not distinguish these preset names.")
        write(env.v1, "config.md", "---\ninference_format: 2\ninference_retired: 1\npreset_scene: watch\n---\n")
        campaign_path = f"{CAMPAIGN}/campaign.md"
        header = (env.v1 / campaign_path).read_text(encoding="utf-8")
        write(env.v1, campaign_path, header.replace("---\n", "---\ninference_format: 2\ninference_retired: 1\npreset_scene: Watch\n", 1))
        expected = run_tagged(tagged, env, """
import json
from grimoire.store import sampler_presets
print(json.dumps(sampler_presets.list_presets()))
""")
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        shown = api.call("providers.sampler_presets", {"archive_id": ARCHIVE, "campaign": CAMPAIGN_ID})
        assert {row["id"]: row["source"] for row in shown["presets"]} == {row["id"]: row for row in expected}
        assert shown["selection"] == {"status": "verification_pending", "origin": "campaign", "preset": "Watch"}
        for path in lower, upper:
            coverage, = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": path})["rows"]
            use, = [row for row in coverage["uses"] if row["operation"] == "review_sampler_scene_scope"]
            assert use["status"] == "verified" and use["requested_preset"] == path.split("/")[-1][:-5]


@pytest.mark.parametrize("case_sensitive_glob", (False, True))
def test_whole_library_sampler_catalog_respects_released_extension_matching(tmp_path, tagged, monkeypatch,
                                                                    case_sensitive_glob):
    from fnmatch import fnmatchcase

    from grimoire.import_v1.catalog import Catalog
    from grimoire.migrate_v1 import _sampling
    from image_fixtures import handle
    from store_helpers import OWNER

    env = Env(tmp_path)
    literal = "sampler_presets/dusk.json"
    alternate = "sampler_presets/Dusk.JSON"
    raw = b'{"name":"Dusk","params":{"temperature":0.4}}\n'
    with closing(env.store):
        write(env.v1, literal, raw)
        if (env.v1 / alternate).exists():
            alternate = "sampler_presets/Alternate.JSON"
        (env.v1 / alternate).hardlink_to(env.v1 / literal)
        assert (env.v1 / alternate).samefile(env.v1 / literal)
        if case_sensitive_glob:
            monkeypatch.setattr(_sampling, "fnmatch", fnmatchcase)
        expected = run_tagged(tagged, env, f"""
import json
from pathlib import Path
from grimoire.store import sampler_presets

base_glob = Path.glob
if {case_sensitive_glob!r}:
    Path.glob = lambda self, pattern: (p for p in base_glob(self, pattern) if p.name.endswith('.json'))
print(json.dumps([row['id'] for row in sampler_presets.list_presets()]))
""")
        assert "dusk" in expected
        catalog = Catalog(env.store, home=env.home, environ={})
        inventory = catalog.refresh(env.v1, ARCHIVE)
        plan = catalog.plan(ARCHIVE, inventory["generation"], {"whole_library": True}, handle=handle(), owner=OWNER)
        plan.apply()
        env.v1.rename(tmp_path / "offline")
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        args = {"archive_id": ARCHIVE}
        assert sorted(row["id"] for row in api.call("providers.sampler_presets", args)["presets"]) == sorted(expected)
        for path in literal, alternate:
            original = {**args, "path": path, "sha256": sha256(raw).hexdigest()}
            if path.rsplit("/", 1)[-1][:-5] in expected:
                assert base64.b64decode(api.call("providers.sampler_preset_original", original)["data"]) == raw
            else:
                row, = api.call("imports.v1_file_coverage", {**args, "path": path})["rows"]
                assert row["uses"] == [{"operation": "v1_file_lookup", "status": "excluded", "reason": "filename_not_effective"}]
                with pytest.raises(ApiRefused):
                    api.call("providers.sampler_preset_original", original)


def test_sampler_scope_uses_exact_paths_from_inventory_witnesses():
    from types import SimpleNamespace

    from grimoire.import_v1.scene_sampler_records import LIBRARY, _lookups
    from grimoire.migrate_v1._sampling import FAMILY

    entries = {path: {"sha256": sha256(path.encode()).hexdigest()}
               for path in ("sampler_presets/watch.json", "sampler_presets/Watch.json")}
    mapper = SimpleNamespace(entries=entries,
                             scene_sampling={"lookups": {path: {"path": path, "status": "present"} for path in entries}},
                             skipped=lambda path: False, legacy=str)
    plan = SimpleNamespace(instruction_mapping=[
        {**row, "scope": LIBRARY, "family": FAMILY, "path": path, "native_sampler_preset": path.split("/")[-1][:-5]}
        for path, row in entries.items()
    ])
    settings = ({"coordinates": {"scene": "watch"}}, {"coordinates": {"scene": "Watch"}})
    verified = _lookups(plan, mapper, "campaign:synthetic", settings)
    assert {name: row["edition"] for name, row in verified.items() if row["status"] == "admitted"} == {
        "watch": "watch", "Watch": "Watch",
    }



def test_format_character_preset_keeps_observed_directory_and_extension_spelling(tmp_path, tagged):
    env = Env(tmp_path)
    identity = "river\u200ctide"
    path = f"Sampler_Presets/{identity}.JSON"
    data = b'{"params":{"temperature":0.6}}\n'
    with closing(env.store):
        write(env.v1, path, data)
        released = run_tagged(tagged, env, """
import json
from grimoire.store import sampler_presets
print(json.dumps({row["id"]: sampler_presets.read_preset(row["id"]) for row in sampler_presets.list_presets()}))
""")
        env.rescan()
        env.plan().apply()
        env.v1.rename(tmp_path / "offline")
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        rows = api.call("providers.sampler_presets", {"archive_id": ARCHIVE})["presets"]
        assert {row["id"]: row["source"] for row in rows} == released
        if rows:
            row, = rows
            assert row["original"]["path"] == path
            original = {"archive_id": ARCHIVE, "path": path, "sha256": sha256(data).hexdigest()}
            assert base64.b64decode(api.call("providers.sampler_preset_original", original)["data"]) == data


@pytest.mark.parametrize("identity", ("a" * 241, "warm\u00a0tone", "river\u200ctide", "bad:synthetic"))
def test_sampler_review_distinguishes_portable_observed_names_from_unsafe_selectors(tmp_path, tagged, identity):
    env = Env(tmp_path)
    valid = ":" not in identity
    path = f"sampler_presets/{identity}.json"
    with closing(env.store):
        write(env.v1, "config.md", f"---\ninference_format: 2\ninference_retired: 1\npreset_scene: {identity}\n---\n")
        if valid:
            write(env.v1, path, '{"name":"Long filename preset","params":{"temperature":0}}')
        released = run_tagged(tagged, env, f"""
import json
from grimoire.store import routing, sampler_presets
from grimoire.store.inference.cascade import preset_for
route = next(row for row in routing.ROUTES if row.key == "scene")
print(json.dumps(preset_for(route, None, campaign={{}}, glob={{"preset_scene": {identity!r}}}, known=sampler_presets.exists)))
""")
        assert released == ([identity, "global"] if valid else ["", "none"])
        env.rescan()
        plan = env.plan()
        if not valid:
            assert any(row["reason"] == "sampler_scene_selector_invalid" for row in plan.review()["unresolved"])
        plan.apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        args = {"archive_id": ARCHIVE, "campaign": CAMPAIGN_ID}
        shown = api.call("providers.sampler_presets", args)
        expected = "verification_pending" if valid else "invalid_scene_selection"
        assert shown["selection"] == {"status": expected, "origin": "global", "preset": identity if valid else None}
        if valid:
            coverage, = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": path})["rows"]
            use, = [item for item in coverage["uses"] if item["operation"] == "review_sampler_scene_scope"]
            assert use["status"] == "verified" and use["requested_preset"] == identity


def test_sampler_scope_reports_a_declined_v1_preset(tmp_path):
    from grimoire.import_v1 import Selection
    from import_fixtures import SALTMARCH

    env = Env(tmp_path)
    path = "sampler_presets/dusk.json"
    with closing(env.store):
        write(env.v1, "config.md", "---\npreset_scene: dusk\n---\n")
        write(env.v1, path, '{"name":"Dusk","params":{"temperature":0.8}}')
        env.rescan()
        selected = Selection({"saltmarch": SALTMARCH}, {CAMPAIGN_ID: CAMPAIGN_ID}, frozenset({f"v1:{ARCHIVE}:{path}"}))
        env.plan(selected).apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        shown = AppApi(device.api).call("providers.sampler_presets", {"archive_id": ARCHIVE, "campaign": CAMPAIGN_ID})
        assert shown["presets"] == []
        assert shown["selection"] == {"status": "source_declined", "origin": "global", "preset": "dusk"}



@pytest.mark.parametrize("skip_exact_preset", (False, True), ids=("absent", "skipped"))
def test_format_character_preset_does_not_fall_back_to_visually_similar_file(tmp_path, tagged, skip_exact_preset):
    from grimoire.import_v1 import Selection
    from import_fixtures import SALTMARCH

    env = Env(tmp_path)
    identity = "river\u200ctide"
    path = f"sampler_presets/{identity}.json"
    with closing(env.store):
        write(env.v1, "config.md", f"---\npreset_scene: {identity}\nrole_primary_preset: rivertide\n---\n")
        write(env.v1, "sampler_presets/rivertide.json", '{"params":{"temperature":0.9}}')
        if skip_exact_preset:
            write(env.v1, path, '{"params":{"temperature":0.2}}')
        released = run_tagged(tagged, env, f"""
import json
from grimoire.store import sampler_presets
print(json.dumps(sampler_presets.read_preset({identity!r})))
""")
        if skip_exact_preset:
            assert released["params"]["temperature"] == 0.2
        else:
            assert released is None
        env.rescan()
        skipped = frozenset({f"v1:{ARCHIVE}:{path}"}) if skip_exact_preset else frozenset()
        selection = Selection({"saltmarch": SALTMARCH}, {CAMPAIGN_ID: CAMPAIGN_ID}, skipped)
        env.plan(selection).apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        shown = api.call("providers.sampler_presets", {"archive_id": ARCHIVE, "campaign": CAMPAIGN_ID})
        assert [row["id"] for row in shown["presets"]] == ["rivertide"]
        if skip_exact_preset:
            assert shown["selection"] == {"status": "source_declined", "origin": "global", "preset": identity}
        else:
            assert shown["selection"] == {"status": "connection_selection_pending", "origin": None, "preset": None}


def test_sampler_lookup_preserves_distinct_filenames_for_same_file(tmp_path):
    env = Env(tmp_path)
    with closing(env.store):
        path = "sampler_presets/dusk.json"
        other = "sampler_presets/earlier-dusk.json"
        write(env.v1, path, '{"name":"Dusk","params":{"temperature":0.8}}')
        try:
            (env.v1 / other).hardlink_to(env.v1 / path)
        except OSError:
            pytest.skip("This source filesystem does not support hard links.")
        write(env.v1, "config.md", "---\npreset_scene: earlier-dusk\n---\n")
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        shown = api.call("providers.sampler_presets", {"archive_id": ARCHIVE, "campaign": CAMPAIGN_ID})
        assert {row["id"] for row in shown["presets"]} == {"dusk", "earlier-dusk"}
        assert shown["selection"] == {"status": "verification_pending", "origin": "global", "preset": "earlier-dusk"}
        coverage, = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": other})["rows"]
        assert any(use["operation"] == "review_sampler_scene_scope" and use["status"] == "verified"
                   for use in coverage["uses"])


def test_sampler_keeps_invalid_controls_and_unknown_members_visible_for_review(tmp_path, tagged):
    env = Env(tmp_path)
    path = "sampler_presets/mixed.json"
    params = {"temperature": 0, "top_p": 95, "stop": {"bad": "shape"}, "reasoning_effort": "medium",
              "top_k": 12.0, "max_tokens": 0, "foreign_control": 17}
    raw = json.dumps({"name": "Mixed controls", "params": params, "foreign_note": "Retain only in the original"}).encode()
    with closing(env.store):
        write(env.v1, path, raw)
        oracle = run_tagged(tagged, env, """
import json
from grimoire import llm_sampling
from grimoire.store import sampler_presets
preset = sampler_presets.read_preset("mixed")
invalid = []
for name, value in preset["params"].items():
    try:
        llm_sampling.validate({name: value})
    except ValueError:
        invalid.append(name)
print(json.dumps({"preset": preset, "invalid": sorted(invalid)}))
""")
        env.rescan()
        plan = env.plan()
        findings = {(row["reason"], row.get("detail")) for row in plan.review()["unresolved"]}
        assert {("sampler_invalid_control", name) for name in oracle["invalid"]} <= findings
        assert {("sampler_unknown_control", "foreign_control"), ("sampler_unknown_member", "foreign_note")} <= findings
        plan.apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        row, = api.call("providers.sampler_presets", {"archive_id": ARCHIVE})["presets"]
        assert row["source"] == oracle["preset"] and row["invalid_controls"] == oracle["invalid"]
        assert row["unknown_members"] == ["foreign_note"] and row["unknown_controls"] == ["foreign_control"]
        assert row["temperature_status"] == "verification_pending"
        coverage, = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": path})["rows"]
        use, = [row for row in coverage["uses"] if row["operation"] == "apply_other_sampling_controls"]
        assert use["diagnostics"]["invalid_controls"] == oracle["invalid"]
        saved = api.call("providers.sampler_preset_original", {"archive_id": ARCHIVE, "path": path,
                         "sha256": sha256(raw).hexdigest()})
        assert base64.b64decode(saved["data"]) == raw


def test_scoped_import_reviews_a_negative_preset_lookup_and_ignores_unselected_bytes(tmp_path, monkeypatch):
    env = Env(tmp_path)
    monkeypatch.setenv("HOME", str(env.home))
    monkeypatch.setenv("USERPROFILE", str(env.home))
    with closing(env.store):
        write(env.v1, "config.md", "---\npreset_scene: shared\n---\n")
        campaign = f"{CAMPAIGN}/campaign.md"
        header = (env.v1 / campaign).read_text(encoding="utf-8")
        write(env.v1, campaign, header.replace("---\n", "---\npreset_scene: arrives\n", 1))
        write(env.v1, "sampler_presets/shared.json", '{"name":"Global shared","params":{"temperature":0.8}}')
        write(env.v1, "sampler_presets/unrelated.json", '{"name":"Unused","params":{"temperature":1}}')
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        archive = {"archive_id": ARCHIVE}
        scan = api.call("imports.v1_catalog_refresh", {**archive, "source": str(env.v1)})
        plan = {**archive, "generation": scan["generation"], "selection": {"campaigns": [CAMPAIGN_ID]}}
        write(env.v1, "sampler_presets/arrives.json", '{"name":"Campaign preset","params":{}}')
        with pytest.raises(ApiRefused) as stale:
            api.call("imports.v1_catalog_preview", plan)
        assert stale.value.reason == "source_changed"
        renewed = api.call("imports.v1_catalog_refresh", {**archive, "source": str(env.v1)})
        write(env.v1, "sampler_presets/unrelated.json", '{"name":"Unselected change"}')
        preview = api.call("imports.v1_catalog_preview", {**plan, "generation": renewed["generation"]})
        api.call("imports.proposal_apply", {"proposal": preview["proposal"], "digest": preview["digest"]})
        library_catalog = api.call("providers.sampler_presets", archive)
        scoped = api.call("providers.sampler_presets", {**archive, "campaign": CAMPAIGN_ID})
        assert not library_catalog["presets"]
        assert scoped["selection"] == {"status": "absent", "origin": "campaign", "preset": "arrives"}
        assert {row["id"] for row in scoped["presets"]} == {"shared", "arrives"}


def test_campaign_sampler_original_is_separate_from_chat_response_files(tmp_path):
    from grimoire.core.identity import SourceRef
    from grimoire.import_v1 import read_receipts
    from grimoire.import_v1.catalog import Catalog
    from grimoire.store.layout import definition_parts
    from image_fixtures import handle
    from scene_fixtures import V1_CHAT
    from store_helpers import OWNER

    env = Env(tmp_path)
    sampler_path = "sampler_presets/night-watch.json"
    responses_path = f"{CAMPAIGN}/responses.json"
    raw = b'{"name":"Night watch","notes":"Private synthetic model notes","params":{"temperature":0.5}}'
    with closing(env.store):
        write(env.v1, sampler_path, raw)
        write(env.v1, responses_path, '{"version":1,"scenes":{}}')
        campaign_path = f"{CAMPAIGN}/campaign.md"
        campaign = (env.v1 / campaign_path).read_text(encoding="utf-8")
        write(env.v1, campaign_path, campaign.replace("---\n", "---\npreset_scene: night-watch\n", 1))
        catalog = Catalog(env.store, home=env.home, environ={})
        shown = catalog.refresh(env.v1, ARCHIVE)
        plan = catalog.plan(ARCHIVE, shown["generation"], {"campaigns": [CAMPAIGN_ID]}, handle=handle(), owner=OWNER)
        env.v1.rename(tmp_path / "offline")
        plan.apply()
        custody, = [row for row in read_receipts(env.store, ARCHIVE).mapping["instruction_sources"] if row["path"] == sampler_path]
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        chat = {"chat": str(V1_CHAT)}
        files = api.call("responses.sources", chat)["files"]
        assert {row["path"] for row in files} == {responses_path}
        exported = api.call("responses.export", {**chat, "format": "json"})
        with pytest.raises(ApiRefused) as blocked:
            api.call("responses.original", {**chat, "ref": custody["ref"]})
        assert blocked.value.reason == "source_not_found"
        original = api.call("providers.sampler_preset_original", {"archive_id": ARCHIVE, "campaign": CAMPAIGN_ID,
                            "path": sampler_path, "sha256": sha256(raw).hexdigest()})
        assert base64.b64decode(original["data"]) == raw
        path = root.joinpath(*definition_parts(SourceRef.parse(custody["ref"])))
        path.rename(tmp_path / "held-sampler-original.json")
        assert api.call("responses.sources", chat)["files"] == files
        assert api.call("responses.export", {**chat, "format": "json"}) == exported


def test_duplicate_sampler_path_download_uses_its_exact_approved_scope(tmp_path, browser):
    from playwright.sync_api import expect

    from grimoire.core.identity import SourceRef
    from grimoire.import_v1 import read_receipts
    from grimoire.import_v1.catalog import Catalog
    from grimoire.import_v1.scene_sampler_records import LIBRARY
    from grimoire.store.layout import definition_parts
    from grimoire.testing.providers import ScriptedTransport
    from image_fixtures import handle
    from scene_fixtures import MARA, V1_CHAT, say
    from store_helpers import OWNER

    env = Env(tmp_path)
    sampler = "sampler_presets/night-watch.json"
    raw = b'{"name":"Night watch","params":{"temperature":0.5}}'
    with closing(env.store):
        write(env.v1, sampler, raw)
        campaign = f"{CAMPAIGN}/campaign.md"
        header = (env.v1 / campaign).read_text(encoding="utf-8")
        write(env.v1, campaign, header.replace("---\n", "---\npreset_scene: night-watch\n", 1))
        catalog = Catalog(env.store, home=env.home, environ={})
        for selection in ({"campaigns": [CAMPAIGN_ID]}, {"whole_library": True}):
            inspection = catalog.refresh(env.v1, ARCHIVE)
            catalog.plan(ARCHIVE, inspection["generation"], selection, handle=handle(), owner=OWNER).apply()
        approvals = {row["scope"]: row for row in read_receipts(env.store, ARCHIVE).mapping["instruction_sources"]
                     if row["path"] == sampler}
        root = env.store.root
        env.v1.rename(tmp_path / "offline")
    secure(root)
    campaign_scope, = approvals.keys() - {LIBRARY}
    path_by_scope = {scope: root.joinpath(*definition_parts(SourceRef.parse(row["ref"])))
                     for scope, row in approvals.items()}
    args = {"archive_id": ARCHIVE, "campaign": CAMPAIGN_ID, "path": sampler, "sha256": sha256(raw).hexdigest()}
    with Device(root, runtime=False) as device:
        transport = ScriptedTransport([say("Mara looks out.")], peer_loopback=True)
        providers.configure(device.api, tmp_path / "device" / "models.json", environ={}, transport=transport)
        app = AppApi(device.api)
        with pytest.raises(ApiRefused) as ambiguous:
            app.call("providers.sampler_preset_original", args)
        assert ambiguous.value.reason == "sampler_original_unavailable"
        coverage, = app.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": sampler})["rows"]
        original_uses = [use for use in coverage["uses"] if use["operation"] == "read_sampler_original"]
        assert {use["scope"]: use["status"] for use in original_uses} == {
            LIBRARY: "verified", campaign_scope: "verified",
        }
        settings = app.call("providers.save_models", {"expected": None, "settings": {
            "provider_id": "local", "base_url": "http://127.0.0.1:2360/v1", "model": "model-a",
        }})
        app.call("providers.sampler_capability_save", {"model": "model-a", "limits": [0, 2], "expected": settings["etag"]})
        owner_scope = {"archive_id": ARCHIVE, "campaign": CAMPAIGN_ID}
        chosen, = [row for row in app.call("providers.sampler_presets", owner_scope)["presets"]
                   if row["scope"] == campaign_scope]
        exact = {**owner_scope, "scope": campaign_scope, "preset": chosen["id"], "edition": chosen["revision"]}
        _apply(app, "providers.sampler_choice_plan", {**exact, "mode": "preset", "expected": None})
        _apply(app, "providers.sampler_preset_plan", {**exact, "changes": {"temperature": {"mode": "value", "value": 0.41}}})
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        device("post", chat=chat, text='"What is out there?"')
        device("generate", chat=chat, speakers=[str(MARA)])
        request, = transport.sends
        assert json.loads(request.body)["temperature"] == 0.41
        coverage, = app.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": sampler})["rows"]
        temperature_uses = [use for use in coverage["uses"] if use["operation"] == "apply_scene_temperature"]
        assert {use["scope"]: use["status"] for use in temperature_uses} == {
            LIBRARY: "pending", campaign_scope: "supported",
        }
        for missing, available in ((campaign_scope, LIBRARY), (LIBRARY, campaign_scope)):
            path = path_by_scope[missing]
            parked = path.rename(tmp_path / "unavailable-sampler.json")
            try:
                exact = app.call("providers.sampler_preset_original", {**args, "scope": available})
                assert base64.b64decode(exact["data"]) == raw
                with pytest.raises(ApiRefused) as unavailable:
                    app.call("providers.sampler_preset_original", {**args, "scope": missing})
                assert unavailable.value.reason == "sampler_original_unavailable"
            finally:
                parked.rename(path)
    path_by_scope[campaign_scope].rename(tmp_path / "campaign-descriptor-offline.json")
    with serve(root) as url:
        page = browser.new_page(accept_downloads=True)
        try:
            page.goto(url)
            page.get_by_role("heading", name="Your characters").wait_for()
            page.evaluate("location.hash = '#/providers'")
            page.get_by_text("Imported scene sampling presets", exact=True).click()
            page.get_by_label("Preset scope", exact=True).select_option(CAMPAIGN_ID)
            rows = page.get_by_role("list", name="Sampling presets")
            campaign_row = rows.get_by_role("listitem").filter(has_text="Campaign preset")
            library_row = rows.get_by_role("listitem").filter(has_text="Library preset")
            expect(campaign_row).to_contain_text("Night watch")
            expect(library_row).to_contain_text("Night watch")
            for row in (campaign_row, library_row):
                row.get_by_text("Original preset editions", exact=True).click()
            with page.expect_download() as downloaded:
                library_row.get_by_role("button", name="Download night-watch.json").click()
            assert downloaded.value.path().read_bytes() == raw
            campaign_row.get_by_role("button", name="Download night-watch.json").click()
            expect(page.get_by_role("alert")).to_contain_text("sampler_original_unavailable")
        finally:
            page.close()


def test_sampler_receipt_preserves_both_independently_approved_campaign_uses(tmp_path):
    from grimoire.core.identity import ScopeRef
    from grimoire.import_v1.catalog import Catalog
    from image_fixtures import handle
    from store_helpers import OWNER
    from v1_fixture import frontmatter

    env = Env(tmp_path)
    path = "sampler_presets/dawn.json"
    other = "the-lantern-watch"
    raw = '{"name":"Dawn","params":{"temperature":0.4}}'
    with closing(env.store):
        write(env.v1, path, raw)
        first = f"{CAMPAIGN}/campaign.md"
        header = (env.v1 / first).read_text(encoding="utf-8")
        write(env.v1, first, header.replace("---\n", "---\npreset_scene: dawn\n", 1))
        write(env.v1, f"campaigns/{other}/campaign.md", frontmatter([
            ("name", "The lantern watch"), ("world", "saltmarch"), ("preset_scene", "dawn"),
        ]))
        catalog = Catalog(env.store, home=env.home, environ={})
        for campaign in (CAMPAIGN_ID, other):
            source = catalog.refresh(env.v1, ARCHIVE)
            catalog.plan(ARCHIVE, source["generation"], {"campaigns": [campaign]}, handle=handle(), owner=OWNER).apply()
        root = env.store.root
        env.v1.rename(tmp_path / "offline")
    secure(root)
    verified = {
        "read_sampler_original": "verified", "open_sampler_preset": "verified",
        "review_sampler_scene_scope": "verified", "apply_scene_temperature": "pending",
        "apply_other_sampling_controls": "pending", "apply_non_scene_sampling_routes": "pending",
    }
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        file, = app.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": path})["rows"]
        for campaign in (CAMPAIGN_ID, other):
            scope = str(ScopeRef(campaign))
            reported = {use["operation"]: use["status"] for use in file["uses"] if use["scope"] == scope}
            assert reported == verified
            exact = app.call("providers.sampler_preset_original", {"archive_id": ARCHIVE, "campaign": campaign,
                             "scope": scope, "path": path, "sha256": sha256(raw.encode()).hexdigest()})
            assert base64.b64decode(exact["data"]) == raw.encode()


def test_two_preset_editions_and_earlier_scope_selection_remain_independently_readable(tmp_path):
    env = Env(tmp_path)
    with closing(env.store):
        heading = "---\ninference_format: 2\ninference_retired: 1\n"
        before = '{"name":"Evening","params":{"temperature":0.4}}'
        after = '{"name":"Later evening","params":{"temperature":0.7}}'
        write(env.v1, "config.md", heading + "preset_scene: evening\n---\n")
        write(env.v1, "sampler_presets/evening.json", before)
        write(env.v1, "sampler_presets/night.json", '{"name":"Night","params":{"temperature":1}}')
        env.rescan()
        env.plan().apply()
        write(env.v1, "config.md", heading + "preset_scene: night\n---\n")
        write(env.v1, "sampler_presets/evening.json", after)
        env.rescan()
        env.plan().apply()
        write(env.v1, "config.md", heading + "preset_scene: evening\n---\n")
        write(env.v1, "sampler_presets/evening.json", before)
        env.rescan()
        earlier = env.plan()
        assert any(row["reason"] == "sampler_earlier_selection_pending" for row in earlier.review()["unresolved"])
        earlier.apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        args = {"archive_id": ARCHIVE, "campaign": CAMPAIGN_ID}
        result = api.call("providers.sampler_presets", args)
        assert result["selection"]["preset"] == "night"
        evening = next(row for row in result["presets"] if row["id"] == "evening")
        assert evening["source"]["name"] == "Later evening"
        assert {edition["source"]["params"]["temperature"] for edition in evening["editions"]} == {0.4, 0.7}
        for raw in (before, after):
            found = api.call("providers.sampler_preset_original", {**args, "path": "sampler_presets/evening.json",
                                                                 "sha256": sha256(raw.encode()).hexdigest()})
            assert base64.b64decode(found["data"]).decode() == raw


def test_explicit_preset_choice_resolves_its_pinned_edition_after_an_uncorrected_reimport(tmp_path):
    from grimoire.import_v1 import plan_import
    from grimoire.import_v1.scene_sampler_choices import active
    from store_helpers import OWNER

    env = Env(tmp_path)
    path = "sampler_presets/coast.json"
    args = {"archive_id": ARCHIVE, "campaign": CAMPAIGN_ID}
    with closing(env.store):
        write(env.v1, path, '{"params":{"temperature":0.25}}')
        env.rescan()
        env.plan().apply()
        root = env.store.root

    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        first, = api.call("providers.sampler_presets", args)["presets"]
        selection = {**args, "scope": first["scope"], "preset": first["id"], "edition": first["revision"]}
        _apply(api, "providers.sampler_choice_plan", {**selection, "expected": None, "mode": "preset"})
        write(env.v1, path, '{"params":{"temperature":0.75}}')
        reviewed = env.rescan()
        plan_import(device.api.store, env.v1, reviewed, handle=device.api.owner_handle, owner=OWNER,
                    home=env.home, environ={}).apply()
        env.v1.rename(tmp_path / "offline")

    with Device(root, runtime=False) as device:
        result = AppApi(device.api).call("providers.sampler_presets", args)
        latest, = result["presets"]
        assert latest["revision"] != first["revision"] and latest["source"]["params"]["temperature"] == 0.75
        assert result["native_choice"]["choice"]["edition"] == first["revision"]
        _, choice, preset = active(device.api.store, OWNER, CAMPAIGN_ID)
        assert choice["edition"] == preset["revision"] == first["revision"]
        assert preset["source"]["params"]["temperature"] == 0.25


def test_unrenderable_unknown_control_keeps_valid_temperature_and_exact_json(tmp_path):
    env = Env(tmp_path)
    raw = br'{"name":"Known","params":{"\ud800":5,"temperature":0.6}}'
    with closing(env.store):
        write(env.v1, "sampler_presets/split.json", raw)
        write(env.v1, "sampler_presets/other.json", '{"params":{"temperature":0}}')
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        args = {"archive_id": ARCHIVE}
        presets = {row["id"]: row for row in api.call("providers.sampler_presets", args)["presets"]}
        assert presets["split"]["source"]["params"] == {"temperature": 0.6}
        assert presets["split"]["unrepresentable_controls"] == ["unknown_control_names"]
        assert presets["other"]["source"]["params"] == {"temperature": 0}
        saved = api.call("providers.sampler_preset_original", {**args, "path": "sampler_presets/split.json",
                                                             "sha256": sha256(raw).hexdigest()})
        assert base64.b64decode(saved["data"]) == raw


def _apply(api, op, args):
    plan = api.call(op, args)
    proposal = plan["proposal"]
    return api.call("imports.proposal_apply", {"proposal": proposal["proposal"], "digest": proposal["digest"]})


def test_approved_existing_frozen_reply_keeps_its_own_request_after_selecting_native_temperature(tmp_path):
    from grimoire.testing.providers import ScriptedTransport
    from scene_fixtures import say
    from test_recovered_scene_import import CHAT
    from test_variant_frozen_generation import replay_scene

    device, response = replay_scene(tmp_path, [], extra_files=(("sampler_presets/native.json", '{"params":{}}'),))
    transport = ScriptedTransport([say("A bell sounds.")], peer_loopback=True)
    with device:
        providers.configure(device.api, tmp_path / "device" / "model.json", environ={}, transport=transport)
        api = AppApi(device.api)
        config = api.call("providers.save_models", {"expected": None, "settings": {
            "provider_id": "local", "base_url": "http://127.0.0.1:2360/v1", "model": "model-a"}})
        api.call("providers.sampler_capability_save", {"model": "model-a", "limits": [0, 2], "expected": config["etag"]})
        args = {"archive_id": ARCHIVE}
        row, = api.call("providers.sampler_presets", args)["presets"]
        selected = {**args, "scope": row["scope"], "preset": row["id"], "edition": row["revision"]}
        _apply(api, "providers.sampler_choice_plan", {**selected, "expected": None, "mode": "preset"})
        _apply(api, "providers.sampler_preset_plan", {**selected, "changes": {"temperature": {"mode": "value", "value": 2}}})
        device("continue", chat=str(CHAT))
        regenerated = device("responses.extend", chat=str(CHAT), group=response, variant="one", request_id="frozen-sampling")
        assert regenerated["status"] == "complete"
        body, = (json.loads(sent.body) for sent in transport.sends)
        assert "temperature" not in body
        assert body["messages"][0]["content"] == "Frozen silver rule."


@pytest.mark.parametrize("changed", ["preset", "model_support", "choice_and_model_support"])
def test_native_temperature_reaches_live_scene_requests_and_clears_to_the_model_default(
        tmp_path, monkeypatch, changed):
    from grimoire.core.identity import SourceRef
    from grimoire.store.layout import definition_parts
    from grimoire.testing.providers import ScriptedTransport
    from scene_fixtures import MARA, V1_CHAT, say
    from test_v1_play_state_wire import library, scenario

    root = library(tmp_path, **{"sampler_presets/empty.json": '{"name":"Empty sampler","params":{}}'})
    steps = [say("Mara listens."), say("A lantern glows."), say("The opening begins."),
             say("The stale request cannot go out."), say("Mara watches.")]
    transport = ScriptedTransport(steps, peer_loopback=True)
    with Device(root, runtime=False) as device:
        providers.configure(device.api, tmp_path / "model.json", environ={}, transport=transport)
        api = AppApi(device.api)
        settings = api.call("providers.save_models", {"expected": None, "settings": {
            "provider_id": "local", "base_url": "http://127.0.0.1:2360/v1", "model": "model-a", "director": 1}})
        capability = api.call("providers.sampler_capability_save", {
            "model": "model-a", "limits": [0, 2], "expected": settings["etag"],
        })
        args = {"archive_id": ARCHIVE}
        initial, = api.call("providers.sampler_presets", args)["presets"]
        selection = {**args, "scope": initial["scope"], "preset": initial["id"], "edition": initial["revision"]}
        _apply(api, "providers.sampler_choice_plan", {**selection, "expected": None, "mode": "preset"})

        with pytest.raises(ApiRefused) as outside:
            api.call("providers.sampler_preset_plan", {**selection, "changes": {"temperature": {"mode": "value", "value": 3}}})
        assert outside.value.reason == "temperature_out_of_range"
        assert not transport.connects

        edit = {**selection, "changes": {"temperature": {"mode": "value", "value": 2}}}
        if changed != "preset":
            _apply(api, "providers.sampler_preset_plan", edit)
            capability = api.call("providers.sampler_capability_save", {
                "model": "model-a", "limits": None, "expected": capability["expected"],
            })
            assert capability["models"][0]["limits"] is None
        absent_choice = None
        if changed == "choice_and_model_support":
            choice = api.call("providers.sampler_presets", args)["native_choice"]["revision"]
            absent_choice = root.joinpath(*definition_parts(SourceRef.parse(choice)))
            choice_original = absent_choice.read_bytes()
            absent_choice.unlink()

        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        device("post", chat=chat, text="Who stays at the gate?")
        connect = transport.connect

        def qualification_changed_before_send(*args, **kwargs):
            connection = connect(*args, **kwargs)
            if absent_choice is not None:
                absent_choice.write_bytes(choice_original)
            if changed != "preset":
                api.call("providers.sampler_capability_save", {
                    "model": "model-a", "limits": [0, 2], "expected": capability["expected"],
                })
            else:
                _apply(api, "providers.sampler_preset_plan", edit)
            return connection

        with monkeypatch.context() as patched:
            patched.setattr(transport, "connect", qualification_changed_before_send)
            refused = device("generate", chat=chat, speakers=[str(MARA)])
        assert "sampler_changed" in json.dumps(refused) and not transport.sends

        take = device("generate", chat=chat, speakers=[str(MARA)], director=True)
        requests = [json.loads(send.body) for send in transport.sends]
        assert [request["temperature"] for request in requests] == [2, 2]
        device("scene.generate_opener", chat=chat, mode="adapt", seed="A brass gate.")
        opener = json.loads(transport.sends[-1].body)
        assert "temperature" not in opener and "A brass gate." in json.dumps(opener["messages"])
        device("keep", chat=chat, turn=take["state"]["open_turn"], take=take["state"]["keepable"][-1])

        current, = api.call("providers.sampler_presets", args)["presets"]

        def clear_before_send(*args, **kwargs):
            _apply(api, "providers.sampler_preset_plan", {**selection, "edit": current["edit"],
                                                        "changes": {"temperature": {"mode": "clear"}}})
            return connect(*args, **kwargs)

        device("post", chat=chat, text="What do you see?")
        with monkeypatch.context() as patched:
            patched.setattr(transport, "connect", clear_before_send)
            refused = device("generate", chat=chat, speakers=[str(MARA)])
        assert "sampler_changed" in json.dumps(refused) and len(transport.sends) == 3
        device("generate", chat=chat, speakers=[str(MARA)])
        assert "temperature" not in json.loads(transport.sends[-1].body)


@pytest.mark.parametrize("request_kind", ["offscreen_actor", "offscreen_director", "steering"])
def test_native_scene_sampler_leaves_explicit_offscreen_and_steering_requests_alone(tmp_path, request_kind):
    from grimoire.testing.providers import ScriptedTransport
    from scene_fixtures import MARA, say
    from test_recovered_scene_import import CHAT, IDENTITY, SCENE
    from test_v1_play_state_wire import scenario
    from v1_fixture import frontmatter

    env = Env(tmp_path)
    with closing(env.store):
        ledger = f"{CAMPAIGN}/appearances.json"
        cast = json.loads((env.v1 / ledger).read_text(encoding="utf-8"))
        write(env.v1, ledger, json.dumps({key: row for key, row in cast.items() if not key.startswith("pcs/")}))
        write(env.v1, SCENE, frontmatter([("identity", IDENTITY)], "**Mara:** The quay is quiet.\n"))
        write(env.v1, "sampler_presets/empty.json", '{"name":"Empty sampler","params":{}}')
        env.rescan()
        env.plan().apply()
        root = env.store.root
        env.v1.rename(tmp_path / "offline")
    secure(root)
    transport = ScriptedTransport([say("A lantern rises."), say("A gull crosses the quay.")], peer_loopback=True)
    with Device(root, runtime=False) as device:
        providers.configure(device.api, tmp_path / "model.json", environ={}, transport=transport)
        api = AppApi(device.api)
        settings = api.call("providers.save_models", {"expected": None, "settings": {
            "provider_id": "local", "base_url": "http://127.0.0.1:2360/v1", "model": "model-a", "director": 1}})
        api.call("providers.sampler_capability_save", {"model": "model-a", "limits": [0, 2], "expected": settings["etag"]})
        args = {"archive_id": ARCHIVE}
        preset, = api.call("providers.sampler_presets", args)["presets"]
        selected = {**args, "scope": preset["scope"], "preset": preset["id"], "edition": preset["revision"]}
        _apply(api, "providers.sampler_choice_plan", {**selected, "expected": None, "mode": "preset"})
        _apply(api, "providers.sampler_preset_plan", {
            **selected, "changes": {"temperature": {"mode": "value", "value": 0.75}},
        })
        chat = str(CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        if request_kind == "steering":
            target = device("play.direct_target", chat=chat)
            device("play.direct", chat=chat, **target, request_id="direct-one", text="Look toward the pier.")
        else:
            device("scene.generate_offscreen", chat=chat, speaker=str(MARA) if request_kind == "offscreen_actor" else "director")
        only, = transport.sends
        assert "temperature" not in json.loads(only.body)
        device("generate", chat=chat, speakers=[str(MARA)])
        assert json.loads(transport.sends[-1].body)["temperature"] == 0.75


def test_native_edit_applies_to_the_inherited_active_preset_without_a_new_scope_choice(tmp_path):
    from grimoire.testing.providers import ScriptedTransport
    from scene_fixtures import MARA, V1_CHAT, say
    from test_v1_play_state_wire import library, scenario

    root = library(tmp_path, **{"config.md": "---\npreset_scene: inherited\n---\n",
                                "sampler_presets/inherited.json": '{"params":{"temperature":0.25}}'})
    transport = ScriptedTransport([say("Mara listens.")], peer_loopback=True)
    with Device(root, runtime=False) as device:
        providers.configure(device.api, tmp_path / "model.json", environ={}, transport=transport)
        api = AppApi(device.api)
        config = api.call("providers.save_models", {"expected": None, "settings": {
            "provider_id": "local", "base_url": "http://127.0.0.1:2360/v1", "model": "model-a"}})
        api.call("providers.sampler_capability_save", {"model": "model-a", "limits": [0, 2], "expected": config["etag"]})
        args = {"archive_id": ARCHIVE, "campaign": CAMPAIGN_ID}
        opened = api.call("providers.sampler_presets", args)
        row, = opened["presets"]
        assert opened["selection"]["preset"] == "inherited" and opened["native_choice"]["choice"] is None
        _apply(api, "providers.sampler_preset_plan", {**args, "scope": row["scope"], "preset": row["id"],
                                                    "edition": row["revision"], "changes": {"temperature": {
                                                        "mode": "value", "value": 1.5}}})
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        device("post", chat=chat, text="What do you see?")
        device("generate", chat=chat, speakers=[str(MARA)])
        wire, = (json.loads(sent.body) for sent in transport.sends)
        assert wire["temperature"] == 1.5


def test_native_library_default_inherits_a_reviewed_campaign_clear(tmp_path):
    from grimoire.core.identity import ChatRef
    from grimoire.testing.providers import ScriptedTransport
    from scene_fixtures import MARA, V1_CHAT, say
    from test_app_inference import _premise_chat
    from test_v1_play_state_wire import scenario

    env = Env(tmp_path)
    with closing(env.store):
        write(env.v1, "sampler_presets/steady.json", '{"name":"Steady","params":{"temperature":0.7}}')
        path = f"{CAMPAIGN}/campaign.md"
        header = (env.v1 / path).read_text(encoding="utf-8")
        write(env.v1, path, header.replace("---\n", "---\npreset_scene: \u2063none\n", 1))
        env.rescan()
        env.plan().apply()
        env.v1.rename(tmp_path / "offline")
        root = env.store.root
    secure(root)
    replies = ["Mara listens.", "Fog gathers.", "A lantern glows.", "Mara nods."]
    transport = ScriptedTransport([say(text) for text in replies], peer_loopback=True)
    with Device(root, runtime=False) as device:
        providers.configure(device.api, tmp_path / "model.json", environ={}, transport=transport)
        api = AppApi(device.api)
        config = api.call("providers.save_models", {"expected": None, "settings": {
            "provider_id": "local", "base_url": "http://127.0.0.1:2360/v1", "model": "model-a"}})
        api.call("providers.sampler_capability_save", {"model": "model-a", "limits": [0, 2], "expected": config["etag"]})
        args = {"archive_id": ARCHIVE}
        row, = api.call("providers.sampler_presets", args)["presets"]
        selection = {**args, "scope": row["scope"], "preset": row["id"], "edition": row["revision"]}
        _apply(api, "providers.sampler_choice_plan", {**selection, "expected": None, "mode": "preset"})
        _apply(api, "providers.sampler_preset_plan", {**selection, "changes": {"temperature": {"mode": "value", "value": 2}}})
        campaign_args = {**args, "campaign": CAMPAIGN_ID}
        shown = api.call("providers.sampler_presets", campaign_args)
        assert shown["selection"] == {"status": "cleared", "origin": "campaign", "preset": None}
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        device("post", chat=chat, text="Mara, what do you see?")
        taken = device("generate", chat=chat, speakers=[str(MARA)], director=True)
        assert len(transport.sends) == 2 and all("temperature" not in json.loads(call.body) for call in transport.sends)
        device("keep", chat=chat, turn=taken["state"]["open_turn"], take=1)
        native = _premise_chat(device)
        device("generate", chat=native, speakers=[], director=True)
        assert json.loads(transport.sends[-1].body)["temperature"] == 2
        evidence, = api.call("imports.v1_file_coverage", {**args, "path": "sampler_presets/steady.json"})["rows"]
        usage = next(item for item in evidence["uses"] if item["operation"] == "apply_scene_temperature")
        assert usage["status"] == "supported"
        assert usage["device_models"] == [{"campaign": ChatRef.parse(native).campaign_id,
                                           "model": "model-a", "status": "verified"}]
        row, = api.call("providers.sampler_presets", args)["presets"]
        _apply(api, "providers.sampler_choice_plan", {**selection, "campaign": CAMPAIGN_ID, "expected": None,
                                                     "mode": "preset", "edit": row["edit"]})
        device("post", chat=chat, text='"What do you hear?"')
        device("generate", chat=chat, speakers=[str(MARA)])
        assert json.loads(transport.sends[-1].body)["temperature"] == 2


@pytest.mark.parametrize("temperature", (
    {"mode": "unsupported-native-mode", "value": 2},
    {"mode": "clear", "value": 2},
    {"mode": "value", "value": True},
    None,
))
def test_cold_unsupported_native_sampler_edit_cannot_set_temperature(tmp_path, temperature):
    from dataclasses import replace

    from grimoire.core.identity import SourceRef
    from grimoire.import_v1.chronicle_records import revision
    from grimoire.import_v1.scene_sampler_view import EDIT_SCHEMA
    from grimoire.store.jsonfmt import thaw
    from grimoire.testing.providers import ScriptedTransport
    from scene_fixtures import say
    from test_app_inference import _premise_chat
    from test_v1_play_state_wire import library

    raw = b'{"name":"Steady","params":{"temperature":0.7}}'
    root = library(tmp_path, **{"sampler_presets/steady.json": raw})
    settings = tmp_path / "device" / "models.json"
    args = {"archive_id": ARCHIVE}
    with Device(root, runtime=False) as device:
        providers.configure(device.api, settings, environ={}, transport=ScriptedTransport([], peer_loopback=True))
        app = AppApi(device.api)
        config = app.call("providers.save_models", {"expected": None, "settings": {
            "provider_id": "local", "base_url": "http://127.0.0.1:2360/v1", "model": "model-a", "director": 1,
        }})
        app.call("providers.sampler_capability_save", {"model": "model-a", "limits": [0, 2], "expected": config["etag"]})
        row, = app.call("providers.sampler_presets", args)["presets"]
        selected = {**args, "scope": row["scope"], "preset": row["id"], "edition": row["revision"]}
        _apply(app, "providers.sampler_choice_plan", {**selected, "mode": "preset", "expected": None})
        _apply(app, "providers.sampler_preset_plan", {**selected, "changes": {"temperature": {"mode": "value", "value": 1}}})
        edited, = app.call("providers.sampler_presets", args)["presets"]
        assert edited["native_temperature"] == {"mode": "value", "value": 1}
        store, owner = device.api.store, device.api.owner
        pin = SourceRef.parse(edited["edit"])
        existing = store.check_definition(pin).envelope
        bad = revision(pin.unpinned(), EDIT_SCHEMA, owner, {**thaw(existing.payload), "temperature": temperature})
        source = store.read_source(pin.source)
        heads = {**source.manifest.heads, f"{pin.kind}/{pin.entity_id}": bad.address.revision}
        tx = store.transaction()
        tx.put(bad, None)
        tx.put(replace(source.manifest, heads=heads), source.etag)
        tx.commit(device.api.owner_handle)
    transport = ScriptedTransport([say("A lantern glows.")], peer_loopback=True)
    with Device(root, runtime=False) as device:
        providers.configure(device.api, settings, environ={}, transport=transport)
        app = AppApi(device.api)
        row, = app.call("providers.sampler_presets", args)["presets"]
        assert row["edit_unavailable"]
        chat = _premise_chat(device)
        device("generate", chat=chat, speakers=[], director=True)
        sent, = transport.sends
        assert "temperature" not in json.loads(sent.body)
        saved = app.call("providers.sampler_preset_original", {**args, "path": "sampler_presets/steady.json",
                                                              "sha256": sha256(raw).hexdigest()})
        assert base64.b64decode(saved["data"]) == raw


def test_cold_unsupported_native_sampler_choice_cannot_activate_a_preset(tmp_path):
    from dataclasses import replace

    from grimoire.core.identity import SourceRef
    from grimoire.import_v1.chronicle_records import revision
    from grimoire.import_v1.scene_sampler_choices import SCHEMA, SOURCE
    from grimoire.store.jsonfmt import thaw
    from grimoire.testing.providers import ScriptedTransport
    from scene_fixtures import say
    from test_app_inference import _premise_chat
    from test_v1_play_state_wire import library

    raw = b'{"name":"Steady","params":{"temperature":0.7}}'
    root = library(tmp_path, **{"sampler_presets/steady.json": raw})
    settings = tmp_path / "device" / "models.json"
    args = {"archive_id": ARCHIVE}
    with Device(root, runtime=False) as device:
        providers.configure(device.api, settings, environ={}, transport=ScriptedTransport([], peer_loopback=True))
        app = AppApi(device.api)
        config = app.call("providers.save_models", {"expected": None, "settings": {
            "provider_id": "local", "base_url": "http://127.0.0.1:2360/v1", "model": "model-a", "director": 1,
        }})
        app.call("providers.sampler_capability_save", {"model": "model-a", "limits": [0, 2], "expected": config["etag"]})
        row, = app.call("providers.sampler_presets", args)["presets"]
        selected = {**args, "scope": row["scope"], "preset": row["id"], "edition": row["revision"]}
        _apply(app, "providers.sampler_choice_plan", {**selected, "mode": "preset", "expected": None})
        _apply(app, "providers.sampler_preset_plan", {**selected, "changes": {"temperature": {"mode": "value", "value": 1}}})
        choice = app.call("providers.sampler_presets", args)["native_choice"]
        pin = SourceRef.parse(choice["revision"])
        store = device.api.store
        payload = thaw(store.check_definition(pin).envelope.payload)
        bad = revision(pin.unpinned(), SCHEMA, device.api.owner, {**payload, "mode": "unknown-choice"})
        source = store.read_source(SOURCE)
        heads = {**source.manifest.heads, f"{pin.kind}/{pin.entity_id}": bad.address.revision}
        tx = store.transaction()
        tx.put(bad, None)
        tx.put(replace(source.manifest, heads=heads), source.etag)
        tx.commit(device.api.owner_handle)
    transport = ScriptedTransport([say("A lantern glows.")], peer_loopback=True)
    with Device(root, runtime=False) as device:
        providers.configure(device.api, settings, environ={}, transport=transport)
        app = AppApi(device.api)
        assert app.call("providers.sampler_presets", args)["native_choice"] is None
        device("generate", chat=_premise_chat(device), speakers=[], director=True)
        sent, = transport.sends
        assert "temperature" not in json.loads(sent.body)
        saved = app.call("providers.sampler_preset_original", {**args, "path": "sampler_presets/steady.json",
                                                              "sha256": sha256(raw).hexdigest()})
        assert base64.b64decode(saved["data"]) == raw


def test_lost_selected_sampler_edit_cannot_revive_the_v1_temperature(tmp_path, tagged, monkeypatch):
    from grimoire.import_v1.scene_sampler_view import local_source
    from grimoire.store.layout import manifest_parts
    from grimoire.testing.providers import ScriptedTransport
    from scene_fixtures import MARA, V1_CHAT, say
    from v1_fixture import frontmatter

    raw = b'{"name":"Steady","params":{"temperature":0.6}}'
    path = "sampler_presets/steady.json"
    env = Env(tmp_path)
    monkeypatch.setenv("HOME", str(env.home))
    monkeypatch.setenv("USERPROFILE", str(env.home))
    endpoint = "http://127.0.0.1:2360/v1"
    with closing(env.store):
        write(env.v1, path, raw)
        config = [("inference_format", "2"), ("inference_retired", "1"), ("role_primary_provider", "a"),
                  ("role_primary_model", "model-a"), ("preset_scene", "steady")]
        write(env.v1, "config.md", frontmatter(config))
        file = f"{CAMPAIGN}/campaign.md"
        header = (env.v1 / file).read_text(encoding="utf-8")
        write(env.v1, file, header.replace("---\n", "---\ninference_format: 2\ninference_retired: 1\n", 1))
        write(env.v1, "llm_connections/.migrated", "1")
        write(env.v1, "llm_connections/a.md", frontmatter([
            ("kind", "openai_compatible"), ("name", "Local test model"), ("base_url", endpoint),
        ]))
        tagged_value = run_tagged(tagged, env, f"""
import json
from grimoire.llm_sampling import effective
from grimoire.store.inference.resolve import resolve
attempt, = resolve("chat", {CAMPAIGN_ID!r}).attempts
print(json.dumps(effective(attempt.target)["effective"]["temperature"]))
""")
        assert tagged_value == 0.6
        root = env.store.root
    secure(root)
    transport = ScriptedTransport([], peer_loopback=True)
    settings = tmp_path / "device" / "models.json"
    archive = {"archive_id": ARCHIVE}
    campaign = {**archive, "campaign": CAMPAIGN_ID}
    with Device(root, runtime=False) as device:
        providers.configure(device.api, settings, environ={}, transport=transport)
        app = AppApi(device.api)
        inventory = app.call("imports.v1_catalog_refresh", {**archive, "source": str(env.v1)})
        selection = {**archive, "generation": inventory["generation"]}
        preview = app.call("imports.v1_catalog_preview", {**selection, "selection": {"whole_library": True}})
        app.call("imports.proposal_apply", {"proposal": preview["proposal"], "digest": preview["digest"]})
        profiles = app.call("imports.v1_providers_preview", {**selection, "include_keys": False})
        assert app.call("imports.v1_providers_apply", {"review_id": profiles["review_id"]})["added"] == 1
        config = app.call("providers.save_models", {"expected": None, "settings": {
            "provider_id": "local", "base_url": endpoint, "model": "model-a",
        }})
        app.call("providers.sampler_capability_save", {"model": "model-a", "limits": [0, 2], "expected": config["etag"]})
        review = app.call("providers.sampler_source_preview", campaign)
        assert app.call("providers.sampler_source_apply", {**campaign, "review": review["review"]})["mapped"]
        initial = app.call("providers.sampler_presets", campaign)
        assert initial["effective_temperatures"][0]["value"] == 0.6
        row, = initial["presets"]
        selected = {**campaign, "scope": row["scope"], "preset": row["id"], "edition": row["revision"]}
        _apply(app, "providers.sampler_preset_plan",
               {**selected, "changes": {"temperature": {"mode": "value", "value": 1.25}}})
        edited, = app.call("providers.sampler_presets", campaign)["presets"]
        pin = edited["edit"]
        _apply(app, "providers.sampler_choice_plan", {**selected, "mode": "preset", "edit": pin, "expected": None})
        _apply(app, "providers.sampler_preset_plan",
               {**selected, "edit": pin, "changes": {"temperature": {"mode": "value", "value": 1.5}}})
        current = app.call("providers.sampler_presets", campaign)
        assert current["native_choice"]["choice"]["edit"] == pin
        assert current["effective_temperatures"][0]["value"] == 1.5
        env.v1.rename(tmp_path / "offline")
    manifest = root.joinpath(*manifest_parts(local_source(ARCHIVE, row["scope"])))
    manifest.rename(tmp_path / "unavailable-edit-manifest.json")
    transport = ScriptedTransport([say("Mara listens.")], peer_loopback=True)
    with Device(root, runtime=False) as device:
        providers.configure(device.api, settings, environ={}, transport=transport)
        app = AppApi(device.api)
        current = app.call("providers.sampler_presets", campaign)
        assert current["native_choice"]["choice"]["edit"] == pin
        assert all(item["status"] != "verified" for item in current["effective_temperatures"])
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        device("post", chat=chat, text='"What is on the quay?"')
        device("generate", chat=chat, speakers=[str(MARA)])
        send, = transport.sends
        assert "temperature" not in json.loads(send.body)
        saved = app.call("providers.sampler_preset_original", {**archive, "path": path,
                                                              "sha256": sha256(raw).hexdigest()})
        assert base64.b64decode(saved["data"]) == raw


def test_approved_campaign_sampling_survives_the_unneeded_library_choice_file(tmp_path, tagged):  # noqa: F811
    from grimoire.core.identity import SourceRef
    from grimoire.store.layout import address_parts
    from grimoire.testing.providers import ScriptedTransport
    from scene_fixtures import MARA, V1_CHAT, say
    from test_v1_play_state_wire import scenario

    env = Env(tmp_path)
    with closing(env.store):
        write(env.v1, "sampler_presets/library.json", '{"params":{"temperature":1.5}}')
        write(env.v1, "sampler_presets/campaign.json", '{"params":{"temperature":0.5}}')
        path = f"{CAMPAIGN}/campaign.md"
        header = (env.v1 / path).read_text(encoding="utf-8")
        write(env.v1, path, header.replace("---\n", "---\npreset_scene: campaign\n", 1))
        write(env.v1, "config.md", "---\npreset_scene: library\n---\n")
        tagged_choice = run_tagged(tagged, env, """
import json
from grimoire.store import routing, sampler_presets
from grimoire.store.inference.cascade import preset_for

route = next(row for row in routing.ROUTES if row.key == 'scene')
print(json.dumps(preset_for(route, None, campaign={'preset_scene': 'campaign'},
                            glob={'preset_scene': 'library'}, known=sampler_presets.exists)))
""")
        assert tagged_choice == ["campaign", "campaign"]
        env.rescan()
        env.plan().apply()
        env.v1.rename(tmp_path / "offline")
        root = env.store.root
    secure(root)
    transport = ScriptedTransport([say("Mara listens."), say("Fog gathers.")], peer_loopback=True)
    with Device(root, runtime=False) as device:
        providers.configure(device.api, tmp_path / "model.json", environ={}, transport=transport)
        api = AppApi(device.api)
        config = api.call("providers.save_models", {"expected": None, "settings": {
            "provider_id": "local", "base_url": "http://127.0.0.1:2360/v1", "model": "model-a"}})
        api.call("providers.sampler_capability_save", {"model": "model-a", "limits": [0, 2], "expected": config["etag"]})
        args = {"archive_id": ARCHIVE}
        rows = {row["id"]: row for row in api.call("providers.sampler_presets", args)["presets"]}
        library = rows["library"]
        _apply(api, "providers.sampler_choice_plan", {**args, "scope": library["scope"], "preset": library["id"],
                                                    "edition": library["revision"], "expected": None, "mode": "preset"})
        campaign = rows["campaign"]
        _apply(api, "providers.sampler_preset_plan", {**args, "scope": campaign["scope"], "preset": campaign["id"],
                                                   "edition": campaign["revision"], "changes": {"temperature": {
                                                       "mode": "value", "value": 0.75}}})
        library_ref = SourceRef.parse(api.call("providers.sampler_presets", args)["native_choice"]["revision"])
        root.joinpath(*address_parts(library_ref)).rename(tmp_path / "unavailable-library-choice.json")
        campaign_args = {**args, "campaign": CAMPAIGN_ID}
        shown = api.call("providers.sampler_presets", campaign_args)
        assert shown["native_choice"]["choice"] is None
        assert shown["effective_temperatures"][0]["value"] == 0.75
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        device("post", chat=chat, text="Mara, what do you see?")
        device("generate", chat=chat, speakers=[str(MARA)], director=True)
        assert [json.loads(call.body)["temperature"] for call in transport.sends] == [0.75, 0.75]


def test_local_sampler_choices_and_corrections_make_the_round_trip_without_provider_configuration(tmp_path):
    from textapi_fixtures import DESKTOP, Device, pair_devices, phone_library, serving
    from test_v1_play_state_wire import library

    raw = '{"name":"First watch","notes":"Original note","params":{"temperature":0.7}}\n'
    root = library(tmp_path, **{"sampler_presets/watch.json": raw})
    phone = phone_library(tmp_path / "phone")
    pair_devices(root, phone)
    args = {"archive_id": ARCHIVE, "campaign": CAMPAIGN_ID}
    with Device(root, runtime=False) as desktop, serving(desktop) as incoming:
        api = AppApi(desktop.api)
        approved, = api.call("providers.sampler_presets", args)["presets"]
        selected = {**args, "scope": approved["scope"], "preset": approved["id"], "edition": approved["revision"]}
        _apply(api, "providers.sampler_choice_plan", {**selected, "expected": None, "mode": "preset"})
        with Device(phone, runtime=False, peers={DESKTOP: incoming.address}) as receiver:
            assert receiver("sync", peer=DESKTOP)["status"] == "synced"
            receiving = AppApi(receiver.api)
            arrived = receiving.call("providers.sampler_presets", args)
            assert arrived["native_choice"]["choice"]["preset"] == "watch"
            picker, = arrived["presets"]
            assert picker["source"]["name"] == "First watch"
            _apply(receiving, "providers.sampler_preset_plan", {**selected, "changes": {"notes": "Corrected on sender's peer"}})
            assert receiver("sync", peer=DESKTOP)["status"] == "synced"
        corrected, = api.call("providers.sampler_presets", args)["presets"]
        assert corrected["current"]["notes"] == "Corrected on sender's peer"
        saved = api.call("providers.sampler_preset_original", {**args, "path": "sampler_presets/watch.json",
                         "sha256": sha256(raw.encode()).hexdigest()})
        assert base64.b64decode(saved["data"]).decode() == raw


def test_paired_sampler_conflict_after_connect_refuses_stale_temperature(tmp_path, monkeypatch):
    from grimoire.import_v1.scene_sampler_view import local_source
    from grimoire.peersync import transfer
    from grimoire.store.layout import manifest_parts
    from grimoire.sync.turns import open_conflicts
    from grimoire.testing.providers import ScriptedTransport
    from scene_fixtures import MARA, V1_CHAT, say
    from test_v1_play_state_wire import library, scenario
    from textapi_fixtures import DESKTOP, pair_devices, phone_library, serving

    root = library(tmp_path, **{"sampler_presets/watch.json": '{"name":"Watch","params":{"temperature":0.7}}'})
    phone = phone_library(tmp_path / "phone")
    pair_devices(root, phone)
    args = {"archive_id": ARCHIVE, "campaign": CAMPAIGN_ID}
    transport = ScriptedTransport([say("The first step is held."), say("Mara listens.")], peer_loopback=True)

    def configure(device, path, adapter):
        providers.configure(device.api, path, environ={}, transport=adapter)
        app = AppApi(device.api)
        config = app.call("providers.save_models", {"expected": None, "settings": {
            "provider_id": "local", "base_url": "http://127.0.0.1:2360/v1", "model": "model-a"}})
        app.call("providers.sampler_capability_save", {"model": "model-a", "limits": [0, 2], "expected": config["etag"]})
        return app

    with Device(root, runtime=False) as desktop, serving(desktop) as incoming:
        sender = configure(desktop, tmp_path / "desktop-model.json", ScriptedTransport([], peer_loopback=True))
        approved, = sender.call("providers.sampler_presets", args)["presets"]
        selected = {**args, "scope": approved["scope"], "preset": approved["id"], "edition": approved["revision"]}
        _apply(sender, "providers.sampler_choice_plan", {**selected, "expected": None, "mode": "preset"})
        _apply(sender, "providers.sampler_preset_plan", {**selected, "changes": {"temperature": {"mode": "value", "value": 0.7}}})
        with Device(phone, runtime=False, peers={DESKTOP: incoming.address}) as receiver:
            assert receiver("sync", peer=DESKTOP)["status"] == "synced"
            receiving = configure(receiver, tmp_path / "phone-model.json", transport)
            initialized, = receiving.call("providers.sampler_presets", args)["presets"]
            for api, notes in ((sender, "Sender notes"), (receiving, "Receiver notes")):
                _apply(api, "providers.sampler_preset_plan", {**selected, "edit": initialized["edit"], "changes": {"notes": notes}})
            chat = str(V1_CHAT)
            receiver("continue", chat=chat)
            scenario(receiver, chat)
            receiver("post", chat=chat, text="Mara, what do you see?")
            connect = transport.connect

            def connect_and_sync(*args):
                connected = connect(*args)
                result = transfer(receiver.api.store, receiver.api.authority, DESKTOP, incoming.address)
                assert result.status == "conflicts"
                return connected

            with monkeypatch.context() as patch:
                patch.setattr(transport, "connect", connect_and_sync)
                refused = receiver("generate", chat=chat, speakers=[str(MARA)])
            assert "sampler_changed" in json.dumps(refused) and not transport.sends
            path = "/".join(manifest_parts(local_source(ARCHIVE, selected["scope"])))
            conflicts, complete = open_conflicts(receiver.api.store, path, (path,), require_kept=True)
            assert complete and conflicts[path]
            receiver("generate", chat=chat, speakers=[str(MARA)])
            sent, = transport.sends
            assert "temperature" not in json.loads(sent.body)


def test_native_sampler_edit_and_head_recover_together_after_interruption(tmp_path, monkeypatch):
    from pathlib import Path

    from grimoire.import_v1.scene_sampler_view import local_source
    from grimoire.store import LibraryStore, PendingRecovery
    from grimoire.store.layout import manifest_parts
    from test_v1_play_state_wire import library

    class Interrupted(BaseException):
        pass

    raw = b'{"name":"Restored","params":{"temperature":0.4}}'
    root = library(tmp_path, **{"sampler_presets/home.json": raw})
    args = {"archive_id": ARCHIVE}
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        row, = api.call("providers.sampler_presets", args)["presets"]
        edit = {**args, "scope": row["scope"], "preset": row["id"], "edition": row["revision"],
                "changes": {"name": "Reviewed name"}}
        head = root.joinpath(*manifest_parts(local_source(ARCHIVE, row["scope"])))
        ops = device.api.store._access.ops
        replace = ops.replace

        def interrupt(staged, destination):
            replace(staged, destination)
            if Path(destination) == head:
                raise Interrupted

        with monkeypatch.context() as patch:
            patch.setattr(ops, "replace", interrupt)
            with pytest.raises(Interrupted):
                _apply(api, "providers.sampler_preset_plan", edit)
        with LibraryStore.open(root, writable=False) as reader, pytest.raises(PendingRecovery):
            reader.read_source(local_source(ARCHIVE, row["scope"]))
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        row, = api.call("providers.sampler_presets", args)["presets"]
        assert row["current"]["name"] == "Reviewed name"
        saved = api.call("providers.sampler_preset_original", {**args, "path": "sampler_presets/home.json",
                                                             "sha256": sha256(raw).hexdigest()})
        assert base64.b64decode(saved["data"]) == raw


@pytest.mark.parametrize(("route_preset", "fallback_path", "wire", "reordered"), [
    ("scene-hot", "/v1", [0, 0], False),
    ("scene\u200chot", "/v1", [0, 0], False),
    ("\u2063none", "/v1", [None, None], False),
    ("", "/v1", [0.6, 1.2], False),
    ("scene-hot", "/other", [0, None], False),
    ("outside", "/v1", [None, None], False),
    pytest.param("", "/v1", [0.6, None], True, id="reordered-primary-and-fallback"),
])
def test_tagged_effective_temperature_follows_only_approved_attempts(tmp_path, monkeypatch, tagged,
                                                           route_preset, fallback_path, wire, reordered):  # noqa: F811
    from grimoire.core.identity import SourceRef
    from grimoire.import_v1.scene_sampler_choices import _source_pin
    from grimoire.import_v1.scene_sampler_sources import selection_digest
    from grimoire.import_v1.scene_sampler_view import _selection
    from grimoire.store.layout import address_parts
    from grimoire.testing.providers import ScriptedTransport, Status
    from scene_fixtures import MARA, SERAPHINE_CARD, SERAPHINE_DIR, V1_CHAT, say
    from test_v1_play_state_wire import scenario
    from textapi_fixtures import DESKTOP, pair_devices, phone_library, serving
    from v1_fixture import frontmatter, sha

    env = Env(tmp_path)
    monkeypatch.setenv("HOME", str(env.home))
    monkeypatch.setenv("USERPROFILE", str(env.home))
    base = "http://127.0.0.1:2360"
    hot_route = route_preset in ("scene-hot", "scene\u200chot")
    preset_path = f"sampler_presets/{route_preset}.json"
    with closing(env.store):
        for folder in (SERAPHINE_DIR, f"{CAMPAIGN}/characters/seraphine"):
            write(env.v1, folder + "/default.json", SERAPHINE_CARD)
        path = f"{CAMPAIGN}/appearances.json"
        appearances = json.loads((env.v1 / path).read_bytes())
        appearances["characters/seraphine"]["base"] = sha(SERAPHINE_CARD)
        write(env.v1, path, json.dumps(appearances))
        write(env.v1, "config.md", frontmatter([
            ("inference_format", "2"), ("inference_retired", "1"), ("role_primary_provider", "a"),
            ("role_primary_model", "model-a"), ("role_primary_preset", "personal-a"),
            ("role_primary_fallback_provider", "b"), ("role_primary_fallback_model", "model-b"),
            ("role_primary_fallback_preset", "" if reordered else "personal-b"), ("preset_scene", route_preset),
        ]))
        campaign = f"{CAMPAIGN}/campaign.md"
        original = (env.v1 / campaign).read_text(encoding="utf-8")
        write(env.v1, campaign, original.replace("---\n", "---\ninference_format: 2\ninference_retired: 1\n", 1))
        write(env.v1, "llm_connections/.migrated", "1")
        for label, endpoint in (("a", base + "/v1"), ("b", base + fallback_path)):
            write(env.v1, f"llm_connections/{label}.md", frontmatter([
                ("kind", "openai_compatible"), ("name", "Connection " + label), ("base_url", endpoint),
            ]))
        for name, value in (("scene-hot", 0), ("scene\u200chot", 0), ("scenehot", 1),
                            ("personal-a", 0.6), ("personal-b", 1.2), ("outside", 3)):
            write(env.v1, f"sampler_presets/{name}.json", json.dumps({"name": name, "params": {"temperature": value}}))
        released = run_tagged(tagged, env, f"""
import json
from grimoire.llm_sampling import effective
from grimoire.store.inference.resolve import resolve

seen = resolve("chat", {CAMPAIGN_ID!r})
print(json.dumps([{{"model": a.target.model, "temperature": effective(a.target)["effective"].get("temperature")}}
                  for a in seen.attempts]))
""")
        assert [row["model"] for row in released] == ["model-a", "model-b"]
        assert [row["temperature"] for row in released] == (
            [0, 0] if hot_route else [3, 3] if route_preset == "outside" else wire
        )
        root = env.store.root
    secure(root)
    phone = None
    if hot_route and fallback_path == "/v1":
        phone = phone_library(tmp_path / "receiver")
        pair_devices(root, phone)
    transport = ScriptedTransport([Status(503), say("Mara waits.")], peer_loopback=True)
    with Device(root, runtime=False) as device:
        providers.configure(device.api, tmp_path / "device" / "model.json", environ={}, transport=transport)
        api = AppApi(device.api)
        args = {"archive_id": ARCHIVE, "campaign": CAMPAIGN_ID}
        inventory = api.call("imports.v1_catalog_refresh", {"source": str(env.v1), "archive_id": ARCHIVE})
        binding = {"archive_id": ARCHIVE, "generation": inventory["generation"]}
        proposal = api.call("imports.v1_catalog_preview", {**binding, "selection": {"whole_library": True}})
        api.call("imports.proposal_apply", {"proposal": proposal["proposal"], "digest": proposal["digest"]})
        profiles = api.call("imports.v1_providers_preview", {**binding, "include_keys": False})
        assert api.call("imports.v1_providers_apply", {"review_id": profiles["review_id"]})["added"] == 2
        saved = api.call("providers.save_models", {"expected": None, "settings": {
            "provider_id": "local", "base_url": base + "/v1", "model": "model-a", "fallbacks": ["model-b"], "attempts": 2,
        }})
        revision = saved["etag"]
        for model in ("model-a", "model-b"):
            capabilities = api.call("providers.sampler_capability_save", {"model": model, "limits": [0, 2], "expected": revision})
            revision = capabilities["expected"]
        plan = api.call("providers.sampler_source_preview", args)
        assert plan["approvable"]
        assert [row["status"] for row in plan["attempts"]] == [
            "temperature_verified", "temperature_verified" if fallback_path == "/v1" else "provider_mapping_pending"]
        api.call("providers.sampler_source_apply", {**args, "review": plan["review"]})
        assert not transport.connects
        if reordered:
            current = api.call("providers.models", {})["etag"]
            api.call("providers.save_models", {"expected": current, "settings": {
                "provider_id": "local", "base_url": base + "/v1", "model": "model-b",
                "fallbacks": ["model-a"], "attempts": 2,
            }})
            review = api.call("providers.sampler_source_preview", args)
            assert [row["status"] for row in review["attempts"]] == ["provider_mapping_pending"] * 2
            assert not api.call("providers.sampler_source_apply", {**args, "review": review["review"]})["mapped"]
        if route_preset == "outside":
            shown = api.call("providers.sampler_presets", args)["effective_temperatures"]
            assert {row["status"] for row in shown} == {"temperature_out_of_range"}
        elif hot_route:
            coverage, = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": preset_path})["rows"]
            use = next(use for use in coverage["uses"] if use["operation"] == "apply_scene_temperature")
            assert use["status"] == "supported"
        if phone is not None:
            matching = next(row for row in api.call("providers.sampler_presets", args)["presets"]
                            if row["id"] == route_preset)
            pinned = {**args, "scope": matching["scope"], "preset": matching["id"], "edition": matching["revision"]}
            _apply(api, "providers.sampler_choice_plan", {**pinned, "expected": None, "mode": "preset"})
            write(env.v1, preset_path, '{"name":"Updated source","params":{"temperature":0.8}}')
            refreshed = api.call("imports.v1_catalog_refresh", {"source": str(env.v1), "archive_id": ARCHIVE})
            preview = api.call("imports.v1_catalog_preview", {"archive_id": ARCHIVE, "generation": refreshed["generation"],
                                                              "selection": {"whole_library": True}})
            api.call("imports.proposal_apply", {"proposal": preview["proposal"], "digest": preview["digest"]})
            shown = api.call("providers.sampler_presets", args)
            latest = next(row for row in shown["presets"] if row["id"] == route_preset)
            assert latest["revision"] != pinned["edition"] and latest["source"]["params"]["temperature"] == 0.8
            assert shown["native_choice"]["choice"]["edition"] == pinned["edition"]
            assert [row["original"]["sha256"] for row in shown["effective_temperatures"]] == [matching["original"]["sha256"]] * 2
            newer_review = api.call("providers.sampler_source_preview", args)
            assert api.call("providers.sampler_source_apply", {**args, "review": newer_review["review"]})["mapped"]

            store = device.api.store
            data, _, _ = _selection(store, device.api.owner, ARCHIVE, CAMPAIGN_ID)
            source = _source_pin(ARCHIVE, data["scope"], selection_digest(data))
            version = store.read_source(source.source).manifest.heads[f"{source.kind}/{source.entity_id}"]
            newer_proof = root.joinpath(*address_parts(source.at(version)))
            unavailable = newer_proof.rename(tmp_path / "unavailable-proof.json")
            still_verified = api.call("providers.sampler_presets", args)["effective_temperatures"]
            assert [row["value"] for row in still_verified] == [0, 0]
            assert api.call("providers.sampler_source_preview", {**args, "saved_source": True})["approvable"]
            unavailable.rename(newer_proof)

            root.joinpath(*address_parts(SourceRef.parse(latest["revision"]))).rename(tmp_path / "unavailable-edition.json")
            shown = api.call("providers.sampler_presets", args)
            assert next(row for row in shown["presets"] if row["id"] == route_preset)["disposition"] == "native_preset_unavailable"
            assert [row["original"]["sha256"] for row in shown["effective_temperatures"]] == [matching["original"]["sha256"]] * 2
            assert not transport.connects
        before = tree_digest(env.v1)
        offline = env.v1.rename(tmp_path / "offline")
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        device("post", chat=chat, text="What do you see?")
        take = device("generate", chat=chat, speakers=[str(MARA)])
        requests = [json.loads(send.body) for send in transport.sends]
        expected_models = ["model-b", "model-a"] if reordered else ["model-a", "model-b"]
        assert [request["model"] for request in requests] == expected_models
        assert [request.get("temperature") for request in requests] == ([None, None] if reordered else wire)
        assert all("top_p" not in request for request in requests)
        if phone is not None:
            device("keep", chat=chat, turn=take["state"]["open_turn"], take=1)
            receiving_transport = ScriptedTransport([say("Mara watches.")], peer_loopback=True)
            with serving(device) as incoming, Device(phone, runtime=False, peers={DESKTOP: incoming.address}) as receiver:
                assert receiver("sync", peer=DESKTOP)["status"] == "synced"
                providers.configure(receiver.api, tmp_path / "phone-device" / "model.json", environ={}, transport=receiving_transport)
                receiving = AppApi(receiver.api)
                model = receiving.call("providers.save_models", {"expected": None, "settings": {
                    "provider_id": "phone-local", "base_url": "http://127.0.0.1:2361/v1", "model": "model-a",
                }})
                receiving.call("providers.sampler_capability_save", {"expected": model["etag"], "model": "model-a", "limits": [0, 2]})
                verified = receiving.call("providers.sampler_source_preview", {**args, "saved_source": True})
                assert verified["approvable"]
                assert receiving.call("providers.sampler_source_apply", {**args, "review": verified["review"]})["mapped"]
                assert not receiving_transport.connects
                receiver("continue", chat=chat)
                receiver("post", chat=chat, text="How long will the watch last?")
                receiver("generate", chat=chat, speakers=[str(MARA)])
                request, = (json.loads(send.body) for send in receiving_transport.sends)
                assert request["temperature"] == 0 and request["model"] == "model-a"
    assert tree_digest(offline) == before



@pytest.mark.parametrize(("source_case", "eligible"), (
    ("no-fallback-key", (True, False)),
    ("fallback-embeddings", (True, False)),
    ("no-primary-key", (False, False)),
    ("primary-embeddings", (False, False)),
    ("valid", (True, True)),
    ("owner-no", (True, False)),
    ("failed-probe-owner-yes", (True, True)),
    ("stale-probe", (True, False)),
    ("current-probe", (True, True)),
    ("malformed-facts", (True, False)),
    ("malformed-probe", (True, False)),
    ("malformed-outputs", (True, False)),
    ("no-fallback-url", (True, False)),
    ("no-primary-url", (False, False)),
    ("unselected-subscription", (True, True)),
    ("unselected-large-facts", (True, True)),
    ("selected-subscription", (False, False)),
    ("owner-no-mixed-case", (True, False)),
    ("credential-overlap", (False, False)),
))
def test_only_eligible_tagged_source_attempts_restore_temperature(tmp_path, tagged, source_case, eligible, monkeypatch):
    from dataclasses import replace

    from grimoire.app.adapters.providers import table
    from grimoire.testing.providers import ScriptedTransport, Status
    from scene_fixtures import MARA, V1_CHAT, say
    from test_v1_play_state_wire import scenario
    from textapi_fixtures import DESKTOP, pair_devices, phone_library, serving
    from v1_fixture import frontmatter

    env = Env(tmp_path)
    monkeypatch.setenv("HOME", str(env.home))
    monkeypatch.setenv("USERPROFILE", str(env.home))
    endpoint = "https://openrouter.ai/api/v1"
    models = ("fictional/model-a", "fictional/model-b")
    value = 0.37
    canary = "synthetic-source-credential-never-copied"
    provider_error = "synthetic-probe-error-never-copied"
    with closing(env.store):
        write(env.v1, "config.md", frontmatter([
            ("inference_format", "2"), ("inference_retired", "1"), ("role_primary_provider", "a"),
            ("role_primary_model", models[0]), ("role_primary_fallback_provider", "b"),
            ("role_primary_fallback_model", models[1]), ("preset_scene", "warm"),
        ]))
        campaign = f"{CAMPAIGN}/campaign.md"
        original = (env.v1 / campaign).read_text(encoding="utf8")
        extra = ""
        if source_case == "credential-overlap":
            extra = "role_primary_provider: a\nrole_primary_model: fiction-" + canary + "-unused\n"
        write(env.v1, campaign, original.replace("---\n", "---\ninference_format: 2\ninference_retired: 1\n" + extra, 1))
        write(env.v1, "llm_connections/.migrated", "1")
        for pos, label in enumerate(("a", "b")):
            blocked_key = source_case == ("no-primary-key" if pos == 0 else "no-fallback-key")
            missing_url = source_case == ("no-primary-url" if pos == 0 else "no-fallback-url")
            kind = "openai_compatible" if missing_url else "openrouter"
            metadata = [("kind", kind), ("name", "Source " + label), ("rev", "probe-" + label)]
            if not blocked_key:
                metadata.append(("api_key", canary + "-" + label))
            write(env.v1, f"llm_connections/{label}.md", frontmatter(metadata))
            embeddings = source_case in (("primary-embeddings",) if pos == 0 else
                ("fallback-embeddings", "failed-probe-owner-yes", "stale-probe", "current-probe"))
            row = {"id": models[pos], "outputs": ["embeddings" if embeddings else "text"], "params": ["temperature"]}
            if pos == 1 and source_case == "malformed-outputs":
                row["outputs"] = "embeddings"
            write(env.v1, f"llm_connections/{label}.models.json", json.dumps({"rev": "probe-" + label, "models": [row]}))
        if source_case == "malformed-facts":
            write(env.v1, "llm_connections/b.facts.json", json.dumps({models[1]: {"overrides": ["generate", "no"]}}))
        if source_case == "malformed-probe":
            write(env.v1, "llm_connections/b.facts.json", json.dumps({
                models[1]: {"verified": {"rev": "probe-b", "caps": {"generate": {"ok": "no"}}}},
            }))
        if source_case in ("owner-no", "owner-no-mixed-case", "failed-probe-owner-yes", "stale-probe", "current-probe"):
            facts = {}
            if source_case in ("owner-no", "owner-no-mixed-case"):
                facts["overrides"] = {"generate": "no"}
            elif source_case == "failed-probe-owner-yes":
                facts["overrides"] = {"generate": "yes"}
                facts["verified"] = {"rev": "probe-b", "caps": {"generate": {"ok": False, "error": provider_error}}}
            else:
                facts["overrides"] = {"generate": "no"}
                facts["verified"] = {"rev": "probe-b" if source_case == "current-probe" else "old",
                                     "caps": {"generate": {"ok": True}}}
            literal = env.v1 / "llm_connections/b.facts.json"
            physical = "llm_connections/B.facts.json" if source_case == "owner-no-mixed-case" else "llm_connections/b.facts.json"
            write(env.v1, physical, json.dumps({models[1]: facts}))
            if source_case == "owner-no-mixed-case":
                eligible = (True, not literal.is_file())
        if source_case in ("unselected-subscription", "selected-subscription", "credential-overlap"):
            label = "a" if source_case == "selected-subscription" else "unused"
            subscription = [("kind", "claude"), ("name", "Subscription source"), ("rev", "unused-profile")]
            if source_case == "credential-overlap":
                subscription.append(("api_key", canary + "-unused"))
            write(env.v1, f"llm_connections/{label}.md", frontmatter(subscription))
        if source_case == "unselected-large-facts":
            write(env.v1, "llm_connections/unused.facts.json", json.dumps({"ignored": "x" * 300_000}))
        write(env.v1, "sampler_presets/warm.json", json.dumps({"params": {"temperature": value}}))
        released = run_tagged(tagged, env, f"""
import json
from grimoire.llm_sampling import effective
from grimoire.store.inference.resolve import known_lacks, resolve, target_problem
seen = resolve("chat", {CAMPAIGN_ID!r})
good_primary = not target_problem(seen.attempts[0].target) and not known_lacks(seen, "generate")
eligible = [bool(good_primary), bool(good_primary and seen.rides)]
print(json.dumps({{"eligible": eligible, "chosen": [effective(a.target)["effective"].get("temperature")
                                                   for a in seen.attempts]}}))
""")
        expected_tagged = (True, True) if source_case.startswith("malformed-") else eligible
        if source_case not in ("selected-subscription", "credential-overlap"):
            assert tuple(released["eligible"]) == expected_tagged
            assert all(temperature == value for temperature in released["chosen"])
        root = env.store.root

    args = {"archive_id": ARCHIVE, "campaign": CAMPAIGN_ID}
    expected = [value if flag else None for flag in eligible]
    secure(root)
    phone = phone_library(tmp_path / "receiver") if source_case in ("no-fallback-key", "fallback-embeddings", "valid", "no-fallback-url") else None
    if phone:
        pair_devices(root, phone)

    def configured(api):
        saved = api.call("providers.save_models", {"expected": None, "settings": {
            "provider_id": "local", "base_url": endpoint, "model": models[0], "fallbacks": [models[1]], "attempts": 2,
        }})
        revision = saved["etag"]
        for model in models:
            row = api.call("providers.sampler_capability_save", {"model": model, "limits": [0, 2], "expected": revision})
            revision = row["expected"]

    def scene_request(device, transport, *, values, attach_scenario=False):
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        if attach_scenario:
            scenario(device, chat)
        device("post", chat=chat, text="What do you see?")
        prior_sends = len(transport.sends)
        take = device("generate", chat=chat, speakers=[str(MARA)])
        requests = [json.loads(send.body) for send in transport.sends[prior_sends:]]
        assert [request["model"] for request in requests] == list(models)
        assert [request.get("temperature") for request in requests] == values
        return chat, take

    transport = ScriptedTransport([Status(503), say("Mara waits.")], peer_loopback=True)
    with Device(root, runtime=False) as device:
        providers.configure(device.api, tmp_path / "desktop-model.json", environ={}, transport=transport)
        api = AppApi(device.api)
        inventory = api.call("imports.v1_catalog_refresh", {"source": str(env.v1), "archive_id": ARCHIVE})
        binding = {"archive_id": ARCHIVE, "generation": inventory["generation"]}
        transfer = api.call("imports.v1_catalog_preview", {**binding, "selection": {"whole_library": True}})
        api.call("imports.proposal_apply", {"proposal": transfer["proposal"], "digest": transfer["digest"]})
        profiles = api.call("imports.v1_providers_preview", {**binding, "include_keys": False})
        expected_profiles = 1 if source_case.endswith("-url") or source_case == "selected-subscription" else 2
        assert api.call("imports.v1_providers_apply", {"review_id": profiles["review_id"]})["added"] == expected_profiles
        configured(api)
        if source_case in ("selected-subscription", "credential-overlap"):
            with pytest.raises(ApiRefused) as unavailable:
                api.call("providers.sampler_source_preview", args)
            assert unavailable.value.reason == "sampler_source_profile_pending"
            assert canary not in str(unavailable.value) and not transport.connects
            if source_case == "credential-overlap":
                assert all(canary.encode() not in path.read_bytes() for path in root.rglob("*.json"))
            return
        review = api.call("providers.sampler_source_preview", args)
        assert review["approvable"]
        held = "temperature_unverified" if source_case.startswith("malformed-") else "temperature_source_ineligible"
        assert [row["status"] for row in review["attempts"]] == [
            "temperature_verified" if flag else held for flag in eligible]
        if source_case == "valid":
            changed_facts = "llm_connections/b.facts.json"
            write(env.v1, changed_facts, json.dumps({models[1]: {"overrides": {"generate": "no"}}}))
            with pytest.raises(ApiRefused) as changed:
                api.call("providers.sampler_source_apply", {**args, "review": review["review"]})
            assert changed.value.reason == "source_changed" and not transport.connects
            (env.v1 / changed_facts).unlink()
            review = api.call("providers.sampler_source_preview", args)
        api.call("providers.sampler_source_apply", {**args, "review": review["review"]})
        assert not transport.connects
        offline = env.v1.rename(tmp_path / "offline")
        chat, take = scene_request(device, transport, values=expected, attach_scenario=True)
        if phone:
            device("keep", chat=chat, turn=take["state"]["open_turn"], take=1)
            requests = 3 if source_case == "valid" else 1
            calls = ScriptedTransport([Status(503), say("Mara looks again.")] * requests, peer_loopback=True)
            with serving(device) as server, Device(phone, runtime=False, peers={DESKTOP: server.address}) as receiver:
                assert receiver("sync", peer=DESKTOP)["status"] == "synced"
                providers.configure(receiver.api, tmp_path / "phone-model.json", environ={}, transport=calls)
                api = AppApi(receiver.api)
                configured(api)
                saved = api.call("providers.sampler_source_preview", {**args, "saved_source": True})
                assert saved["approvable"]
                if source_case == "no-fallback-url":
                    assert [row["status"] for row in saved["attempts"]] == [
                        "temperature_verified", "temperature_source_ineligible"]
                api.call("providers.sampler_source_apply", {**args, "review": saved["review"]})
                assert not calls.connects
                if source_case == "valid":
                    inference = table(receiver.api)
                    legacy = tuple((digest, {key: value for key, value in evidence.items() if key != "proof"})
                                   for digest, evidence in inference.config.sampling_sources)
                    revision = api.call("providers.models", {})["etag"]
                    inference._save_config(replace(inference.config, sampling_sources=legacy), revision)
                    chat, take = scene_request(receiver, calls, values=[None, None])
                    receiver("keep", chat=chat, turn=take["state"]["open_turn"], take=1)
                    saved = api.call("providers.sampler_source_preview", {**args, "saved_source": True})
                    api.call("providers.sampler_source_apply", {**args, "review": saved["review"]})
                chat, take = scene_request(receiver, calls, values=expected)
                if source_case == "valid":
                    receiver("keep", chat=chat, turn=take["state"]["open_turn"], take=1)
                    offline.rename(env.v1)
                    write(env.v1, "llm_connections/b.facts.json", json.dumps({models[1]: {"overrides": {"generate": "no"}}}))
                    sender = AppApi(device.api)
                    changed = sender.call("providers.sampler_source_preview", args)
                    assert changed["attempts"][1]["status"] == "temperature_source_ineligible"
                    sender.call("providers.sampler_source_apply", {**args, "review": changed["review"]})
                    env.v1.rename(offline)
                    assert receiver("sync", peer=DESKTOP)["status"] == "synced"
                    scene_request(receiver, calls, values=[None, None])
    for path in root.rglob("*.json"):
        raw = path.read_bytes()
        assert canary.encode() not in raw and provider_error.encode() not in raw


def test_source_mapping_guards_only_the_campaign_that_can_use_it(tmp_path, monkeypatch):
    from grimoire.app.inference import SettingsFile
    from grimoire.testing.providers import ScriptedTransport
    from scene_fixtures import MARA, V1_CHAT, say
    from test_app_inference import _premise_chat
    from test_v1_play_state_wire import scenario
    from v1_fixture import frontmatter

    env = Env(tmp_path)
    monkeypatch.setenv("HOME", str(env.home))
    monkeypatch.setenv("USERPROFILE", str(env.home))
    base = "http://127.0.0.1:2360/v1"
    with closing(env.store):
        write(env.v1, "config.md", frontmatter([
            ("inference_format", "2"), ("inference_retired", "1"), ("role_primary_provider", "a"),
            ("role_primary_model", "model-a"), ("preset_scene", "imported"),
        ]))
        campaign = f"{CAMPAIGN}/campaign.md"
        original = (env.v1 / campaign).read_text(encoding="utf-8")
        write(env.v1, campaign, original.replace("---\n", "---\ninference_format: 2\ninference_retired: 1\n", 1))
        write(env.v1, "llm_connections/.migrated", "1")
        write(env.v1, "llm_connections/a.md", frontmatter([
            ("kind", "openai_compatible"), ("name", "Original connection"), ("base_url", base),
        ]))
        write(env.v1, "sampler_presets/imported.json", '{"name":"Imported","params":{"temperature":0.6}}')
        root = env.store.root
    secure(root)
    args = {"archive_id": ARCHIVE, "campaign": CAMPAIGN_ID}

    def configure(device, name, transport):
        providers.configure(device.api, tmp_path / name / "model.json", environ={}, transport=transport)
        api = AppApi(device.api)
        saved = api.call("providers.save_models", {"expected": None, "settings": {
            "provider_id": "local", "base_url": base, "model": "model-a", "director": 1,
        }})
        api.call("providers.sampler_capability_save", {"model": "model-a", "limits": [0, 2], "expected": saved["etag"]})
        return api

    native = ScriptedTransport([say("A bell rings."), say("The lantern is lit.")], peer_loopback=True)
    with Device(root, runtime=False) as desktop:
        api = configure(desktop, "desktop-config", native)
        inventory = api.call("imports.v1_catalog_refresh", {"source": str(env.v1), "archive_id": ARCHIVE})
        binding = {"archive_id": ARCHIVE, "generation": inventory["generation"]}
        proposal = api.call("imports.v1_catalog_preview", {**binding, "selection": {"whole_library": True}})
        api.call("imports.proposal_apply", {"proposal": proposal["proposal"], "digest": proposal["digest"]})
        profiles = api.call("imports.v1_providers_preview", {**binding, "include_keys": False})
        assert api.call("imports.v1_providers_apply", {"review_id": profiles["review_id"]})["added"] == 1
        plan = api.call("providers.sampler_source_preview", args)
        native_connect = native.connect

        def approve_unrelated_mapping(*positional, **named):
            ready = native_connect(*positional, **named)
            assert api.call("providers.sampler_source_apply", {**args, "review": plan["review"]})["mapped"]
            return ready

        chat = _premise_chat(desktop)
        with monkeypatch.context() as patched:
            patched.setattr(native, "connect", approve_unrelated_mapping)
            desktop("generate", chat=chat, speakers=[], director=True)
        assert len(native.sends) == 1
        chat = _premise_chat(desktop)
        with monkeypatch.context() as patched:
            patched.setattr(SettingsFile, "_hold", lambda _: pytest.fail("Unrelated mapping acquired the settings lock."))
            desktop("generate", chat=chat, speakers=[], director=True)
        assert len(native.sends) == 2 and all("temperature" not in json.loads(request.body) for request in native.sends)
    env.v1.rename(tmp_path / "offline")

    portable = ScriptedTransport([say("This prepared request should be withheld."), say("Mara listens.")], peer_loopback=True)
    with Device(root, runtime=False) as receiver:
        api = configure(receiver, "receiver-config", portable)
        plan = api.call("providers.sampler_source_preview", {**args, "saved_source": True})
        assert plan["approvable"]
        chat = str(V1_CHAT)
        receiver("continue", chat=chat)
        scenario(receiver, chat)
        receiver("post", chat=chat, text="Who stands guard?")
        connect = portable.connect

        def approve_while_connecting(*positional, **named):
            ready = connect(*positional, **named)
            assert api.call("providers.sampler_source_apply", {**args, "review": plan["review"]})["mapped"]
            return ready

        with monkeypatch.context() as patched:
            patched.setattr(portable, "connect", approve_while_connecting)
            result = receiver("generate", chat=chat, speakers=[str(MARA)])
        assert "sampler_changed" in json.dumps(result) and not portable.sends
        receiver("generate", chat=chat, speakers=[str(MARA)])
        request, = portable.sends
        assert json.loads(request.body)["temperature"] == 0.6


@pytest.mark.parametrize(("cache_revision", "reasoning", "expected"), [
    ("source-revision", "medium", "temperature_suppressed"),
    ("source-revision", "off", "temperature_verified"),
    ("old-revision", "medium", "temperature_unverified"),
])
def test_source_thinking_and_model_catalog_revision_match_the_tagged_request(tmp_path, tagged,
                                                                            cache_revision, reasoning, expected):  # noqa: F811
    from grimoire.import_v1.scene_sampler_sources import source_attempts, temperature_effect
    from grimoire.import_v1.scene_sampler_view import _selection, route_opinion
    from store_helpers import OWNER
    from v1_fixture import frontmatter

    env = Env(tmp_path)
    model = "claude-3-7-sonnet-20250219"
    with closing(env.store):
        write(env.v1, "config.md", frontmatter([
            ("inference_format", "2"), ("inference_retired", "1"), ("role_primary_provider", "messages"),
            ("role_primary_model", model), ("preset_scene", "considered"),
        ]))
        write(env.v1, "llm_connections/.migrated", "1")
        write(env.v1, "llm_connections/messages.md", frontmatter([
            ("kind", "anthropic"), ("name", "Messages"), ("base_url", "http://127.0.0.1:2360"),
            ("rev", "source-revision"), ("api_key", "synthetic-anthropic-key"),
        ]))
        write(env.v1, "llm_connections/messages.models.json", json.dumps({
            "rev": cache_revision, "models": [{"id": model, "features": {"enabled_thinking": True, "adaptive_thinking": False}}],
        }))
        campaign = f"{CAMPAIGN}/campaign.md"
        header = (env.v1 / campaign).read_text(encoding="utf-8")
        write(env.v1, campaign, header.replace("---\n", "---\ninference_format: 2\ninference_retired: 1\n", 1))
        write(env.v1, "sampler_presets/considered.json", json.dumps({
            "name": "Considered", "params": {"temperature": 0.5, "reasoning_effort": reasoning},
        }))
        tagged_fields = run_tagged(tagged, env, f"""
import json
from grimoire.llm_sampling import effective
from grimoire.store.inference.resolve import resolve, target_problem
source = resolve("chat", {CAMPAIGN_ID!r}).attempts[0].target
assert target_problem(source) is None
print(json.dumps(effective(source)["effective"]))
""")
        if expected == "temperature_suppressed":
            assert tagged_fields["thinking"]["type"] == "enabled" and "temperature" not in tagged_fields
        else:
            assert "thinking" not in tagged_fields and tagged_fields["temperature"] == 0.5
        env.rescan()
        env.plan().apply()
        data, receipt, _ = _selection(env.store, OWNER, ARCHIVE, CAMPAIGN_ID)
        _, _, _, preset = route_opinion(env.store, OWNER, data, receipt)
        st = env.v1.stat()
        (primary, fallback), _ = source_attempts(env.v1, (st.st_dev, st.st_ino), data)
        assert fallback is None and temperature_effect(primary, preset) == expected



@pytest.mark.parametrize("native_preset", (False, True), ids=("defaults", "native-preset"))
def test_configured_sampler_keeps_the_current_director_schedule_guard(tmp_path, tagged, monkeypatch, native_preset):
    from grimoire.app.appapi import AppApi
    from grimoire.testing.providers import ScriptedTransport
    from scene_fixtures import MARA, V1_CHAT, say
    from test_v1_play_state_wire import scenario
    from test_v1_scheduled_events import DIRECTOR, SCENE, _sealed_clock, released_events

    env = Env(tmp_path)
    with closing(env.store):
        oracle = released_events(tagged, env)
        scene = (env.v1 / SCENE).read_text(encoding="utf8")
        write(env.v1, SCENE, scene.replace("---\n", "---\ntime_history: 2041-08-05\n", 1))
        if native_preset:
            write(env.v1, "sampler_presets/empty.json", "{}")
        env.rescan()
        env.plan().apply()
        root = env.store.root
        env.v1.rename(tmp_path / "v1-offline")
    secure(root)
    transport = ScriptedTransport([say("Mara listens."), say("The stale schedule should never be sent.")],
                                  peer_loopback=True)
    with Device(root, runtime=False) as device:
        providers.configure(device.api, tmp_path / "models.json", environ={}, transport=transport)
        app = AppApi(device.api)
        settings = app.call("providers.save_models", {"expected": None, "settings": {
            "provider_id": "local", "base_url": "http://127.0.0.1:2360/v1", "model": "model-a", "director": 1,
        }})
        if native_preset:
            app.call("providers.sampler_capability_save", {"model": "model-a", "limits": [0, 2],
                                                          "expected": settings["etag"]})
            args = {"archive_id": ARCHIVE}
            preset, = app.call("providers.sampler_presets", args)["presets"]
            selected = {**args, "scope": preset["scope"], "preset": preset["id"], "edition": preset["revision"]}
            _apply(app, "providers.sampler_choice_plan", {**selected, "expected": None, "mode": "preset"})
            _apply(app, "providers.sampler_preset_plan",
                   {**selected, "changes": {"temperature": {"mode": "value", "value": 0.42}}})
        _sealed_clock(device)
        # A configured app with a preexisting runtime override accepts the ordinary call signature.
        run_turn = device.api.runner.runtime.run_turn

        def current_signature(meter, briefs, *, controls, director=None, token=None, cancel=None,
                              scene_voices=(), hears=None, modes=None, picture_reader=None,
                              send_guard=None, director_schedule_guard=None):
            return run_turn(meter, briefs, controls=controls, director=director, token=token, cancel=cancel,
                            scene_voices=scene_voices, hears=hears, modes=modes, picture_reader=picture_reader,
                            send_guard=send_guard, director_schedule_guard=director_schedule_guard)

        monkeypatch.setattr(device.api.runner.runtime, "run_turn", current_signature)
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        row = next(row for row in app.call("time.imported_events", DIRECTOR)["rows"] if row["id"] == oracle["future"])
        stale = "The Tide Ceremony"
        edited = {**DIRECTOR, "action": "correct", "event": row["id"], "lifetime": row["lifetime"],
                  "corrections": {"name": "Changed Tide Ceremony"}}
        review = app.call("time.imported_event_plan", edited)["review"]
        device("post", chat=chat, text="What is coming up?")
        connect = transport.connect

        def correct_in_connect(*args):
            connection = connect(*args)
            if len(transport.sends) == 1:
                app.call("time.imported_event_commit", {**edited, "review": review})
            return connection

        monkeypatch.setattr(transport, "connect", correct_in_connect)
        result = device("generate", chat=chat, director=True, speakers=[str(MARA)])
        assert "scheduled_events_changed" in json.dumps(result)
        actor, = transport.sends
        assert stale not in actor.body.decode()
        assert json.loads(actor.body).get("temperature") == (0.42 if native_preset else None)


@pytest.mark.parametrize("verification", ("scoped", "full"))
def test_campaign_only_sampler_verification_keeps_unselected_receipts(tmp_path, tagged, verification):
    from grimoire.import_v1.catalog import Catalog
    from image_fixtures import handle
    from store_helpers import OWNER
    from textapi_fixtures import DESKTOP, Device, pair_devices, phone_library, serving
    from v1_fixture import STAMP, frontmatter

    env = Env(tmp_path)
    other = "lantern-watch"
    chosen = "sampler_presets/watched.json"
    unrelated = "sampler_presets/unrelated.json"
    new = "sampler_presets/new-unrelated.json"
    initial = b'{"name":"First lantern","params":{"temperature":0.3}}'
    replacement = b'{"name":"Later lantern","params":{"temperature":0.7}}'
    revised = b'{"name":"Revised watched","params":{"temperature":0.6}}'
    with closing(env.store):
        path = f"{CAMPAIGN}/campaign.md"
        header = (env.v1 / path).read_text(encoding="utf-8")
        write(env.v1, path, header.replace("---\n", "---\npreset_scene: watched\n", 1))
        write(env.v1, f"campaigns/{other}/campaign.md", frontmatter([
            ("name", "The Lantern Watch"), ("world", "saltmarch"), ("world_copy", "overlay"),
            ("created", STAMP), ("updated", STAMP), ("preset_scene", "unrelated"),
        ]))
        write(env.v1, chosen, '{"name":"First watched","params":{"temperature":0.5}}')
        write(env.v1, unrelated, initial)
        released = run_tagged(tagged, env, """
import json, sys
from grimoire.store import routing, sampler_presets
from grimoire.store.frontmatter import parse_frontmatter
from grimoire.store.inference.cascade import preset_for
from pathlib import Path

route = next(row for row in routing.ROUTES if row.key == 'scene')
root = Path(sys.argv[1])
def choose(campaign):
    meta, _ = parse_frontmatter((root / 'campaigns' / campaign / 'campaign.md').read_text())
    return preset_for(route, None, campaign=meta, glob={}, known=sampler_presets.exists)
print(json.dumps([choose(sys.argv[2]), choose('lantern-watch')]))
""")
        assert released == [["watched", "campaign"], ["unrelated", "campaign"]]
        catalog = Catalog(env.store, home=env.home, environ={})
        source = catalog.refresh(env.v1, ARCHIVE)
        catalog.plan(ARCHIVE, source["generation"], {"whole_library": True}, handle=handle(), owner=OWNER).apply()
        root = env.store.root

    secure(root)
    phone_root = phone_library(tmp_path / "phone")
    pair_devices(root, phone_root)
    args = {"archive_id": ARCHIVE}

    def read_files(app, path):
        return app.call("imports.v1_file_coverage", {**args, "path": path})["rows"]

    def raw(download, path, data, **scope):
        return base64.b64decode(download.call("providers.sampler_preset_original", {
            **args, **scope, "path": path, "sha256": sha256(data).hexdigest(),
        })["data"])

    def preset(app):
        return next(row for row in app.call("providers.sampler_presets", args)["presets"] if row["id"] == "unrelated")

    with Device(root, runtime=False) as desktop, serving(desktop) as sender:
        app = AppApi(desktop.api)
        before, = read_files(app, unrelated)
        assert before["sha256"] == sha256(initial).hexdigest()
        assert {use["operation"]: use["status"] for use in before["uses"]}["read_sampler_original"] == "verified"
        native = preset(app)
        _apply(app, "providers.sampler_preset_plan", {
            **args, "scope": native["scope"], "preset": native["id"], "edition": native["revision"],
            "changes": {"name": "Owner's native lantern"},
        })
        write(env.v1, chosen, revised)
        write(env.v1, unrelated, replacement)
        write(env.v1, new, '{"name":"Unapproved reserve","params":{"temperature":1}}')
        catalog = Catalog(desktop.api.store, home=env.home, environ={})
        source = catalog.refresh(env.v1, ARCHIVE)
        catalog.plan(ARCHIVE, source["generation"], {"campaigns": [CAMPAIGN_ID]}, handle=desktop.api.owner_handle,
                     owner=OWNER, verification=verification).apply()
        offline = env.v1.rename(tmp_path / "offline")
        assert read_files(app, unrelated) == [before]
        assert read_files(app, new) == []
        reviewed, = read_files(app, chosen)
        assert reviewed["sha256"] == sha256(revised).hexdigest()
        assert raw(app, chosen, revised, campaign=CAMPAIGN_ID, scope=f"campaign:{CAMPAIGN_ID}") == revised
        assert raw(app, unrelated, initial) == initial

        with Device(phone_root, peers={DESKTOP: sender.address}, runtime=False) as phone:
            assert phone("sync", peer=DESKTOP)["status"] == "synced"
        with Device(phone_root, runtime=False) as phone:
            cold = AppApi(phone.api)
            assert read_files(cold, unrelated) == [before] and read_files(cold, new) == []
            assert raw(cold, unrelated, initial) == initial
            assert preset(cold)["current"]["name"] == "Owner's native lantern"
            assert not phone.prompts()

        offline.rename(env.v1)
        source = catalog.refresh(env.v1, ARCHIVE)
        catalog.plan(ARCHIVE, source["generation"], {"whole_library": True}, handle=desktop.api.owner_handle,
                     owner=OWNER).apply()
        env.v1.rename(offline)
        advanced, = read_files(app, unrelated)
        assert advanced["sha256"] == sha256(replacement).hexdigest() and read_files(app, new)
        assert preset(app)["current"]["name"] == "Owner's native lantern"
        assert raw(app, unrelated, initial) == initial and raw(app, unrelated, replacement) == replacement
        assert not desktop.prompts()


@pytest.mark.parametrize("kind", ("missing", "malformed"))
def test_full_verification_preserves_selected_sampler_diagnostics(tmp_path, kind):
    from grimoire.import_v1 import read_receipts
    from grimoire.import_v1.catalog import Catalog
    from image_fixtures import handle
    from store_helpers import OWNER

    env = Env(tmp_path)
    path = "sampler_presets/preset.json"
    with closing(env.store):
        campaign = f"{CAMPAIGN}/campaign.md"
        header = (env.v1 / campaign).read_text(encoding="utf-8")
        write(env.v1, campaign, header.replace("---\n", "---\npreset_scene: preset\n", 1))
        if kind == "malformed":
            write(env.v1, path, b"{")
        catalog = Catalog(env.store, home=env.home, environ={})
        source = catalog.refresh(env.v1, ARCHIVE)
        catalog.plan(ARCHIVE, source["generation"], {"campaigns": [CAMPAIGN_ID]}, handle=handle(), owner=OWNER,
                     verification="full").apply()
        env.v1.rename(tmp_path / "offline")
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        rows = app.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": path})["rows"]
        if kind == "missing":
            selection, = read_receipts(device.api.store, ARCHIVE).mapping["scene_sampling"]
            assert selection["scope"] == f"campaign:{CAMPAIGN_ID}"
            assert selection["lookups"]["preset"] == {"status": "absent", "path": path}
            assert rows == []
        else:
            item, = rows
            assert item["sha256"] == sha256(b"{").hexdigest()
            uses = {use["operation"]: use for use in item["uses"]}
            assert uses["read_sampler_original"]["status"] == "verified"
            assert uses["open_sampler_preset"]["status"] == "pending"
            assert uses["open_sampler_preset"]["reason"] == "source_unreadable"
        assert not device.prompts()




@pytest.mark.parametrize("case", (
    "before-request", "at-connect", "library", "selected-at-connect", "missing-kept", "metadata", "metadata-type",
))
def test_sampler_native_choice_reads_only_the_qualified_scope_of_a_paired_manifest(tmp_path, monkeypatch, case):
    from dataclasses import replace

    from grimoire.core.identity import ChatRef
    from grimoire.import_v1.scene_sampler_choices import SOURCE, _identity, view as native_choice
    from grimoire.peersync import transfer
    from grimoire.store.jsonfmt import etag
    from grimoire.store.layout import manifest_parts
    from grimoire.sync.keeps import kept_slots
    from grimoire.sync.turns import open_conflicts
    from grimoire.testing.providers import ScriptedTransport
    from scene_fixtures import V1_CHAT, say
    from test_app_inference import _premise_chat
    from test_v1_play_state_wire import library, scenario
    from textapi_fixtures import DESKTOP, pair_devices, phone_library, serving

    original_path = "sampler_presets/watch.json"
    raw = '{"name":"Watch","params":{}}'
    root = library(tmp_path, **{original_path: raw})
    phone = phone_library(tmp_path / "phone")
    pair_devices(root, phone)
    transport = ScriptedTransport([say("The watch carries on.") for _ in range(7)], peer_loopback=True)
    requested = {"archive_id": ARCHIVE, "campaign": CAMPAIGN_ID}
    report = {"archive_id": ARCHIVE, "path": original_path}

    def configure(device, adapter, configuration):
        providers.configure(device.api, configuration, environ={}, transport=adapter)
        api = AppApi(device.api)
        settings = api.call("providers.save_models", {"expected": None, "settings": {
            "provider_id": "local", "base_url": "http://127.0.0.1:2360/v1", "model": "model-a",
        }})
        api.call("providers.sampler_capability_save", {
            "model": "model-a", "limits": [0, 2], "expected": settings["etag"],
        })
        return api

    with Device(root, runtime=False) as desktop, serving(desktop) as peer:
        sender = configure(desktop, ScriptedTransport([], peer_loopback=True), tmp_path / "sender-model.json")
        sibling_chat = _premise_chat(desktop)
        sibling = ChatRef.parse(sibling_chat).campaign_id
        assert sibling != CAMPAIGN_ID
        impacted_chat = str(V1_CHAT)
        scenario(desktop, impacted_chat)

        preset, = sender.call("providers.sampler_presets", {"archive_id": ARCHIVE})["presets"]
        selection = {"archive_id": ARCHIVE, "scope": preset["scope"], "preset": preset["id"],
                     "edition": preset["revision"]}
        _apply(sender, "providers.sampler_preset_plan", {**selection, "changes": {
            "temperature": {"mode": "value", "value": 0.7},
        }})
        edited, = sender.call("providers.sampler_presets", {"archive_id": ARCHIVE})["presets"]
        chosen = {**selection, "expected": None, "mode": "preset", "edit": edited["edit"]}
        _apply(sender, "providers.sampler_choice_plan", {**chosen, "campaign": CAMPAIGN_ID})
        other_choice = {} if case == "library" else {"campaign": sibling}
        _apply(sender, "providers.sampler_choice_plan", {**chosen, **other_choice})
        if case == "selected-at-connect":
            _apply(sender, "providers.sampler_choice_plan", chosen)

        def change_manifest(**changes):
            store = desktop.api.store
            manifest = store.read_source(SOURCE)
            tx = store.transaction()
            tx.put(replace(manifest.manifest, **changes), manifest.etag)
            tx.commit(desktop.api.owner_handle)

        if case == "metadata-type":
            manifest = desktop.api.store.read_source(SOURCE).manifest
            change_manifest(extra={**manifest.extra, "comparison": {"enabled": True}})

        with Device(phone, runtime=False, peers={DESKTOP: peer.address}) as receiver:
            assert receiver("sync", peer=DESKTOP)["status"] == "synced"
            api = configure(receiver, transport, tmp_path / "receiver-model.json")
            receiver("continue", chat=sibling_chat)
            receiver("continue", chat=impacted_chat)
            receiver("generate", chat=sibling_chat, speakers=[], director=True)
            assert json.loads(transport.sends[-1].body)["temperature"] == 0.7
            receiver("generate", chat=impacted_chat, speakers=[], director=True)
            assert len(transport.sends) == 2 and json.loads(transport.sends[-1].body)["temperature"] == 0.7

            def uses():
                row, = api.call("imports.v1_file_coverage", report)["rows"]
                assert row["sha256"] == sha256(raw.encode()).hexdigest()
                return next(use for use in row["uses"] if use["operation"] == "apply_scene_temperature")

            assert {use["campaign"] for use in uses()["device_models"]} == {CAMPAIGN_ID, sibling}
            before = api.call("providers.sampler_presets", requested)["native_choice"]["revision"]
            store = receiver.api.store
            expected_sibling = native_choice(store, receiver.api.owner, sibling)["revision"]
            _apply(sender, "providers.sampler_choice_plan", {**requested, "expected": before, "mode": "clear"})
            _apply(api, "providers.sampler_choice_plan", {**requested, "expected": before, "mode": "inherit"})
            if case == "selected-at-connect":
                receiver("generate", chat=impacted_chat, speakers=[], director=True)
                assert json.loads(transport.sends[-1].body)["temperature"] == 0.7
                assert {use["campaign"] for use in uses()["device_models"]} == {CAMPAIGN_ID, sibling}
            if case == "metadata":
                change_manifest(title="Changed owner review metadata")
            if case == "metadata-type":
                manifest = desktop.api.store.read_source(SOURCE).manifest
                change_manifest(extra={**manifest.extra, "comparison": {"enabled": 1}})
            sends_before_hold = len(transport.sends)
            path = "/".join(manifest_parts(SOURCE))
            conflict_seen = False

            def hold_choice():
                nonlocal conflict_seen
                sync = transfer(store, receiver.api.authority, DESKTOP, peer.address)
                assert sync.status == "conflicts" and any(item.path == path for item in sync.conflicts)
                kept, complete = open_conflicts(store, path, (path,), require_kept=True)
                assert complete
                competitor, = kept[path]
                live = json.loads(store.read_exact(path))
                incoming = json.loads(competitor)
                disputed = "choice/" + _identity(CAMPAIGN_ID)
                other = "choice/" + _identity(sibling)
                assert live["heads"][disputed] != incoming["heads"][disputed]
                if case == "library":
                    assert other not in live["heads"] and other not in incoming["heads"]
                    assert live["heads"]["choice/library"] == incoming["heads"]["choice/library"]
                else:
                    assert live["heads"][other] == incoming["heads"][other]
                assert (live["title"] != incoming["title"]) == (case == "metadata")
                if case == "metadata-type":
                    assert live["comparison"]["enabled"] is True
                    assert type(incoming["comparison"]["enabled"]) is int
                if case == "missing-kept":
                    found, unreadable = kept_slots(store, path, etag(competitor))
                    slot, = found
                    assert not unreadable
                    phone.joinpath(*slot.split("/")).rename(tmp_path / "offline-sampler-kept-version")
                    _, complete = open_conflicts(store, path, (path,), require_kept=True)
                    assert not complete
                conflict_seen = True

            if case in ("at-connect", "selected-at-connect"):
                connect = transport.connect

                def connect_with_hold(*args, **kwargs):
                    connection = connect(*args, **kwargs)
                    if not conflict_seen:
                        hold_choice()
                    return connection

                chat = impacted_chat if case == "selected-at-connect" else sibling_chat
                with monkeypatch.context() as patch:
                    patch.setattr(transport, "connect", connect_with_hold)
                    result = receiver("generate", chat=chat, speakers=[], director=True)
                if case == "selected-at-connect":
                    assert "sampler_changed" in json.dumps(result) and len(transport.sends) == sends_before_hold
                    call, = receiver.api.runner.read_scene(V1_CHAT).pending.takes[-1].calls
                    attempt = call.attempts[-1]
                    assert attempt.outcome == "not_sent" and attempt.usage.input_tokens == attempt.usage.output_tokens == 0
                    receiver("generate", chat=sibling_chat, speakers=[], director=True)
            else:
                hold_choice()
                receiver("generate", chat=sibling_chat, speakers=[], director=True)

            assert conflict_seen and len(transport.sends) == sends_before_hold + 1
            unaffected = case not in ("missing-kept", "metadata", "metadata-type")
            assert json.loads(transport.sends[-1].body).get("temperature") == (0.7 if unaffected else None)
            current = uses()
            assert {entry["campaign"] for entry in current.get("device_models", ())} == (
                {sibling} if unaffected else set()
            )
            assert current["status"] == ("supported" if unaffected else "pending")
            with pytest.raises(ApiRefused):
                api.call("providers.sampler_choice_plan", {
                    "archive_id": ARCHIVE, "campaign": sibling, "mode": "clear", "expected": expected_sibling,
                })




def test_sampler_v1_source_proof_survives_an_unrelated_native_scope_conflict(tmp_path, tagged, monkeypatch):
    from pathlib import Path

    from grimoire.core.identity import ChatRef
    from grimoire.import_v1.scene_sampler_choices import SOURCE, _source_pin
    from grimoire.import_v1.scene_sampler_sources import selection_digest
    from grimoire.import_v1.scene_sampler_view import _selection
    from grimoire.peersync import transfer
    from grimoire.store.layout import manifest_parts
    from grimoire.sync.turns import open_conflicts
    from grimoire.testing.providers import ScriptedTransport
    from scene_fixtures import MARA, V1_CHAT, say
    from test_app_inference import _premise_chat
    from textapi_fixtures import DESKTOP, pair_devices, phone_library, serving
    from v1_fixture import frontmatter

    env = Env(tmp_path)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: env.home))
    filename = "sampler_presets/watch.json"
    raw = '{"name":"Watch","params":{"temperature":0.7}}'
    base = "http://127.0.0.1:2360/v1"
    with closing(env.store):
        write(env.v1, filename, raw)
        write(env.v1, "config.md", frontmatter([
            ("inference_format", "2"), ("inference_retired", "1"), ("role_primary_provider", "watch"),
            ("role_primary_model", "model-a"), ("preset_scene", "watch"),
        ]))
        campaign = f"{CAMPAIGN}/campaign.md"
        current = (env.v1 / campaign).read_text(encoding="utf-8")
        write(env.v1, campaign, current.replace("---\n", "---\ninference_format: 2\ninference_retired: 1\n", 1))
        write(env.v1, "llm_connections/.migrated", "1")
        write(env.v1, "llm_connections/watch.md", frontmatter([
            ("kind", "openai_compatible"), ("name", "Watch"), ("base_url", base),
        ]))
        said = run_tagged(tagged, env, f"""
import json
from grimoire.llm_sampling import effective
from grimoire.store.inference.resolve import resolve
attempt, = resolve('chat', {CAMPAIGN_ID!r}).attempts
print(json.dumps(effective(attempt.target)['effective']['temperature']))
""")
        assert said == 0.7
        root = env.store.root
    secure(root)
    phone = phone_library(tmp_path / "receiver")
    pair_devices(root, phone)
    sender_transport = ScriptedTransport([], peer_loopback=True)
    receiver_transport = ScriptedTransport([say("The air smells of salt."), say("The watchman waits.")],
                                           peer_loopback=True)
    location = {"archive_id": ARCHIVE, "campaign": CAMPAIGN_ID}

    def configure(api, endpoint):
        stored = api.call("providers.save_models", {"expected": None, "settings": {
            "provider_id": "local", "base_url": endpoint, "model": "model-a",
        }})
        api.call("providers.sampler_capability_save", {"model": "model-a", "limits": [0, 2],
                                                      "expected": stored["etag"]})

    with Device(root, runtime=False) as desktop:
        providers.configure(desktop.api, tmp_path / "sender" / "model.json", environ={}, transport=sender_transport)
        sender = AppApi(desktop.api)
        found = sender.call("imports.v1_catalog_refresh", {"source": str(env.v1), "archive_id": ARCHIVE})
        binding = {"archive_id": ARCHIVE, "generation": found["generation"]}
        pending = sender.call("imports.v1_catalog_preview", {**binding, "selection": {"whole_library": True}})
        sender.call("imports.proposal_apply", {"proposal": pending["proposal"], "digest": pending["digest"]})
        profiles = sender.call("imports.v1_providers_preview", {**binding, "include_keys": False})
        assert sender.call("imports.v1_providers_apply", {"review_id": profiles["review_id"]})["added"] == 1
        configure(sender, base)
        approval = sender.call("providers.sampler_source_preview", location)
        assert approval["approvable"] and approval["attempts"][0]["status"] == "temperature_verified"
        assert sender.call("providers.sampler_source_apply", {**location, "review": approval["review"]})["mapped"]
        assert not sender_transport.connects
        assert env.v1.rename(tmp_path / "offline").is_dir()
        other = ChatRef.parse(_premise_chat(desktop)).campaign_id
        assert other != CAMPAIGN_ID
        other_choice = {"archive_id": ARCHIVE, "campaign": other, "expected": None}

        with serving(desktop) as peer, Device(phone, runtime=False, peers={DESKTOP: peer.address}) as receiver:
            assert receiver("sync", peer=DESKTOP)["status"] == "synced"
            providers.configure(receiver.api, tmp_path / "phone-device" / "model.json", environ={},
                                transport=receiver_transport)
            api = AppApi(receiver.api)
            configure(api, "http://127.0.0.1:2370/v1")
            saved = api.call("providers.sampler_source_preview", {**location, "saved_source": True})
            assert saved["approvable"]
            assert api.call("providers.sampler_source_apply", {**location, "review": saved["review"]})["mapped"]
            assert not receiver_transport.connects
            catalog = api.call("providers.sampler_presets", location)
            assert catalog["native_choice"]["choice"] is None
            row, = catalog["presets"]
            assert row.get("native_temperature") is None

            chat = str(V1_CHAT)
            receiver("continue", chat=chat)
            receiver("post", chat=chat, text='"What do you see through the fog?"')
            generate = {"chat": chat, "speakers": [str(MARA)]}
            receiver("generate", **generate)
            wire, = receiver_transport.sends
            assert json.loads(wire.body)["temperature"] == 0.7

            _apply(sender, "providers.sampler_choice_plan", {**other_choice, "mode": "clear"})
            _apply(api, "providers.sampler_choice_plan", {**other_choice, "mode": "inherit"})
            store = receiver.api.store
            synced = transfer(store, receiver.api.authority, DESKTOP, peer.address)
            path = "/".join(manifest_parts(SOURCE))
            assert synced.status == "conflicts" and any(item.path == path for item in synced.conflicts)
            source, _, _ = _selection(store, receiver.api.owner, ARCHIVE, CAMPAIGN_ID)
            qualified = _source_pin(ARCHIVE, source["scope"], selection_digest(source))
            key = f"{qualified.kind}/{qualified.entity_id}"
            held, complete = open_conflicts(store, path, (path,), require_kept=True)
            assert complete
            competitor, = held[path]
            live = json.loads(store.read_exact(path))
            assert live["heads"][key] == json.loads(competitor)["heads"][key]

            receiver("generate", **generate)
            assert len(receiver_transport.sends) == 2
            assert json.loads(receiver_transport.sends[-1].body).get("temperature") == 0.7
            coverage, = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": filename})["rows"]
            assert coverage["sha256"] == sha256(raw.encode()).hexdigest()
            applied = next(use for use in coverage["uses"] if use["operation"] == "apply_scene_temperature")
            assert applied["status"] == "supported"
            assert {row["campaign"] for row in applied["device_models"]} == {CAMPAIGN_ID}
