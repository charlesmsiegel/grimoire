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
from grimoire.mechanics.v1 import released_packs
from grimoire.textapi import ApiRefused, TextApi
from import_fixtures import CAMPAIGN_ID, SALTMARCH, Env
from scene_fixtures import Table, secure
from store_helpers import OWNER
from test_v1_catalog_browser import browser, serve  # noqa: F401
from test_v1_mechanics_release import release_sources
from v1_fixture import frontmatter, write


@pytest.fixture
def sample_library(tmp_path):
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


def test_lore_without_a_trigger_becomes_an_editable_untriggered_lorebook(samples):
    table, app, pin = samples
    args = {"pack": pin, "path": "content/lore/watch.md", "scope": SALTMARCH,
            "id": "watch-notes", "audience": "director"}
    plan = app.call("rules.sample_plan", args)
    saved = app.call("rules.instantiate", {**args, "review": plan["review"]})
    book = table.store.read(SourceRef.parse(saved["entity"])).envelope
    assert book.address.kind == "lorebook" and book.payload["entries"][0]["content"].strip() == "Keep the bell dry."
    assert not book.payload["entries"][0]["keys"]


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
        expect(page.get_by_text("world:saltmarch/item/test-amulet@r1", exact=False)).to_be_visible()
        page.get_by_role("button", name="Create in this scope").click()
        page.get_by_role("link", name="Open Moonwell Talisman").click()
        expect(page.get_by_role("heading", name="Moonwell Talisman", exact=True).first).to_be_visible()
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
