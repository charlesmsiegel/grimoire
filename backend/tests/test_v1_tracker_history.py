"""Compare owned Tracker history to the released V1 readers on synthetic scenes."""

import json
import re
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from import_fixtures import Env
from test_v1_catalog_browser import browser, page_at, serve  # noqa: F401
from test_v1_portrayal_release import run_tagged, tagged  # noqa: F401
from v1_fixture import SID


def test_tagged_snapshot_and_recorded_status_have_separate_native_evidence(tmp_path, tagged):  # noqa: F811
    from grimoire.import_v1.tracker_history_projection import read_index, read_snapshot

    env = Env(tmp_path)
    with closing(env.store):
        expected = run_tagged(tagged, env, f"""
import json, sys
from grimoire.store import scenes
from grimoire.store.tracker import fields, paths, records
campaign = sys.argv[2]
lifetime = scenes.scene_identity(campaign, {SID!r})
first = paths.post_key("1" * 32)
second = paths.post_key("2" * 32)
snapshot = {{
    "characters:mara": {{"present": True, "fields": {{
        "gear": {{"value": ["Lantern", "Map"], "aware": "present"}},
        "motive": {{"value": "Private fictional motive", "aware": ["characters:seraphine"], "set_by": "user"}},
    }}}},
    "characters:seraphine": {{"present": False, "fields": {{
        "motive": {{"value": "An own-only value", "aware": []}},
    }}}},
}}
changed = [["characters:mara", "gear", ["Lantern", "Map"]]]
touched = [["characters:mara", "motive"]]
definition = fields.digest(fields.effective(campaign, {SID!r}))
for key in (first, second):
    records.save(campaign, lifetime, key, snapshot, changed=changed, fields_digest=definition,
                 model="user", touched=touched)
records.set_flags(campaign, lifetime, [first], "text_changed")
records.mark_pending(campaign, lifetime, first)
records.mark_failed(campaign, lifetime, second, "the scene was replaced before the update started")
print(json.dumps({{"directory": str(paths.scene_dir(campaign, lifetime)), "lifetime": lifetime,
                  "records": records.read_index(campaign, lifetime),
                  "snapshots": {{key: records.read_snapshot(campaign, lifetime, key) for key in (first, second)}}}}))
""")
        directory = Path(expected["directory"])
        keys = set(expected["records"])
        index = read_index((directory / "index.json").read_bytes(), keys)
        assert index.state == "recorded" and index.original_allowed
        for key, record in expected["records"].items():
            row = index.entries[key]
            assert row["recorded_status"] == record["status"]
            assert row["display_status"] == "failed"
            assert row["reason"] == ("interrupted" if record["status"] == "pending" else "scene_replaced")
            assert row["flags"] == record["flags"] and row["changed"] == record["changed"]
            assert row["touched"] == record["touched"]
            item = read_snapshot((directory / f"{key}.json").read_bytes(), key, expected["lifetime"])
            assert item.original_allowed and item.body == expected["snapshots"][key]


def test_rebuilt_index_status_never_proves_a_stored_result():
    from grimoire.import_v1.tracker_history_projection import read_index, read_snapshot

    key, lifetime = "p-" + "0" * 32, "9" * 32
    unrelated = "r-" + "1" * 32 + "-" + "2" * 32
    for raw in (None, b"{"):
        recovered = read_index(raw, {key})
        assert recovered.entries[key]["recorded_status"] is None
        assert recovered.entries[key]["display_status"] == "ok"
        assert recovered.entries[key]["evidence"] == "reconstructed"
        assert not recovered.original_allowed
        unreadable = read_snapshot(b"{", key, lifetime)
        assert unreadable.body is None and not unreadable.original_allowed
    malformed_row = json.dumps({"version": 1, "entries": {key: {"status": "wrong"}}}).encode()
    recovered = read_index(malformed_row, {key, unrelated})
    assert set(recovered.entries) == {key}
    assert recovered.entries[key]["evidence"] == "reconstructed"
    assert not read_index(None, {key}, state="held").entries


def test_diagnostic_metadata_cannot_enter_raw_custody_or_typed_view():
    from grimoire.import_v1.tracker_history_projection import read_index, read_snapshot

    key, lifetime = "p-" + "0" * 32, "9" * 32
    actor = "characters:mara"
    value = "Story diagnostics belong to the character's authored prose"
    original = {"version": 1, "snapshot": {actor: {"present": True, "fields": {
        "story": {"value": value, "aware": [], "set_by": "user"},
    }}}, "fields_digest": "a" * 16, "model": "user", "at": "2026-12-12T12:00:00Z"}
    bad_index = {"version": 1, "entries": {key: {"status": "failed", "error": "SYNTHETIC_DIAGNOSTIC",
        "changed": [[actor, "story", value], [actor, "story", {"message": "SYNTHETIC_DIAGNOSTIC"}]]}}}
    index = read_index(json.dumps(bad_index).encode(), {key})
    assert not index.original_allowed and value in json.dumps(index.entries)
    assert "SYNTHETIC_DIAGNOSTIC" not in json.dumps(index.entries)
    assert index.omissions == ("index_changes", "index_diagnostic")
    for extra, omission in (
        ({"unclassified": "SYNTHETIC_DIAGNOSTIC"}, "snapshot_envelope"),
        ({"provenance": {"key": key, "debug": "SYNTHETIC_DIAGNOSTIC"}}, "snapshot_provenance"),
        ({"expressions": {"key": key, "errors": {actor: "SYNTHETIC_DIAGNOSTIC"}}}, "snapshot_expressions"),
    ):
        snapshot = read_snapshot(json.dumps({**original, **extra}).encode(), key, lifetime)
        assert not snapshot.original_allowed
        assert snapshot.omissions == (omission,)
        assert snapshot.body["snapshot"][actor]["fields"]["story"]["value"] == value
        assert "SYNTHETIC_DIAGNOSTIC" not in json.dumps(snapshot.body)
    assert read_snapshot(json.dumps(original).encode(), key, lifetime).original_allowed


def test_tracker_expression_evidence_accepts_custom_slugs_and_omits_malformed_slots():
    from grimoire.import_v1.tracker_history_projection import read_snapshot

    key, lifetime = "p-" + "0" * 32, "9" * 32
    actor = "characters:mara"
    fields = {"expression-outfit": {"value": "rain-coat", "aware": "present"},
              "expression-mood": {"value": "a-custom-expression", "aware": "present"}}
    expressions = {"scene_identity": lifetime, "key": key, "post_id": key[2:],
                   "versions": {actor: "revised_portrait"}, "collections": {actor: "a" * 64}, "errors": {}}
    doc = {"version": 1, "snapshot": {actor: {"present": True, "fields": fields}}, "expressions": expressions}
    assert read_snapshot(json.dumps(doc).encode(), key, lifetime).original_allowed
    canary = "C:/Private/synthetic-expression-debug"
    fields["expression-mood"]["value"] = [canary]
    expressions["versions"][actor] = canary
    read = read_snapshot(json.dumps(doc).encode(), key, lifetime)
    assert not read.original_allowed
    assert read.omissions == ("snapshot_expressions", "snapshot_snapshot")
    assert canary not in json.dumps(read.body)
    assert set(read.body["snapshot"][actor]["fields"]) == {"expression-outfit"}


def test_catalog_opens_tagged_tracker_history_after_disconnect(tmp_path, tagged):  # noqa: F811
    import base64

    from grimoire.app.appapi import AppApi
    from grimoire.import_v1.catalog import Catalog
    from grimoire.textapi import ApiRefused
    from image_fixtures import handle
    from import_fixtures import ARCHIVE
    from scene_fixtures import V1_CHAT, secure
    from store_helpers import OWNER
    from textapi_fixtures import Device

    env = Env(tmp_path)
    root = env.store.root
    with closing(env.store):
        expected = run_tagged(tagged, env, f"""
import json, sys
from grimoire.store import scenes
from grimoire.store.tracker import fields, paths, provenance, records, walk
campaign = sys.argv[2]
sid = {SID!r}
lifetime = scenes.scene_identity(campaign, sid)
ordinal, key = walk.ordered_keys(campaign, sid)[0]
snapshot = {{"characters:mara": {{"present": True, "fields": {{
    "motive": {{"value": "Keep the map secret", "aware": ["characters:seraphine"], "set_by": "user"}}
}}}}}}
definition = fields.digest(fields.effective(campaign, sid))
proof = provenance.certificates(campaign, sid)[0][key]
assert proof is not None and proof["fields"] == definition
records.save(campaign, lifetime, key, snapshot, changed=[], fields_digest=definition, model="user",
             touched=[["characters:mara", "motive"]], provenance=proof)
print(json.dumps({{"folder": str(paths.scene_dir(campaign, lifetime)), "key": key, "ordinal": ordinal,
                  "lifetime": lifetime, "snapshot": snapshot, "proof": proof}}))
""")
        folder = Path(expected["folder"])
        original = (folder / f'{expected["key"]}.json').read_bytes()
        catalog = Catalog(env.store, home=env.home, environ={})
        shown = catalog.refresh(env.v1, ARCHIVE)
        plan = catalog.plan(ARCHIVE, shown["generation"], {"whole_library": True}, handle=handle(), owner=OWNER)
        plan.apply()
        identical = catalog.plan(ARCHIVE, shown["generation"], {"whole_library": True}, handle=handle(), owner=OWNER)
        assert identical.review()["writes"] == []
        env.v1.rename(tmp_path / "unplugged")
    secure(root)
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        args = {"chat": str(V1_CHAT), "audience": "director"}
        view = app.call("tracker_history.list", args)
        assert view["status"] == "available"
        row = next(item for item in view["rows"] if item["key"] == expected["key"])
        assert row["binding"]["ordinal"] == expected["ordinal"]
        assert row["index"]["touched"] == [["characters:mara", "motive"]]
        selected = {**args, "lifetime": expected["lifetime"]}
        item = app.call("tracker_history.detail", {**selected, "key": expected["key"]})
        assert item["body"]["snapshot"] == expected["snapshot"]
        assert item["body"]["fields_digest"] == expected["proof"]["fields"]
        assert item["body"]["provenance"] == expected["proof"]
        file = next(row for row in view["originals"] if row["path"].endswith(expected["key"] + ".json"))
        raw = app.call("tracker_history.original", {**selected, "path": file["path"], "sha256": file["sha256"]})
        assert base64.b64decode(raw["data"]) == original
        coverage = app.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": file["path"]})
        assert {item["operation"]: item["status"] for item in coverage["rows"][0]["uses"]} == {
            "read_tracker_history": "verified", "read_tracker_history_original": "verified",
            "use_tracker_history_in_play": "pending", "run_tracker_updates": "pending",
        }
        with pytest.raises(ApiRefused):
            app.call("tracker_history.detail", {**selected, "key": expected["key"], "audience": "table"})
        with pytest.raises(ApiRefused):
            app.call("tracker_history.original", {"scope": str(V1_CHAT.scope), "audience": "director",
                                                  "lifetime": expected["lifetime"], "path": file["path"], "sha256": file["sha256"]})


