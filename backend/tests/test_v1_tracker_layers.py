"""Compare the V2 tracker projection to the released V1 field reader."""

import json
from contextlib import closing
from errno import EACCES

import pytest

from import_fixtures import ARCHIVE, CAMPAIGN_ID, Env
from test_v1_catalog_browser import browser, serve  # noqa: F401
from test_v1_portrayal_release import run_tagged, tagged  # noqa: F401
from v1_fixture import CAMPAIGN, SID, tree_digest, write


def field(key, label, kind="text", **props):
    return {"key": key, "label": label, "type": kind, "aware": "self", "hint": "Synthetic guidance.", **props}


def test_tagged_tracker_fields_preserve_order_and_scope_rules(tmp_path, tagged):  # noqa: F811
    from grimoire.import_v1.tracker_fields import builtins, parse_layer, project

    env = Env(tmp_path)
    world = {"fields": [field("badge", "World badge", "enum", options=["Silver", "Gold"])],
             "change": {"clothing": {"label": "Coat", "aware": "self"}}, "off": ["expression-mood"]}
    campaign = {"fields": [field("injury", "Injury", "list")], "change": {"badge": {"type": "text"}}}
    scene = {"fields": [field("token", "Shore token", aware="present")], "off": ["injury", "token"]}
    with closing(env.store):
        written = run_tagged(tagged, env, f"""
import json
from grimoire.store.scenes.identity import scene_identity
from grimoire.store.tracker import fields

cid, sid = {CAMPAIGN_ID!r}, {SID!r}
fields.write_world_layer('saltmarch', {world!r})
fields.write_campaign_layer(cid, {campaign!r})
fields.write_scene_layer(cid, sid, {scene!r})
print(json.dumps([fields.world_fields('saltmarch'), fields.campaign_fields(cid),
                  fields.effective(cid, sid), scene_identity(cid, sid)]))
""")
        paths = ("worlds/saltmarch/tracker.json", f"{CAMPAIGN}/tracker.json",
                 f"{CAMPAIGN}/tracker/{written[3]}/fields.json")
        effective = builtins()
        for index, path in enumerate(paths):
            directives, findings = parse_layer((env.v1 / path).read_bytes(), scene=index == 2)
            assert not findings
            effective, applicability = project(effective, directives)
            assert not applicability and effective == written[index]
        by_key = {row["key"]: row for row in effective}
        assert by_key["injury"]["off"] and by_key["expression-mood"]["off"]
        assert "off" not in by_key["token"] and "options" not in by_key["badge"]


def test_tagged_tracker_reprojects_same_layer_after_world_changes(tmp_path, tagged):  # noqa: F811
    from grimoire.import_v1.tracker_fields import builtins, parse_layer, project

    env = Env(tmp_path)
    campaign = {"fields": [field("badge", "Campaign badge"), field("rations", "Rations")], "off": ["badge"]}
    new_world = {"fields": [field("badge", "World badge", aware="present")]}
    with closing(env.store):
        samples = run_tagged(tagged, env, f"""
import json
from grimoire.store.tracker import fields

cid = {CAMPAIGN_ID!r}
fields.write_world_layer('saltmarch', {{}})
fields.write_campaign_layer(cid, {campaign!r})
first = fields.campaign_fields(cid)
fields.write_world_layer('saltmarch', {new_world!r})
blocked = fields.campaign_fields(cid)
fields.write_world_layer('saltmarch', {{}})
print(json.dumps([first, blocked, fields.campaign_fields(cid)]))
""")
        saved, structural = parse_layer((env.v1 / CAMPAIGN / "tracker.json").read_bytes(), scene=False)
        changed, _ = parse_layer(json.dumps(new_world).encode(), scene=False)
        changed_world, _ = project(builtins(), changed)
        first, first_problems = project(builtins(), saved)
        blocked, blocked_problems = project(changed_world, saved)
        restored, restored_problems = project(builtins(), saved)
        assert [first, blocked, restored] == samples
        assert not structural and not first_problems and not restored_problems
        assert blocked_problems["fields/1"] == "inherited_field_collision"
        assert [row["key"] for row in saved["fields"]] == ["badge", "rations"]


def test_malformed_tracker_layer_and_bad_sibling_have_distinct_outcomes():
    from grimoire.import_v1.tracker_fields import builtins, parse_layer, project, validate_layer

    directives, findings = parse_layer(json.dumps({"fields": [{"key": "bad", "type": "enum"},
                                                              field("good", "Good")]}).encode(), scene=False)
    assert set(findings) == {"fields/1"}
    assert project(builtins(), directives)[0][-1] == field("good", "Good")
    empty, garble = parse_layer(b"{", scene=False)
    assert garble == {"document": "tracker_layer_malformed"}
    assert project(builtins(), empty)[0] == builtins()
    with pytest.raises(ValueError, match="change/expression-mood"):
        validate_layer({"change": {"expression-mood": {"label": "Altered"}}}, builtins(), scene=False)
    with pytest.raises(ValueError, match="change/clothing"):
        validate_layer({"change": {"clothing": {"type": "list"}}}, builtins(), scene=True)


def test_inventory_tracks_portable_tracker_settings_and_lifetime_coordinates(tmp_path, tagged):  # noqa: F811
    env = Env(tmp_path)
    campaign = f"{CAMPAIGN}/campaign.md"
    with closing(env.store):
        write(env.v1, "config.md", "---\ntracker: MALFORMED-PRIVATE-VALUE\nprovider_token: UNRELATED-PRIVATE-VALUE\n---\n")
        content = (env.v1 / campaign).read_text(encoding="utf-8")
        write(env.v1, campaign, content.replace("---\n", "---\ntracker: off\n", 1))
        layer = f"{CAMPAIGN}/tracker/00000000000000000000000000000001/fields.json"
        snapshot = layer.replace("fields.json", "p-00000000000000000000000000000011.json")
        for path in ("worlds/saltmarch/tracker.json", f"{CAMPAIGN}/tracker.json", layer):
            write(env.v1, path, "{}")
        write(env.v1, snapshot, '{"fixture-private-field":"SNAPSHOT-PRIVATE-VALUE"}')
        expected = run_tagged(tagged, env, f"""
import json
from grimoire.store.config import tracker_enabled
from grimoire.store.tracker.settings import enabled
print(json.dumps([tracker_enabled(), enabled({CAMPAIGN_ID!r})]))
""")
        assert expected == [True, False]
        before = tree_digest(env.v1)
        manifest = env.rescan()
        rows = {entry["path"]: entry for entry in manifest["entries"]}
        assert rows[layer]["family"] == "tracker_field_layer"
        assert rows[snapshot]["family"] == "tracker_snapshot" and rows[snapshot]["sha256"]
        assert {rows[p]["family"] for p in ("worlds/saltmarch/tracker.json", f"{CAMPAIGN}/tracker.json")} == {"tracker_field_layer"}
        assert manifest["tracker_settings"] == {
            "library": {"path": "config.md", "status": "invalid", "value": "on"},
            "campaigns": {CAMPAIGN_ID: {"path": campaign, "status": "verified", "value": "off"}},
        }
        assert "PRIVATE-VALUE" not in json.dumps(manifest)
        assert tree_digest(env.v1) == before


