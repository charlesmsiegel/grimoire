"""Released V1 standing and retired facts through the normal V2 Campaign hub."""
import json
from base64 import b64decode
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
import shutil

import pytest
from grimoire.app.appapi import AppApi
from grimoire.core.identity import ScopeRef, SourceRef
from grimoire.import_v1 import Selection, plan_import, read_receipts
from grimoire.import_v1.catalog import Catalog
from grimoire.import_v1.fact_edit import correct, remove
from grimoire.import_v1.fact_records import FAMILY, index_for, index_proof
from grimoire.import_v1.fact_view import identity, read_index, view
from grimoire.peersync import resolve_conflict
from grimoire.scene_material import SourceFile, file_descriptors
from grimoire.store import LibraryStore, PendingRecovery, StaleWrite, etag
from grimoire.store.layout import definition_parts, manifest_parts
from grimoire.textapi import ApiRefused
from import_fixtures import ARCHIVE, CAMPAIGN_ID, Env, build_two_npc_library
from peersync_helpers import PHONE, paired, serving as serve_peer
from review_fixtures import Desk, secured
from scene_fixtures import MARA, V1_CHAT, say, secure
from store_helpers import OWNER
from test_peersync_v1_authored import exchange
from test_v1_catalog_browser import browser, page_at, serve  # noqa: F401
from test_v1_play_state_wire import prompts, scenario
from test_v1_portrayal_release import run_tagged, tagged  # noqa: F401
from textapi_fixtures import DESKTOP, Device, keep, pair_devices, phone_library, serving
from v1_fixture import CAMPAIGN, SID, tree_digest, write

FACTS = f"{CAMPAIGN}/facts.json"
ARGS = {"campaign": CAMPAIGN_ID, "audience": "director"}
SCOPE = ScopeRef(CAMPAIGN_ID)


def test_tagged_ledger_keeps_both_lifecycles_and_a_fully_retired_chain(tmp_path, tagged):  # noqa: F811
    env = Env(tmp_path)
    with closing(env.store):
        expected = run_tagged(tagged, env, """
import json, sys
from grimoire.routes.campaigns._ledger import get_ledger
from grimoire.store import facts
from grimoire.store.campaigns.paths import campaign_root
cid = sys.argv[2]
first = facts.record(cid, "The gate is shut.", "First tide", "001--gate")
second = facts.record(cid, "The gate is open.", "After the bell", "002--bell", supersedes=first)
last = facts.record(cid, "The passage is empty.", "Three nights later", "003--night", supersedes=second)
assert facts.retire(cid, last, "004--mist")
stray = facts.record(cid, "The lamps use oil.", "An earlier summer", "")
path = campaign_root(cid) / "facts.json"
data = json.loads(path.read_text(encoding="utf-8"))
data[last]["status"] = " ReTiReD "
data[stray]["superseded_by"] = second
data["f9"] = {"text": "", "date": "   ", "scene": "020--quay"}
data["f10"] = {"text": {"malformed": "coerces to blank"}, "scene": "020--quay"}
data["f11"] = {"text": "  The mill has two doors.  ", "date": " Third dusk ", "scene": "020--quay"}
path.write_text(json.dumps(data), encoding="utf-8")
ledger = get_ledger(cid)
print(json.dumps({"standing": facts.active(cid), "retired": facts.retired(cid),
                  "ledger_standing": [r["id"] for r in ledger["facts"]],
                  "ledger_retired": [r["id"] for r in ledger["retired"]],
                  "chain": [first, second, last], "stray": stray}))
""")
        env.rescan()
        before = tree_digest(env.v1)
        plan = env.plan()
        offline = env.v1.rename(tmp_path / "offline")
        plan.apply()
        assert tree_digest(offline) == before
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        native = app.call("campaign.imported_facts", ARGS)
        standing = [{key: row[key] for key in ("id", "text", "scene", "date")} for row in native["standing"]]
        retired = [{key: row[key] for key in ("id", "text", "scene", "date", "retired_scene", "superseded_by")}
                   for row in native["retired"]]
        assert standing == expected["standing"]
        assert retired == expected["retired"]
        assert [row["id"] for row in standing] == expected["ledger_standing"]
        assert [row["id"] for row in retired] == expected["ledger_retired"]
        first, second, last = expected["chain"]
        rows = {row["id"]: row for row in (*native["standing"], *native["retired"])}
        assert rows[first]["replacement"]["id"] == second and rows[second]["replacement"]["id"] == last
        assert rows[last]["replacement"] is None and rows[last]["state"] == "retired"
        assert not rows[expected["stray"]]["replacement"] and "standing_pointer" in rows[expected["stray"]]["problems"]
        assert rows["f9"]["text"] == rows["f10"]["text"] == ""
        assert "text" in rows["f10"]["problems"]