def test_tracker_history_cold_paired_browser_uses_exact_tagged_variants(tmp_path, tagged, browser):  # noqa: F811
    from playwright.sync_api import expect
    from import_fixtures import build_two_npc_library
    from peersync_helpers import DESKTOP, PHONE, Device, paired
    from scene_fixtures import V1_CHAT
    from test_peersync_v1_authored import exchange

    source = build_two_npc_library(tmp_path / "v1")
    home = tmp_path / "source-home"
    home.mkdir()
    oracle = run_tagged(tagged, SimpleNamespace(v1=source, home=home), f"""
import json, sys
from grimoire.store import responses, scenes
from grimoire.store.tracker import fields, paths, records, walk
campaign = sys.argv[2]
sid = {SID!r}
actor = "characters:mara"
appearance = "characters/mara"
turn = responses.new_round(campaign, sid, eligible=[{{"ref": appearance}}], automatic=False, post=0,
                           run_id="synthetic", actor_ref=appearance)
rid = responses.prepare(campaign, sid, turn["id"], appearance, "Mara", {{}})["id"]
responses.save_variant(campaign, sid, rid, "First response part.", "incomplete", part="before")
active = responses.save_variant(campaign, sid, rid, "Last response part.", "complete", part="after")
inactive = responses.save_variant(campaign, sid, rid, "Alternative response.", "incomplete", activate=False)
identity = scenes.scene_identity(campaign, sid)
definition = fields.digest(fields.effective(campaign, sid))
for variant, value in [(active, "Active Tracker value"), (inactive, "Inactive private Tracker value")]:
    key = paths.response_key(rid, variant["id"])
    snapshot = {{actor: {{"present": True, "fields": {{"motive": {{"value": value, "aware": [], "set_by": "user"}}}}}}}}
    expressions = {{"scene_identity": identity, "key": key, "post_id": variant["posts"][-1]["post_id"],
                    "versions": {{actor: "revised_portrait"}}, "collections": {{}}, "errors": {{}}}}
    records.save(campaign, identity, key, snapshot, changed=[[actor, "motive", value]],
                 fields_digest=definition, model="user", touched=[[actor, "motive"]], expressions=expressions)
folder = paths.scene_dir(campaign, identity)
fallback_key = next(key for _, key in walk.ordered_keys(campaign, sid) if key.startswith("p-"))
(folder / (fallback_key + ".json")).mkdir()
index_path = folder / "index.json"
damaged_entry = json.loads(index_path.read_text(encoding="utf-8"))
damaged_entry["entries"][fallback_key] = {{"status": "unknown"}}
index_path.write_text(json.dumps(damaged_entry), encoding="utf-8")
index = records.read_index(campaign, identity)
assert index[fallback_key]["status"] == "ok" and records.read_snapshot(campaign, identity, fallback_key) is None
active_key = paths.response_key(rid, active["id"])
active_at = next(at for at, key in walk.ordered_keys(campaign, sid) if key == active_key)
post_parts = [at for at, row in enumerate(scenes.read_scene(campaign, sid)["messages"]) if row.get("response_id") == rid]
print(json.dumps({{"folder": str(folder), "active": active["id"], "inactive": inactive["id"],
                  "active_at": active_at, "parts": post_parts, "keys": sorted(index)}}))
""")
    assert len(oracle["parts"]) == 2 and oracle["active_at"] == oracle["parts"][-1]
    original_name = next(key + ".json" for key in oracle["keys"] if key.endswith(oracle["inactive"]))
    original = (Path(oracle["folder"]) / original_name).read_bytes()
    desk, phone, _ = paired(tmp_path)
    desk.close()
    phone.close()
    with serve(tmp_path / DESKTOP) as url:
        page = page_at(browser, url)
        try:
            page.get_by_label("Grimoire 0.2.1 library folder", exact=True).fill(str(source))
            page.get_by_role("button", name="Scan library", exact=True).click()
            page.get_by_role("checkbox", name="Whole library", exact=True).check()
            page.get_by_role("button", name="Preview import").click()
            page.get_by_role("button", name="Approve and write").click()
            source.rename(tmp_path / "offline")
            page.get_by_role("dialog").get_by_role("button", name=re.compile("^Write ")).click()
            page.get_by_role("heading", name=re.compile("^Import report")).wait_for()
        finally:
            page.close()
    with closing(Device.reopen(tmp_path, DESKTOP)) as desk, closing(Device.reopen(tmp_path, PHONE)) as phone:
        assert exchange(desk, phone).status == "synced"
    with serve(tmp_path / PHONE) as url:
        page = browser.new_page(viewport={"width": 430, "height": 760}, accept_downloads=True)
        try:
            page.goto(url)
            page.get_by_role("heading", name="Your characters").wait_for()
            page.evaluate("chat => location.hash = '#/chat/' + encodeURIComponent(chat) + '?history=1'", str(V1_CHAT))
            page.get_by_role("button", name="Open Tracker history in Director view").click()
            page.get_by_text(re.compile(rf"Post {oracle['active_at'] + 1} · Variant {oracle['active']} · Selected in V1")).click()
            expect(page.get_by_text("Active Tracker value", exact=True)).to_be_visible()
            inactive = page.get_by_text(re.compile(rf"Variant {oracle['inactive']} · Inactive in V1 · Response incomplete · Succeeded"))
            inactive.click()
            expect(page.get_by_text("Inactive private Tracker value", exact=True)).to_be_visible()
            item = inactive.locator("..")
            item.get_by_text("Recorded Tracker evidence", exact=True).click()
            expect(item.get_by_text("Field definitions digest", exact=True)).to_be_visible()
            expect(item.get_by_text("revised_portrait", exact=True)).to_be_visible()
            fallback = page.get_by_text(re.compile(r"V1 fallback displayed OK · recorded result unknown"))
            fallback.click()
            expect(fallback.locator("..").get_by_text("Unavailable", exact=True)).to_be_visible()
            page.get_by_text("Reviewed Tracker originals", exact=True).click()
            with page.expect_download() as download:
                page.get_by_role("button", name=re.compile(re.escape(original_name) + "$")).click()
            assert download.value.path().read_bytes() == original
            page.get_by_role("button", name="Close Director Tracker history").click()
            expect(page.get_by_text("Inactive private Tracker value", exact=True)).to_have_count(0)
        finally:
            page.close()


@pytest.mark.parametrize("entry", ["catalog", "manifest"])
@pytest.mark.parametrize("change", ["snapshot", "new_key", "index", "offline"])
def test_tracker_history_approval_checks_connected_sources(tmp_path, entry, change):
    from grimoire.reviewapi import ReviewRefused
    from import_fixtures import ARCHIVE, build_two_npc_library
    from review_fixtures import Desk, secured
    from test_reviewapi import files_of
    from v1_fixture import CAMPAIGN, write

    source = build_two_npc_library(tmp_path / "v1")
    home = tmp_path / "review"
    home.mkdir()
    folder = f"{CAMPAIGN}/tracker/00000000000000000000000000000001"
    key = "p-00000000000000000000000000000011"
    snapshot = f"{folder}/{key}.json"
    index = f"{folder}/index.json"
    extra = f"{folder}/p-00000000000000000000000000000019.json"
    write(source, snapshot, '{"version":1,"snapshot":{}}')
    write(source, index, json.dumps({"version": 1, "entries": {key: {"status": "ok"}}}))
    with Desk(secured(tmp_path / "library"), home=home) as desk:
        if entry == "catalog":
            offer = desk("v1.catalog_refresh", source=str(source), archive_id=ARCHIVE)
            preview = desk("v1.catalog_preview", archive_id=ARCHIVE, generation=offer["generation"],
                           selection={"whole_library": True})
        else:
            offer = desk("v1.scan", source=str(source), archive_id=ARCHIVE)
            preview = desk("v1.preview", scan=offer["scan"])
        before = files_of(desk.folder)
        approval = {"proposal": preview["proposal"], "digest": preview["digest"]}
        if change == "offline":
            source.rename(tmp_path / "offline")
            assert desk("proposal.apply", **approval)["state"] == "applied"
        else:
            affected = {"snapshot": snapshot, "new_key": extra, "index": index}[change]
            write(source, affected, '{"version":1,"snapshot":{},"model":"edited"}')
            with pytest.raises(ReviewRefused) as caught:
                desk("proposal.apply", **approval)
            assert caught.value.reason == "source_changed" and affected in str(caught.value)
            assert files_of(desk.folder) == before