def test_unreadable_tracker_default_is_distinct_from_a_proven_missing_config(tmp_path):
    from grimoire.migrate_v1 import Options, scan

    env = Env(tmp_path)
    with closing(env.store):
        config = env.v1 / "config.md"
        config.unlink(missing_ok=True)
        assert env.rescan()["tracker_settings"]["library"] == {"path": "config.md", "status": "absent", "value": "on"}
        write(env.v1, "config.md", "---\ntracker: off\n---\n")
        result = scan(env.v1, archive_id=ARCHIVE, destination=env.store.root, home=env.home, environ={},
                      _options=Options(fail=lambda path, operation: EACCES if path == "config.md" and operation == "stat" else None))
        assert result.manifest["tracker_settings"]["library"] == {"path": "config.md", "status": "unavailable", "value": None}


def test_tracker_layers_have_independent_qualified_originals_after_v1_disconnects(tmp_path):
    from hashlib import sha256

    from grimoire.import_v1 import read_receipts
    from grimoire.scene_material import read_file
    from grimoire.core.identity import SourceRef
    from scene_fixtures import V1_CHAT
    from store_helpers import OWNER

    originals = {
        "worlds/saltmarch/tracker.json": ("world:saltmarch", b'{"off":["clothing"]}\r\n'),
        f"{CAMPAIGN}/tracker.json": (str(V1_CHAT.scope), b'{"off":["position"]}\n'),
        f"{CAMPAIGN}/tracker/00000000000000000000000000000001/fields.json": (str(V1_CHAT.scope), b'{\r\n'),
    }
    env = Env(tmp_path)
    with closing(env.store):
        for path, (_, data) in originals.items():
            write(env.v1, path, data)
        write(env.v1, "config.md", "---\ntracker: off\nold_access: SYNTHETIC-CREDENTIAL\n---\n")
        env.rescan()
        reviewed = env.plan()
        env.v1.rename(tmp_path / "offline")
        reviewed.apply()
        receipt = read_receipts(env.store, ARCHIVE)
        rows = {row["path"]: row for row in receipt.mapping["instruction_sources"] if row["family"] == "tracker_field_layer"}
        assert set(rows) == originals.keys()
        for path, (scope, raw) in originals.items():
            row = rows[path]
            assert row["scope"] == scope and row["sha256"] == sha256(raw).hexdigest()
            assert read_file(env.store, SourceRef.parse(row["ref"]), OWNER) == raw
        layers = {row["path"]: row for row in receipt.mapping["tracker_layers"]}
        assert layers[next(path for path in originals if path.endswith("fields.json"))]["target"] == str(V1_CHAT)
        assert layers[next(path for path in originals if path.endswith("fields.json"))]["status"] == "malformed"
        assert "SYNTHETIC-CREDENTIAL" not in json.dumps(receipt.report)


def test_reviewed_tracker_edit_reprojects_live_world_and_preserves_original(tmp_path):
    import base64
    from hashlib import sha256

    from grimoire.app.appapi import AppApi
    from grimoire.textapi import ApiRefused
    from scene_fixtures import V1_CHAT, secure
    from textapi_fixtures import Device

    env = Env(tmp_path)
    world_file = "worlds/saltmarch/tracker.json"
    campaign_file = f"{CAMPAIGN}/tracker.json"
    campaign_fields = json.dumps({"fields": [field("badge", "Campaign badge")]}).encode()
    with closing(env.store):
        write(env.v1, world_file, b"{}\r\n")
        write(env.v1, campaign_file, campaign_fields)
        write(env.v1, "config.md", "---\ntracker: off\n---\n")
        env.rescan()
        env.plan().apply()
        root = env.store.root
        env.v1.rename(tmp_path / "offline")
    secure(root)

    world = {"archive_id": ARCHIVE, "level": "world", "target": "world:saltmarch"}
    campaign = {"archive_id": ARCHIVE, "level": "campaign", "target": str(V1_CHAT.scope), "audience": "director"}
    library = {"archive_id": ARCHIVE, "level": "library", "target": ARCHIVE}
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)

        def apply(review):
            proposal = review["proposal"]
            api.call("imports.proposal_get", {"proposal": proposal["proposal"]})
            return api.call("imports.proposal_apply", {"proposal": proposal["proposal"], "digest": proposal["digest"]})

        original = api.call("tracker.fields", campaign)
        assert original["effective"][-1]["label"] == "Campaign badge" and original["enabled"] is False
        parent = api.call("tracker.fields", world)
        staged = api.call("tracker.layer_plan", {**campaign, "expected": original["expected"], "layer": {
            "fields": [field("badge", "Campaign badge revised")]}})["proposal"]
        apply(api.call("tracker.layer_plan", {**world, "expected": parent["expected"], "layer": {
            "fields": [field("badge", "World badge")]}}))
        shadowed = api.call("tracker.fields", campaign)
        assert shadowed["effective"][-1]["label"] == "World badge"
        assert shadowed["findings"]["fields/1"] == "inherited_field_collision"
        with pytest.raises(ApiRefused, match="changed"):
            api.call("imports.proposal_apply", {"proposal": staged["proposal"], "digest": staged["digest"]})
        parent = api.call("tracker.fields", world)
        apply(api.call("tracker.layer_plan", {**world, "expected": parent["expected"], "layer": {}}))
        restored = api.call("tracker.fields", campaign)
        assert restored["revision"] == original["revision"] and restored["effective"][-1]["label"] == "Campaign badge"

        setting = api.call("tracker.fields", library)
        apply(api.call("tracker.setting_plan", {**library, "expected": setting["expected"], "setting": "on"}))
        assert api.call("tracker.fields", campaign)["enabled"] is True
        download = api.call("tracker.layer_original", {**campaign, "path": campaign_file,
                            "sha256": sha256(campaign_fields).hexdigest()})
        assert base64.b64decode(download["data"]) == campaign_fields
        with pytest.raises(ApiRefused):
            api.call("tracker.fields", {**campaign, "audience": "table"})
        with pytest.raises(ApiRefused):
            api.call("tracker.layer_original", {**world, "path": campaign_file, "sha256": sha256(campaign_fields).hexdigest()})


