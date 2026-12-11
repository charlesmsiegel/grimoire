"""Deliberately copying a pack sample creates one native scoped entity and its independent sheet."""
import json
import os
from shutil import copytree
import subprocess
import sys

import pytest

from grimoire.app.appapi import AppApi
from grimoire.core.identity import SourceRef
from grimoire.import_v1.authored_scope import campaign_authored_records
from grimoire.mechanicsstore.v1_pack import open_pack, read_member
from grimoire.migrate_v1 import released_packs
from grimoire.textapi import ApiRefused, TextApi
from import_fixtures import CAMPAIGN_ID, SALTMARCH, Env
from scene_fixtures import Table, secure
from store_helpers import OWNER
from test_v1_catalog_browser import browser, serve  # noqa: F401
from test_v1_mechanics_release import release_sources
from v1_fixture import CAMPAIGN, frontmatter, write


def _sample_library(tmp_path, *, reserve_ids):
    env = Env(tmp_path)
    try:
        world = "worlds/saltmarch/world.md"
        header = (env.v1 / world).read_text(encoding="utf-8")
        write(env.v1, world, header.replace("---\n", "---\nmodule: pool-basic\n", 1))
        for filename in released_packs.filenames("pool-basic"):
            write(env.v1, "modules/pool-basic/" + filename, released_packs.read("release-0.2.1/pool-basic/" + filename))
        write(env.v1, "modules/pool-basic/content/items/trail-marker.md", frontmatter([
            ("name", "Trail marker"), ("keys", "path, light"), ("rarity", "common"), ("color", "amber")], "A beacon."))
        write(env.v1, "modules/pool-basic/content/lore/watch.md", frontmatter([("name", "Watch notes")], "Keep the bell dry."))
        write(env.v1, "modules/pool-basic/content/lore/harbor.md",
              frontmatter([("keys", "Black-Eyed")], "The bronze gull is watching."))
        if reserve_ids:
            write(env.v1, "worlds/saltmarch/items/world-id.md", frontmatter([("name", "World item")]))
            write(env.v1, "worlds/saltmarch/items/Beacon.md", frontmatter([("name", "Beacon")]))
            write(env.v1, "worlds/saltmarch/items/lamp.md/notes.txt", "Asset directory with a file-like name.")
            write(env.v1, f"{CAMPAIGN}/items/local-id.md", frontmatter([("name", "Local item")]))
            write(env.v1, "worlds/saltmarch/lore/sibling.md", frontmatter([("name", "A different family")]))
            for root, item in (("worlds/saltmarch", "world-assets"), (CAMPAIGN, "local-assets")):
                write(env.v1, f"{root}/items/{item}/assets/default/caption.md", "Stored assets")
            ledger = f"{CAMPAIGN}/deleted.json"
            write(env.v1, ledger, json.dumps([*json.loads((env.v1 / ledger).read_bytes()), "items/hidden-id"]))
        env.rescan()
        plan = env.plan()
        pin = plan.review()["mapping"]["rules_packs"][0]["ref"]
        plan.apply()
        env.v1.rename(tmp_path / "unplugged")
        folder = env.store.root
    finally:
        env.store.close()
    secure(folder)
    return folder, pin


@pytest.fixture
def sample_library(tmp_path):
    return _sample_library(tmp_path, reserve_ids=False)


@pytest.fixture
def reserved_library(tmp_path):
    return _sample_library(tmp_path, reserve_ids=True)


@pytest.fixture
def samples(sample_library):
    folder, pin = sample_library
    with Table(folder) as table:
        yield table, AppApi(TextApi(table.store, table.authority, owner=OWNER)), pin