@pytest.mark.parametrize("change", ["appearance", "campaign_card", "world_card", "unrelated", "departed", "returned"])
def test_tracker_partial_cast_approval_rechecks_connected_portrayal_sources(tmp_path, change):
    from grimoire.import_v1.tracker_history_view import detail, list_history
    from grimoire.reviewapi import ReviewRefused
    from import_fixtures import ARCHIVE, CAMPAIGN_ID, SALTMARCH, build_two_npc_library
    from review_fixtures import Desk, secured
    from scene_fixtures import V1_CHAT
    from store_helpers import OWNER
    from test_reviewapi import files_of
    from v1_fixture import CAMPAIGN, write

    source = build_two_npc_library(tmp_path / "v1")
    home = tmp_path / "review"
    home.mkdir()
    folder = f"{CAMPAIGN}/tracker/00000000000000000000000000000001"
    key = "p-00000000000000000000000000000011"
    snapshot = f"{folder}/{key}.json"
    values = {"characters:mara": {"present": True, "fields": {"motive": {"value": "Qualified value", "aware": []}}}}
    write(source, snapshot, json.dumps({"version": 1, "snapshot": values}))
    write(source, f"{folder}/index.json", json.dumps({"version": 1, "entries": {key: {"status": "ok"}}}))
    selection = {"worlds": {"saltmarch": SALTMARCH}, "campaigns": {CAMPAIGN_ID: CAMPAIGN_ID},
                 "skip": [f"v1:{ARCHIVE}:worlds/saltmarch/characters/seraphine/default.json"]}
    paths = {"appearance": f"{CAMPAIGN}/appearances.json", "campaign_card": f"{CAMPAIGN}/characters/mara/default.json",
             "world_card": "worlds/saltmarch/characters/mara/default.json",
             "unrelated": "worlds/saltmarch/characters/unrelated/default.json"}
    if change in ("departed", "returned"):
        appearances_path = paths["appearance"]
        paths[change] = appearances_path
        full_roster = (source / appearances_path).read_bytes()
        roster = json.loads(full_roster)
        del roster["characters/seraphine"]
        without_seraphine = json.dumps(roster)
        write(source, appearances_path, without_seraphine)
        values["characters:seraphine"] = {"present": True, "fields": {"motive": {"value": "Declined value", "aware": []}}}
        write(source, snapshot, json.dumps({"version": 1, "snapshot": values}))
    affected = paths[change]
    with Desk(secured(tmp_path / "library"), home=home) as desk:
        def preview():
            inventory = desk("v1.scan", source=str(source), archive_id=ARCHIVE)
            proposed = desk("v1.preview", scan=inventory["scan"], selection=selection)
            return {"proposal": proposed["proposal"], "digest": proposed["digest"]}

        approval = preview()
        before = files_of(desk.folder)
        if change == "returned":
            (source / affected).write_bytes(full_roster)
        elif change == "appearance":
            appearances = json.loads((source / affected).read_bytes())
            del appearances["characters/mara"]
            write(source, affected, json.dumps(appearances))
        elif change != "departed":
            write(source, affected, "{invalid portrayal")
        if change in ("unrelated", "departed"):
            assert desk("proposal.apply", **approval)["state"] == "applied"
        else:
            with pytest.raises(ReviewRefused) as caught:
                desk("proposal.apply", **approval)
            assert caught.value.reason == "source_changed" and affected in str(caught.value)
            assert files_of(desk.folder) == before
            assert desk("proposal.apply", **preview())["state"] == "applied"
        shown = list_history(desk.store, OWNER, V1_CHAT.scope, V1_CHAT)
        assert any(row["path"] == snapshot for row in shown["originals"]) == (change == "unrelated")
        assert all(b"Declined value" not in data for data in files_of(desk.folder).values() if data is not None)
        if any(row["key"] == key for row in shown["rows"]):
            row = detail(desk.store, OWNER, V1_CHAT.scope, V1_CHAT, shown["lifetime"], shown["edition"], key)
            assert ("Qualified value" in json.dumps(row)) == (change in ("unrelated", "departed", "returned"))
            assert "Declined value" not in json.dumps(row)
        else:
            assert change != "unrelated"


@pytest.mark.parametrize("edit_required", [False, True])
def test_tracker_catalog_approval_checks_only_reviewed_parent_versions(tmp_path, edit_required):
    from grimoire.reviewapi import ReviewRefused
    from import_fixtures import ARCHIVE, CAMPAIGN_ID, SALTMARCH, build_two_npc_library
    from review_fixtures import Desk, secured
    from test_reviewapi import files_of
    from v1_fixture import CAMPAIGN, write

    source = build_two_npc_library(tmp_path / "v1")
    home = tmp_path / "review"
    home.mkdir()
    key = "p-00000000000000000000000000000011"
    snapshot = f"{CAMPAIGN}/tracker/00000000000000000000000000000001/{key}.json"
    values = {"characters:mara": {"present": True, "fields": {"motive": {"value": "Before", "aware": []}}}}
    write(source, snapshot, json.dumps({"version": 1, "snapshot": values}))
    selection = {"worlds": {"saltmarch": SALTMARCH}, "campaigns": {CAMPAIGN_ID: CAMPAIGN_ID},
                 "skip": [f"v1:{ARCHIVE}:worlds/saltmarch/characters/seraphine/default.json"]}
    required = "worlds/saltmarch/characters/mara/default.json"
    unused = "worlds/saltmarch/characters/mara/ceremonial.json"
    with Desk(secured(tmp_path / "library"), home=home) as desk:
        inventory = desk("v1.scan", source=str(source), archive_id=ARCHIVE)
        initial = desk("v1.preview", scan=inventory["scan"], selection=selection)
        assert desk("proposal.apply", proposal=initial["proposal"], digest=initial["digest"])["state"] == "applied"
        (source / unused).write_bytes((source / required).read_bytes())
        values["characters:mara"]["fields"]["motive"]["value"] = "Updated"
        write(source, snapshot, json.dumps({"version": 1, "snapshot": values}))
        catalog = desk("v1.catalog_refresh", source=str(source), archive_id=ARCHIVE)
        proposed = desk("v1.catalog_preview", archive_id=ARCHIVE, generation=catalog["generation"],
                        selection={"campaigns": [CAMPAIGN_ID]})
        approval = {"proposal": proposed["proposal"], "digest": proposed["digest"]}
        if edit_required:
            before = files_of(desk.folder)
            write(source, required, "{invalid portrayal")
            with pytest.raises(ReviewRefused) as caught:
                desk("proposal.apply", **approval)
            assert caught.value.reason == "source_changed" and required in str(caught.value)
            assert unused not in str(caught.value)
            assert files_of(desk.folder) == before
        else:
            assert desk("proposal.apply", **approval)["state"] == "applied"


@pytest.mark.parametrize("decline", ["actor", "scene", "snapshot"])
def test_tracker_history_partial_manifest_defers_declined_data(tmp_path, decline):
    from hashlib import sha256

    from grimoire.history_original import OriginalUnavailable
    from grimoire.import_v1 import read_receipts
    from grimoire.import_v1.tracker_history_view import original
    from grimoire.import_v1.tracker_history_view import list_history
    from import_fixtures import ARCHIVE, CAMPAIGN_ID, SALTMARCH, build_two_npc_library
    from peersync_helpers import DESKTOP, Device, paired
    from review_fixtures import Desk
    from scene_fixtures import V1_CHAT
    from store_helpers import OWNER
    from test_peersync_v1_authored import exchange
    from test_reviewapi import files_of
    from v1_fixture import CAMPAIGN, write

    source = build_two_npc_library(tmp_path / "v1")
    home = tmp_path / "review"
    home.mkdir()
    folder = f"{CAMPAIGN}/tracker/00000000000000000000000000000001"
    key = "p-00000000000000000000000000000011"
    snapshot = f"{folder}/{key}.json"
    canary = "SYNTHETIC-DECLINED-TRACKER-FIELD"
    safe = {"characters:mara": {"present": True, "fields": {"motive": {"value": "Reviewed earlier value", "aware": []}}}}
    write(source, snapshot, json.dumps({"version": 1, "snapshot": safe}))
    write(source, f"{folder}/index.json", json.dumps({"version": 1, "entries": {key: {"status": "ok"}}}))
    desk, phone, _ = paired(tmp_path)
    root = desk.store.root
    desk.close()
    with Desk(root, home=home) as review:
        def apply(selection=None):
            offer = review("v1.scan", source=str(source), archive_id=ARCHIVE)
            preview = review("v1.preview", scan=offer["scan"], **({"selection": selection} if selection else {}))
            if preview["proposal"] is not None:
                review("proposal.apply", proposal=preview["proposal"], digest=preview["digest"])
            return preview["report"]

        apply()
        earlier = list_history(review.store, OWNER, V1_CHAT.scope, V1_CHAT)
        assert earlier["status"] == "available" and earlier["originals"]
        mixed = {**safe, "characters:seraphine": {"present": True, "fields": {
            "motive": {"value": canary, "aware": []},
        }}}
        raw = json.dumps({"version": 1, "snapshot": mixed}).encode()
        write(source, snapshot, raw)
        write(source, f"{folder}/index.json", json.dumps({"version": 1, "entries": {key: {"status": "ok",
            "changed": [["characters:seraphine", "motive", canary]]}}}))
        paths = {"actor": "worlds/saltmarch/characters/seraphine/default.json",
                 "scene": f"{CAMPAIGN}/scenes/{SID}.md", "snapshot": snapshot}
        shown = apply({"worlds": {"saltmarch": SALTMARCH}, "campaigns": {CAMPAIGN_ID: CAMPAIGN_ID},
                       "skip": [f"v1:{ARCHIVE}:{paths[decline]}"]})
        assert canary not in json.dumps(shown)
        assert all(canary.encode() not in data for data in files_of(root).values() if data is not None)
        archived = list_history(review.store, OWNER, V1_CHAT.scope, V1_CHAT,
                                selected=earlier["edition"])
        assert archived["status"] == "available"
        assert earlier["originals"][0] in archived["originals"]
        with pytest.raises(OriginalUnavailable):
            original(review.store, OWNER, V1_CHAT.scope, V1_CHAT, earlier["lifetime"], snapshot, sha256(raw).hexdigest(), 1)
    with closing(Device.reopen(tmp_path, DESKTOP)) as primary, closing(phone):
        assert exchange(primary, phone).status == "synced"
        assert all(canary.encode() not in data for data in files_of(phone.store.root).values() if data is not None)
        assert all(row["sha256"] != sha256(raw).hexdigest()
                   for row in read_receipts(phone.store, ARCHIVE).mapping["instruction_sources"])


