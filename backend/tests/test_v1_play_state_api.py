"""V1's per-actor campaign state stays readable and editable by its owner after unplugging V1."""
import base64

import pytest

from grimoire.app.appapi import AppApi
from grimoire.import_v1.catalog import Catalog
from grimoire.textapi import ApiRefused
from image_fixtures import handle
from import_fixtures import ARCHIVE, CAMPAIGN_ID, Env, MARA_DEFAULT_REF
from scene_fixtures import secure
from store_helpers import OWNER
from textapi_fixtures import Device
from v1_fixture import CAMPAIGN, write

MARA = (b"---\r\nupdated: 2026-01-02T03:04:05Z\r\n---\r\n## Current state\r\nWaiting at the south gate.\r\n\r\n"
        b"## Knows\r\nThe ledger is forged.\r\n\r\n## Suspects\r\nSeraphine took the seal.\r\n")
PC = b"## Current state\nSoaked through.\n\n## Knows\nA hand-written line.\n"
ARGS = {"campaign": CAMPAIGN_ID, "audience": "director"}


def imported(tmp_path, files):
    env = Env(tmp_path)
    for path, raw in files.items():
        write(env.v1, path, raw)
    try:
        catalog = Catalog(env.store, home=env.home, environ={})
        generation = catalog.refresh(env.v1, ARCHIVE)["generation"]
        proposal = catalog.plan(ARCHIVE, generation, {"whole_library": True}, handle=handle(), owner=OWNER)
        env.v1.rename(tmp_path / "offline")
        review = proposal.apply().review
        folder = env.store.root
    finally:
        env.store.close()
    secure(folder)
    actors = {row["v1_ref"]: row["ref"] for row in review["mapping"]["actors"]}
    return folder, actors, review


def test_owner_reads_and_edits_each_actors_own_state(tmp_path):
    folder, actors, review = imported(tmp_path, {
        CAMPAIGN + "/characters/mara/state.md": MARA,
        CAMPAIGN + "/pcs/winifred/play/state.md": PC,
        "worlds/saltmarch/characters/mara/state.md": b"Never read by V1.",
    })
    rows = {r["legacy_id"].split(":", 2)[2]: r for r in review["mapping"]["portrayal_sidecars"] if r["legacy_id"].endswith("state.md")}
    assert {path: (r["status"], r["applicability"], r["reason"]) for path, r in rows.items()} == {
        CAMPAIGN + "/characters/mara/state.md": ("available", "active", "authored text"),
        CAMPAIGN + "/pcs/winifred/play/state.md": ("available", "inactive", "player character")}
    with Device(folder) as device:
        api = AppApi(device.api)
        listed = {row["actor"]: row for row in api.call("chronicle.campaign_states", ARGS)["characters"]}
        assert listed[actors["characters/mara"]]["kind"] == "characters"
        assert listed[actors["pcs/winifred"]] == {"actor": actors["pcs/winifred"], "name": listed[actors["pcs/winifred"]]["name"],
                                                   "kind": "pcs", "status": "ok"}
        mara = {**ARGS, "actor": actors["characters/mara"]}
        opened = api.call("chronicle.campaign_state", mara)
        assert (opened["current_state"], opened["knows"], opened["suspects"]) == (
            "Waiting at the south gate.", "The ledger is forged.", "Seraphine took the seal.")
        assert opened["updated"] == "2026-01-02T03:04:05Z" and opened["use_in_play"] is True
        assert opened["path"] == CAMPAIGN + "/characters/mara/state.md" and base64.b64decode(opened["original"]) == MARA
        pc = api.call("chronicle.campaign_state", {**ARGS, "actor": actors["pcs/winifred"]})
        assert (pc["current_state"], pc["knows"], pc["kind"]) == ("Soaked through.", "A hand-written line.", "pcs")
        assert base64.b64decode(pc["original"]) == PC
        blank = api.call("chronicle.campaign_state", {**ARGS, "actor": actors["characters/seraphine"]})
        assert blank["original"] is None and blank["current_state"] == "" and blank["etag"] is None
        for audience in ("table", "actor"):
            with pytest.raises(ApiRefused):
                api.call("chronicle.campaign_state", {**mara, "audience": audience})
            with pytest.raises(ApiRefused):
                api.call("chronicle.campaign_states", {**ARGS, "audience": audience})
        with pytest.raises(ApiRefused):
            api.call("sources.guidance", {"ref": str(MARA_DEFAULT_REF), "campaign": CAMPAIGN_ID, "field": "state"})
        tricky = {"current_state": "## Knows\nstays in current state", "knows": "one\n## Suspects\nstill knows",
                  "suspects": "", "use_in_play": False}
        saved = api.call("chronicle.save_campaign_state", {**mara, "expected": opened["etag"], **tricky})
        assert {key: saved[key] for key in tricky} == tricky and saved["updated"] == "" and saved["edited"]
        assert base64.b64decode(saved["original"]) == MARA
        with pytest.raises(ApiRefused, match="changed"):
            api.call("chronicle.save_campaign_state", {**mara, "expected": opened["etag"], **tricky})
        with pytest.raises(ApiRefused):
            api.call("chronicle.save_campaign_state", {**mara, "expected": saved["etag"], **tricky, "knows": 3})
        first = api.call("chronicle.save_campaign_state", {
            **ARGS, "actor": actors["characters/seraphine"], "expected": None, "current_state": "New here.", "knows": "",
            "suspects": "", "use_in_play": True})
        assert first["current_state"] == "New here." and first["original"] is None and first["etag"]
