"""Reviewed relationship families through authenticated sync and interrupted apply."""
from contextlib import closing
from pathlib import Path

import pytest
from grimoire.app.appapi import AppApi
from grimoire.core.identity import ScopeRef, SourceRef
from grimoire.import_v1 import read_receipts
from grimoire.import_v1.catalog import Catalog
from grimoire.import_v1.relationship_records import HISTORY as HISTORY_FAMILY, family_ref, proof_ref
from grimoire.import_v1.relationship_view import admission, view
from grimoire.scene_material import SourceFile, file_descriptors
from grimoire.store import LibraryStore, PendingRecovery
from grimoire.store.layout import definition_parts, manifest_parts
from grimoire.textapi import ApiRefused
from import_fixtures import ARCHIVE, CAMPAIGN_ID, build_two_npc_library
from peersync_helpers import DESKTOP, PHONE, Device, paired
from review_fixtures import Desk, secured
from scene_fixtures import V1_CHAT
from store_helpers import OWNER
from test_peersync_v1_authored import exchange
from test_v1_relationship_standing import ARGS, CHANGES, HISTORY, STANDING, _edit, _standing, relationships_source
from textapi_fixtures import Device as AppDevice
from v1_fixture import tree_digest

SCOPE = ScopeRef(CAMPAIGN_ID)
LEGACY_CAMPAIGN = "the-drowned-ledger"


def _migrate(tmp_path, desktop):
    source = build_two_npc_library(tmp_path / "v1")
    relationships_source(source)
    home = tmp_path / "review"
    home.mkdir()
    catalog = Catalog(desktop.store, home=home, environ={})
    inventory = catalog.refresh(source, ARCHIVE)
    plan = catalog.plan(ARCHIVE, inventory["generation"], {"whole_library": True}, handle=desktop.handle, owner=OWNER)
    source.rename(tmp_path / "offline")
    plan.apply()


def test_cold_receiver_offline_edits_and_competing_revisions_keep_both(tmp_path):
    desktop, phone, _ = paired(tmp_path)
    with closing(desktop), closing(phone):
        _migrate(tmp_path, desktop)
        assert exchange(desktop, phone).status == "synced"
    for name in (PHONE, DESKTOP):
        with AppDevice(tmp_path / name, runtime=False) as device:
            app = AppApi(device.api)
            feeling = _standing(app)[0]
            assert not feeling["editable"]
            history = app.call("campaign.imported_relationships", ARGS)["history"]["rows"]
            assert [row["id"] for row in history] == ["rh2", "rh1"]
            device("continue", chat=str(V1_CHAT))
            if name == PHONE:
                _edit(app, _standing(app)[0], note="Written offline on the receiver.")
    with closing(Device.reopen(tmp_path, DESKTOP)) as desktop, closing(Device.reopen(tmp_path, PHONE)) as phone:
        assert exchange(phone, desktop).status == "synced"
    for name in (PHONE, DESKTOP):
        with AppDevice(tmp_path / name, runtime=False) as device:
            app = AppApi(device.api)
            feeling = _standing(app)[0]
            assert feeling["note"] == "Written offline on the receiver."
            _edit(app, feeling, note="Another offline edit on " + name)
    with closing(Device.reopen(tmp_path, DESKTOP)) as desktop, closing(Device.reopen(tmp_path, PHONE)) as phone:
        report = exchange(desktop, phone)
        assert report.status == "conflicts" and len(report.conflicts) == 1
    for name in (PHONE, DESKTOP):
        with AppDevice(tmp_path / name, runtime=False) as device:
            app = AppApi(device.api)
            feeling = _standing(app)[0]
            assert feeling["conflicted"] and not feeling["editable"]
            assert feeling["note"] == "Another offline edit on " + name
            with pytest.raises(ApiRefused) as refused:
                _edit(app, feeling, note="This would overwrite a held edit.")
            assert refused.value.reason == "relationship_conflict"


def test_cold_sync_separates_source_bytes_typed_page_and_family_approval(tmp_path):
    desktop, phone, _ = paired(tmp_path)
    with closing(desktop), closing(phone):
        _migrate(tmp_path, desktop)
        store = desktop.store
        current, _ = admission(store, OWNER, ARCHIVE, SCOPE, LEGACY_CAMPAIGN, HISTORY_FAMILY)
        raw = SourceFile(ARCHIVE, str(SCOPE), **current["source"])
        descriptor = file_descriptors(raw.pin, store.check_definition(raw.pin).envelope)[0]
        store.root.joinpath(*definition_parts(SourceRef.parse(descriptor["ref"]))).unlink()
        exchange(desktop, phone)
    with AppDevice(tmp_path / PHONE, runtime=False) as device:
        app = AppApi(device.api)
        shown = app.call("campaign.imported_relationships", ARGS)
        assert len(shown["history"]["rows"]) == len(CHANGES["entries"])
        assert len(shown["standing"]["rows"]) == 3
        edition = next(file for file in shown["editions"] if file["path"] == HISTORY)
        with pytest.raises(ApiRefused) as refused:
            app.call("campaign.imported_relationship_original", {**ARGS, "path": HISTORY, "sha256": edition["sha256"]})
        assert refused.value.reason == "relationship_original_unavailable"
        store = device.api.store
        page = SourceRef.parse(current["pages"][0]["ref"])
        store.root.joinpath(*definition_parts(page)).unlink()
        gap = app.call("campaign.imported_relationships", ARGS)
        assert gap["history"]["unavailable"] == [1]
        assert len(gap["standing"]["rows"]) == 3
        proof = proof_ref(family_ref(ARCHIVE, SCOPE, HISTORY_FAMILY))
        source = store.read_source(proof.source).manifest
        pin = proof.at(source.heads[f"{proof.kind}/{proof.entity_id}"])
        store.root.joinpath(*definition_parts(pin)).unlink()
        held = app.call("campaign.imported_relationships", ARGS)
        assert held["history"]["unavailable"] == ["current admission"]
        assert len(held["standing"]["rows"]) == 3
        standing_file = next(file for file in held["editions"] if file["path"] == STANDING)
        assert app.call("campaign.imported_relationship_original", {
            **ARGS, "path": STANDING, "sha256": standing_file["sha256"],
        })["original"]


def test_interrupted_relationship_apply_recovers_one_admitted_history(tmp_path, monkeypatch):
    source = build_two_npc_library(tmp_path / "v1")
    relationships_source(source)
    before = tree_digest(source)
    root = secured(tmp_path / "lib")
    path = root.joinpath(*manifest_parts(family_ref(ARCHIVE, SCOPE, HISTORY_FAMILY).source))
    with Desk(root, home=tmp_path) as desk:
        inventory = desk("v1.catalog_refresh", archive_id=ARCHIVE, source=str(source))
        preview = desk("v1.catalog_preview", archive_id=ARCHIVE, generation=inventory["generation"],
                       selection={"whole_library": True})
        approval = {"proposal": preview["proposal"], "digest": preview["digest"]}
        ops = desk.store._access.ops
        replace = ops.replace

        class Interrupted(BaseException):
            pass

        def interrupt(before, after):
            replace(before, after)
            if Path(before).name.startswith("rec") and Path(after) == path:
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
        history = view(desk.store, OWNER, SCOPE)["history"]["rows"]
        assert [row["id"] for row in history] == ["rh2", "rh1"]
    assert tree_digest(source) == before
