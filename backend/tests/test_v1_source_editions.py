"""Whole-library source custody is separate from live V2 adoption."""
import base64
import hashlib
from contextlib import closing
from dataclasses import replace
import json
import re

import pytest

from grimoire.app.appapi import AppApi
from grimoire.import_v1 import ImportRefused, Selection
from grimoire.core.identity import SourceRef
from grimoire.store.layout import address_parts
from import_fixtures import ARCHIVE, CAMPAIGN_ID, Env
from scene_fixtures import secure
from test_v1_catalog_browser import browser, page_at, serve, secured  # noqa: F401
from test_v1_portrayal_release import run_tagged, tagged  # noqa: F401
from test_v1_reference_files import ARGS, READ, review
from textapi_fixtures import DESKTOP, Device, pair_devices, phone_library, serving
from v1_fixture import CAMPAIGN, RED, frontmatter, tree_digest, write

WORLD = "worlds/saltmarch/world.md"
CHAR = "worlds/saltmarch/characters/mara/character.md"
HEADER = CAMPAIGN + "/campaign.md"
APPEAR = CAMPAIGN + "/appearances.json"
PC = "pcs/pilot/pc.md"
REVISION = "pcs/pilot/history/summer/20260406T235959000001Z-1.md"
PORTRAIT = "pcs/pilot/assets/summer/avatar.png"
FOCUS = "pcs/pilot/assets/summer/focus.json"
CLIMATE = "climates/harbor.json"
PRIVATE = "HIDDEN_DEVICE_TEST"
WHOLE = {"whole_library": True, "preserve_sources": True}


def fixture(tmp_path):
    env = Env(tmp_path)
    for path in [WORLD, CHAR, HEADER, CAMPAIGN + "/sync.md", CAMPAIGN + "/pcs/winifred/pc.md"]:
        data = (env.v1 / path).read_text(encoding="utf-8")
        write(env.v1, path, data + "\n\nFurther authored text " + path)
    write(env.v1, PC, frontmatter([("name", "Pilot"), ("default_version", "summer")], "Extra body"))
    write(env.v1, "pcs/pilot/summer.md", "Flying")
    write(env.v1, REVISION, "Earlier flights")
    write(env.v1, PORTRAIT, RED)
    write(env.v1, FOCUS, '{"avatar":42}')
    write(env.v1, CAMPAIGN + "/activity.txt", "1999-12-30T23:00:00Z")
    write(env.v1, CAMPAIGN + "/revision.txt", "opaque-historical-marker")
    write(env.v1, "response_presets/unused.md", "---\nreply_words: 66\n---\n")
    write(env.v1, "sampler_presets/unused.json", '{"name":"Unused","params":{"temperature":0.4}}')
    write(env.v1, "not-a-reader.txt", "opaque file")
    return env


def test_preserved_bytes_on_disconnected_peer(tmp_path, tagged):  # noqa: F811
    env = fixture(tmp_path)
    with closing(env.store):
        assert run_tagged(tagged, env, """
import json, sys
from pathlib import Path
from grimoire.store import climates
row = json.loads((Path(climates.__file__).parent / "presets/boreal.json").read_bytes())
row.update(id="harbor", name="A custom harbor")
path = Path(sys.argv[1]) / "climates/harbor.json"
path.parent.mkdir(exist_ok=True)
path.write_text(json.dumps(row), encoding="utf-8")
print(json.dumps(any(x["id"]=="harbor" and x["custom"] for x in climates.list_climates())))
""")
        paths = {WORLD, HEADER, CHAR, APPEAR, PC, "pcs/pilot/summer.md", REVISION, CLIMATE, FOCUS,
                 CAMPAIGN + "/pcs/winifred/pc.md", CAMPAIGN + "/sync.md",
                 CAMPAIGN + "/activity.txt", CAMPAIGN + "/revision.txt"}
        before = tree_digest(env.v1)
        plan = review(env)
        with pytest.raises(ImportRefused):
            plan(campaigns=[CAMPAIGN_ID], preserve_sources=True)
        full = plan(**WHOLE)
        report = full.review()
        assert report["provider_calls"] == 0 and report["reviewed_scope"]["preserve_sources"]
        entries = {f.relative_to(env.v1).as_posix() for f in env.v1.rglob("*") if f.is_file()}
        assert entries <= report["file_coverage"].keys()
        assert report["file_coverage"]["config.md"]["preservation"] == "excluded"
        assert all(report["file_coverage"][p]["preservation"] == "original" for p in paths)
        assert any(u["status"] == "pending" for u in report["file_coverage"]["not-a-reader.txt"]["uses"])
        for preset in ("sampler_presets/unused.json", "response_presets/unused.md"):
            assert any(u["status"] == "planned" for u in report["file_coverage"][preset]["uses"])
        full.apply()
        assert not plan(**WHOLE).preview()
        assert tree_digest(env.v1) == before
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
        for path in paths:
            item, = api.call(READ, {**ARGS, "query": path})["editions"]
            args = {**ARGS, "edition": item["edition"], "original": True}
            assert base64.b64decode(api.call(READ, args)["original"]) == (tmp_path / "offline" / path).read_bytes()
            uses = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": path})["rows"][0]["uses"]
            assert any(u["operation"] == "read_reference_original" and u["status"] == "verified" for u in uses)
        assert not api.call(READ, {**ARGS, "query": "not-a-reader"})["editions"]
        art, = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": PORTRAIT})["rows"]
        assert art["preservation"] == "original"