@pytest.mark.parametrize("scope", [SALTMARCH, "campaign:" + CAMPAIGN_ID])
def test_create_scoped_sample_and_companion_in_one_review(samples, scope):
    table, app, pin = samples
    path = "content/items/moonwell-talisman.md"
    args = {"pack": pin, "path": path, "scope": scope, "id": "first-talisman", "audience": "director"}
    old = open_pack(table.store, SourceRef.parse(pin), owner=OWNER)
    original = read_member(table.store, old, path, owner=OWNER)
    preview = app.call("rules.sample_plan", args)
    assert preview["name"] == "Moonwell Talisman" and preview["sheet_type"] == "talisman"
    assert table.store.check_definition(SourceRef.parse(preview["entity"])) in ("missing_entity", "missing_source")
    with pytest.raises(ApiRefused):
        app.call("rules.instantiate", {**args, "id": "replacement", "review": preview["review"]})
    result = app.call("rules.instantiate", {**args, "review": preview["review"]})
    ref = SourceRef.parse(result["entity"])
    assert ref.pinned and ref.kind == "item"
    assert table.store.read(ref).envelope.payload["name"] == preview["name"]
    if scope.startswith("campaign:"):
        rows = campaign_authored_records(table.store, CAMPAIGN_ID)
        assert any(row["ref"] == str(ref) and row["family"] == "items" for row in rows)
    listing = app.call("rules.scope_sheets", {"scope": scope, "audience": "director"})
    assert any(row["ref"] == result["sheet"] and row["holder"] == "first-talisman" for row in listing["sheets"])
    params = {"scope": scope, "audience": "director", "ref": result["sheet"]}
    opened = app.call("rules.open_sheet", params)
    assert opened["sheet"]["sheet_type"] == "talisman"
    app.call("rules.save_sheet", {**params, "type": "talisman", "fields": {"power": 2}})
    assert app.call("rules.instantiate", {**args, "review": preview["review"]})["entity"] == str(ref)
    assert read_member(table.store, old, path, owner=OWNER) == original
    with pytest.raises(ApiRefused):
        app.call("rules.sample_plan", {**args, "audience": "table"})


def test_stale_copy_review_leaves_no_entity_or_companion(samples):
    table, app, pin = samples
    args = {"pack": pin, "path": "content/items/moonwell-talisman.md", "scope": SALTMARCH,
            "id": "first", "audience": "director"}
    first = app.call("rules.sample_plan", args)
    other = {**args, "id": "second"}
    stale = app.call("rules.sample_plan", other)
    app.call("rules.instantiate", {**args, "review": first["review"]})
    with pytest.raises(ApiRefused, match="review"):
        app.call("rules.instantiate", {**other, "review": stale["review"]})
    assert table.store.check_definition(SourceRef.parse(stale["entity"])) == "missing_entity"
    listing = app.call("rules.scope_sheets", {"scope": SALTMARCH, "audience": "director"})
    assert "second" not in [row["holder"] for row in listing["sheets"]]
    with pytest.raises(ApiRefused):
        app.call("rules.sample_plan", {**args, "scope": "world:outside"})


def test_reserve_flat_ids_by_family_in_the_reviewed_destination(reserved_library):
    folder, pin = reserved_library
    campaign = "campaign:" + CAMPAIGN_ID
    args = {"pack": pin, "path": "content/items/moonwell-talisman.md", "audience": "director"}
    admitted = []
    with Table(folder) as table:
        app = AppApi(TextApi(table.store, table.authority, owner=OWNER))
        for scope, holder in ((SALTMARCH, "world-id"), (campaign, "world-id"), (campaign, "local-id"),
                              (campaign, "hidden-id"), (SALTMARCH, "world-assets"), (campaign, "world-assets"),
                              (campaign, "local-assets")):
            try:
                app.call("rules.sample_plan", {**args, "scope": scope, "id": holder})
            except ApiRefused:
                continue
            admitted.append((scope, holder))
        assert app.call("rules.sample_plan", {**args, "scope": campaign, "id": "sibling"})["review"]
        assert app.call("rules.sample_plan", {**args, "scope": SALTMARCH, "id": "local-id"})["review"]
    assert admitted == []