def _write(env, value):
    raw = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode()
    write(env.v1, FACTS, raw)
    env.rescan()
    return raw


def _rows(page):
    return {row["id"]: row for status in ("standing", "retired", "pending") for row in page.get(status, ())}


def _edit(page, fact, **fields):
    row = _rows(page)[fact]
    return {**ARGS, "approval": page["expected"], "expected": row["expected"],
            "incarnation": row["incarnation"], "fields": fields}


def test_corrected_fact_follows_supersession_without_reusing_ended_id(tmp_path):
    env = Env(tmp_path)

    def reapprove():
        with Device(root, runtime=False) as device:
            plan_import(device.table.store, env.v1, env.manifest, handle=device.table.owner, owner=device.api.owner,
                        home=env.home, environ={}).apply()

    with closing(env.store):
        start = {"f1": {"text": "The chain is unbroken.", "date": "Dawn", "scene": "001--chain"},
                 "f7": {"text": "There was a tower.", "status": "retired", "superseded_by": "f9"},
                 "f8": {"text": "The barn is closed."}}
        raw = _write(env, start)
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as later:
        app = AppApi(later.api)
        page = app.call("campaign.imported_facts", ARGS)
        initial = _rows(page)
        edit = _edit(page, "f1", text="  The old chain is unbroken.  ", date=" ")
        app.call("campaign.correct_imported_fact", edit)
        with pytest.raises(ApiRefused, match="local fact changed"):
            app.call("campaign.correct_imported_fact", edit)
        copied = app.call("campaign.imported_fact_originals", {**ARGS, "path": FACTS, "sha256": sha256(raw).hexdigest()})
        assert b64decode(copied["original"]) == raw
        with pytest.raises(ApiRefused, match="Director view"):
            app.call("campaign.imported_facts", {**ARGS, "audience": "table"})
        with pytest.raises(ApiRefused):
            app.call("campaign.correct_imported_fact", {**edit, "campaign": "foreign"})
        with pytest.raises(ApiRefused):
            app.call("campaign.imported_fact_originals", {**ARGS, "campaign": "foreign",
                                                         "path": FACTS, "sha256": sha256(raw).hexdigest()})
        app.call("campaign.correct_imported_fact", _edit(page, "f8", text="The side barn is closed."))
        page = app.call("campaign.imported_facts", ARGS)
        remove(later.table.store, later.table.owner, later.api.owner, SCOPE, _edit(page, "f8"))
    follow = {**start, "f1": {**start["f1"], "status": "retired", "superseded_by": "f2"},
              "f8": {**start["f8"], "status": "retired", "superseded_by": "f10"},
              "f2": {"text": "The chain is broken."}, "f9": {"text": "A new tower stands."},
              "f10": {"text": "The side barn is open."}}
    _write(env, follow)
    before = tree_digest(env.v1)
    reapprove()
    assert tree_digest(env.v1) == before
    with Device(root, runtime=False) as later:
        app = AppApi(later.api)
        page = app.call("campaign.imported_facts", ARGS)
        rows = _rows(page)
        assert rows["f1"]["text"] == "The old chain is unbroken." and rows["f1"]["date"] == ""
        assert rows["f1"]["state"] == "retired" and rows["f1"]["replacement"]["id"] == "f2"
        assert rows["f7"]["replacement"] is None and "replacement_unverified" in rows["f7"]["problems"]
        predecessor, = page["tombstones"]
        assert predecessor["id"] == "f8" and predecessor["state"] == "retired"
        assert predecessor["replacement"]["id"] == "f10" and "f8" not in rows and "f10" in rows
        app.call("campaign.correct_imported_fact", _edit(page, "f2", text="The new chain broke."))
        page = app.call("campaign.imported_facts", ARGS)
        remove(later.table.store, later.table.owner, later.api.owner, ScopeRef(CAMPAIGN_ID),
               _edit(page, "f2"))
        rows = _rows(app.call("campaign.imported_facts", ARGS))
        assert "f2" not in rows and rows["f1"]["superseded_by"] == "f2" and rows["f1"]["replacement"] is None
        deleted = {row["id"]: row for row in app.call("campaign.imported_facts", ARGS)["tombstones"]}
        assert deleted["f2"]["positions"] == [4]
    _write(env, {"f7": start["f7"]})
    reapprove()
    _write(env, start)
    reapprove()
    with Device(root, runtime=False) as later:
        app = AppApi(later.api)
        rows = _rows(app.call("campaign.imported_facts", ARGS))
        assert rows["f1"]["incarnation"] == initial["f1"]["incarnation"]
        assert rows["f1"]["text"] == "The old chain is unbroken." and rows["f1"]["state"] == "standing"
    _write(env, {**start, "f1": {"text": "A new chain has arrived."}})
    reapprove()
    with Device(root, runtime=False) as later:
        app = AppApi(later.api)
        page = app.call("campaign.imported_facts", ARGS)
        row = _rows(page)["f1"]
        assert row["text"] == "A new chain has arrived." and not row["editable"]
        assert "reused_fact_id" in row["problems"] and "incarnation" not in row
        archive = next(item for item in page["editions"] if item["sha256"] == sha256(raw).hexdigest())
        archived = _rows(app.call("campaign.imported_facts", {**ARGS, "edition": archive}))
        assert archived["f1"]["text"] == "The old chain is unbroken." and not archived["f1"]["editable"]


