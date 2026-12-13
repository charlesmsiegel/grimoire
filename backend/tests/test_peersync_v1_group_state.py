"""Group state retains reviewed custody during concurrent editing and recovery."""
from contextlib import closing

import pytest
from grimoire.core.identity import SourceRef
from grimoire.import_v1 import group_state, read_receipts
from grimoire.import_v1.catalog import Catalog
from grimoire.peersync import resolve_conflict
from grimoire.store import etag
from grimoire.store.layout import definition_parts
from grimoire.textapi import ApiRefused
from import_fixtures import ARCHIVE, CAMPAIGN_ID, build_two_npc_library
from peersync_helpers import PHONE, paired, serving
from store_helpers import OWNER
from test_peersync_v1_authored import exchange
from test_v1_group_state_release import add_groups


def read(device):
    groups = group_state.directory(device.store, OWNER, CAMPAIGN_ID)
    group = next(row for row in groups if row["id"] == "tide-wardens")
    return group_state.view(device.store, device.handle, OWNER, CAMPAIGN_ID, SourceRef.parse(group["ref"]))


def test_concurrent_group_state_edits_keep_both_versions(tmp_path):
    desktop, peer, _ = paired(tmp_path)
    with closing(desktop), closing(peer):
        source = build_two_npc_library(tmp_path / "v1")
        add_groups(source)
        home = tmp_path / "catalog"
        home.mkdir()
        catalog = Catalog(desktop.store, home=home, environ={})
        generation = catalog.refresh(source, ARCHIVE)["generation"]
        catalog.plan(ARCHIVE, generation, {"whole_library": True}, handle=desktop.handle, owner=OWNER).apply()
        source.rename(tmp_path / "offline")
        assert exchange(desktop, peer).status == "synced"
        for device in (desktop, peer):
            state = read(device)
            group = next(row for row in group_state.directory(device.store, OWNER, CAMPAIGN_ID)
                         if row["id"] == "tide-wardens")
            fields = {key: state[key] for key in group_state.LABELS}
            group_state.view(device.store, device.handle, OWNER, CAMPAIGN_ID, SourceRef.parse(group["ref"]),
                             edit=(state["etag"], {**fields, "goals": "Edited on " + device.name}))
        report = exchange(desktop, peer)
        assert report.status == "conflicts" and len(report.conflicts) == 1
        conflict = report.conflicts[0].path
        versions = {}
        for device in (desktop, peer):
            versions[device.name] = etag(device.store.read_exact(conflict))
            with pytest.raises(ApiRefused) as refused:
                read(device)
            assert refused.value.reason == "guidance_conflict"
        with serving(peer) as server:
            result = resolve_conflict(desktop.store, desktop.authority, PHONE, server.address, conflict,
                                      versions[PHONE], versions)
        assert result.status == "resolved"
        assert read(desktop)["goals"] == read(peer)["goals"] == "Edited on " + PHONE
        receipt = read_receipts(peer.store, ARCHIVE)
        original_pin = next(SourceRef.parse(row["ref"]) for row in receipt.mapping["portrayal_sidecars"]
                            if row["legacy_id"].endswith("tide-wardens/state.md"))
        first = peer.store.check_definition(original_pin).envelope.payload["original"]["chunks"][0]
        peer.store.root.joinpath(*definition_parts(SourceRef.parse(first))).unlink()
        with pytest.raises(ApiRefused, match="cannot be verified"):
            read(peer)
        assert read(desktop)["goals"] == "Edited on " + PHONE