def test_campaign_copy_rechecks_parent_and_replays_its_own_completed_receipt(samples):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    table, campaign_api, pin = samples
    world_api = AppApi(TextApi(table.store, table.authority, owner=OWNER))
    scope = "campaign:" + CAMPAIGN_ID
    args = {"pack": pin, "path": "content/items/moonwell-talisman.md", "scope": scope,
            "audience": "director", "id": "shared"}
    plan = campaign_api.call("rules.sample_plan", args)
    release = Event()
    def publish_after_parent():
        assert release.wait(timeout=30)
        return campaign_api.call("rules.instantiate", {**args, "review": plan["review"]})
    with ThreadPoolExecutor(max_workers=1) as pool:
        waiting = pool.submit(publish_after_parent)
        world = {**args, "scope": SALTMARCH}
        try:
            proposal = world_api.call("rules.sample_plan", world)
            world_api.call("rules.instantiate", {**world, "review": proposal["review"]})
        finally:
            release.set()
        with pytest.raises(ApiRefused):
            waiting.result()
    assert table.store.check_definition(SourceRef.parse(plan["entity"])) in ("missing_source", "missing_entity")
    assert "shared" not in [s["holder"] for s in campaign_api.call("rules.scope_sheets",
                                {"scope": scope, "audience": "director"})["sheets"]]
    first = {**args, "id": "local-first"}
    reviewed = campaign_api.call("rules.sample_plan", first)
    saved = campaign_api.call("rules.instantiate", {**first, "review": reviewed["review"]})
    parent = {**first, "scope": SALTMARCH}
    world_api.call("rules.instantiate", {**parent, "review": world_api.call("rules.sample_plan", parent)["review"]})
    replay = campaign_api.call("rules.instantiate", {**first, "review": reviewed["review"]})
    assert replay["already"] and (replay["entity"], replay["sheet"]) == (saved["entity"], saved["sheet"])


@pytest.mark.parametrize("scope", [SALTMARCH, "campaign:" + CAMPAIGN_ID])
def test_same_slug_in_two_native_families_can_be_copied_and_replayed(samples, scope):
    table, app, pin = samples
    args = {"scope": scope, "pack": pin, "id": "same-slug", "audience": "director"}
    for path in ("content/items/trail-marker.md", "content/lore/watch.md"):
        request = {**args, "path": path}
        reviewed = app.call("rules.sample_plan", request)
        saved = app.call("rules.instantiate", {**request, "review": reviewed["review"]})
        assert app.call("rules.instantiate", {**request, "review": reviewed["review"]})["entity"] == saved["entity"]
        if scope == SALTMARCH:
            with pytest.raises(ApiRefused):
                app.call("rules.sample_plan", {**request, "scope": "campaign:" + CAMPAIGN_ID})
    rows = [r for r in campaign_authored_records(table.store, CAMPAIGN_ID) if r["id"] == "same-slug"]
    assert {r["family"] for r in rows} == {"items", "lore"} and len({r["ref"] for r in rows}) == 2


def test_existing_imported_head_still_reserves_a_slug_after_its_v1_file_is_removed(reserved_library, tmp_path):
    from grimoire.import_v1.catalog import Catalog

    folder, pin = reserved_library
    archive = (tmp_path / "unplugged").rename(tmp_path / "v1")
    (archive / "worlds/saltmarch/items/world-id.md").unlink()
    with Table(folder) as table:
        app = AppApi(TextApi(table.store, table.authority, owner=OWNER))
        catalog = Catalog(table.store, home=tmp_path / "home", environ={})
        generation = catalog.refresh(archive, "fixture")["generation"]
        catalog.plan("fixture", generation, {"worlds": ["saltmarch"]}, handle=app.api.owner_handle, owner=OWNER).apply()
        assert any(row["id"] == "world-id" and row["inherited"]
                   for row in campaign_authored_records(table.store, CAMPAIGN_ID))
        for scope in (SALTMARCH, "campaign:" + CAMPAIGN_ID):
            with pytest.raises(ApiRefused):
                app.call("rules.sample_plan", {"audience": "director", "scope": scope, "pack": pin,
                         "id": "world-id", "path": "content/items/trail-marker.md"})


def test_simultaneous_creations_can_publish_only_one_entity_and_its_matching_sheet(samples):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    table, _, pin = samples
    scope = "campaign:" + CAMPAIGN_ID
    args = {"pack": pin, "scope": scope, "audience": "director", "id": "claimed"}
    paths = ["content/items/moonwell-talisman.md", "content/items/trail-marker.md"]
    gate = Barrier(2, timeout=30)
    def publish(path):
        app = AppApi(TextApi(table.store, table.authority, owner=OWNER))
        proposal = app.call("rules.sample_plan", {**args, "path": path})
        gate.wait()
        try:
            return app.call("rules.instantiate", {**args, "path": path, "review": proposal["review"]})
        except ApiRefused:
            return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(publish, paths))
    [(path, result)] = [(p, r) for p, r in zip(paths, results) if r is not None]
    origin = table.store.read(SourceRef.parse(result["entity"])).envelope.payload["rules_sample"]
    assert origin["path"] == path and origin["sheet"] == result["sheet"]
    app = AppApi(TextApi(table.store, table.authority, owner=OWNER))
    listing = app.call("rules.scope_sheets", {"scope": scope, "audience": "director"})
    claimed = [s["ref"] for s in listing["sheets"] if s["holder"] == "claimed"]
    assert claimed == ([result["sheet"]] if path == paths[0] else [])


