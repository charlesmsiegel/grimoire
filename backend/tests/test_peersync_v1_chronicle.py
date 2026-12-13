"""Admitted canonical Chronicle rows and exact source custody survive paired transfer."""
from contextlib import closing

import pytest
from grimoire.app.appapi import AppApi
from grimoire.core.identity import ScopeRef, SourceRef
from grimoire.import_v1.catalog import Catalog
from grimoire.import_v1.chronicle_records import campaign_index
from grimoire.import_v1.chronicle_view import read_admission
from grimoire.scene_material import SourceFile, file_descriptors
from grimoire.store.layout import definition_parts
from grimoire.textapi import ApiRefused
from import_fixtures import ARCHIVE, CAMPAIGN_ID, build_two_npc_library
from peersync_helpers import DESKTOP, PHONE, Device, paired
from store_helpers import OWNER
from test_peersync_v1_authored import exchange
from test_v1_chronicle_release import ARGS, RECAP, chronicle_source
from textapi_fixtures import Device as AppDevice
from v1_fixture import SID, write


def test_first_exchange_can_open_chronicle_when_sender_has_lost_the_raw_chunk(tmp_path):
    desktop, phone, _ = paired(tmp_path)
    with closing(desktop), closing(phone):
        source = build_two_npc_library(tmp_path / "v1")
        chronicle_source(source)
        home = tmp_path / "review"
        home.mkdir()
        catalog = Catalog(desktop.store, home=home, environ={})
        inventory = catalog.refresh(source, ARCHIVE)
        plan = catalog.plan(ARCHIVE, inventory["generation"], {"whole_library": True}, handle=desktop.handle, owner=OWNER)
        plan.apply()
        scope = ScopeRef(CAMPAIGN_ID)
        admission = read_admission(desktop.store, OWNER, ARCHIVE, scope, "the-drowned-ledger")
        raw = SourceFile(ARCHIVE, str(scope), **admission["timeline_source"])
        envelope = desktop.store.check_definition(raw.pin).envelope
        chunk = SourceRef.parse(file_descriptors(raw.pin, envelope)[0]["ref"])
        desktop.store.root.joinpath(*definition_parts(chunk)).unlink()
        exchange(desktop, phone)
    with AppDevice(tmp_path / PHONE, runtime=False) as device:
        app = AppApi(device.api)
        shown = app.call("chronicle.imported_history", {**ARGS, "query": "brass compass"})
        assert shown["matches"]["total"] == 2
        with pytest.raises(ApiRefused):
            app.call("chronicle.imported_original", {**ARGS, "family": "search_timeline_source"})