def test_tracker_browser_edits_a_cold_peer_and_downloads_exact_authored_fields(tmp_path, browser):  # noqa: F811
    from playwright.sync_api import expect
    from grimoire.app.appapi import AppApi
    from grimoire.import_v1.catalog import Catalog
    from import_fixtures import build_two_npc_library
    from peersync_helpers import DESKTOP, PHONE, Device, paired
    from scene_fixtures import V1_CHAT
    from store_helpers import OWNER
    from test_peersync_v1_authored import exchange
    from textapi_fixtures import Device as AppDevice

    desk, phone, _ = paired(tmp_path)
    raw = json.dumps({"fields": [field("badge", "Campaign badge")]}).encode() + b"\r\n"
    layer = f"{CAMPAIGN}/tracker.json"
    with closing(desk), closing(phone):
        source = build_two_npc_library(tmp_path / "v1")
        write(source, layer, raw)
        write(source, "worlds/saltmarch/tracker.json", json.dumps({"fields": [field("banner", "World banner")]}))
        write(source, f"{CAMPAIGN}/tracker/00000000000000000000000000000001/fields.json",
              json.dumps({"fields": [field("shell", "Scene shell")]}))
        home = tmp_path / "review"
        home.mkdir()
        catalog = Catalog(desk.store, home=home, environ={})
        generation = catalog.refresh(source, ARCHIVE)["generation"]
        plan = catalog.plan(ARCHIVE, generation, {"whole_library": True}, handle=desk.handle, owner=OWNER)
        source.rename(tmp_path / "offline-v1")
        plan.apply()
        assert exchange(desk, phone).status == "synced"

    options = {"viewport": {"width": 430, "height": 760}, "accept_downloads": True}
    with serve(tmp_path / PHONE) as url:
        page = browser.new_page(**options)
        try:
            page.goto(url)
            page.get_by_role("heading", name="Your characters").wait_for()
            page.evaluate("id => location.hash = '#/campaign/' + id", CAMPAIGN_ID)
            page.get_by_role("link", name="Open the chat", exact=True).wait_for()
            expect(page.get_by_text("Campaign tracker settings", exact=True)).to_have_count(0)
            page.evaluate("id => location.hash = '#/campaign/' + id + '?audience=director'", CAMPAIGN_ID)
            page.get_by_text("Scene tracker fields", exact=True).click()
            scene = page.locator("details").filter(has=page.get_by_text("Scene tracker fields", exact=True))
            scene.get_by_label("Tracker field", exact=True).select_option(label="Scene shell")
            expect(scene.get_by_role("textbox", name="Field label")).to_have_value("Scene shell")
            page.evaluate("chat => location.hash = '#/chat/' + encodeURIComponent(chat) + '?history=1'", str(V1_CHAT))
            page.get_by_role("button", name="Open Tracker settings in Director view").wait_for()
            expect(page.get_by_text("Scene shell", exact=True)).to_have_count(0)
            page.get_by_role("button", name="Open Tracker settings in Director view").click()
            page.get_by_label("Tracker field", exact=True).select_option(label="Scene shell")
            page.get_by_role("button", name="Return to Table view").click()
            expect(page.get_by_label("Tracker field", exact=True)).to_have_count(0)
            page.evaluate("id => location.hash = '#/campaign/' + id + '?audience=director'", CAMPAIGN_ID)
            page.get_by_text("Campaign tracker settings", exact=True).click()
            campaign = page.locator("details").filter(has=page.get_by_text("Campaign tracker settings", exact=True))
            campaign.get_by_label("Tracker field", exact=True).select_option(label="Campaign badge")
            campaign.get_by_role("textbox", name="Field label").fill("Paired badge")
            campaign.get_by_role("button", name="Review field change").click()
            with page.expect_response(lambda response: response.url.endswith("/api/imports.proposal_apply")) as approval:
                campaign.get_by_role("button", name="Apply reviewed tracker change").click()
            assert approval.value.ok
            campaign.get_by_label("Tracker field", exact=True).select_option(label="Paired badge")
            with page.expect_download() as download:
                campaign.get_by_role("button", name=f"Download {layer}", exact=True).click()
            assert download.value.path().read_bytes() == raw
            page.evaluate("id => location.hash = '#/world/' + id + '?audience=director'", CAMPAIGN_ID)
            page.get_by_text("World tracker fields", exact=True).click()
            page.get_by_label("Tracker field", exact=True).select_option(label="World banner")
        finally:
            page.close()

    with closing(Device.reopen(tmp_path, DESKTOP)) as desk, closing(Device.reopen(tmp_path, PHONE)) as phone:
        assert exchange(phone, desk).status == "synced"
    with AppDevice(tmp_path / DESKTOP, runtime=False) as desk:
        saved = AppApi(desk.api).call("tracker.fields", {"archive_id": ARCHIVE, "level": "campaign",
                                                         "target": str(V1_CHAT.scope), "audience": "director"})
        assert any(row["label"] == "Paired badge" for row in saved["effective"])


def test_reviewed_tracker_edition_opens_without_its_raw_chunk_or_current_record(tmp_path, browser):  # noqa: F811
    from hashlib import sha256

    from playwright.sync_api import expect
    from grimoire.app.appapi import AppApi
    from grimoire.core.identity import SourceRef
    from grimoire.import_v1 import read_receipts
    from grimoire.import_v1.tracker_layer_records import record_path
    from grimoire.scene_material import file_descriptors
    from grimoire.textapi import ApiRefused
    from scene_fixtures import V1_CHAT, secure
    from textapi_fixtures import Device

    env = Env(tmp_path)
    root = env.store.root
    path = f"{CAMPAIGN}/tracker.json"
    first = json.dumps({"fields": [field("badge", "Earlier badge")]}).encode()
    with closing(env.store):
        write(env.v1, path, first)
        env.rescan()
        env.plan().apply()
        write(env.v1, path, json.dumps({"fields": [field("badge", "Current badge")]}))
        env.rescan()
        env.plan().apply()
        mapping = read_receipts(env.store, ARCHIVE).mapping
        earlier, current = [item for item in mapping["tracker_layers"] if item["path"] == path]
        raw_ref = SourceRef.parse(earlier["original"])
        parts = file_descriptors(raw_ref, env.store.check_definition(raw_ref).envelope)
        (root / record_path(SourceRef.parse(parts[0]["ref"]))).unlink()
        (root / record_path(SourceRef.parse(current["ref"]))).unlink()
        env.v1.rename(tmp_path / "offline")
    secure(root)
    args = {"archive_id": ARCHIVE, "level": "campaign", "target": str(V1_CHAT.scope), "audience": "director"}
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        with pytest.raises(ApiRefused):
            api.call("tracker.fields", args)
        with pytest.raises(ApiRefused):
            api.call("tracker.layer_original", {**args, "path": path, "sha256": sha256(first).hexdigest()})
        earlier_edition = api.call("tracker.edition", {**args, "ref": earlier["ref"]})
        assert earlier_edition["layer"]["fields"][0]["label"] == "Earlier badge"
        with pytest.raises(ApiRefused):
            api.call("tracker.edition", {**args, "ref": current["ref"]})
        with pytest.raises(ApiRefused):
            api.call("tracker.edition", {**args, "ref": earlier["ref"], "audience": "table"})
        with pytest.raises(ApiRefused):
            api.call("tracker.edition", {**args, "ref": earlier["ref"], "level": "world", "target": "world:saltmarch"})
    with serve(root) as url:
        page = browser.new_page()
        try:
            page.goto(url)
            page.get_by_role("heading", name="Your characters").wait_for()
            page.evaluate("id => location.hash = '#/campaign/' + id + '?audience=director'", CAMPAIGN_ID)
            page.get_by_text("Campaign tracker settings", exact=True).click()
            page.get_by_text("Reviewed field editions", exact=True).click()
            page.get_by_role("button", name=f"Read {path} (edition 1)", exact=True).click()
            expect(page.get_by_text('"label": "Earlier badge"', exact=False)).to_be_visible()
        finally:
            page.close()