def test_release_reserves_the_same_local_parent_deleted_and_directory_ids(reserved_library, release_sources, tmp_path):
    folder, pin = reserved_library
    tagged = copytree(tmp_path / "unplugged", tmp_path / "tagged-namespace")
    account = tmp_path / "tagged-account"
    account.mkdir()
    identifiers = ["local-id", "world-id", "hidden-id", "local-assets", "world-assets", "sibling", "available",
                   "beacon", "lamp"]
    case_sensitive = not (tagged / "worlds/saltmarch/items/beacon.md").exists()
    driver = """
import json, os, sys
from pathlib import Path
from grimoire.store import overlay, proclock
proclock._user_home = lambda: Path(os.environ["HOME"])
print(json.dumps([overlay.create_entity(sys.argv[1], "items", name) for name in json.loads(sys.argv[2])]))
"""
    variables = {**os.environ, "PYTHONPATH": str(release_sources), "GRIMOIRE_HOME": str(tagged),
                 "HOME": str(account), "USERPROFILE": str(account), "LOCALAPPDATA": str(account / "local")}
    released = subprocess.run([os.environ.get("GRIMOIRE_V021_PYTHON") or sys.executable, "-B", "-c", driver,
                               CAMPAIGN.split("/")[-1], json.dumps(identifiers)], cwd=tmp_path, env=variables,
                              text=True, capture_output=True, timeout=60)
    assert released.returncode == 0, released.stderr
    allocated = json.loads(released.stdout)
    assert [actual == wanted for actual, wanted in zip(allocated, identifiers)] == (
        [False] * 5 + [True] * 2 + [case_sensitive, False])
    with Table(folder) as table:
        app = AppApi(TextApi(table.store, table.authority, owner=OWNER))
        args = {"pack": pin, "scope": "campaign:" + CAMPAIGN_ID, "audience": "director",
                "path": "content/items/trail-marker.md"}
        for holder, actual in zip(identifiers, allocated):
            if actual == holder:
                assert app.call("rules.sample_plan", {**args, "id": holder})["review"]
            else:
                with pytest.raises(ApiRefused):
                    app.call("rules.sample_plan", {**args, "id": holder})


def test_partial_parent_names_remain_private_until_world_review(reserved_library, tmp_path):
    from grimoire.import_v1.catalog import Catalog
    from image_fixtures import handle

    _, pin = reserved_library
    second = tmp_path / "second"
    second.mkdir()
    env = Env(second)
    try:
        catalog = Catalog(env.store, home=env.home, environ={})
        source = tmp_path / "unplugged"
        generation = catalog.refresh(source, "fixture")["generation"]
        selected = {"campaigns": [CAMPAIGN_ID], "packs": ["pool-basic"]}
        partial = catalog.plan("fixture", generation, selected, handle=handle(), owner=OWNER)
        assert "items/world-assets" not in json.dumps(partial.review())
        partial.apply()
        from grimoire.mechanicsstore.v1_samples import instantiate_sample
        args = {"owner": OWNER, "pin": SourceRef.parse(pin), "path": "content/items/trail-marker.md",
                "scope": "campaign:" + CAMPAIGN_ID, "holder": "free"}
        with pytest.raises(ValueError, match="review"):
            instantiate_sample(env.store, handle(), **args)
        catalog.plan("fixture", generation, {"worlds": ["saltmarch"]}, handle=handle(), owner=OWNER).apply()
        assert instantiate_sample(env.store, handle(), **args)["review"]
        with pytest.raises(ValueError, match="already"):
            instantiate_sample(env.store, handle(), **{**args, "holder": "world-assets"})
    finally:
        env.store.close()


def test_sheetless_sample_retains_authored_keys_and_declared_item_fields(samples):
    table, app, pin = samples
    args = {"pack": pin, "path": "content/items/trail-marker.md", "scope": SALTMARCH,
            "id": "marker", "audience": "director"}
    plan = app.call("rules.sample_plan", args)
    saved = app.call("rules.instantiate", {**args, "review": plan["review"]})
    assert saved["sheet"] is None
    payload = table.store.read(SourceRef.parse(saved["entity"])).envelope.payload
    assert payload["rules_sample"]["keys"] == "path, light"
    assert payload["rules_sample"]["fields"] == {"rarity": "common"}