def test_warm_device_syncs_correction_then_canonical_deletion_and_exact_file(tmp_path):
    env = Env(tmp_path)
    with closing(env.store):
        raw = _write(env, {"f1": {"text": "The fire is lit."}, "f2": {"text": "There is dry wood."}})
        env.plan().apply()
        offline = env.v1.rename(tmp_path / "offline")
        before = tree_digest(offline)
        root = env.store.root
    secure(root)
    phone = phone_library(tmp_path / "phone")
    pair_devices(root, phone)

    def sync_and_open():
        with Device(root, runtime=False) as sender, serving(sender) as service:
            with Device(phone, peers={DESKTOP: service.address}, runtime=False) as receiver:
                assert receiver("sync", peer=DESKTOP)["status"] == "synced"
                return AppApi(receiver.api).call("campaign.imported_facts", ARGS)

    assert _rows(sync_and_open())["f1"]["text"] == "The fire is lit."
    with Device(phone, runtime=False) as receiver:
        app = AppApi(receiver.api)
        page = app.call("campaign.imported_facts", ARGS)
        app.call("campaign.correct_imported_fact", _edit(page, "f1", text="The fire has embers."))
    assert _rows(sync_and_open())["f1"]["text"] == "The fire has embers."
    with Device(root, runtime=False) as sender:
        app = AppApi(sender.api)
        page = app.call("campaign.imported_facts", ARGS)
        assert _rows(page)["f1"]["text"] == "The fire has embers."
        remove(sender.table.store, sender.table.owner, sender.api.owner, ScopeRef(CAMPAIGN_ID), _edit(page, "f1"))
    assert set(_rows(sync_and_open())) == {"f2"}
    with Device(phone, runtime=False) as receiver:
        app = AppApi(receiver.api)
        proof = app.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": FACTS})
        assert {use["operation"]: use["status"] for use in proof["rows"][0]["uses"]} == {
            "read_facts": "verified", "edit_facts": "supported", "read_fact_original": "verified",
            "review_fact_snapshot": "pending", "undo_fact_change": "pending",
            "search_facts": "pending", "investigate_facts": "pending", "create_fact": "pending",
            "retire_fact": "pending", "correct_fact_scene": "pending", "delete_fact": "pending",
        }
        file = app.call("campaign.imported_fact_originals", {**ARGS, "path": FACTS, "sha256": sha256(raw).hexdigest()})
        assert b64decode(file["original"]) == raw
    assert tree_digest(offline) == before