@pytest.mark.parametrize("which", [
    "changed_world", "new_scene", "new_default", "renamed_scene", "first_scene_identity", "first_scene", "standalone_default",
])
def test_live_tracker_source_change_refuses_normal_import_approval(tmp_path, which):
    from grimoire.reviewapi import ReviewRefused
    from import_fixtures import build_two_npc_library
    from review_fixtures import Desk, secured
    from test_reviewapi import files_of

    source = tmp_path / "v1"
    world_path = "worlds/saltmarch/tracker.json"
    scene_path = f"{CAMPAIGN}/tracker/00000000000000000000000000000001/fields.json"
    scene = f"{CAMPAIGN}/scenes/{SID}.md"
    if which == "standalone_default":
        from v1_fixture import card
        write(source, "characters/synthetic/character.md", "---\nname: Synthetic\ndefault_version: default\n---\n")
        write(source, "characters/synthetic/default.json", card("Synthetic"))
    else:
        build_two_npc_library(source)
        write(source, world_path, json.dumps({"fields": [field("badge", "Reviewed badge")]}))
    if which == "first_scene_identity":
        original = (source / scene).read_text(encoding="utf-8")
        tokenless = original.replace("identity: 00000000000000000000000000000001\n", "")
        assert original != tokenless
        write(source, scene, tokenless)
    elif which == "first_scene":
        original = (source / scene).read_text(encoding="utf-8")
        (source / scene).unlink()
    home = tmp_path / "review"
    home.mkdir()
    with Desk(secured(tmp_path / "library"), home=home) as desk:
        inventory = desk("v1.catalog_refresh", source=str(source), archive_id=ARCHIVE)
        proposal = desk("v1.catalog_preview", archive_id=ARCHIVE, generation=inventory["generation"],
                        selection={"whole_library": True})
        before = files_of(desk.folder)
        diagnostic = {"changed_world": world_path, "new_scene": scene_path, "new_default": "config.md",
                      "renamed_scene": scene, "first_scene_identity": scene, "first_scene": scene,
                      "standalone_default": "config.md"}
        if which == "renamed_scene":
            (source / scene).rename(source / CAMPAIGN / "scenes" / "011--renamed.md")
        elif which in ("first_scene_identity", "first_scene"):
            write(source, scene, original)
            write(source, scene_path, "{}\n")
        else:
            write(source, diagnostic[which], "---\ntracker: off\n---\n" if diagnostic[which] == "config.md" else "{}\n")
        with pytest.raises(ReviewRefused) as caught:
            desk("proposal.apply", proposal=proposal["proposal"], digest=proposal["digest"])
        assert caught.value.reason == "source_changed" and diagnostic[which] in str(caught.value)
        assert files_of(desk.folder) == before


def test_tracker_literal_paths_win_over_distinct_case_siblings(tmp_path, tagged):  # noqa: F811
    from collections import defaultdict

    from grimoire.import_v1.tracker_layer_input import _lookup
    from grimoire.migrate_v1._layout import DIRECTORY, HASHED

    lower = "worlds/saltmarch/tracker.json"
    upper = "worlds/saltmarch/Tracker.json"
    row_file = {"kind": "file", "disposition": HASHED, "sha256": "f" * 64}
    row_dir = {"kind": "dir", "disposition": DIRECTORY, "sha256": None}
    entries = {"worlds": row_dir, "worlds/saltmarch": row_dir,
               lower: {**row_file, "flat_lower_alias": False}, upper: {**row_file, "flat_lower_alias": False}}
    names = defaultdict(list)
    for path in entries:
        names[path.casefold()].append(path)
    assert _lookup(entries, names, lower) == ("present", lower)
    entries[upper]["flat_lower_alias"] = True
    assert _lookup(entries, names, lower) == ("ambiguous", lower)

    env = Env(tmp_path)
    with closing(env.store):
        write(env.v1, lower, json.dumps({"fields": [field("badge", "V1 literal badge")]}))
        write(env.v1, "config.md", "---\ntracker: off\n---\n")
        distinct = not (env.v1 / upper).exists()
        if distinct:
            write(env.v1, upper, json.dumps({"fields": [field("badge", "Inert uppercase badge")]}))
            write(env.v1, "Config.md", "---\ntracker: on\n---\n")
        expected = run_tagged(tagged, env, f"""
import json
from grimoire.store import config
from grimoire.store.tracker import fields
print(json.dumps([config.tracker_enabled(), fields.effective({CAMPAIGN_ID!r}, {SID!r})[-1]["label"]]))
""")
        assert expected == [False, "V1 literal badge"]
        env.rescan()
        if distinct:
            # Root structural case variants are blocked by the general scanner even
            # when Tracker's literal config lookup was unambiguous in V1.
            assert env.manifest["status"] == "blocked"
            assert any(row["code"] == "case_variant_name" and "Config.md" in row["paths"]
                       for row in env.manifest["findings"])
            (env.v1 / "Config.md").unlink()
            env.rescan()
        plan = env.plan()
        if distinct:
            assert plan.review()["file_coverage"][upper]["uses"] == [
                {"operation": "v1_file_lookup", "reason": "filename_not_effective", "status": "excluded"}]
        plan.apply()
        from grimoire.import_v1.tracker_layer_view import view
        from store_helpers import OWNER
        assert [view(env.store, OWNER, ARCHIVE, "library", ARCHIVE)["enabled"],
                view(env.store, OWNER, ARCHIVE, "world", "world:saltmarch")["effective"][-1]["label"]] == expected