def test_sample_field_copy_drops_an_empty_value_and_rejects_an_unusable_reference():
    from grimoire.mechanicsstore.v1_samples import _fields

    assert _fields("items", {"item_type": "", "holder": ""}, {}) == {}
    with pytest.raises(ValueError, match="holder"):
        _fields("items", {"holder": " "}, {})


def test_lore_without_a_trigger_becomes_an_editable_untriggered_lorebook(samples):
    table, app, pin = samples
    args = {"pack": pin, "path": "content/lore/watch.md", "scope": SALTMARCH,
            "id": "watch-notes", "audience": "director"}
    plan = app.call("rules.sample_plan", args)
    saved = app.call("rules.instantiate", {**args, "review": plan["review"]})
    book = table.store.read(SourceRef.parse(saved["entity"])).envelope
    assert book.address.kind == "lorebook" and book.payload["entries"][0]["content"].strip() == "Keep the bell dry."
    assert not book.payload["entries"][0]["keys"]


def test_keyed_lore_copy_reaches_only_its_campaign_and_literal_trigger(sample_library):
    from grimoire.chats import Launch
    from grimoire.core.identity import ScopeRef
    from import_fixtures import WINIFRED_REF
    from scene_fixtures import ANA, say
    from test_quickstart import quick

    folder, pin = sample_library
    with Table(folder, [say("A bell rings.")] * 3) as table:
        api = AppApi(TextApi(table.store, table.authority, owner=OWNER))
        args = {"pack": pin, "path": "content/lore/harbor.md", "scope": "campaign:" + CAMPAIGN_ID,
                "id": "gull", "audience": "director"}
        review = api.call("rules.sample_plan", args)
        assert "literal key" in review["activation_note"]
        result = api.call("rules.instantiate", {**args, "review": review["review"]})
        ref = SourceRef.parse(result["entity"])
        qs = quick(table)
        for scope, words, wanted in ((None, "Black-Eyed", False), (ScopeRef(CAMPAIGN_ID), "black eyed", False),
                                     (ScopeRef(CAMPAIGN_ID), "Black-Eyed", True)):
            chat = qs.chats.start_chat(Launch("premise", premise="At sea."), persona=WINIFRED_REF, scope=scope,
                                       attach=[(ref, "lorebook")]).commit().chat
            table.runner.seat(chat, ANA)
            ana = table.player()
            table.runner.post(chat, ana, f'"See the {words} gull."')
            table.runner.generate(chat, ana, director=True)
            assert ("The bronze gull is watching." in table.harness.prompts()[-1]) == wanted


def test_rules_page_creates_and_opens_the_native_sample(sample_library, browser):
    from playwright.sync_api import expect

    folder, pin = sample_library
    with serve(folder) as address:
        page = browser.new_page()
        page.goto(address)
        page.get_by_role("heading", name="Your characters").wait_for()
        page.evaluate("""pin => {
          location.hash = "#/rules?" + new URLSearchParams({pack: pin, member: "content/items/moonwell-talisman.md"});
        }""", pin)
        page.get_by_label("Destination for this sample").select_option(SALTMARCH)
        page.get_by_label("New entity ID").fill("test-amulet")
        page.get_by_role("button", name="Review copy").click()
        expect(page.get_by_text("world:saltmarch/item/test-amulet@r1", exact=False)).to_be_visible(timeout=30000)
        page.get_by_role("button", name="Create in this scope").click()
        page.get_by_role("link", name="Open Moonwell Talisman").click()
        expect(page.get_by_role("heading", name="Moonwell Talisman", exact=True).first).to_be_visible(timeout=30000)
        page.close()