def test_campaign_hub_filters_and_edits_imported_facts(tmp_path, browser):  # noqa: F811
    env = Env(tmp_path)
    with closing(env.store):
        raw = _write(env, {"f1": {"text": "<em>The mill has two doors.</em>", "date": "Dawn"},
                           "f2": {"text": "The ferry is tied to the dock.", "status": "retired", "superseded_by": "f1"}})
        env.plan().apply()
        root = env.store.root
        env.v1.rename(tmp_path / "offline")
    secure(root)
    with serve(root) as url:
        page = page_at(browser, url)
        try:
            page.evaluate(f"location.hash = '#/campaign/{CAMPAIGN_ID}'")
            page.get_by_role("link", name="All campaigns").wait_for()
            assert page.get_by_text("Imported facts", exact=True).count() == 0
            page.evaluate(f"location.hash = '#/campaign/{CAMPAIGN_ID}?audience=director'")
            page.get_by_text("Imported facts", exact=True).click()
            page.get_by_text("f1 · <em>The mill has two doors.</em>", exact=True).wait_for()
            ferry = page.get_by_text("f2 · The ferry is tied to the dock.", exact=True)
            ferry.wait_for()
            with page.expect_request(lambda request: request.url.endswith("/api/campaign.imported_facts")
                                     and request.method == "POST") as request:
                page.get_by_role("button", name="Show f1", exact=True).click()
            assert request.value.post_data_json["edition"]["sha256"] == sha256(raw).hexdigest()
            ferry.wait_for(state="detached")
            page.get_by_role("button", name="Show all facts", exact=True).click()
            ferry.wait_for()
            page.get_by_label("Filter imported facts").fill("MILL")
            page.get_by_role("button", name="Filter", exact=True).click()
            ferry.wait_for(state="detached")
            page.get_by_text("Correct f1", exact=True).click()
            page.get_by_label("Fact text", exact=True).fill("The mill has a window.")
            page.get_by_label("Fictional date", exact=True).fill("")
            page.get_by_role("button", name="Save correction", exact=True).click()
            page.get_by_text("f1 · The mill has a window.", exact=True).wait_for()
            page.get_by_role("button", name="Get original").click()
            with page.expect_download() as download:
                page.get_by_role("link", name="Download original facts.json").click()
            assert download.value.path().read_bytes() == raw
        finally:
            page.close()


def test_malformed_links_and_native_and_original_custody_are_independent(tmp_path):
    env = Env(tmp_path)
    with closing(env.store):
        raw = b"""{
          "f1": {"text":"A chain","status":"retired","superseded_by":"f2"},
          "f2": {"text":"A rope","status":"retired","superseded_by":"f1"},
          "f3": {"text":"Old doors","status":"retired","superseded_by":"f4"},
          "f4": {"text":"One door"},
          "f4": {"text":"Two doors"},
          "f5": {"text":"A missing successor","status":"retired","superseded_by":"f6"},
          "f7": false
        }"""
        write(env.v1, FACTS, raw)
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    digest = sha256(raw).hexdigest()
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        store = device.api.store
        page = app.call("campaign.imported_facts", ARGS)
        rows = _rows(page)
        assert all(rows[key]["replacement"] is None for key in ("f1", "f2", "f3", "f5"))
        assert "replacement_cycle" in rows["f1"]["problems"]
        assert rows["f4"]["positions"] == [4, 5] and "repeated_id" in rows["f4"]["problems"]
        assert "unreadable_fact" in rows["f7"]["problems"]
        raw_pin = SourceFile(ARCHIVE, str(SCOPE), FACTS, FAMILY, digest, len(raw)).pin
        descriptor, = file_descriptors(raw_pin, store.check_definition(raw_pin).envelope)
        bytes_path = root.joinpath(*definition_parts(SourceRef.parse(descriptor["ref"])))
        original = bytes_path.read_bytes()
        bytes_path.unlink()
        original_args = {**ARGS, "path": FACTS, "sha256": digest}
        with pytest.raises(ApiRefused, match="exact fact source"):
            app.call("campaign.imported_fact_originals", original_args)
        assert _rows(app.call("campaign.imported_facts", ARGS)) == rows
        bytes_path.write_bytes(original)
        index = index_for(ARCHIVE, SCOPE)
        _, _, head = read_index(store, OWNER, index, identity(ARCHIVE, SCOPE, CAMPAIGN_ID))
        proof = index_proof(index)
        ref = proof.at(head.manifest.heads[f"{proof.kind}/{proof.entity_id}"])
        root.joinpath(*definition_parts(ref)).unlink()
        with pytest.raises(ApiRefused, match="approved facts"):
            app.call("campaign.imported_facts", ARGS)
        assert b64decode(app.call("campaign.imported_fact_originals", original_args)["original"]) == raw