def test_tracker_history_upgrades_exact_predecessor_writer_and_reader(tmp_path):
    import os
    import subprocess
    import sys
    import zipfile

    from grimoire.import_v1.tracker_history_view import list_history
    from import_fixtures import ARCHIVE, reviewed_manifest
    from grimoire.import_v1 import plan_import
    from grimoire.store import LibraryStore
    from image_fixtures import handle
    from scene_fixtures import V1_CHAT
    from store_helpers import OWNER

    repo = Path(__file__).resolve().parents[2]
    preceding = "42525e8004d18450e9f443ec56e7510fcf5ec9a9"
    if subprocess.run(["git", "cat-file", "-e", preceding + "^{commit}"], cwd=repo, capture_output=True).returncode:
        pytest.skip("Fetch the exact preceding V2 writer used by the Tracker upgrade comparison.")
    zipped = tmp_path / "writer.zip"
    subprocess.run(["git", "archive", "--format=zip", "-o", str(zipped), preceding, "backend/src", "backend/tests"],
                   cwd=repo, check=True)
    build = tmp_path / "preceding"
    with zipfile.ZipFile(zipped) as files:
        files.extractall(build)
    source = tmp_path / "v1"
    root = tmp_path / "library"
    home = tmp_path / "home"
    home.mkdir()
    variables = {**os.environ, "PYTHONPATH": os.pathsep.join(str(build / item) for item in ("backend/src", "backend/tests"))}
    subprocess.run([sys.executable, "-B", "-c", """
import sys
import json
from pathlib import Path
from grimoire.import_v1 import plan_import
from grimoire.store import LibraryStore
from image_fixtures import handle
from import_fixtures import build_two_npc_library, reviewed_manifest
from store_helpers import OWNER
from v1_fixture import CAMPAIGN, write
source, root, home = map(Path, sys.argv[1:])
build_two_npc_library(source)
folder = f"{CAMPAIGN}/tracker/00000000000000000000000000000001"
key = "p-00000000000000000000000000000011"
write(source, f"{folder}/{key}.json", '{"version":1,"snapshot":{}}')
write(source, f"{folder}/index.json", json.dumps({"version": 1, "entries": {key: {"status": "ok"}}}))
with LibraryStore.create(root) as store:
    plan_import(store, source, reviewed_manifest(source, root, home), handle=handle(), owner=OWNER,
                home=home, environ={}).apply()
""", str(source), str(root), str(home)], cwd=build, env=variables, check=True, timeout=90)
    key = "p-00000000000000000000000000000011"
    with LibraryStore.open(root) as store:
        before = store.read(V1_CHAT)
        plan = plan_import(store, source, reviewed_manifest(source, root, home), handle=handle(), owner=OWNER,
                           home=home, environ={})
        plan.apply()
        after = store.read(V1_CHAT)
        assert after.record.payload == before.record.payload
        assert after.record.extra == before.record.extra
        assert after.etag == before.etag
        history_before = before.etag
        shown = list_history(store, OWNER, V1_CHAT.scope, V1_CHAT)
        assert shown["status"] == "available" and shown["rows"][0]["key"] == key
    subprocess.run([sys.executable, "-B", "-c", """
import sys
from grimoire.import_v1 import read_receipts
from grimoire.store import LibraryStore
from grimoire.textapi.recovered import find_history
from scene_fixtures import V1_CHAT
from grimoire.app.adapters import ADAPTERS
with LibraryStore.open(sys.argv[1]) as store:
    assert read_receipts(store, sys.argv[2]).run == 2
    assert find_history(store, V1_CHAT) is not None
    assert store.read(V1_CHAT).etag == sys.argv[3]
    assert all(adapter.name != "tracker_history" for adapter in ADAPTERS)
""", str(root), ARCHIVE, history_before], cwd=build, env=variables, check=True, timeout=90)


@pytest.mark.parametrize("failure", ["held", "missing", "malformed_approval", "wrong_original_size"])
def test_tracker_history_earlier_edition_survives_an_unavailable_paired_current_approval(tmp_path, failure):
    from hashlib import sha256

    from grimoire.core.identity import SourceRef
    from grimoire.history_original import OriginalUnavailable
    from grimoire.import_v1.catalog import Catalog
    from grimoire.import_v1.tracker_history_view import detail, list_history, original
    from grimoire.store.layout import definition_parts
    from import_fixtures import ARCHIVE, build_two_npc_library
    from peersync_helpers import paired
    from scene_fixtures import V1_CHAT
    from store_helpers import OWNER
    from test_peersync_v1_authored import exchange
    from v1_fixture import CAMPAIGN, write

    source = build_two_npc_library(tmp_path / "v1")
    home = tmp_path / "review"
    home.mkdir()
    lifetime = "00000000000000000000000000000001"
    folder = f"{CAMPAIGN}/tracker/{lifetime}"
    key = "p-00000000000000000000000000000011"
    position = f"{folder}/{key}.json"
    write(source, f"{folder}/index.json", json.dumps({"version": 1, "entries": {key: {"status": "ok"}}}))

    def approve(device, label):
        values = {"characters:mara": {"present": True, "fields": {"motive": {"value": label, "aware": []}}}}
        write(source, position, json.dumps({"version": 1, "snapshot": values}))
        catalog = Catalog(device.store, home=home, environ={})
        offer = catalog.refresh(source, ARCHIVE)
        plan = catalog.plan(ARCHIVE, offer["generation"], {"whole_library": True}, handle=device.handle, owner=OWNER)
        plan.apply()

    desk, phone, _ = paired(tmp_path)
    with closing(desk), closing(phone):
        approve(desk, "Joint approved Tracker value")
        raw = (source / position).read_bytes()
        assert exchange(desk, phone).status == "synced"
        common = list_history(phone.store, OWNER, V1_CHAT.scope, V1_CHAT)["edition"]
        approve(desk, "Independent desktop continuity")
        newer_digest = sha256((source / position).read_bytes()).hexdigest()
        if failure == "held":
            approve(phone, "Independent phone continuity")
            assert exchange(desk, phone).conflicts
            receivers = (desk.store, phone.store)
        else:
            assert exchange(desk, phone).status == "synced"
            latest = SourceRef(f"import:{ARCHIVE}", "receipt", "runs", "r2")
            latest_path = phone.store.root.joinpath(*definition_parts(latest))
            if failure == "missing":
                latest_path.unlink()
            else:
                receipt = json.loads(latest_path.read_bytes())
                mapping = receipt["payload"]["mapping"]
                if failure == "malformed_approval":
                    mapping["tracker_history"].append({"scope": str(V1_CHAT.scope)})
                else:
                    for member in mapping["instruction_sources"]:
                        if member["path"] == position and member["sha256"] == sha256(raw).hexdigest():
                            member["size"] += 1
                latest_path.write_text(json.dumps(receipt), encoding="utf-8")
            receivers = (phone.store,)
        source.rename(tmp_path / "offline")
        for store in receivers:
            current = list_history(store, OWNER, V1_CHAT.scope, V1_CHAT)
            assert current["status"] == ("available" if failure == "wrong_original_size" else "unavailable")
            assert common in current["editions"]
            earlier = detail(store, OWNER, V1_CHAT.scope, V1_CHAT, lifetime, common, key)
            assert earlier["body"]["snapshot"]["characters:mara"]["fields"]["motive"]["value"] == "Joint approved Tracker value"
            file = next(row for row in current["originals"] if (row["path"], row["sha256"]) ==
                        (position, sha256(raw).hexdigest()))
            assert file["size"] == len(raw)
            assert original(store, OWNER, V1_CHAT.scope, V1_CHAT, lifetime, position, file["sha256"], 1)[0] == raw
            if failure in ("missing", "malformed_approval"):
                assert not any(row["sha256"] == newer_digest for row in current["originals"])
                with pytest.raises(OriginalUnavailable):
                    original(store, OWNER, V1_CHAT.scope, V1_CHAT, lifetime, position, newer_digest, 1)


def test_tracker_original_cannot_be_reattached_to_another_lifetime_by_receipt_metadata(tmp_path):
    from hashlib import sha256

    from grimoire.core.identity import SourceRef
    from grimoire.history_original import OriginalUnavailable
    from grimoire.import_v1.tracker_history_view import list_history, original
    from grimoire.store.layout import definition_parts
    from import_fixtures import ARCHIVE
    from scene_fixtures import V1_CHAT
    from store_helpers import OWNER
    from v1_fixture import CAMPAIGN, write

    env = Env(tmp_path)
    lifetime, other = "0" * 31 + "1", "2" * 32
    key = f"p-{'3' * 32}.json"
    first_path = f"{CAMPAIGN}/tracker/{lifetime}/{key}"
    other_path = f"{CAMPAIGN}/tracker/{other}/{key}"
    raw = b'{"version":1,"snapshot":{}}'
    digest = sha256(raw).hexdigest()
    with closing(env.store):
        write(env.v1, first_path, raw)
        write(env.v1, other_path, raw)
        env.rescan()
        env.plan().apply()
        receipt = SourceRef(f"import:{ARCHIVE}", "receipt", "runs", "r1")
        receipt_path = env.store.root.joinpath(*definition_parts(receipt))
        document = json.loads(receipt_path.read_bytes())
        mapping = document["payload"]["mapping"]["tracker_history"]
        first = next(row for row in mapping if row["lifetime"] == lifetime)
        unassigned = next(row for row in mapping if row["lifetime"] == other)
        first["originals"][other_path] = unassigned["originals"][other_path]
        receipt_path.write_text(json.dumps(document), encoding="utf-8")
        assert {row["path"] for row in list_history(env.store, OWNER, V1_CHAT.scope, V1_CHAT)["originals"]} == {first_path}
        with pytest.raises(OriginalUnavailable):
            original(env.store, OWNER, V1_CHAT.scope, V1_CHAT, lifetime, other_path, digest, 1)
        assert original(env.store, OWNER, V1_CHAT.scope, None, other, other_path, digest, 1)[0] == raw