def test_credentials_and_local_controls_do_not_get_a_second_route(tmp_path):
    env = fixture(tmp_path)
    with closing(env.store):
        body = (env.v1 / HEADER).read_text(encoding="utf-8")
        write(env.v1, HEADER, body.replace("---\n", "---\nroute_scene: " + PRIVATE +
              "\nuse_scene_provider: " + PRIVATE + "\n", 1))
        data = json.loads((env.v1 / APPEAR).read_bytes())
        data["characters/mara"]["extra"] = {"nested": {"api_key": PRIVATE}, "also": "kept"}
        write(env.v1, APPEAR, json.dumps(data).replace("api_key", "api_\\u006bey"))
        plan = review(env)(**WHOLE)
        assert PRIVATE not in json.dumps(plan.review())
        assert plan.review()["file_coverage"][APPEAR]["preservation"] == "projected"
        plan.apply()
        assert not review(env)(**WHOLE).preview()
        root = env.store.root
    secure(root)
    with Device(root) as device:
        api = AppApi(device.api)
        for path, expected in [(APPEAR, "kept"), (HEADER, "Further authored text")]:
            item, = api.call(READ, {**ARGS, "query": path})["editions"]
            query = {**ARGS, "edition": item["edition"]}
            assert not api.call(READ, query)["has_original"]
            data = base64.b64decode(api.call(READ, {**query, "portable": True})["portable"])
            assert PRIVATE.encode() not in data and expected.encode() in data


def test_source_browser(tmp_path, browser):  # noqa: F811
    v1 = tmp_path / "v1"
    write(v1, PC, frontmatter([("name", "Pilot"), ("default_version", "summer")], "Earlier biography"))
    write(v1, "pcs/pilot/summer.md", "Flying")
    folder = secured(tmp_path / "library")
    with serve(folder) as url:
        page = page_at(browser, url)
        page.get_by_label("Grimoire 0.2.1 library folder", exact=True).fill(str(v1))
        page.get_by_role("button", name="Scan library", exact=True).click()
        page.get_by_role("checkbox", name="Whole library", exact=True).check()
        page.get_by_role("button", name="Preview import").click()
        page.get_by_text("Source preservation", exact=True).first.wait_for()
        page.get_by_role("button", name="Approve and write").click()
        page.get_by_role("dialog").get_by_role("button", name=re.compile("^Write ")).click()
        page.get_by_role("heading", name="Import report: fixture, run 1").wait_for()
        page.get_by_text("Imported library and world files", exact=True).click()
        page.get_by_role("button", name=PC, exact=True).click()
        page.get_by_text("Earlier biography", exact=False).first.wait_for()
        with page.expect_download() as download:
            page.get_by_role("button", name="Download original", exact=True).click()
        assert download.value.path().read_bytes() == (v1 / PC).read_bytes()
        page.close()