def test_interrupted_fact_approval_recovers_one_native_edition(tmp_path, monkeypatch):
    source = build_two_npc_library(tmp_path / "v1")
    write(source, FACTS, '{"f1":{"text":"The ledger is intact."}}')
    before = tree_digest(source)
    root = secured(tmp_path / "lib")
    selector = root.joinpath(*manifest_parts(index_for(ARCHIVE, SCOPE).source))
    with Desk(root, home=tmp_path) as desk:
        inventory = desk("v1.catalog_refresh", archive_id=ARCHIVE, source=str(source))
        preview = desk("v1.catalog_preview", archive_id=ARCHIVE, generation=inventory["generation"],
                       selection={"whole_library": True})
        approval = {"proposal": preview["proposal"], "digest": preview["digest"]}
        ops = desk.store._access.ops
        replace = ops.replace

        class Interrupted(BaseException):
            pass

        def interrupt(start, destination):
            replace(start, destination)
            if Path(start).name.startswith("rec") and Path(destination) == selector:
                raise Interrupted

        monkeypatch.setattr(ops, "replace", interrupt)
        with pytest.raises(Interrupted):
            desk("proposal.apply", **approval)
        with LibraryStore.open(root, writable=False) as reader, pytest.raises(PendingRecovery):
            view(reader, OWNER, SCOPE)
    with Desk(root, home=tmp_path) as desk:
        status = desk("v1.status", operation_id=approval["proposal"])
        assert status["state"] == "applied"
        assert desk("proposal.apply", **approval)["result"]["receipt"] == status["receipt"]
        assert read_receipts(desk.store, ARCHIVE).run == 1
        shown = view(desk.store, OWNER, SCOPE)
        assert len(shown["editions"]) == 1
        assert _rows(shown)["f1"]["text"] == "The ledger is intact."
    assert tree_digest(source) == before


def test_paired_corrections_hold_and_a_competing_edition_arriving_after_preview_refuses(tmp_path):
    desktop, phone, _ = paired(tmp_path)
    with closing(desktop), closing(phone):
        source = build_two_npc_library(tmp_path / "source")
        home = tmp_path / "catalog"
        home.mkdir()
        desktop_catalog = Catalog(desktop.store, home=home, environ={})
        peer_home = tmp_path / "peer-catalog"
        peer_home.mkdir()
        peer_catalog = Catalog(phone.store, home=peer_home, environ={})

        def review(catalog, device, text):
            write(source, FACTS, json.dumps({"f1": {"text": text}, "f2": {"text": "The same hill."}}))
            reviewed = catalog.refresh(source, ARCHIVE)
            return catalog.plan(ARCHIVE, reviewed["generation"], {"whole_library": True},
                                handle=device.handle, owner=OWNER)

        review(desktop_catalog, desktop, "The bridge is down.").apply()
        assert exchange(desktop, phone).status == "synced"
        for device in (desktop, phone):
            page = view(device.store, OWNER, SCOPE)
            correct(device.store, device.handle, OWNER, SCOPE, _edit(page, "f1", text="Correction on " + device.name))
        report = exchange(desktop, phone)
        assert report.status == "conflicts"
        conflict, = report.conflicts
        assert "v1-fact-edit" in conflict.path
        versions = {device.name: etag(device.store.read_exact(conflict.path)) for device in (desktop, phone)}
        for device in (desktop, phone):
            page = view(device.store, OWNER, SCOPE)
            assert _rows(page)["f1"]["local"] == "conflicted" and not _rows(page)["f1"]["editable"]
            assert _rows(page)["f2"]["editable"]
            with pytest.raises(ApiRefused, match="local fact changed"):
                correct(device.store, device.handle, OWNER, SCOPE, _edit(page, "f1", text="Replace both."))
        with serve_peer(phone) as server:
            result = resolve_conflict(desktop.store, desktop.authority, PHONE, server.address, conflict.path,
                                      versions[PHONE], versions)
        assert result.status == "resolved"
        assert _rows(view(desktop.store, OWNER, SCOPE))["f1"]["text"] == "Correction on " + PHONE

        review(desktop_catalog, desktop, "Desktop sees a temporary crossing.").apply()
        review(peer_catalog, phone, "Phone sees no crossing.").apply()
        proposed = review(desktop_catalog, desktop, "A new reviewed bridge.")
        assert proposed.preview()
        current = view(desktop.store, OWNER, SCOPE)["selected"]
        path = "/".join(manifest_parts(index_for(ARCHIVE, SCOPE).source))
        snapshot = desktop.store.read_exact(path)
        report = exchange(desktop, phone)
        assert any(item.path == path for item in report.conflicts)
        assert desktop.store.read_exact(path) == snapshot
        held = view(desktop.store, OWNER, SCOPE)
        assert held["conflicted"] and "standing" not in held and current not in held["editions"]
        with pytest.raises(ValueError, match="approved edition"):
            view(desktop.store, OWNER, SCOPE, archived=current)
        with pytest.raises(StaleWrite, match="held revision"):
            proposed.apply()