def test_tracker_original_list_requires_readable_parts(tmp_path):
    from base64 import b64decode
    from hashlib import sha256

    from grimoire.app.appapi import AppApi
    from grimoire.core.identity import SourceRef
    from grimoire.scene_material import file_descriptors
    from grimoire.store.layout import definition_parts
    from grimoire.textapi import ApiRefused
    from scene_fixtures import V1_CHAT, secure
    from textapi_fixtures import Device
    from v1_fixture import CAMPAIGN, write

    env = Env(tmp_path)
    lifetime = "0" * 31 + "1"
    key = "p-" + "0" * 30 + "11"
    path = f"{CAMPAIGN}/tracker/{lifetime}/{key}.json"
    raw = b'{"version":1,"snapshot":{}}'
    digest = sha256(raw).hexdigest()
    with closing(env.store):
        write(env.v1, path, raw)
        env.rescan()
        env.plan().apply()
        root = env.store.root
        env.v1.rename(tmp_path / "offline")
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        args = {"chat": str(V1_CHAT), "audience": "director", "lifetime": lifetime}
        request = {**args, "path": path, "sha256": digest}
        original, = api.call("tracker_history.list", args)["originals"]
        assert b64decode(api.call("tracker_history.original", request)["data"]) == raw
        pin = SourceRef.parse(original["ref"])
        stored = device.api.store.check_definition(pin)
        part, = file_descriptors(pin, stored.envelope)
        root.joinpath(*definition_parts(SourceRef.parse(part["ref"]))).unlink()
        assert api.call("tracker_history.list", args)["originals"] == []
        assert api.call("tracker_history.detail", {**args, "key": key})["body"]["snapshot"] == {}
        with pytest.raises(ApiRefused):
            api.call("tracker_history.original", request)


def test_imported_tracker_snapshots_stay_out_of_actor_provider_context(tmp_path, monkeypatch):
    from grimoire.app.appapi import AppApi
    from grimoire.textapi import ApiRefused
    from scene_fixtures import MARA, V1_CHAT, say
    from test_v1_play_state_wire import library, scenario
    from textapi_fixtures import Device
    from v1_fixture import CAMPAIGN

    lifetime = "00000000000000000000000000000001"
    folder = f"{CAMPAIGN}/tracker/{lifetime}"
    key = "p-00000000000000000000000000000011"
    first = json.dumps({"version": 1, "entries": {key: {"status": "ok"}}})
    label = "SYNTHETIC_PRIVATE_HISTORIC_TRACKER_VALUE"
    snapshot = {"characters:mara": {"present": True, "fields": {
        "motive": {"value": label, "aware": "present", "set_by": "user"},
    }}}
    root = library(tmp_path, **{f"{folder}/index.json": first, f"{folder}/{key}.json": json.dumps({"version": 1, "snapshot": snapshot})})
    with Device(root, [say("Mara listens.")]) as device:
        app = AppApi(device.api)
        chat = str(V1_CHAT)
        args = {"chat": chat, "audience": "director", "lifetime": lifetime, "key": key}
        shown = app.call("tracker_history.detail", args)
        assert shown["body"]["snapshot"] == snapshot
        for op, params in (("tracker_history.list", args), ("tracker_history.detail", args),
                           ("tracker_history.original", {**args, "path": f"{folder}/{key}.json", "sha256": "0" * 64})):
            with pytest.raises(ApiRefused) as mismatched:
                app.call(op, {**params, "scope": "campaign:another-scope"})
            assert mismatched.value.reason == "invalid_field"
        with monkeypatch.context() as scoped:
            scoped.setattr(device.api, "player", "human:synthetic-table-player")
            for op, params in (("tracker_history.list", args), ("tracker_history.detail", args),
                               ("tracker_history.original", {**args, "path": f"{folder}/{key}.json", "sha256": "0" * 64})):
                with pytest.raises(ApiRefused) as caught:
                    app.call(op, params)
                assert caught.value.reason == "denied"
        device("continue", chat=chat)
        scenario(device, chat)
        device("post", chat=chat, text="What do you see?")
        device("generate", chat=chat, speakers=[str(MARA)])
        wire, = device.table.harness.transport.sends
        assert label.encode() not in wire.body


def test_tracker_history_apply_recovers_typed_and_raw_evidence_independently(tmp_path, monkeypatch):
    from hashlib import sha256

    from grimoire.core.identity import SourceRef
    from grimoire.import_v1 import read_receipts
    from grimoire.import_v1.tracker_history_records import address, head_path, record_path
    from grimoire.import_v1.tracker_history_view import detail, list_history, original
    from import_fixtures import ARCHIVE, build_two_npc_library
    from review_fixtures import Desk, secured
    from scene_fixtures import V1_CHAT
    from store_helpers import OWNER
    from v1_fixture import CAMPAIGN, tree_digest, write

    source = build_two_npc_library(tmp_path / "v1")
    root = secured(tmp_path / "library")
    lifetime = "00000000000000000000000000000001"
    folder = f"{CAMPAIGN}/tracker/{lifetime}"
    key = "p-00000000000000000000000000000011"
    path = f"{folder}/{key}.json"
    raw = b'{"version":1,"snapshot":{}}\r\n'
    write(source, path, raw)
    write(source, f"{folder}/index.json", json.dumps({"version": 1, "entries": {key: {"status": "ok"}}}))
    untouched = tree_digest(source)
    expected_head = root / head_path(address(ARCHIVE, str(V1_CHAT.scope), lifetime))

    class Interrupted(BaseException):
        pass

    home = tmp_path / "review"
    home.mkdir()
    with Desk(root, home=home) as desk:
        inventory = desk("v1.catalog_refresh", archive_id=ARCHIVE, source=str(source))
        preview = desk("v1.catalog_preview", archive_id=ARCHIVE, generation=inventory["generation"], selection={"whole_library": True})
        approval = {"proposal": preview["proposal"], "digest": preview["digest"]}
        operations = desk.store._access.ops
        replace = operations.replace

        def interrupt(before, after):
            replace(before, after)
            if Path(before).name.startswith("rec") and Path(after) == expected_head:
                raise Interrupted

        monkeypatch.setattr(operations, "replace", interrupt)
        with pytest.raises(Interrupted):
            desk("proposal.apply", **approval)
    assert tree_digest(source) == untouched
    source.rename(tmp_path / "offline")
    with Desk(root, home=home) as desk:
        run = desk("v1.status", operation_id=approval["proposal"])
        assert run["state"] == "applied"
        assert desk("proposal.apply", **approval)["result"]["receipt"] == run["receipt"]
        assert read_receipts(desk.store, ARCHIVE).run == 1
        active = list_history(desk.store, OWNER, V1_CHAT.scope, V1_CHAT)
        row = detail(desk.store, OWNER, V1_CHAT.scope, V1_CHAT, lifetime, active["edition"], key)
        assert row["body"]["snapshot"] == {}
        result = original(desk.store, OWNER, V1_CHAT.scope, V1_CHAT, lifetime, path, sha256(raw).hexdigest(), 1)
        assert result[0] == raw
        typed = root / record_path(SourceRef.parse(row["snapshot"]))
        typed.unlink()
        assert detail(desk.store, OWNER, V1_CHAT.scope, V1_CHAT, lifetime, active["edition"], key)["body"] is None
        assert original(desk.store, OWNER, V1_CHAT.scope, V1_CHAT, lifetime, path, sha256(raw).hexdigest(), 1)[0] == raw


def test_tagged_tracker_history_keeps_renamed_lifetime_separate_from_reused_filename(tmp_path, tagged):  # noqa: F811
    from grimoire.core.identity import ChatRef
    from grimoire.import_v1.tracker_history_view import detail, list_history
    from import_fixtures import CAMPAIGN_ID
    from scene_fixtures import V1_CHAT
    from store_helpers import OWNER
    from v1_fixture import CAMPAIGN, frontmatter, write

    env = Env(tmp_path)
    original = "00000000000000000000000000000001"
    replacement = "00000000000000000000000000000099"
    key = "p-00000000000000000000000000000011"

    def write_snapshot(lifetime, text):
        data = {"characters:mara": {"present": True, "fields": {"motive": {"value": text, "aware": []}}}}
        folder = f"{CAMPAIGN}/tracker/{lifetime}"
        write(env.v1, f"{folder}/{key}.json", json.dumps({"version": 1, "snapshot": data}))
        write(env.v1, f"{folder}/index.json", json.dumps({"version": 1, "entries": {key: {"status": "ok"}}}))

    with closing(env.store):
        write_snapshot(original, "The earlier lifetime")
        env.rescan()
        env.plan().apply()
        first = list_history(env.store, OWNER, V1_CHAT.scope, V1_CHAT)["edition"]
        renamed = run_tagged(tagged, env, f"""
import json
from grimoire.store.scenes.lifecycle import rename_scene
print(json.dumps(rename_scene({CAMPAIGN_ID!r}, {SID!r}, 'Renamed tracked scene')))
""")
        write(env.v1, f"{CAMPAIGN}/scenes/{SID}.md", frontmatter([("identity", replacement), ("title", "Replacement")],
             "A completely different scene.\n"))
        write_snapshot(replacement, "Unassigned replacement Tracker")
        env.rescan()
        outcome = env.plan().apply()
        moved = ChatRef.parse(next(row["chat"] for row in outcome.review["mapping"]["scenes"]
                                   if row["legacy_id"].endswith(f"/{renamed}.md")))
        stored = list_history(env.store, OWNER, V1_CHAT.scope, moved)
        assert stored["lifetime"] == original
        assert first in stored["editions"]
        previous = detail(env.store, OWNER, V1_CHAT.scope, moved, original, first, key)
        assert previous["body"]["snapshot"]["characters:mara"]["fields"]["motive"]["value"] == "The earlier lifetime"
        pending = list_history(env.store, OWNER, V1_CHAT.scope, None, replacement)
        assert pending["lifetime"] == replacement and pending["rows"][0]["binding"] is None
        assert all(replacement not in row["path"] for row in stored["originals"])