def test_tracker_defaults_are_archive_qualified_and_scoped_campaigns_keep_their_pin(tmp_path):
    from shutil import copytree

    from grimoire.app.appapi import AppApi
    from grimoire.import_v1.catalog import Catalog
    from import_fixtures import build_two_npc_library
    from scene_fixtures import secure
    from store_helpers import OWNER
    from textapi_fixtures import Device

    env = Env(tmp_path)
    with closing(env.store):
        write(env.v1, "config.md", "---\ntracker: off\n---\n")
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    copytree(env.v1 / CAMPAIGN, env.v1 / "campaigns/pinned-harbor")
    other = build_two_npc_library(tmp_path / "other-v1")
    (other / "worlds/saltmarch").rename(other / "worlds/second-world")
    (other / CAMPAIGN).rename(other / "campaigns/other-harbor")
    other_meta = other / "campaigns/other-harbor/campaign.md"
    other_meta.write_text(other_meta.read_text(encoding="utf-8").replace("world: saltmarch", "world: second-world"), encoding="utf-8")
    write(other, "config.md", "---\ntracker: on\n---\n")

    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        catalog = Catalog(device.api.store, home=env.home, environ={})
        for archive, source, selection in ((ARCHIVE, env.v1, {"campaigns": ["pinned-harbor"]}),
                                           ("other", other, {"whole_library": True})):
            generation = catalog.refresh(source, archive)["generation"]
            catalog.plan(archive, generation, selection, handle=device.api.owner_handle, owner=OWNER).apply()

        def campaign(archive, target):
            return api.call("tracker.fields", {"archive_id": archive, "level": "campaign",
                                               "target": f"campaign:{target}", "audience": "director"})

        def set_library(setting):
            args = {"archive_id": ARCHIVE, "level": "library", "target": ARCHIVE}
            expected = api.call("tracker.fields", args)["expected"]
            review = api.call("tracker.setting_plan", {**args, "expected": expected, "setting": setting})["proposal"]
            api.call("imports.proposal_apply", {"proposal": review["proposal"], "digest": review["digest"]})

        assert campaign(ARCHIVE, CAMPAIGN_ID)["enabled"] is False
        assert campaign(ARCHIVE, "pinned-harbor")["default_mode"] == "pinned"
        assert campaign("other", "other-harbor")["enabled"] is True
        set_library("on")
        assert campaign(ARCHIVE, CAMPAIGN_ID)["enabled"] is True
        assert campaign(ARCHIVE, "pinned-harbor")["enabled"] is False
        refreshed = catalog.refresh(env.v1, ARCHIVE)["generation"]
        catalog.plan(ARCHIVE, refreshed, {"campaigns": [CAMPAIGN_ID]}, handle=device.api.owner_handle, owner=OWNER).apply()
        assert campaign(ARCHIVE, CAMPAIGN_ID)["default_mode"] == "live"
        assert campaign(ARCHIVE, CAMPAIGN_ID)["enabled"] is True
        catalog.plan(ARCHIVE, refreshed, {"whole_library": True}, handle=device.api.owner_handle, owner=OWNER).apply()
        assert campaign(ARCHIVE, "pinned-harbor")["default_mode"] == "pinned"
        assert campaign(ARCHIVE, "pinned-harbor")["enabled"] is False
        set_library("off")
        assert campaign("other", "other-harbor")["enabled"] is True


def test_optional_tracker_manifest_limit_preserves_reviewed_original_and_scene(tmp_path, monkeypatch, browser):  # noqa: F811
    from grimoire.import_v1 import read_receipts
    from grimoire.import_v1.tracker_layer_records import address
    from scene_fixtures import V1_CHAT, secure

    env = Env(tmp_path)
    relative = f"{CAMPAIGN}/tracker.json"
    raw = b'{"off":["clothing"]}\r\n'
    with closing(env.store):
        write(env.v1, relative, raw)
        env.rescan()
        dest = address(ARCHIVE, "campaign", str(V1_CHAT.scope)).source
        original = env.store.manifest_fits
        monkeypatch.setattr(env.store, "manifest_fits", lambda source: source != dest and original(source))
        plan = env.plan()
        assert any(row["reason"] == "tracker_layer_path_unstorable" for row in plan.review()["unresolved"])
        plan.apply()
        receipt = read_receipts(env.store, ARCHIVE)
        assert any(row["path"] == relative for row in receipt.mapping["tracker_originals"])
        assert all(row["path"] != relative for row in receipt.mapping["tracker_layers"])
        assert env.store.read(V1_CHAT).record.address == V1_CHAT
        root = env.store.root
        env.v1.rename(tmp_path / "unplugged")
    secure(root)
    with serve(root) as url:
        page = browser.new_page(accept_downloads=True)
        try:
            page.goto(url)
            page.get_by_role("heading", name="Your characters").wait_for()
            page.evaluate("id => location.hash = '#/campaign/' + id + '?audience=director'", CAMPAIGN_ID)
            page.get_by_text("Campaign tracker settings", exact=True).click()
            with page.expect_download() as download:
                page.get_by_role("button", name=f"Download {relative}", exact=True).click()
            assert download.value.path().read_bytes() == raw
        finally:
            page.close()