def test_prior_skip_blocks_source_descendants(tmp_path):
    env = fixture(tmp_path)
    with closing(env.store):
        legacy = f"v1:{ARCHIVE}:{CHAR}"
        env.plan(replace(Selection.proposed(env.rescan()), skip=frozenset({legacy}))).apply()
        report = review(env)(**WHOLE).review()
        paths = {i["path"] for i in report["mapping"]["instruction_sources"] if i["family"].endswith("_source")}
        assert "worlds/realm/world.md" in paths and PC in paths
        assert not any(p.startswith("worlds/saltmarch/") or p.startswith(CAMPAIGN + "/") for p in paths)
        assert report["file_coverage"][CHAR]["preservation"] == "excluded"
        assert report["file_coverage"][PORTRAIT]["preservation"] == "original"


def test_damage_and_change_cannot_inherit_proof(tmp_path, monkeypatch):
    env = fixture(tmp_path)
    with closing(env.store):
        plan = review(env)
        original = plan()
        assert not any(i["path"] == PC for i in original.review()["mapping"]["instruction_sources"])
        original.apply()
        upgrade = plan(**WHOLE)
        source, = [i for i in upgrade.review()["mapping"]["instruction_sources"] if i["path"] == PC]
        upgrade.apply()
        assert not plan(**WHOLE).preview()
        write(env.v1, PC, "unsafe\napi_key: " + PRIVATE)
        with pytest.raises(ImportRefused):
            plan(**WHOLE)
        updated = review(env)(**WHOLE).review()
        assert updated["file_coverage"][PC]["preservation"] == "unverified"
        root = env.store.root
        damaged = root.joinpath(*address_parts(SourceRef.parse(source["ref"])))
    secure(root)
    with Device(root) as device:
        def status():
            return AppApi(device.api).call("imports.v1_file_coverage", {
                "archive_id": ARCHIVE, "path": PC})["rows"][0]["preservation"]
        assert status() == "original"
        with monkeypatch.context() as m:
            m.setattr("grimoire.import_v1.story_ledgers.held", lambda store, path: True)
            assert status() == "unverified"
        damaged.write_bytes(b"damaged")
        assert status() == "unverified"