def test_tracker_history_directory_obstruction_is_not_a_removed_source(tmp_path):
    from grimoire.import_v1.tracker_history_view import list_history
    from scene_fixtures import V1_CHAT
    from store_helpers import OWNER
    from v1_fixture import CAMPAIGN, write

    env = Env(tmp_path)
    folder = f"{CAMPAIGN}/tracker/00000000000000000000000000000001"
    key = "p-00000000000000000000000000000011"
    with closing(env.store):
        write(env.v1, f"{folder}/{key}.json", '{"version":1,"snapshot":{}}')
        write(env.v1, f"{folder}/index.json", json.dumps({"version": 1, "entries": {key: {"status": "ok"}}}))
        env.rescan()
        env.plan().apply()
        prior = list_history(env.store, OWNER, V1_CHAT.scope, V1_CHAT)
        (env.v1 / folder).rename(tmp_path / "removed-folder")
        write(env.v1, folder, "Ordinary file at the tracked directory path")
        env.rescan()
        plan = env.plan()
        assert any(row["reason"] == "tracker_snapshot_directory_unavailable" for row in plan.review()["unresolved"])
        plan.apply()
        current = list_history(env.store, OWNER, V1_CHAT.scope, V1_CHAT)
        assert current["status"] == "unavailable" and current["index"]["state"] == "unavailable"
        assert prior["edition"] in current["editions"]
        earlier = list_history(env.store, OWNER, V1_CHAT.scope, V1_CHAT, selected=prior["edition"])
        assert earlier["status"] == "available" and earlier["originals"] == prior["originals"]


def test_tracker_history_declined_predecessor_is_absent_from_retained_typed_snapshot(tmp_path):
    from hashlib import sha256

    from grimoire.history_original import OriginalUnavailable
    from grimoire.import_v1 import Selection
    from grimoire.import_v1.tracker_history_view import detail, list_history, original
    from import_fixtures import ARCHIVE, CAMPAIGN_ID, SALTMARCH
    from scene_fixtures import V1_CHAT
    from store_helpers import OWNER
    from v1_fixture import CAMPAIGN, write

    env = Env(tmp_path)
    lifetime = "00000000000000000000000000000001"
    folder = f"{CAMPAIGN}/tracker/{lifetime}"
    omitted = "p-00000000000000000000000000000011"
    admitted = "p-00000000000000000000000000000019"
    path = f"{folder}/{admitted}.json"
    proof = {"format": 1, "scene_identity": lifetime, "post_id": admitted[2:], "key": admitted, "prefix": "a" * 64,
             "fields": "b" * 16, "predecessor": {"key": omitted, "fingerprint": "c" * 64}}
    value = {"characters:mara": {"present": True, "fields": {"motive": {"value": "Selected evidence", "aware": []}}}}
    raw = json.dumps({"version": 1, "snapshot": value, "provenance": proof}).encode()
    with closing(env.store):
        write(env.v1, f"{folder}/{omitted}.json", '{"version":1,"snapshot":{}}')
        write(env.v1, path, raw)
        write(env.v1, f"{folder}/index.json", json.dumps({"version": 1,
                                                         "entries": {key: {"status": "ok"} for key in (omitted, admitted)}}))
        env.rescan()
        chosen = Selection({"saltmarch": SALTMARCH}, {CAMPAIGN_ID: CAMPAIGN_ID}, frozenset({f"v1:{ARCHIVE}:{folder}/{omitted}.json"}))
        plan = env.plan(chosen)
        assert any(row["reason"] == "tracker_snapshot_predecessor_excluded_by_selection" for row in plan.review()["unresolved"])
        plan.apply()
        history = list_history(env.store, OWNER, V1_CHAT.scope, V1_CHAT)
        assert {row["key"] for row in history["rows"]} == {admitted}
        snapshot = detail(env.store, OWNER, V1_CHAT.scope, V1_CHAT, lifetime, history["edition"], admitted)
        assert snapshot["body"]["snapshot"] == value and "provenance" not in snapshot["body"]
        with pytest.raises(OriginalUnavailable):
            original(env.store, OWNER, V1_CHAT.scope, V1_CHAT, lifetime, path, sha256(raw).hexdigest(), 1)


@pytest.mark.parametrize("key", ("p-" + "0" * 30 + "19", f"r-{'2' * 32}-{'3' * 32}"))
def test_tracker_snapshot_metadata_cannot_reference_declined_post(tmp_path, key):
    from hashlib import sha256

    from grimoire.history_original import OriginalUnavailable
    from grimoire.import_v1 import Selection
    from grimoire.import_v1.tracker_history_view import detail, list_history, original
    from import_fixtures import ARCHIVE, CAMPAIGN_ID, SALTMARCH
    from scene_fixtures import V1_CHAT
    from store_helpers import OWNER
    from v1_fixture import CAMPAIGN, write

    lifetime = "0" * 31 + "1"
    declined_post = "0" * 30 + "11"
    folder = f"{CAMPAIGN}/tracker/{lifetime}"
    omitted = f"{folder}/p-{declined_post}.json"
    path = f"{folder}/{key}.json"
    values = {"characters:mara": {"present": True, "fields": {"motive": {"value": "Retained", "aware": []}}}}
    binding = {"scene_identity": lifetime, "key": key, "post_id": declined_post}
    proof = {**binding, "format": 1, "prefix": "a" * 64, "fields": "b" * 16, "predecessor": None}
    expressions = {**binding, "versions": {"characters:mara": "default"}, "collections": {}, "errors": {}}
    raw = json.dumps({"version": 1, "snapshot": values, "provenance": proof, "expressions": expressions}).encode()
    env = Env(tmp_path)
    with closing(env.store):
        write(env.v1, omitted, '{"version":1,"snapshot":{}}')
        write(env.v1, path, raw)
        env.rescan()
        selected = Selection({"saltmarch": SALTMARCH}, {CAMPAIGN_ID: CAMPAIGN_ID}, frozenset({f"v1:{ARCHIVE}:{omitted}"}))
        plan = env.plan(selected)
        assert any(row.get("detail") == "snapshot_expressions, snapshot_provenance" for row in plan.review()["unresolved"])
        plan.apply()
        history = list_history(env.store, OWNER, V1_CHAT.scope, V1_CHAT)
        snapshot = detail(env.store, OWNER, V1_CHAT.scope, V1_CHAT, lifetime, history["edition"], key)
        assert snapshot["body"] == {"version": 1, "snapshot": values}
        with pytest.raises(OriginalUnavailable):
            original(env.store, OWNER, V1_CHAT.scope, V1_CHAT, lifetime, path, sha256(raw).hexdigest(), 1)


def test_inactive_tracker_take_cannot_claim_another_responses_saved_post(tmp_path, tagged):
    from hashlib import sha256

    from grimoire.history_original import OriginalUnavailable
    from grimoire.import_v1 import Selection
    from grimoire.import_v1.tracker_history_view import detail, list_history, original
    from import_fixtures import ARCHIVE, CAMPAIGN_ID, SALTMARCH
    from scene_fixtures import V1_CHAT
    from store_helpers import OWNER
    from v1_fixture import CAMPAIGN, write

    env = Env(tmp_path)
    with closing(env.store):
        released = run_tagged(tagged, env, f"""
import json, sys
from grimoire.store import responses, scenes

cid, sid = sys.argv[2], {SID!r}
actor = "characters/mara"
keys = []
for number in range(2):
    turn = responses.new_round(cid, sid, eligible=[{{"ref": actor}}], automatic=False, post=0,
                               run_id=f"synthetic-{{number}}", actor_ref=actor)
    rid = responses.prepare(cid, sid, turn["id"], actor, "Mara", {{}})["id"]
    responses.save_variant(cid, sid, rid, f"Active {{number}}.", "complete")
    alt = responses.save_variant(cid, sid, rid, f"Inactive {{number}}.", "complete", activate=False)
    keys.append((rid, alt["id"], alt["post_id"]))
print(json.dumps({{"lifetime": scenes.scene_identity(cid, sid), "keys": keys}}))
""")
        lifetime = released["lifetime"]
        (rid, vid, shared_post), (other_rid, other_vid, _) = released["keys"]
        key = f"r-{rid}-{vid}"
        folder = f"{CAMPAIGN}/tracker/{lifetime}"
        path = f"{folder}/{key}.json"
        omitted = f"{folder}/r-{other_rid}-{other_vid}.json"
        ledger_path = f"{CAMPAIGN}/responses.json"
        ledger = json.loads((env.v1 / ledger_path).read_bytes())
        other = next(row for row in ledger["scenes"][lifetime]["responses"][other_rid]["variants"] if row["id"] == other_vid)
        other["post_id"] = other["posts"][-1]["post_id"] = shared_post
        write(env.v1, ledger_path, json.dumps(ledger))
        values = {"characters:mara": {"present": True, "fields": {"motive": {"value": "Retained", "aware": []}}}}
        binding = {"scene_identity": lifetime, "key": key, "post_id": shared_post}
        proof = {**binding, "format": 1, "prefix": "a" * 64, "fields": "b" * 16, "predecessor": None}
        expressions = {**binding, "versions": {"characters:mara": "default"}, "collections": {}, "errors": {}}
        raw = json.dumps({"version": 1, "snapshot": values, "provenance": proof, "expressions": expressions}).encode()
        write(env.v1, path, raw)
        write(env.v1, omitted, '{"version":1,"snapshot":{}}')
        env.rescan()
        selected = Selection({"saltmarch": SALTMARCH}, {CAMPAIGN_ID: CAMPAIGN_ID}, frozenset({f"v1:{ARCHIVE}:{omitted}"}))
        env.plan(selected).apply()
        history = list_history(env.store, OWNER, V1_CHAT.scope, V1_CHAT)
        stored = detail(env.store, OWNER, V1_CHAT.scope, V1_CHAT, lifetime, history["edition"], key)
        assert stored["binding"]["response"] == rid and stored["binding"]["post_id"] is None
        assert stored["body"] == {"version": 1, "snapshot": values}
        with pytest.raises(OriginalUnavailable):
            original(env.store, OWNER, V1_CHAT.scope, V1_CHAT, lifetime, path, sha256(raw).hexdigest(), 1)


