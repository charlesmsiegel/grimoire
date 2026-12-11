"""Imported character state on two authenticated peers: cold read, offline edits, a kept-both conflict."""
import base64
from contextlib import closing

import pytest

from grimoire.import_v1.catalog import Catalog
from grimoire.peersync import resolve_conflict
from grimoire.store import etag
from grimoire.textapi import ApiRefused
from import_fixtures import ARCHIVE, CAMPAIGN_ID, build_two_npc_library
from peersync_helpers import DESKTOP, PHONE, Device, paired, serving
from scene_fixtures import MARA, SERAPHINE, WINIFRED
from store_helpers import OWNER
from test_peersync_v1_authored import exchange
from v1_fixture import CAMPAIGN, write

RAW = b"## Current state\r\nAt the gate.\r\n\r\n## Knows\r\nThe ledger is forged.\r\n"
ARGS = {"campaign": CAMPAIGN_ID, "audience": "director"}


class owner_api:
    """The campaign page's three state operations against one peer's own library."""

    def __init__(self, device):
        self.device = device

    def call(self, op, args):
        from grimoire.core.identity import InstanceRef
        from grimoire.import_v1 import play_state

        store, handle = self.device.store, self.device.handle
        if op == "chronicle.campaign_states":
            return {"characters": play_state.directory(store, OWNER, args["campaign"])}
        edit = None
        if op == "chronicle.save_campaign_state":
            edit = args["expected"], {key: args[key] for key in ("current_state", "knows", "suspects", "use_in_play")}
        return play_state.view(store, handle, OWNER, args["campaign"], InstanceRef.parse(args["actor"]), edit=edit)


def save(api, actor, **fields):
    args = {**ARGS, "actor": str(actor)}
    current = api.call("chronicle.campaign_state", args)
    values = {key: current[key] for key in ("current_state", "knows", "suspects", "use_in_play")}
    return api.call("chronicle.save_campaign_state", {**args, "expected": current["etag"], **values, **fields})


def read(api, actor):
    return api.call("chronicle.campaign_state", {**ARGS, "actor": str(actor)})


def test_state_reaches_a_cold_peer_and_divergent_edits_are_both_kept(tmp_path):
    desktop, phone, _ = paired(tmp_path)
    with closing(desktop), closing(phone):
        source = build_two_npc_library(tmp_path / "legacy")
        write(source, CAMPAIGN + "/characters/mara/state.md", RAW)
        write(source, CAMPAIGN + "/pcs/winifred/play/state.md", "Soaked.")
        home = tmp_path / "catalog"
        home.mkdir()
        catalog = Catalog(desktop.store, home=home, environ={})
        scan = catalog.refresh(source, ARCHIVE)
        plan = catalog.plan(ARCHIVE, scan["generation"], {"whole_library": True}, handle=desktop.handle, owner=OWNER)
        source.rename(tmp_path / "source-offline")
        plan.apply()
        save(owner_api(desktop), SERAPHINE, current_state="Native only.")  # no V1 file behind this one
        assert exchange(desktop, phone).status == "synced"
    origin, unplugged = tmp_path / DESKTOP, tmp_path / "desk-offline"
    origin.rename(unplugged)
    with closing(Device.reopen(tmp_path, PHONE)) as phone:  # sender and V1 both offline
        api = owner_api(phone)
        cold = read(api, MARA)
        assert (cold["current_state"], cold["knows"]) == ("At the gate.", "The ledger is forged.")
        assert base64.b64decode(cold["original"]) == RAW
        assert read(api, WINIFRED)["current_state"] == "Soaked."
        native = read(api, SERAPHINE)
        assert native["current_state"] == "Native only." and native["original"] is None
        save(api, MARA, knows="The ledger is forged, and Mara can prove it.", use_in_play=False)
    unplugged.rename(origin)
    with closing(Device.reopen(tmp_path, DESKTOP)) as desktop, closing(Device.reopen(tmp_path, PHONE)) as phone:
        desk = owner_api(desktop)
        save(desk, WINIFRED, current_state="Dry again.")  # a different actor: no conflict
        merged = exchange(phone, desktop)
        assert merged.status == "synced", (merged.reason, merged.conflicts)
        for peer in (phone, desktop):
            api = owner_api(peer)
            mara = read(api, MARA)
            assert mara["knows"].endswith("can prove it.") and mara["use_in_play"] is False
            assert base64.b64decode(mara["original"]) == RAW
            assert read(api, WINIFRED)["current_state"] == "Dry again."
        for peer in (desktop, phone):
            save(owner_api(peer), MARA, current_state="Edited on " + peer.name)
        report = exchange(desktop, phone)
        assert report.status == "conflicts" and len(report.conflicts) == 1
        path = report.conflicts[0].path
        versions = {}
        for peer in (desktop, phone):
            api = owner_api(peer)
            with pytest.raises(ApiRefused) as refusal:
                read(api, MARA)
            assert refusal.value.reason == "guidance_conflict"
            with pytest.raises(ApiRefused):
                api.call("chronicle.save_campaign_state", {**ARGS, "actor": str(MARA), "expected": None,
                         "current_state": "x", "knows": "", "suspects": "", "use_in_play": True})
            listed = {r["actor"]: r["status"] for r in api.call("chronicle.campaign_states", ARGS)["characters"]}
            assert listed[str(MARA)] == "unavailable:guidance_conflict" and listed[str(WINIFRED)] == "ok"
            assert read(api, WINIFRED)["current_state"] == "Dry again."
            versions[peer.name] = etag(peer.store.read_exact(path))
        with serving(phone) as server:
            resolved = resolve_conflict(desktop.store, desktop.authority, PHONE, server.address, path,
                                        versions[PHONE], versions)
            assert resolved.status == "resolved", resolved
        for peer in (desktop, phone):
            assert read(owner_api(peer), MARA)["current_state"] == "Edited on " + PHONE