@pytest.mark.parametrize(("blocked_as_link", "campaign_only", "block_typed"), (
    (False, False, False), (True, False, False), (True, True, False), (True, True, True),
))
def test_tracker_original_and_typed_storage_coverage(tmp_path, monkeypatch, blocked_as_link, campaign_only, block_typed):
    from hashlib import sha256

    from grimoire.app.appapi import AppApi
    from grimoire.history_original import OriginalUnavailable
    from grimoire.import_v1.catalog import Catalog
    from grimoire.import_v1.tracker_layer_records import address
    from grimoire.import_v1.tracker_layer_view import original, view
    from image_fixtures import handle
    from import_fixtures import SALTMARCH
    from grimoire.migrate_v1._layout import TRACKER_FIELD_LAYER
    from grimoire.scene_material import SourceFile
    from grimoire.store import LibraryStore, LinkRefused, UnstorableIdentifier
    from grimoire.store.guard import Guard
    from grimoire.store.layout import address_parts, conflict_parts
    from scene_fixtures import V1_CHAT, secure
    from store_helpers import OWNER
    from textapi_fixtures import Device

    env = Env(tmp_path)
    path = "worlds/saltmarch/tracker.json" if campaign_only else f"{CAMPAIGN}/tracker.json"
    raw = json.dumps({"fields": [field("badge", "Typed badge")]}).encode()
    digest = sha256(raw).hexdigest()
    scope = str(V1_CHAT.scope)
    source = SourceFile(ARCHIVE, SALTMARCH if campaign_only else scope, path, TRACKER_FIELD_LAYER, digest, len(raw))
    blocked = conflict_parts(address_parts(source.pin), "0" * 64)
    check = Guard.check_write
    typed_source = address(ARCHIVE, "world-dependency", scope).source
    manifest_fits = LibraryStore.manifest_fits

    def manifest_available(store, source_id):
        return source_id != typed_source and manifest_fits(store, source_id)

    def check_path(guard, parts, *, staging_device):
        if parts == blocked:
            if blocked_as_link:
                raise LinkRefused("Synthetic Tracker original keep-both link")
            raise UnstorableIdentifier("Synthetic Tracker original keep-both limit")
        return check(guard, parts, staging_device=staging_device)

    with closing(env.store):
        write(env.v1, path, raw)
        catalog = Catalog(env.store, home=env.home, environ={})
        shown = catalog.refresh(env.v1, ARCHIVE)
        selection = {"campaigns": [CAMPAIGN_ID]} if campaign_only else {"whole_library": True}
        monkeypatch.setattr(Guard, "check_write", check_path)
        if block_typed:
            monkeypatch.setattr(LibraryStore, "manifest_fits", manifest_available)
        plan = catalog.plan(ARCHIVE, shown["generation"], selection, handle=handle(), owner=OWNER)
        reason = "tracker_original_destination_unavailable" if blocked_as_link else "tracker_original_path_unstorable"
        assert any(row["reason"] == reason for row in plan.review()["unresolved"])
        if block_typed:
            assert any(row["reason"] == "tracker_layer_path_unstorable" for row in plan.review()["unresolved"])
        plan.apply()
        after = view(env.store, OWNER, ARCHIVE, "campaign", scope)
        if block_typed:
            assert not any(field["label"] == "Typed badge" for field in after["effective"] or [])
        else:
            assert after["effective"][-1]["label"] == "Typed badge"
        with pytest.raises(OriginalUnavailable):
            original(env.store, OWNER, ARCHIVE, "campaign", scope, path, digest, 1)
        assert env.store.read(V1_CHAT).record.address == V1_CHAT
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        row, = app.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": path})["rows"]
        operations = {use["operation"]: use for use in row["uses"]}
        for operation in ("read_tracker_directives", "open_tracker_fields"):
            if block_typed:
                assert operations[operation] == {"operation": operation, "status": "pending",
                                                 "reason": "tracker_layer_path_unstorable"}
            else:
                assert operations[operation]["status"] == "verified"
        assert operations["read_tracker_original"] == {"operation": "read_tracker_original", "status": "pending", "reason": reason}


@pytest.mark.parametrize("conflict_level", ["campaign", "world"])
def test_tracker_review_refuses_a_late_pair_hold_with_the_same_local_head(tmp_path, conflict_level):
    from grimoire.app.appapi import AppApi
    from grimoire.import_v1.tracker_layer_records import address, head_path
    from grimoire.textapi import ApiRefused
    from scene_fixtures import V1_CHAT, secure
    from test_mediaapi import Both
    from textapi_fixtures import DESKTOP, Device, pair_devices, phone_library, serving

    env = Env(tmp_path)
    with closing(env.store):
        write(env.v1, "worlds/saltmarch/tracker.json", "{}")
        write(env.v1, f"{CAMPAIGN}/tracker.json", "{}")
        env.rescan()
        env.plan().apply()
        root = env.store.root
        env.v1.rename(tmp_path / "offline")
    secure(root)
    phone = phone_library(tmp_path / "phone")
    pair_devices(root, phone)
    campaign = {"archive_id": ARCHIVE, "level": "campaign", "target": str(V1_CHAT.scope), "audience": "director"}
    world = {"archive_id": ARCHIVE, "level": "world", "target": "world:saltmarch"}
    conflict_args = campaign if conflict_level == "campaign" else world
    path = head_path(address(ARCHIVE, conflict_level, conflict_args["target"], edited=True))

    def preview(api, args, label):
        current = api.call("tracker.fields", args)
        return api.call("tracker.layer_plan", {**args, "expected": current["expected"],
                                              "layer": {"fields": [field("badge", label)]}})["proposal"]

    def apply(api, review):
        return api.call("imports.proposal_apply", {"proposal": review["proposal"], "digest": review["digest"]})

    with Device(root, runtime=False) as first, serving(first) as server:
        with Device(phone, peers={DESKTOP: server.address}, runtime=False) as second:
            desk, receiver = AppApi(first.api), AppApi(second.api)
            sync = Both(second)
            assert sync("sync.run", peer=DESKTOP)["status"] == "synced"
            apply(desk, preview(desk, conflict_args, "Desktop badge"))
            apply(receiver, preview(receiver, conflict_args, "Phone badge"))

            def review_campaign():
                if conflict_level == "campaign":
                    return preview(receiver, campaign, "After sync")
                args = {**campaign, "expected": receiver.call("tracker.fields", campaign)["expected"],
                        "layer": {"change": {"badge": {"label": "After sync"}}}}
                return receiver.call("tracker.layer_plan", args)["proposal"]

            staged = review_campaign()
            before = second.api.store.read_exact(path)
            assert sync("sync.run", peer=DESKTOP)["conflicts"]
            assert second.api.store.read_exact(path) == before
            with pytest.raises(ApiRefused, match="changed"):
                apply(receiver, staged)
            assert second.api.store.read_exact(path) == before
            conflict, = receiver.call("tracker.conflicts", conflict_args)["conflicts"]
            assert conflict["path"] == path and conflict["mine"] and conflict["theirs"][0] != conflict["mine"]
            assert conflict["mine_preview"]["layer"]["fields"][0]["label"] == "Phone badge"
            assert conflict["other_previews"][0]["layer"]["fields"][0]["label"] == "Desktop badge"
            resolved = receiver.call("tracker.resolve", {**conflict_args, **conflict, "keep": "mine"})
            assert resolved["status"] == "resolved"
            apply(receiver, review_campaign())
            assert any(row["label"] == "After sync" for row in receiver.call("tracker.fields", campaign)["effective"])


