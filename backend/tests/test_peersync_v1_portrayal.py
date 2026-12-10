"""The native field heads of independent offline edits meet on two authenticated peers."""
from contextlib import closing

import pytest

from grimoire.import_v1.catalog import Catalog
from grimoire.peersync import resolve_conflict
from grimoire.store import etag
from grimoire.textapi import ApiRefused
from import_fixtures import ARCHIVE, CAMPAIGN_ID, MARA_DEFAULT_REF, build_two_npc_library
from peersync_helpers import DESKTOP, PHONE, Device, paired, serving
from store_helpers import OWNER
from test_peersync_v1_authored import exchange, owner_api
from v1_fixture import write


def test_distinct_edits_to_one_character_round_trip_offline(tmp_path):
    desktop, phone, _ = paired(tmp_path)
    with closing(desktop), closing(phone):
        source = build_two_npc_library(tmp_path / "legacy")
        folder = "worlds/saltmarch/characters/mara"
        write(source, folder + "/tagline.md", b"A sailor.\r\n")
        write(source, folder + "/voice_anchor.md", "---\nid: needle\n---\nSpeak slowly.")
        home = tmp_path / "catalog"
        home.mkdir()
        catalog = Catalog(desktop.store, home=home, environ={})
        scan = catalog.refresh(source, ARCHIVE)
        plan = catalog.plan(ARCHIVE, scan["generation"], {"whole_library": True}, handle=desktop.handle, owner=OWNER)
        source.rename(tmp_path / "source-offline")
        plan.apply()
        first = exchange(desktop, phone)
        assert first.status == "synced", first.reason
    origin = tmp_path / DESKTOP
    unplugged = tmp_path / "desk-offline"
    origin.rename(unplugged)
    tag = {"ref": str(MARA_DEFAULT_REF), "field": "tagline"}
    anchor = {**tag, "field": "voice_anchor"}
    with closing(Device.reopen(tmp_path, PHONE)) as phone:
        api = owner_api(phone)
        original = api.call("sources.guidance", anchor)
        assert original["nonce"] == "needle"
        api.call("sources.save_guidance", {**anchor, "text": "Answer in a whisper.", "expected": original["etag"]})
    unplugged.rename(origin)
    with closing(Device.reopen(tmp_path, DESKTOP)) as desktop, closing(Device.reopen(tmp_path, PHONE)) as phone:
        desk = owner_api(desktop)
        first = desk.call("sources.guidance", tag)
        desk.call("sources.save_guidance", {**tag, "expected": first["etag"], "text": "A navigator."})
        merged = exchange(phone, desktop)
        assert merged.status == "synced", (merged.reason, merged.conflicts)
        for peer in (phone, desktop):
            api = owner_api(peer)
            assert api.call("sources.guidance", tag)["effective"] == "A navigator."
            changed = api.call("sources.guidance", anchor)
            assert changed["effective"] == "Answer in a whisper."
            assert changed["original"] == original["original"] and changed["nonce"] == "needle"

        versions = {}
        for peer in (desktop, phone):
            api = owner_api(peer)
            current = api.call("sources.guidance", tag)
            api.call("sources.save_guidance", {**tag, "expected": current["etag"], "text": "Sailed from " + peer.name})
        report = exchange(desktop, phone)
        assert report.status == "conflicts"
        assert len(report.conflicts) == 1
        path = report.conflicts[0].path
        for peer in (desktop, phone):
            api = owner_api(peer)
            with pytest.raises(ApiRefused) as refusal:
                api.call("sources.guidance", tag)
            assert refusal.value.reason == "guidance_conflict"
            assert api.call("sources.guidance", anchor)["nonce"] == "needle"
            versions[peer.name] = etag(peer.store.read_exact(path))
        with serving(phone) as server:
            resolved = resolve_conflict(desktop.store, desktop.authority, PHONE, server.address, path,
                                        versions[PHONE], versions)
            assert resolved.status == "resolved", resolved
        for peer in (desktop, phone):
            current = owner_api(peer).call("sources.guidance", tag)
            assert current["effective"] == "Sailed from " + PHONE
            assert current["original"] == first["original"]

        local = {**anchor, "campaign": CAMPAIGN_ID}
        def edit_phone(field, value):
            api = owner_api(phone)
            current = api.call("sources.guidance", field)
            saved = api.call("sources.save_guidance", {**field, "expected": current["etag"], "text": value})
            report = exchange(phone, desktop)
            assert report.status in ("synced", "unchanged"), report
            at_sender = desk.call("sources.guidance", field)
            assert (at_sender["effective"], at_sender["nonce"], at_sender["origin"]) == (
                saved["effective"], saved["nonce"], saved["origin"])
            return at_sender

        same = edit_phone(local, "Answer   in a whisper.")
        assert same["nonce"] == "needle" and same["origin"] == "inherited"
        assert edit_phone(local, "")["origin"] == "disabled"
        edit_phone(anchor, "")
        edit_phone(anchor, "Answer in a whisper.")
        assert desk.call("sources.guidance", local)["origin"] == "disabled"
        restored = edit_phone(local, "Answer in a whisper.")
        assert restored["nonce"] and restored["nonce"] != "needle"
        assert restored["nonce"] != desk.call("sources.guidance", anchor)["nonce"]
        assert desk.call("sources.guidance", anchor)["original"] == original["original"]
