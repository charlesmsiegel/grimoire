"""Journal custody, page gaps and publication recovery on paired synthetic libraries."""
from contextlib import closing
from pathlib import Path

import pytest
from grimoire.app.appapi import AppApi
from grimoire.core.identity import ScopeRef, SourceRef
from grimoire.import_v1 import read_receipts
from grimoire.import_v1.catalog import Catalog
from grimoire.import_v1.journal_records import FAMILY, address, proof_of
from grimoire.import_v1.journal_view import identity, read_index, view
from grimoire.scene_material import SourceFile, file_descriptors
from grimoire.store import LibraryStore, PendingRecovery, StaleWrite
from grimoire.store.layout import definition_parts, manifest_parts
from grimoire.textapi import ApiRefused
from import_fixtures import ARCHIVE, CAMPAIGN_ID, build_two_npc_library
from peersync_helpers import PHONE, paired
from review_fixtures import Desk, secured
from store_helpers import OWNER
from test_peersync_v1_authored import exchange
from test_v1_journal_transfer import ARGS, JOURNAL, journal_source
from textapi_fixtures import Device as AppDevice
from v1_fixture import tree_digest

SCOPE = ScopeRef(CAMPAIGN_ID)
INDEX = address(ARCHIVE, SCOPE)


def _catalog(tmp_path, device, site):
    home = tmp_path / site
    home.mkdir()
    return Catalog(device.store, home=home, environ={})


def _plan(catalog, source, device):
    info = catalog.refresh(source, ARCHIVE)
    return catalog.plan(ARCHIVE, info["generation"], {"whole_library": True}, handle=device.handle, owner=OWNER)


def test_cold_journal_reads_without_raw_and_preserves_newest_missing_page_slots(tmp_path):
    desktop, phone, _ = paired(tmp_path)
    with closing(desktop), closing(phone):
        source = build_two_npc_library(tmp_path / "v1")
        journal_source(source, rows=128, extra=" Quiet detail." * 150)
        plan = _plan(_catalog(tmp_path, desktop, "review"), source, desktop)
        source.rename(tmp_path / "offline")
        plan.apply()
        selected = view(desktop.store, OWNER, SCOPE)["selected"]
        data = view(desktop.store, OWNER, SCOPE)["source"]
        raw = SourceFile(ARCHIVE, str(SCOPE), JOURNAL, FAMILY, data["sha256"], data["size"])
        descriptor = file_descriptors(raw.pin, desktop.store.check_definition(raw.pin).envelope)[0]
        desktop.store.root.joinpath(*definition_parts(SourceRef.parse(descriptor["ref"]))).unlink()
        exchange(desktop, phone)

    with AppDevice(tmp_path / PHONE, runtime=False) as device:
        app = AppApi(device.api)
        start = app.call("chronicle.imported_journal", ARGS)
        assert len(start["rows"]) == 100 and start["selected"] == selected
        with pytest.raises(ApiRefused) as refused:
            app.call("chronicle.imported_journal_original", {**ARGS, "path": JOURNAL, "sha256": data["sha256"]})
        assert refused.value.reason == "journal_original_unavailable"
        store = device.api.store
        admitted, source = read_index(store, OWNER, INDEX, identity(ARCHIVE, SCOPE, CAMPAIGN_ID))
        record = admitted["current"]
        pin = SourceRef(INDEX.source, "edition", record["entity"], record["revision"])
        native = store.check_definition(pin).envelope.payload
        latest = native["pages"][-1]
        store.root.joinpath(*definition_parts(SourceRef.parse(latest["ref"]))).unlink()
        gap = app.call("chronicle.imported_journal", ARGS)
        assert gap["gaps"] == [[latest["first"], latest["last"]]]
        assert min(row["slot"] for row in gap["rows"]) == 29
        assert max(row["slot"] for row in gap["rows"]) == latest["first"] - 1
        assert 100 - len(gap["rows"]) == latest["last"] - latest["first"] + 1
        proof = proof_of(INDEX)
        pin = proof.at(source.manifest.heads[f"{proof.kind}/{proof.entity_id}"])
        store.root.joinpath(*definition_parts(pin)).unlink()
        with pytest.raises(ApiRefused) as refused:
            app.call("chronicle.imported_journal", ARGS)
        assert refused.value.reason == "journal_unavailable"


def test_a_kept_competitor_after_preview_holds_journal_even_with_unchanged_local_head(tmp_path):
    desktop, phone, _ = paired(tmp_path)
    with closing(desktop), closing(phone):
        source = build_two_npc_library(tmp_path / "source")
        primary = _catalog(tmp_path, desktop, "primary-review")
        other = _catalog(tmp_path, phone, "other-review")
        journal_source(source, rows=3)
        _plan(primary, source, desktop).apply()
        assert exchange(desktop, phone).status == "synced"

        journal_source(source, rows=3, value="Desktop journal change.")
        _plan(primary, source, desktop).apply()
        journal_source(source, rows=3, value="Phone journal change.")
        _plan(other, source, phone).apply()

        journal_source(source, rows=3, value="New proposal awaiting approval.")
        proposed = _plan(primary, source, desktop)
        assert proposed.preview()
        unheld = view(desktop.store, OWNER, SCOPE)["selected"]
        path = "/".join(manifest_parts(INDEX.source))
        current = desktop.store.read_exact(path)
        report = exchange(desktop, phone)
        assert any(conflict.path == path for conflict in report.conflicts)
        assert desktop.store.read_exact(path) == current
        held = view(desktop.store, OWNER, SCOPE)
        assert held["conflicted"] and "rows" not in held and unheld not in held["editions"]
        with pytest.raises(ValueError, match="approved archived journal"):
            view(desktop.store, OWNER, SCOPE, archive_edition=unheld)
        earlier, = held["editions"]
        assert view(desktop.store, OWNER, SCOPE, archive_edition=earlier)["rows"]
        with pytest.raises(StaleWrite, match="held revision"):
            proposed.apply()


def test_interrupted_journal_selector_recovers_one_approval(tmp_path, monkeypatch):
    source = build_two_npc_library(tmp_path / "v1")
    journal_source(source, rows=2)
    before = tree_digest(source)
    root = secured(tmp_path / "lib")
    selector = root.joinpath(*manifest_parts(INDEX.source))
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
        assert len(shown["editions"]) == 1 and [row["id"] for row in shown["rows"]] == ["j2", "j1"]
    assert tree_digest(source) == before