def test_tagged_scene_rename_preserves_tracker_edits_and_reused_filename_cannot_take_them(tmp_path, tagged):  # noqa: F811
    from grimoire.app.appapi import AppApi
    from grimoire.import_v1 import plan_import
    from scene_fixtures import V1_CHAT, secure
    from store_helpers import OWNER
    from textapi_fixtures import Device
    from v1_fixture import frontmatter

    env = Env(tmp_path)
    first_id = "00000000000000000000000000000001"
    other_id = "00000000000000000000000000000099"
    scene = {"archive_id": ARCHIVE, "level": "scene", "target": str(V1_CHAT), "audience": "director"}
    with closing(env.store):
        write(env.v1, f"{CAMPAIGN}/tracker/{first_id}/fields.json", json.dumps({"fields": [field("badge", "Old badge")]}))
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        first = app.call("tracker.fields", scene)
        proposal = app.call("tracker.layer_plan", {**scene, "expected": first["expected"], "layer": {
            "fields": [field("badge", "Native scene correction")]}})["proposal"]
        app.call("imports.proposal_apply", {"proposal": proposal["proposal"], "digest": proposal["digest"]})
        renamed = run_tagged(tagged, env, f"""
import json
from grimoire.store.scenes.lifecycle import rename_scene
print(json.dumps(rename_scene({CAMPAIGN_ID!r}, {SID!r}, 'Rename with original tracker identity')))
""")
        write(env.v1, f"{CAMPAIGN}/scenes/{SID}.md", frontmatter([("identity", other_id), ("title", "Replacement")], "A new scene.\n"))
        run_tagged(tagged, env, f"""
import json
from grimoire.store.tracker.fields import write_scene_layer
print(json.dumps(write_scene_layer({CAMPAIGN_ID!r}, {SID!r}, {{"fields": [{field('shell', 'Replacement shell')!r}]}})))
""")
        reviewed = env.rescan()
        plan = plan_import(device.api.store, env.v1, reviewed, handle=device.api.owner_handle, owner=OWNER,
                           home=env.home, environ={})
        env.v1.rename(tmp_path / "offline")
        result = plan.apply()
        moved = next(row for row in result.review["mapping"]["scenes"] if row["legacy_id"].endswith(f"/{renamed}.md"))
        restored = app.call("tracker.fields", {**scene, "target": moved["chat"]})
        assert restored["layer_target"] == first["layer_target"]
        assert restored["effective"][-1]["label"] == "Native scene correction"
        campaign = app.call("tracker.fields", {**scene, "level": "campaign", "target": str(V1_CHAT.scope)})
        pending, = campaign["unassigned"]
        assert other_id in pending["path"] and pending["layer"]["fields"][0]["label"] == "Replacement shell"
        assert all(row["key"] != "shell" for row in restored["effective"])


def test_tracker_definitions_stay_out_of_actual_actor_requests_and_actor_review(tmp_path, monkeypatch):
    from grimoire.app.appapi import AppApi
    from grimoire.textapi import ApiRefused
    from scene_fixtures import MARA, V1_CHAT, say
    from test_v1_play_state_wire import library, scenario
    from textapi_fixtures import Device

    archive = {"archive_id": ARCHIVE, "level": "campaign", "target": str(V1_CHAT.scope), "audience": "director"}
    canary = field("thought", "SYNTHETIC-PRIVATE-TRACKER-LABEL", hint="SYNTHETIC-PRIVATE-TRACKER-HINT")
    root = library(tmp_path, **{f"{CAMPAIGN}/tracker.json": json.dumps({"fields": [canary]})})
    with Device(root, [say("Mara listens.")]) as device:
        app = AppApi(device.api)
        state = app.call("tracker.fields", archive)
        staged = app.call("tracker.layer_plan", {**archive, "expected": state["expected"],
                                                 "layer": {"fields": [canary]}})["proposal"]
        with monkeypatch.context() as seat:
            seat.setattr(device.api, "player", "human:synthetic-table-player")
            with pytest.raises(ApiRefused, match="owner"):
                app.call("tracker.fields", archive)
            for op in ("imports.proposal_get", "imports.proposal_apply"):
                with pytest.raises(ApiRefused) as verified:
                    app.call(op, {"proposal": staged["proposal"], "digest": staged["digest"]})
                assert verified.value.reason == "denied"
        assert not device.table.harness.transport.sends
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        device("post", chat=chat, text="What do you see?")
        device("generate", chat=chat, speakers=[str(MARA)])
        wire, = device.table.harness.transport.sends
        assert b"SYNTHETIC-PRIVATE-TRACKER" not in wire.body