@pytest.mark.parametrize("scope_changes", ("clean", "mixed", "mixed_oversized"))
def test_tracker_keeps_an_independently_approved_snapshot_when_another_actor_is_declined(tmp_path, scope_changes):
    from hashlib import sha256

    from grimoire.history_original import OriginalUnavailable
    from grimoire.import_v1 import Selection
    from grimoire.import_v1.tracker_history_projection import INDEX_FIELD_BYTES
    from grimoire.import_v1.tracker_history_view import detail, list_history, original
    from import_fixtures import ARCHIVE, CAMPAIGN_ID, SALTMARCH
    from scene_fixtures import V1_CHAT
    from store_helpers import OWNER
    from v1_fixture import CAMPAIGN, write

    env = Env(tmp_path)
    lifetime = "0" * 31 + "1"
    key = "p-" + "0" * 30 + "11"
    folder = f"{CAMPAIGN}/tracker/{lifetime}"
    path = f"{folder}/{key}.json"
    denied = "worlds/saltmarch/characters/seraphine/default.json"
    values = {"characters:mara": {"present": True, "fields": {"motive": {"value": "Approved value", "aware": []}}}}
    raw = json.dumps({"version": 1, "snapshot": values}).encode()
    entry = {"status": "ok"}
    small = ["characters:mara", "gear", "Small approved change"]
    if scope_changes != "clean":
        denied_change = ["characters:seraphine", "gear", ""]
        # Fill the old shared budget with the declined actor's first change.
        size = len(json.dumps(denied_change, separators=(",", ":")).encode())
        denied_change[2] = "x" * (INDEX_FIELD_BYTES - size - 2)
        entry["changed"] = [denied_change, small]
        if scope_changes == "mixed_oversized":
            entry["changed"].insert(1, ["characters:mara", "motive", "y" * INDEX_FIELD_BYTES])
    index_path = f"{folder}/index.json"
    index = json.dumps({"version": 1, "entries": {key: entry}}).encode()
    with closing(env.store):
        write(env.v1, path, raw)
        write(env.v1, index_path, index)
        env.rescan()
        selected = Selection({"saltmarch": SALTMARCH}, {CAMPAIGN_ID: CAMPAIGN_ID}, frozenset({f"v1:{ARCHIVE}:{denied}"}))
        env.plan(selected).apply()
        history = list_history(env.store, OWNER, V1_CHAT.scope, V1_CHAT)
        snapshot = detail(env.store, OWNER, V1_CHAT.scope, V1_CHAT, lifetime, history["edition"], key)
        assert snapshot["body"]["snapshot"] == values
        assert snapshot["index"]["recorded_status"] == "ok"
        data, pages, size = original(env.store, OWNER, V1_CHAT.scope, V1_CHAT, lifetime, path, sha256(raw).hexdigest(), 1)
        assert (data, pages, size) == (raw, 1, len(raw))
        if scope_changes == "clean":
            data, pages, size = original(env.store, OWNER, V1_CHAT.scope, V1_CHAT, lifetime, index_path,
                                         sha256(index).hexdigest(), 1)
            assert (data, pages, size) == (index, 1, len(index))
        else:
            assert snapshot["index"]["changed"] == [small]
            assert snapshot["index"].get("omitted", {}) == ({"changed": 1} if scope_changes == "mixed_oversized" else {})
            with pytest.raises(OriginalUnavailable):
                original(env.store, OWNER, V1_CHAT.scope, V1_CHAT, lifetime, index_path, sha256(index).hexdigest(), 1)


def test_large_tracker_index_keeps_typed_siblings_and_exact_index_bytes(tmp_path):
    from hashlib import sha256

    from grimoire.core.identity import SourceRef
    from grimoire.import_v1 import read_receipts
    from grimoire.import_v1.tracker_history_view import detail, list_history
    from grimoire.scene_material import read_file
    from grimoire.store.jsonfmt import MAX_FILE_BYTES
    from grimoire.store.layout import definition_parts
    from import_fixtures import ARCHIVE
    from scene_fixtures import V1_CHAT, secure
    from store_helpers import OWNER
    from textapi_fixtures import Device
    from v1_fixture import CAMPAIGN, write

    env = Env(tmp_path)
    lifetime = "0" * 31 + "1"
    key, giant = "p-" + "0" * 30 + "11", "p-" + "0" * 30 + "19"
    folder = f"{CAMPAIGN}/tracker/{lifetime}"
    index_path = f"{folder}/index.json"
    large = "x" * MAX_FILE_BYTES
    entries = {f"p-{number:032x}": {"status": "pending"} for number in range(1000, 2600)}
    entries[key] = {"status": "ok"}
    entries[giant] = {"status": "failed", "changed": [["characters:mara", "motive", large],
                                                     ["characters:mara", "gear", "A small change"]]}
    raw = json.dumps({"version": 1, "entries": entries}).encode()
    values = {"characters:mara": {"present": True, "fields": {"motive": {"value": "Typed values", "aware": []}}}}
    with closing(env.store):
        write(env.v1, index_path, raw)
        write(env.v1, f"{folder}/{key}.json", json.dumps({"version": 1, "snapshot": values}))
        env.rescan()
        plan = env.plan()
        assert any(row["reason"] == "tracker_index_native_value_limit" for row in plan.review()["unresolved"])
        plan.apply()
        history = list_history(env.store, OWNER, V1_CHAT.scope, V1_CHAT)
        assert history["status"] == "available"
        giant_row = detail(env.store, OWNER, V1_CHAT.scope, V1_CHAT, lifetime, history["edition"], giant)["index"]
        assert giant_row["recorded_status"] == "failed" and giant_row["omitted"] == {"changed": 1}
        assert giant_row["changed"] == [["characters:mara", "gear", "A small change"]]
        edition = env.store.check_definition(SourceRef.parse(history["edition"])).envelope.payload
        assert len(edition["row_pages"]) > 1
        entries = read_receipts(env.store, ARCHIVE).mapping["instruction_sources"]
        source, = [row for row in entries if row["path"] == index_path]
        assert source["sha256"] == sha256(raw).hexdigest()
        assert read_file(env.store, SourceRef.parse(source["ref"]), OWNER) == raw
        root = env.store.root
        page = root.joinpath(*definition_parts(SourceRef.parse(edition["row_pages"][-1])))
        page.rename(tmp_path / "unavailable-tracker-history-page.json")
        partial = list_history(env.store, OWNER, V1_CHAT.scope, V1_CHAT)
        assert partial["status"] == "partial" and partial["missing_rows"] > 0
        snapshot = detail(env.store, OWNER, V1_CHAT.scope, V1_CHAT, lifetime, history["edition"], key)
        assert snapshot["body"]["snapshot"] == values
    from grimoire.app.appapi import AppApi

    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        coverage, = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": index_path})["rows"]
        uses = {use["operation"]: use["status"] for use in coverage["uses"]}
        assert uses["read_tracker_history"] == "partial" and uses["read_tracker_history_original"] == "verified"


def test_tracker_history_rebuild_counts_an_observed_oversized_snapshot(tmp_path, monkeypatch):
    from grimoire.import_v1.tracker_history_view import list_history
    from grimoire.migrate_v1._fs import Snapshot, TooLarge
    from scene_fixtures import V1_CHAT
    from store_helpers import OWNER
    from v1_fixture import CAMPAIGN, write

    env = Env(tmp_path)
    key = "p-00000000000000000000000000000011"
    path = f"{CAMPAIGN}/tracker/00000000000000000000000000000001/{key}.json"
    read = Snapshot.read

    def limited(snapshot, name):
        if name == path:
            raise TooLarge("Synthetic Tracker read limit")
        return read(snapshot, name)

    with closing(env.store):
        write(env.v1, path, '{"version":1,"snapshot":{}}')
        env.rescan()
        monkeypatch.setattr(Snapshot, "read", limited)
        env.plan().apply()
        shown = list_history(env.store, OWNER, V1_CHAT.scope, V1_CHAT)
        row, = shown["rows"]
        assert row["key"] == key and row["status"] == "unavailable"
        assert row["index"]["evidence"] == "reconstructed" and row["index"]["recorded_status"] is None