def test_an_earlier_played_import_keeps_controls_and_does_not_send_facts_to_the_provider(tmp_path):
    env = Env(tmp_path)
    with closing(env.store):
        env.plan().apply()
        root = env.store.root
    secure(root)
    chat = {"chat": str(V1_CHAT)}
    with Device(root, [say("The wind gusts."), say("The reeds sway.")]) as device:
        device("continue", **chat)
        scenario(device, chat["chat"])
        device("post", **chat, text="Can we see the quay?")
        device("generate", **chat, director=True, speakers=[str(MARA)])
        assert len(prompts(device)) == 2
        keep(device, chat["chat"])
    campaign_files = root / "campaigns" / CAMPAIGN_ID
    before = tree_digest(campaign_files)
    secret = "Behind the shutter is a confidential fact."
    _write(env, {"f1": {"text": secret}})
    before_source = tree_digest(env.v1)
    with Device(root, [say("A lamp flickers."), say("The leaves rustle.")]) as device:
        plan_import(device.table.store, env.v1, env.manifest, handle=device.table.owner, owner=device.api.owner,
                    home=env.home, environ={}).apply()
        assert tree_digest(env.v1) == before_source
        assert tree_digest(campaign_files) == before
        app = AppApi(device.api)
        assert _rows(app.call("campaign.imported_facts", ARGS))["f1"]["text"] == secret
        assert not prompts(device)
        device("post", **chat, text="What can we see now?")
        device("generate", **chat, director=True, speakers=[str(MARA)])
        sent = prompts(device)
        assert len(sent) == 2 and sum("You are Mara" in message for message in sent) == 1
        assert all(secret not in message for message in sent)


def test_tagged_filename_lookup_partial_selection_and_same_title_are_scoped(tmp_path, tagged):  # noqa: F811
    env = Env(tmp_path)
    other_id = "another-ledger"
    other_path = f"campaigns/{other_id}"
    alias = f"{CAMPAIGN}/Facts.JSON"
    raw = b'{"f1":{"text":"The archive has a clock."}}'
    with closing(env.store):
        shutil.copytree(env.v1 / CAMPAIGN, env.v1 / other_path)
        write(env.v1, alias, raw)
        write(env.v1, f"{other_path}/facts.json", '{"f1":{"text":"This archive has a bell."}}')
        released = run_tagged(tagged, env, """
import json, sys
from grimoire.store import facts
print(json.dumps(facts.active(sys.argv[2])))
""")
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        primary = app.call("campaign.imported_facts", ARGS)
        other = {**ARGS, "campaign": other_id}
        assert _rows(app.call("campaign.imported_facts", other))["f1"]["text"] == "This archive has a bell."
        assert _rows(primary).get("f1", {}).get("text") == (released[0]["text"] if released else None)
        evidence = app.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": alias})["rows"][0]["uses"]
        assert evidence[0]["status"] == ("verified" if released else "excluded")
        if released:
            exact = app.call("campaign.imported_fact_originals", {**ARGS, "path": alias, "sha256": sha256(raw).hexdigest()})
            assert b64decode(exact["original"]) == raw
        with pytest.raises(ApiRefused, match="exact fact source"):
            app.call("campaign.imported_fact_originals", {**other, "path": alias, "sha256": sha256(raw).hexdigest()})
        previous = primary.get("selected")
        write(env.v1, FACTS, '{"f1":{"text":"The source now has two clocks."}}')
        env.rescan()
        selection = replace(Selection.proposed(env.manifest), skip=frozenset({f"v1:{ARCHIVE}:{CAMPAIGN}/scenes/{SID}.md"}))
        proposal = plan_import(device.table.store, env.v1, env.manifest, selection=selection,
                               handle=device.table.owner, owner=device.api.owner, home=env.home, environ={})
        assert any(row["reason"] == "whole_file_excluded_by_selection" for row in proposal.review()["unresolved"])
        proposal.apply()
        assert app.call("campaign.imported_facts", ARGS).get("selected") == previous