def test_tracker_upgrade_uses_a_receipt_from_the_actual_previous_v2_importer(tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path
    from zipfile import ZipFile

    from grimoire.import_v1 import plan_import, read_receipts
    from grimoire.store import LibraryStore
    from image_fixtures import handle
    from import_fixtures import reviewed_manifest
    from scene_fixtures import V1_CHAT
    from store_helpers import OWNER

    prior = "b8c2db88ce5cd8c9a96282a1b38d6c13e572c1d8"
    checkout = Path(__file__).resolve().parents[2]
    if subprocess.run(["git", "cat-file", "-e", f"{prior}^{{commit}}"], cwd=checkout, capture_output=True).returncode:
        pytest.skip("Fetch the exact preceding V2 writer used by the Tracker settings comparison.")
    previous = tmp_path / "previous"
    bundle = tmp_path / "previous.zip"
    state = tmp_path / "state"
    state.mkdir()
    subprocess.run(["git", "archive", "--format=zip", "-o", str(bundle), prior, "backend/src", "backend/tests"],
                   cwd=checkout, check=True)
    with ZipFile(bundle) as archive:
        archive.extractall(previous)
    module_paths = os.pathsep.join(str(previous / "backend" / dirname) for dirname in ("src", "tests"))
    run = subprocess.run([sys.executable, "-B", "-c", f"""
import json, sys
from pathlib import Path
from import_fixtures import Env
from scene_fixtures import V1_CHAT
from v1_fixture import write

env = Env(Path(sys.argv[1]))
try:
    write(env.v1, {f'{CAMPAIGN}/tracker.json'!r}, '{{"off":["clothing"]}}')
    env.rescan()
    env.plan().apply()
    print(json.dumps({{"chat": env.store.read(V1_CHAT).etag}}))
finally:
    env.store.close()
""", str(state)], env={**os.environ, "PYTHONPATH": module_paths}, cwd=previous, capture_output=True,
                         encoding="utf-8", timeout=90)
    assert run.returncode == 0, run.stderr
    old = json.loads(run.stdout)
    with closing(LibraryStore.open(state / "v2")) as store:
        assert not read_receipts(store, ARCHIVE).mapping.get("tracker_layers")
        source, home = state / "v1", state / "home"
        manifest = reviewed_manifest(source, store.root, home)
        plan = plan_import(store, source, manifest, handle=handle(), owner=OWNER, home=home, environ={})
        source.rename(state / "offline")
        plan.apply()
        assert store.read(V1_CHAT).etag == old["chat"]
        saved = read_receipts(store, ARCHIVE)
        assert saved.run == 2 and any(row["level"] == "campaign" for row in saved.mapping["tracker_layers"])


def test_interrupted_tracker_apply_recovers_matching_layer_and_original(tmp_path, monkeypatch):
    from pathlib import Path

    from grimoire.import_v1 import read_receipts
    from grimoire.import_v1.tracker_layer_records import address, head_path
    from grimoire.import_v1.tracker_layer_view import view
    from import_fixtures import build_two_npc_library
    from review_fixtures import Desk, secured
    from scene_fixtures import V1_CHAT
    from store_helpers import OWNER

    source = build_two_npc_library(tmp_path / "v1")
    original = f"{CAMPAIGN}/tracker.json"
    write(source, original, '{"off":["position"]}')
    tree = tree_digest(source)
    root = secured(tmp_path / "v2")
    scope = str(V1_CHAT.scope)
    path = root / head_path(address(ARCHIVE, "campaign", scope))

    class Interrupted(BaseException):
        pass

    with Desk(root, home=tmp_path) as desk:
        inventory = desk("v1.catalog_refresh", archive_id=ARCHIVE, source=str(source))
        preview = desk("v1.catalog_preview", archive_id=ARCHIVE, generation=inventory["generation"], selection={"whole_library": True})
        approval = {"proposal": preview["proposal"], "digest": preview["digest"]}
        ops = desk.store._access.ops
        replace = ops.replace

        def interrupt(before, after):
            replace(before, after)
            if Path(before).name.startswith("rec") and Path(after) == path:
                raise Interrupted

        monkeypatch.setattr(ops, "replace", interrupt)
        with pytest.raises(Interrupted):
            desk("proposal.apply", **approval)
    with Desk(root, home=tmp_path) as desk:
        run = desk("v1.status", operation_id=approval["proposal"])
        assert run["state"] == "applied"
        assert desk("proposal.apply", **approval)["result"]["receipt"] == run["receipt"]
        assert read_receipts(desk.store, ARCHIVE).run == 1
        shown = view(desk.store, OWNER, ARCHIVE, "campaign", scope)
        assert next(item for item in shown["effective"] if item["key"] == "position")["off"]
        assert [row["path"] for row in shown["originals"]] == [original]
    assert tree_digest(source) == tree


def test_first_review_with_no_tracker_files_establishes_editable_builtins(tmp_path):
    from grimoire.app.appapi import AppApi
    from scene_fixtures import V1_CHAT, secure
    from textapi_fixtures import Device

    env = Env(tmp_path)
    with closing(env.store):
        env.plan().apply()
        root = env.store.root
        env.v1.rename(tmp_path / "offline")
    secure(root)
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        args = {"archive_id": ARCHIVE, "level": "scene", "target": str(V1_CHAT), "audience": "director"}
        assert app.call("tracker.scopes", args)["archives"] == [ARCHIVE]
        empty = app.call("tracker.fields", args)
        assert empty["revision"] is None and empty["source"] == "absent" and empty["effective"][0]["key"] == "clothing"
        library = app.call("tracker.fields", {"archive_id": ARCHIVE, "level": "library", "target": ARCHIVE})
        assert library["enabled"] is True
        proposal = app.call("tracker.layer_plan", {**args, "expected": empty["expected"], "layer": {
            "fields": [field("first", "First native field")]}})["proposal"]
        app.call("imports.proposal_apply", {"proposal": proposal["proposal"], "digest": proposal["digest"]})
        assert app.call("tracker.fields", args)["effective"][-1]["label"] == "First native field"


def test_campaign_switch_and_directives_can_be_read_without_live_world_fields(tmp_path):
    from grimoire.app.appapi import AppApi
    from grimoire.import_v1.tracker_layer_records import address, head_path
    from scene_fixtures import V1_CHAT, secure
    from textapi_fixtures import Device

    env = Env(tmp_path)
    with closing(env.store):
        write(env.v1, "config.md", "---\ntracker: SYNTHETIC-CANARY\n---\n")
        write(env.v1, "worlds/saltmarch/tracker.json", "{}")
        path = f"{CAMPAIGN}/tracker.json"
        write(env.v1, path, '{"off":["position"]}')
        campaign = f"{CAMPAIGN}/campaign.md"
        content = (env.v1 / campaign).read_text(encoding="utf-8")
        write(env.v1, campaign, content.replace("---\n", "---\ntracker: off\n", 1))
        env.rescan()
        plan = env.plan()
        assert any(row["reason"] == "tracker_setting_invalid" for row in plan.review()["unresolved"])
        assert "SYNTHETIC-CANARY" not in json.dumps(plan.review())
        plan.apply()
        root = env.store.root
        (root / head_path(address(ARCHIVE, "world", "world:saltmarch"))).rename(tmp_path / "missing-world.json")
    secure(root)
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        args = {"archive_id": ARCHIVE, "level": "campaign", "target": str(V1_CHAT.scope), "audience": "director"}
        shown = app.call("tracker.fields", args)
        assert shown["enabled"] is False and shown["layer"]["off"] == ["position"] and shown["effective"] is None
        coverage, = app.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": path})["rows"]
        uses = {row["operation"]: row["status"] for row in coverage["uses"]}
        assert uses["read_tracker_directives"] == uses["read_tracker_original"] == "verified"
        assert uses["open_tracker_fields"] == uses["edit_tracker_fields"] == "unavailable"


def test_a_replaced_world_cannot_read_or_apply_reviews_from_its_prior_archive(tmp_path):
    from dataclasses import replace
    from hashlib import sha256

    from grimoire.app.appapi import AppApi
    from grimoire.textapi import ApiRefused
    from scene_fixtures import secure
    from textapi_fixtures import Device

    env = Env(tmp_path)
    path = "worlds/saltmarch/tracker.json"
    raw = b'{"off":["clothing"]}'
    with closing(env.store):
        write(env.v1, path, raw)
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        args = {"archive_id": ARCHIVE, "level": "world", "target": "world:saltmarch"}
        state = app.call("tracker.fields", args)
        review = app.call("tracker.layer_plan", {**args, "expected": state["expected"], "layer": {"off": ["pose"]}})["proposal"]
        opened = device.api.store.read_source(args["target"])
        foreign = {"archive_id": "unrelated", "legacy_id": "v1:unrelated:worlds/other/world.md"}
        changed = replace(opened.manifest, extra={**opened.manifest.extra, "v1_import": foreign})
        write_world = device.api.store.transaction()
        write_world.put(changed, opened.etag)
        write_world.commit(device.api.owner_handle)
        for op, values in (("tracker.fields", args), ("tracker.layer_original", {**args, "path": path, "sha256": sha256(raw).hexdigest()}),
                           ("imports.proposal_get", {"proposal": review["proposal"]}),
                           ("imports.proposal_apply", {"proposal": review["proposal"], "digest": review["digest"]})):
            with pytest.raises(ApiRefused):
                app.call(op, values)