def test_released_d20_sample_writer_and_native_copy_agree(release_sources, tmp_path):
    env = Env(tmp_path)
    try:
        world = "worlds/saltmarch/world.md"
        text = (env.v1 / world).read_text(encoding="utf-8")
        write(env.v1, world, text.replace("---\n", "---\nmodule: d20-basic\n", 1))
        env.rescan()
        plan = env.plan()
        pin = plan.review()["mapping"]["rules_packs"][0]["ref"]
        plan.apply()
        old = copytree(env.v1, tmp_path / "disposable-tagged-copy")
        folder = env.store.root
    finally:
        env.store.close()
    account = tmp_path / "tagged-account"
    account.mkdir()
    driver = """
import json, os
from pathlib import Path
from grimoire.routes.worlds._mechanics import post_world_instantiate
from grimoire.store import entities, proclock
from grimoire.store.sheets import reader
proclock._user_home = lambda: Path(os.environ["HOME"])
rid = post_world_instantiate("saltmarch", "items", "d20-basic", "lantern-of-winnowing")["id"]
record = entities.read_entity(Path(os.environ["GRIMOIRE_HOME"])/"worlds"/"saltmarch", "items", rid)
sheet = reader.read_world("saltmarch", "d20-basic", "items", rid)
print(json.dumps([record["meta"]["name"], record["body"], sheet["sheet_type"], sheet["fields"]]))
"""
    variables = {**os.environ, "PYTHONPATH": str(release_sources), "GRIMOIRE_HOME": str(old),
                 "HOME": str(account), "USERPROFILE": str(account), "LOCALAPPDATA": str(account / "local")}
    run = subprocess.run([os.environ.get("GRIMOIRE_V021_PYTHON") or sys.executable, "-B", "-c", driver],
                         cwd=tmp_path, env=variables, capture_output=True, encoding="utf-8", timeout=90)
    assert run.returncode == 0, run.stderr
    name, body, sheet_type, fields = json.loads(run.stdout)
    secure(folder)
    with Table(folder) as table:
        api = AppApi(TextApi(table.store, table.authority, owner=OWNER))
        args = {"pack": pin, "path": "content/items/lantern-of-winnowing.md", "scope": SALTMARCH,
                "id": "lamp", "audience": "director"}
        review = api.call("rules.sample_plan", args)
        result = api.call("rules.instantiate", {**args, "review": review["review"]})
        entity = table.store.read(SourceRef.parse(result["entity"])).envelope
        sheet = api.call("rules.open_sheet", {"scope": SALTMARCH, "ref": result["sheet"], "audience": "director"})["sheet"]
        assert (entity.name, entity.payload["description"].strip(), sheet["sheet_type"], sheet["fields"]) == (
            name, body.strip(), sheet_type, fields)