def test_display_fallback_never_matches_a_different_raw_fact_identifier(tmp_path):
    env = Env(tmp_path)
    with closing(env.store):
        def approve(raw):
            write(env.v1, FACTS, raw)
            env.rescan()
            env.plan().apply()
            return view(env.store, OWNER, SCOPE)

        original = approve(br'{"f?":{"text":"Old wall.","status":"retired","superseded_by":"f2"},'
                           br'"f\ud800":{"text":"A distinct unreadable ID."},"f3":{"text":"Steady.","status":"retired",'
                           br'"superseded_by":"f4"},"f4":{"text":"The old replacement."}}')
        first = next(row for row in original["retired"] if row["id"] == "f?")
        assert first["replacement"] is None
        known_target = _rows(original)["f3"]["replacement"]["incarnation"]
        update = approve(br'{"f?":{"text":"Old wall.","status":"retired","superseded_by":"f2"},'
                         br'"f2":{"text":"A new wall."},"f3":{"text":"Steady.","status":"retired",'
                         br'"superseded_by":"f4"},"f4":{"text":"The revised replacement."}}')
        assert _rows(update)["f?"]["replacement"] is None
        assert _rows(view(env.store, OWNER, SCOPE, focus=known_target))["f4"]["text"] == "The revised replacement."
        original_target = view(env.store, OWNER, SCOPE, archived=original["selected"], focus=known_target)
        assert _rows(original_target)["f4"]["text"] == "The old replacement."
        approve(br'{"f\ud800":{"text":"A distinct unreadable ID."},"f2":{"text":"A new wall."}}')
        reused = _rows(approve(b'{"f?":{"text":"New wall after removal."},"f2":{"text":"A new wall."}}'))["f?"]
        assert reused["text"] == "New wall after removal." and not reused["editable"]
        assert "reused_fact_id" in reused["problems"] and "incarnation" not in reused


def test_exact_reapproval_keeps_the_latest_novel_dangling_pointer_witness(tmp_path):
    env = Env(tmp_path)
    with closing(env.store):
        def approve(value):
            _write(env, value)
            env.plan().apply()
            return view(env.store, OWNER, SCOPE)

        earlier = {"f1": {"text": "A quay.", "status": "retired", "superseded_by": "f2"},
                   "f2": {"text": "Two quays."}}
        first = approve(earlier)
        assert _rows(first)["f1"]["replacement"]["id"] == "f2"
        later = {**earlier, "f1": {**earlier["f1"], "superseded_by": "f9"}}
        assert _rows(approve(later))["f1"]["replacement"] is None
        replay = approve(earlier)
        assert replay["selected"] == first["selected"] and _rows(replay)["f1"]["replacement"]["id"] == "f2"
        after = approve({**later, "f9": {"text": "A bridge."}})
        revised = _rows(after)["f1"]
        assert revised["replacement"] is None and "replacement_unverified" in revised["problems"]
        assert len(after["editions"]) == 3
        repeat = env.plan()
        assert all(row["reason"] != "fact_publication_unavailable" for row in repeat.review()["unresolved"])
        repeat.apply()
        assert view(env.store, OWNER, SCOPE)["selected"] == after["selected"]


def test_exact_reapproval_keeps_the_latest_novel_qualified_pointer_witness(tmp_path):
    env = Env(tmp_path)
    with closing(env.store):
        def approve(value):
            _write(env, value)
            env.plan().apply()
            return view(env.store, OWNER, SCOPE)

        earliest = {"f1": {"text": "A quay.", "status": "retired", "superseded_by": "f9"},
                    "f2": {"text": "Two quays."}}
        first = approve(earliest)
        assert _rows(first)["f1"]["replacement"] is None
        revised = {**earliest, "f1": {**earliest["f1"], "superseded_by": "f2"}}
        assert _rows(approve(revised))["f1"]["replacement"]["id"] == "f2"
        verified = {**earliest, "f9": {"text": "A bridge."}}
        before = _rows(approve(verified))
        assert before["f1"]["replacement"]["id"] == "f9"
        replay = approve(earliest)
        assert replay["selected"] == first["selected"] and _rows(replay)["f1"]["replacement"] is None
        fresh = _rows(approve({**verified, "f9": {"text": "A wide bridge."}}))
        assert fresh["f1"]["replacement"] == before["f1"]["replacement"]