def test_cold_peer_reads_and_corrects_recaps_with_or_without_the_raw_download(tmp_path):
    desktop, phone, _ = paired(tmp_path)
    with closing(desktop), closing(phone):
        source = build_two_npc_library(tmp_path / "v1")
        chronicle_source(source)
        home = tmp_path / "review"
        home.mkdir()
        catalog = Catalog(desktop.store, home=home, environ={})
        inventory = catalog.refresh(source, ARCHIVE)
        plan = catalog.plan(ARCHIVE, inventory["generation"], {"whole_library": True}, handle=desktop.handle, owner=OWNER)
        source.rename(tmp_path / "v1-offline")
        plan.apply()
        report = exchange(desktop, phone)
        assert report.status == "synced", report

    with AppDevice(tmp_path / PHONE, runtime=False) as device:
        app = AppApi(device.api)
        history = app.call("chronicle.imported_history", {**ARGS, "query": "brass compass"})
        assert history["matches"]["total"] == 2
        recap = next(row for row in history["recaps"] if row["id"] == SID)
        changed = app.call("chronicle.correct_imported_recap", {
            **ARGS, "scene": SID, "expected": recap["expected"], "date": "Autumn 13",
        })
        assert changed["current"]["date"] == "Autumn 13"
        assert changed["original"]["date"] == RECAP[SID]["date"]

    with closing(Device.reopen(tmp_path, DESKTOP)) as desktop, closing(Device.reopen(tmp_path, PHONE)) as phone:
        assert exchange(phone, desktop).status == "synced"

    for folder, date in ((DESKTOP, "Autumn 14"), (PHONE, "Autumn 15")):
        with AppDevice(tmp_path / folder, runtime=False) as device:
            app = AppApi(device.api)
            recap = app.call("chronicle.imported_history", ARGS)["recaps"][-1]
            assert recap["current"]["date"] == "Autumn 13"
            app.call("chronicle.correct_imported_recap", {**ARGS, "scene": SID, "expected": recap["expected"], "date": date})

    with closing(Device.reopen(tmp_path, DESKTOP)) as desktop, closing(Device.reopen(tmp_path, PHONE)) as phone:
        report = exchange(phone, desktop)
        assert report.conflicts

    with AppDevice(tmp_path / DESKTOP, runtime=False) as device:
        app = AppApi(device.api)
        history = app.call("chronicle.imported_history", ARGS)
        recap = history["recaps"][-1]
        assert recap["current"]["date"] == "Autumn 14" and recap["conflicted"]
        with pytest.raises(ApiRefused) as conflict:
            app.call("chronicle.correct_imported_recap", {**ARGS, "scene": SID,
                                                        "expected": recap["expected"], "date": "Autumn 16"})
        assert conflict.value.reason == "chronicle_recap_unavailable"
        scope = ScopeRef(CAMPAIGN_ID)
        store = device.api.store
        admission = read_admission(store, OWNER, ARCHIVE, scope, "the-drowned-ledger")
        assert campaign_index(ARCHIVE, scope).source == SourceRef.parse(admission["timeline"]).source
        raw = SourceFile(ARCHIVE, str(scope), **history["timeline_source"])
        file = store.check_definition(raw.pin).envelope
        first = SourceRef.parse(file_descriptors(raw.pin, file)[0]["ref"])
        store.root.joinpath(*definition_parts(first)).unlink()
        assert app.call("chronicle.imported_history", {**ARGS, "query": "brass compass"})["matches"]["total"] == 2
        with pytest.raises(ApiRefused) as unavailable:
            app.call("chronicle.imported_original", {**ARGS, "family": "search_timeline_source"})
        assert unavailable.value.reason == "chronicle_original_unavailable"

        edition = store.check_definition(SourceRef.parse(admission["timeline"])).envelope
        page = SourceRef.parse(edition.payload["pages"][0]["ref"])
        store.root.joinpath(*definition_parts(page)).unlink()
        partial = app.call("chronicle.imported_history", {**ARGS, "query": "brass compass"})
        assert partial["unavailable"] == ["timeline.md"]
        assert [row["kind"] for row in partial["matches"]["rows"]] == ["chronicle"]


def test_a_peer_does_not_advance_the_timeline_to_an_edition_missing_a_typed_page(tmp_path):
    from test_v1_chronicle_release import TIMELINE

    desktop, phone, _ = paired(tmp_path)
    with closing(desktop), closing(phone):
        source = build_two_npc_library(tmp_path / "v1")
        chronicle_source(source)
        home = tmp_path / "review"
        home.mkdir()
        catalog = Catalog(desktop.store, home=home, environ={})

        def migrate():
            inventory = catalog.refresh(source, ARCHIVE)
            plan = catalog.plan(ARCHIVE, inventory["generation"], {"whole_library": True}, handle=desktop.handle, owner=OWNER)
            plan.apply()

        migrate()
        assert exchange(desktop, phone).status == "synced"
        scope, campaign = ScopeRef(CAMPAIGN_ID), "the-drowned-ledger"
        prior = read_admission(phone.store, OWNER, ARCHIVE, scope, campaign)["timeline"]
        write(source, TIMELINE, "- A different timeline entry.\n")
        migrate()
        current = read_admission(desktop.store, OWNER, ARCHIVE, scope, campaign)["timeline"]
        assert prior != current
        edition = desktop.store.check_definition(SourceRef.parse(current)).envelope
        page = SourceRef.parse(edition.payload["pages"][0]["ref"])
        desktop.store.root.joinpath(*definition_parts(page)).unlink()
        exchange(desktop, phone)
        assert read_admission(phone.store, OWNER, ARCHIVE, scope, campaign)["timeline"] == prior