def test_public_scene_files_are_bound_to_their_own_identity(tmp_path):
    env = fixture(tmp_path)
    with closing(env.store):
        identity = "0" * 31 + "1"
        folder = f"{CAMPAIGN}/scene-history/{identity}/"
        state = {"actors": [{"ref": "characters:mara", "version_id": "default", "clothing": "Grey"}]}
        token = hashlib.sha256(json.dumps([identity, state], sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        checkpoint = json.dumps({"format": 1, "state": state})
        path = folder + token + ".json"
        write(env.v1, path, checkpoint)
        wrong = folder + "e" * 64 + ".json"
        write(env.v1, wrong, checkpoint)
        manual = folder + "presentation.json"
        write(env.v1, manual, json.dumps({"format": 1, "posts": {}}))
        unknown = manual.replace(identity, "e" * 32)
        write(env.v1, unknown, json.dumps({"format": 1, "posts": {}}))
        write(env.v1, CAMPAIGN + "/membership_review_tokens.json", json.dumps({"token": PRIVATE}))
        coverage = review(env)(**WHOLE).review()["file_coverage"]
        for key in (path, manual):
            assert coverage[key]["preservation"] == "original"
        for key in (wrong, unknown):
            assert coverage[key]["preservation"] == "unverified"
        assert coverage[CAMPAIGN + "/membership_review_tokens.json"]["preservation"] == "excluded"


def test_incomplete_owners_are_not_sources_and_other_art_survives_skips(tmp_path):
    env = fixture(tmp_path)
    with closing(env.store):
        orphans = ("pcs/archive/notes.md", "characters/archive/private.json", "modules/nopack/rules/private.md",
                   "worlds/saltmarch/pcs/spare/private.md", "modules/private folder/rules/secret.md")
        for path in orphans:
            write(env.v1, path, '{"notes":"private"}')
        env.plan(replace(Selection.proposed(env.rescan()), skip=frozenset({f"v1:{ARCHIVE}:{PC}"}))).apply()
        coverage = review(env)(**WHOLE).review()["file_coverage"]
        assert all(coverage[path]["preservation"] == "unverified" for path in orphans)
        assert coverage[PORTRAIT]["preservation"] == "excluded"
        assert coverage["worlds/realm/characters/mara/assets/default/image-refs/avatar.json"]["preservation"] == "original"


def test_skipping_calendar_directory_blocks_descendants(tmp_path):
    env = fixture(tmp_path)
    with closing(env.store):
        path = "calendars/skipped.py"
        write(env.v1, path, "print('do not transfer')")
        env.plan(replace(Selection.proposed(env.rescan()), skip=frozenset({f"v1:{ARCHIVE}:calendars"}))).apply()
        report = review(env)(**WHOLE).review()
        assert report["file_coverage"][path]["preservation"] == "excluded"
        assert all(i["path"] != path for i in report["mapping"]["instruction_sources"])


def test_native_rules_and_characters_do_not_bypass_skips(tmp_path):
    env = fixture(tmp_path)
    with closing(env.store):
        rule = "modules/harbor/rules/readme.md"
        write(env.v1, "modules/harbor/module.md", "---\nname: Harbor\n---\n")
        write(env.v1, rule, PRIVATE + " rule")
        path = "worlds/saltmarch/characters/mara/default.json"
        card = json.loads((env.v1 / path).read_bytes())
        card["data"]["description"] = PRIVATE + " character"
        write(env.v1, path, json.dumps(card))
        env.rescan()
        env.plan(Selection({}, standalone=True,
                           skip=frozenset(f"v1:{ARCHIVE}:{p}" for p in (CHAR, rule)))).apply()
        plan = review(env)(**WHOLE)
        assert not plan.review()["mapping"].get("rules_packs")
        plan.apply()
        for file in env.store.root.rglob("*.json"):
            raw = file.read_bytes()
            assert PRIVATE.encode() not in raw, file
            for chunk in re.findall(rb'"([A-Za-z0-9+/]{20,}={0,2})"', raw):
                if len(chunk) % 4 == 0:
                    assert PRIVATE.encode() not in base64.b64decode(chunk), file


def test_no_unsafe_native_copies_of_projected_sources(tmp_path):
    env = fixture(tmp_path)
    with closing(env.store):
        paths = ["pcs/pilot/summer.md", "worlds/saltmarch/pcs/winifred/default.md",
                 "worlds/saltmarch/lore/the-salt-pact.md", "worlds/saltmarch/characters/mara/tagline.md",
                 "modules/harbor/rules/readme.md"]
        write(env.v1, "modules/harbor/module.md", "---\nname: Harbor\n---\n")
        for path in paths:
            write(env.v1, path, frontmatter([("name", "Sample"), ("api_key", PRIVATE)], "Public text"))
        for path in ["worlds/saltmarch/characters/mara/default.json", CAMPAIGN + "/characters/mara/default.json"]:
            card = json.loads((env.v1 / path).read_bytes())
            card["data"].setdefault("extensions", {})["api_key"] = PRIVATE
            write(env.v1, path, json.dumps(card))
            paths.append(path)
        plan = review(env)(**WHOLE)
        for path in paths:
            assert plan.review()["file_coverage"][path]["preservation"] == "projected"
        plan.apply()
        for file in env.store.root.rglob("*.json"):
            raw = file.read_bytes()
            assert PRIVATE.encode() not in raw, file
            for chunk in re.findall(rb'"([A-Za-z0-9+/]{20,}={0,2})"', raw):
                if len(chunk) % 4 == 0:
                    assert PRIVATE.encode() not in base64.b64decode(chunk), file


def test_projected_instructions_cannot_travel_as_native_originals(tmp_path):
    env = fixture(tmp_path)
    with closing(env.store):
        paths = ["regex.json", "prompt_layout.json", CAMPAIGN + "/regex.json", "worlds/realm/regex.json"]
        for path in paths:
            write(env.v1, path, json.dumps({"api_key": PRIVATE, "extra": "retained"}))
        plan = review(env)(**WHOLE)
        for path in paths:
            row = plan.review()["file_coverage"][path]
            assert row["preservation"] == "projected"
            assert any(u["operation"] == "read_reference_portable" for u in row["uses"])
        plan.apply()
        from grimoire.import_v1 import read_receipts
        from grimoire.scene_material import read_file
        from store_helpers import OWNER
        for item in read_receipts(env.store, ARCHIVE).mapping["instruction_sources"]:
            contents = read_file(env.store, SourceRef.parse(item["ref"]), OWNER)
            assert PRIVATE.encode() not in contents
            if item["path"] in paths:
                assert b"retained" in contents
        assert not review(env)(**WHOLE).preview()