@pytest.mark.parametrize("index_name", ["index.json", "INDEX.JSON"])
def test_tagged_tracker_glob_keeps_a_directory_stem_and_literal_snapshot(tmp_path, tagged, index_name):
    from hashlib import sha256

    from grimoire.history_original import OriginalUnavailable
    from grimoire.import_v1.tracker_history_view import detail, list_history, original
    from scene_fixtures import V1_CHAT
    from store_helpers import OWNER
    from v1_fixture import CAMPAIGN, write

    env = Env(tmp_path)
    lifetime = "0" * 31 + "1"
    folder = f"{CAMPAIGN}/tracker/{lifetime}"
    directory_key = f"p-{'1' * 32}"
    file_key = f"p-ff{'0' * 30}"
    position = f"{folder}/{file_key}.json"
    alias = f"{folder}/{file_key.replace('ff', 'ﬀ')}.json"
    values = {"characters:mara": {"present": True, "fields": {"gear": {"value": "Map", "aware": "present"}}}}
    raw = json.dumps({"version": 1, "snapshot": values}).encode()
    with closing(env.store):
        write(env.v1, position, raw)
        (env.v1 / alias).hardlink_to(env.v1 / position)
        (env.v1 / f"{folder}/{directory_key}.json").mkdir()
        (env.v1 / f"{folder}/{index_name}").mkdir()
        index_state = "malformed" if (env.v1 / f"{folder}/index.json").is_dir() else "absent"
        tagged_result = run_tagged(tagged, env, f"""
import json, sys
from grimoire.store.tracker import records
campaign, lifetime = sys.argv[2], {lifetime!r}
keys = ({directory_key!r}, {file_key!r})
print(json.dumps({{"index": records.read_index(campaign, lifetime),
                   "records": {{key: records.read_snapshot(campaign, lifetime, key) for key in keys}}}}))
""")
        assert set(tagged_result["index"]) == {directory_key, file_key}
        assert tagged_result["records"][directory_key] is None
        assert tagged_result["records"][file_key]["snapshot"]["characters:mara"]["fields"]["gear"]["value"] == "Map"
        env.rescan()
        plan = env.plan()
        assert any(row["reason"] == "tracker_snapshot_unavailable" for row in plan.review()["unresolved"])
        plan.apply()
        shown = list_history(env.store, OWNER, V1_CHAT.scope, V1_CHAT)
        assert shown["index"]["state"] == index_state
        assert {row["key"]: row["index"]["display_status"] for row in shown["rows"]} == {
            key: item["status"] for key, item in tagged_result["index"].items()
        }
        missing = detail(env.store, OWNER, V1_CHAT.scope, V1_CHAT, lifetime, shown["edition"], directory_key)
        assert missing["body"] is None and missing["status"] == "unavailable"
        assert (missing["index"]["evidence"], missing["index"]["recorded_status"]) == ("reconstructed", None)
        readable = detail(env.store, OWNER, V1_CHAT.scope, V1_CHAT, lifetime, shown["edition"], file_key)
        assert readable["body"]["snapshot"] == values
        approved, = shown["originals"]
        digest = sha256(raw).hexdigest()
        assert (approved["path"], approved["sha256"]) == (position, digest)
        assert original(env.store, OWNER, V1_CHAT.scope, V1_CHAT, lifetime, position, digest, 1)[0] == raw
        with pytest.raises(OriginalUnavailable):
            original(env.store, OWNER, V1_CHAT.scope, V1_CHAT, lifetime, alias, digest, 1)


def test_tracker_lookup_alias_is_separate_from_platform_glob_membership(monkeypatch):
    from grimoire.import_v1 import tracker_history_inputs as inputs

    key = "p-" + "f" * 32
    path = f"tracker/{key}.JSON"
    row = {"kind": "file", "flat_lower_alias": True, "disposition": "known"}
    assert inputs._candidate({path: row}, path, f"{key}.json")
    monkeypatch.setattr(inputs, "_PLATFORM", "posix")
    assert not inputs._globbed_snapshot(path, row, key)
    monkeypatch.setattr(inputs, "_PLATFORM", "nt")
    assert inputs._globbed_snapshot(path, row, key)


@pytest.mark.parametrize("declined", [False, True])
def test_tracker_glob_only_decline_also_excludes_the_recorded_index_member(tmp_path, monkeypatch, declined):
    from grimoire.import_v1 import Selection, tracker_history_inputs
    from grimoire.import_v1.tracker_history_view import detail, list_history
    from grimoire.migrate_v1._fs import Snapshot
    from import_fixtures import ARCHIVE, CAMPAIGN_ID, SALTMARCH
    from scene_fixtures import V1_CHAT
    from store_helpers import OWNER
    from v1_fixture import CAMPAIGN, write

    env = Env(tmp_path)
    lifetime = "0" * 31 + "1"
    key = "p-" + "0" * 30 + "11"
    folder = f"{CAMPAIGN}/tracker/{lifetime}"
    observed = f"{folder}/{key}.jſon"
    canonical = tuple(folder.split("/")) + (f"{key}.json",)
    monkeypatch.setattr(tracker_history_inputs, "_PLATFORM", "nt")
    real_lookup = Snapshot._lstat

    def glob_only_lookup(snapshot, parts, dfd):
        # Some case-insensitive volumes also resolve the literal lowercase path.
        if parts == canonical:
            raise FileNotFoundError(parts[-1])
        return real_lookup(snapshot, parts, dfd)

    monkeypatch.setattr(Snapshot, "_lstat", glob_only_lookup)
    with closing(env.store):
        write(env.v1, observed, '{"version":1,"snapshot":{}}')
        index = {"version": 1, "entries": {key: {"status": "ok"}}}
        write(env.v1, f"{folder}/index.json", json.dumps(index))
        manifest = env.rescan()
        entry = next(row for row in manifest["entries"] if row["path"] == observed)
        assert not entry.get("flat_lower_alias")
        skip = frozenset({f"v1:{ARCHIVE}:{observed}"}) if declined else frozenset()
        env.plan(Selection({"saltmarch": SALTMARCH}, {CAMPAIGN_ID: CAMPAIGN_ID}, skip)).apply()
        shown = list_history(env.store, OWNER, V1_CHAT.scope, V1_CHAT)
        if declined:
            assert shown["rows"] == [] and shown["originals"] == []
        else:
            body = detail(env.store, OWNER, V1_CHAT.scope, V1_CHAT, lifetime, shown["edition"], key)
            assert body["index"]["recorded_status"] == "ok" and body["body"] is None
            assert {item["path"] for item in shown["originals"]} == {f"{folder}/index.json"}


@pytest.mark.parametrize("limited", ["original", "original_keep", "original_link", "typed"])
def test_tracker_history_optional_portable_paths_fail_independently(tmp_path, monkeypatch, limited):
    from hashlib import sha256

    from grimoire.history_original import OriginalUnavailable
    from grimoire.import_v1.tracker_history_records import address, head_path
    from grimoire.import_v1.tracker_history_view import detail, list_history, original
    from grimoire.migrate_v1._layout import TRACKER_SNAPSHOT
    from grimoire.scene_material import SourceFile
    from grimoire.store import LinkRefused, UnstorableIdentifier
    from grimoire.store.guard import Guard
    from grimoire.store.layout import address_parts, conflict_parts
    from import_fixtures import ARCHIVE
    from scene_fixtures import V1_CHAT
    from store_helpers import OWNER
    from v1_fixture import CAMPAIGN, write

    env = Env(tmp_path)
    lifetime = "00000000000000000000000000000001"
    folder = f"{CAMPAIGN}/tracker/{lifetime}"
    key = "p-00000000000000000000000000000011"
    path = f"{folder}/{key}.json"
    raw = b'{"version":1,"snapshot":{}}'
    digest = sha256(raw).hexdigest()
    source = SourceFile(ARCHIVE, str(V1_CHAT.scope), path, TRACKER_SNAPSHOT, digest, len(raw))
    raw_parts = address_parts(source.pin)
    blocked_path = conflict_parts(raw_parts, "0" * 64) if limited in ("original_keep", "original_link") else raw_parts
    scope_parts = tuple(head_path(address(ARCHIVE, str(V1_CHAT.scope), lifetime)).split("/")[:-2])
    check = Guard.check_write

    def check_path(guard, parts, *, staging_device):
        blocked = parts[:len(scope_parts)] == scope_parts and "snapshot" in parts if limited == "typed" else parts == blocked_path
        if blocked:
            if limited == "original_link":
                raise LinkRefused("Synthetic Tracker raw keep-both link")
            raise UnstorableIdentifier("Synthetic Tracker path limit")
        return check(guard, parts, staging_device=staging_device)

    with closing(env.store):
        write(env.v1, path, raw)
        write(env.v1, f"{folder}/index.json", json.dumps({"version": 1, "entries": {key: {"status": "ok"}}}))
        env.rescan()
        monkeypatch.setattr(Guard, "check_write", check_path)
        plan = env.plan()
        issue = {"typed": "tracker_snapshot_path_unstorable", "original_link": "tracker_original_destination_unavailable"}.get(
            limited, "tracker_original_path_unstorable")
        assert any(row["reason"] == issue for row in plan.review()["unresolved"])
        plan.apply()
        shown = list_history(env.store, OWNER, V1_CHAT.scope, V1_CHAT)
        row = detail(env.store, OWNER, V1_CHAT.scope, V1_CHAT, lifetime, shown["edition"], key)
        if limited == "typed":
            assert row["body"] is None
            assert original(env.store, OWNER, V1_CHAT.scope, V1_CHAT, lifetime, path, digest, 1)[0] == raw
        else:
            assert row["body"]["snapshot"] == {}
            with pytest.raises(OriginalUnavailable):
                original(env.store, OWNER, V1_CHAT.scope, V1_CHAT, lifetime, path, digest, 1)
        assert env.store.read(V1_CHAT).record.address == V1_CHAT


def test_tracker_history_removal_preview_rechecks_attached_scene_identity(tmp_path):
    from grimoire.reviewapi import ReviewRefused
    from import_fixtures import ARCHIVE, build_two_npc_library
    from review_fixtures import Desk, secured
    from test_reviewapi import files_of
    from v1_fixture import CAMPAIGN, write

    source = build_two_npc_library(tmp_path / "v1")
    home = tmp_path / "review"
    home.mkdir()
    lifetime = "00000000000000000000000000000001"
    folder = f"{CAMPAIGN}/tracker/{lifetime}"
    key = "p-00000000000000000000000000000011"
    write(source, f"{folder}/{key}.json", '{"version":1,"snapshot":{}}')
    write(source, f"{folder}/index.json", json.dumps({"version": 1, "entries": {key: {"status": "ok"}}}))
    with Desk(secured(tmp_path / "library"), home=home) as desk:
        def preview():
            inventory = desk("v1.catalog_refresh", source=str(source), archive_id=ARCHIVE)
            plan = desk("v1.catalog_preview", archive_id=ARCHIVE, generation=inventory["generation"],
                        selection={"whole_library": True})
            return {"proposal": plan["proposal"], "digest": plan["digest"]}

        desk("proposal.apply", **preview())
        (source / folder).rename(tmp_path / "source-history-removed")
        pending = preview()
        before = files_of(desk.folder)
        scene = f"{CAMPAIGN}/scenes/{SID}.md"
        edited = (source / scene).read_text(encoding="utf-8").replace(lifetime, "8" * 32)
        write(source, scene, edited)
        with pytest.raises(ReviewRefused) as caught:
            desk("proposal.apply", **pending)
        assert caught.value.reason == "source_changed" and scene in str(caught.value)
        assert files_of(desk.folder) == before