def test_location_copy_uses_only_a_released_validated_custom_climate(release_sources, tmp_path):
    from grimoire.import_v1.catalog import Catalog
    from image_fixtures import handle

    preset = release_sources / "grimoire/store/climates/presets/boreal.json"
    climate = {**json.loads(preset.read_bytes()), "id": "cove", "name": "Cove"}
    original = (json.dumps(climate, indent=2) + "\r\n").encode()
    env = Env(tmp_path)
    try:
        write(env.v1, "climates/cove.json", original)
        write(env.v1, "climates/broken.json", '{"id":"broken","name":"Broken"}')
        write(env.v1, "climates/elsewhere.json", json.dumps({**climate, "id": "elsewhere"}))
        for name in ("cove", "broken"):
            write(env.v1, "modules/coast/content/locations/" + name + ".md",
                  frontmatter([("name", name), ("climate", name)], "A dry shore."))
        write(env.v1, "modules/coast/module.md", frontmatter([("name", "Coast")]))
        write(env.v1, "modules/coast/sheets.json", "{}")
        write(env.v1, "modules/coast/content/lore/watch.md", frontmatter([("keys", "gull, Black-Eyed")], "A bell rings."))
        home = tmp_path / "review-home"
        home.mkdir()
        catalog = Catalog(env.store, home=home, environ={})
        fingerprint = catalog.refresh(env.v1, "fixture")["generation"]
        plan = catalog.plan("fixture", fingerprint, {"worlds": ["saltmarch"], "packs": ["coast"]},
                            handle=handle(), owner=OWNER)
        mapping = plan.review()["mapping"]["rules_packs"][0]
        pin = mapping["ref"]
        assert [entry["path"] for entry in mapping["climates"]] == ["climates/cove.json"]
        old = env.v1.rename(tmp_path / "disconnected")
        plan.apply()
        folder = env.store.root
    finally:
        env.store.close()
    # Independently query the genuine registry on the exact isolated input.
    account = tmp_path / "account"
    account.mkdir()
    tagged = copytree(old, tmp_path / "tagged-copy")
    variables = {**os.environ, "PYTHONPATH": str(release_sources), "GRIMOIRE_HOME": str(tagged), "HOME": str(account),
                 "USERPROFILE": str(account), "LOCALAPPDATA": str(account / "local")}
    driver = """
import json, os
from pathlib import Path
from grimoire.routes.worlds._mechanics import post_world_instantiate
from grimoire.store import climates, entities, proclock
proclock._user_home = lambda: Path(os.environ["HOME"])
rid = post_world_instantiate("saltmarch", "lore", "coast", "watch")["id"]
lore = entities.read_entity(Path(os.environ["GRIMOIRE_HOME"])/"worlds"/"saltmarch", "lore", rid)
print(json.dumps([sorted(c["id"] for c in climates.list_climates() if c["custom"]), lore["meta"]["keys"], lore["body"]]))
"""
    oracle = subprocess.run([os.environ.get("GRIMOIRE_V021_PYTHON") or sys.executable, "-B", "-c", driver],
                            env=variables, cwd=tmp_path, text=True, capture_output=True, timeout=60)
    assert oracle.returncode == 0, oracle.stderr
    names, keys, body = json.loads(oracle.stdout)
    assert names == ["cove", "elsewhere"]
    secure(folder)
    with Table(folder) as table:
        api = AppApi(TextApi(table.store, table.authority, owner=OWNER))
        args = {"pack": pin, "path": "content/locations/cove.md", "scope": SALTMARCH, "id": "bay", "audience": "director"}
        review = api.call("rules.sample_plan", args)
        saved = api.call("rules.instantiate", {**args, "review": review["review"]})
        entity = table.store.read(SourceRef.parse(saved["entity"])).envelope
        assert entity.payload["rules_sample"]["fields"]["climate"] == "cove"
        from grimoire.mechanicsstore.v1_climates import climate_bytes
        pointer = SourceRef.parse(entity.payload["rules_sample"]["climate"])
        assert climate_bytes(table.store, pointer, "cove", OWNER) == original
        with pytest.raises(ApiRefused, match="climate"):
            api.call("rules.sample_plan", {**args, "id": "shoal", "path": "content/locations/broken.md"})
        pack = open_pack(table.store, SourceRef.parse(pin), owner=OWNER)
        assert set(pack.climates) == {"cove"}
        lore = {**args, "id": "watch", "path": "content/lore/watch.md"}
        result = api.call("rules.instantiate", {**lore, "review": api.call("rules.sample_plan", lore)["review"]})
        entry = table.store.read(SourceRef.parse(result["entity"])).envelope.payload["entries"][0]
        assert (list(entry["keys"]), entry["content"].strip()) == ([k.strip() for k in keys.split(",")], body.strip())


def test_copy_reopens_with_its_editable_sheet_after_authenticated_transfer(sample_library, tmp_path):
    from grimoire.peersync import new_pairing_key, pair, transfer
    from grimoire.sync import identify
    from peersync_helpers import DESKTOP, PHONE, Device, serving

    folder, pin = sample_library
    phone = Device(tmp_path, PHONE)
    try:
        with Table(folder) as table:
            identify(table.store, DESKTOP)
            key = new_pairing_key()
            pair(table.store, table.authority, PHONE, key, granted_by=OWNER)
            pair(phone.store, phone.authority, DESKTOP, key, granted_by=OWNER)
            api = AppApi(TextApi(table.store, table.authority, owner=OWNER))
            scope = "campaign:" + CAMPAIGN_ID
            args = {"pack": pin, "path": "content/items/moonwell-talisman.md", "scope": scope,
                    "id": "away", "audience": "director"}
            review = api.call("rules.sample_plan", args)
            result = api.call("rules.instantiate", {**args, "review": review["review"]})
            with serving(phone) as receiver:
                assert transfer(table.store, table.authority, PHONE, receiver.address).status == "synced"
    finally:
        phone.close()
    phone = Device.reopen(tmp_path, PHONE)
    try:
        api = AppApi(TextApi(phone.store, phone.authority, owner=OWNER))
        assert phone.store.read(SourceRef.parse(result["entity"])).envelope.name == review["name"]
        saved = api.call("rules.save_sheet", {"scope": scope, "audience": "director", "ref": result["sheet"],
                                              "type": "talisman", "fields": {"power": 4}})
        assert saved["sheet"]["fields"]["power"] == 4
    finally:
        phone.close()
