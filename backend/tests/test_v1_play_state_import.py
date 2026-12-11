"""Reviewed import, re-import and file evidence for V1 campaign play state."""
import base64

from grimoire.app.appapi import AppApi
from grimoire.import_v1.catalog import Catalog
from import_fixtures import ARCHIVE, CAMPAIGN_ID, Env
from scene_fixtures import MARA, secure
from store_helpers import OWNER
from textapi_fixtures import Device
from v1_fixture import CAMPAIGN, write

NPC = CAMPAIGN + "/characters/mara/state.md"
PC = CAMPAIGN + "/pcs/winifred/play/state.md"
GHOST = CAMPAIGN + "/characters/nobody/state.md"
BAD = CAMPAIGN + "/characters/seraphine/state.md"
ARGS = {"campaign": CAMPAIGN_ID, "audience": "director", "actor": str(MARA)}


def rows(review):
    return {r["legacy_id"].split(":", 2)[2]: r for r in review["mapping"].get("portrayal_sidecars", ())
            if r["legacy_id"].endswith("/state.md")}


def state_paths(env):
    return sorted(path for path in env.v2() if "guidance" in path)


def test_review_reports_every_file_and_a_rerun_writes_nothing(tmp_path):
    env = Env(tmp_path)
    write(env.v1, NPC, "## Current state\n\n## Knows\n")  # headings only: nothing to say in play
    write(env.v1, PC, "Soaked.")
    write(env.v1, GHOST, b"Kept for the owner.\r\n")
    write(env.v1, BAD, b"\xff\xfe not text")
    try:
        env.rescan()
        plan = env.plan()
        review = plan.review()
        found = rows(review)
        assert {path: (r["status"], r["applicability"], r["reason"]) for path, r in found.items()} == {
            NPC: ("available", "inactive", "blank"), PC: ("available", "inactive", "player character"),
            GHOST: ("unattached", "retained", "unattached actor"), BAD: ("malformed", "retained", "malformed text")}
        reasons = {(r["legacy_id"].split(":", 2)[2], r["reason"]) for r in review["unresolved"]}
        assert {(GHOST, "sidecar_unattached"), (BAD, "sidecar_malformed")} <= reasons
        coverage = review["file_coverage"]
        uses = {path: {u["operation"]: (u["status"], u.get("reason")) for u in coverage[path]["uses"]} for path in found}
        assert uses[NPC] == uses[PC] == {"read_play_state": ("planned", None), "read_original": ("planned", None)}
        assert uses[GHOST] == {"read_play_state": ("pending", "sidecar_unattached"), "read_original": ("planned", None)}
        assert uses[BAD] == {"read_play_state": ("pending", "sidecar_malformed"), "read_original": ("planned", None)}
        plan.apply()
        before = env.v2()
        again = env.plan()
        assert not again.preview() and rows(again.review()) == found
        again.apply()
        assert env.v2() == before
        folder = env.store.root
    finally:
        env.store.close()
    secure(folder)
    with Device(folder) as device:
        api = AppApi(device.api)
        for path, raw in ((GHOST, b"Kept for the owner.\r\n"), (BAD, b"\xff\xfe not text")):
            kept = api.call("sources.guidance_original", {"legacy_id": found[path]["legacy_id"], "ref": found[path]["ref"]})
            assert base64.b64decode(kept["bytes"]) == raw
        for path in (NPC, PC, GHOST, BAD):
            page = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": path})
            outcome = {u["operation"]: u["status"] for u in page["rows"][0]["uses"]}
            assert outcome["read_original"] == "verified"
            assert outcome["read_play_state"] == ("verified" if path in (NPC, PC) else "pending")
        listed = {r["name"]: r["status"] for r in api.call("chronicle.campaign_states", {
            "campaign": CAMPAIGN_ID, "audience": "director"})["characters"]}
        assert listed["Seraphine"] == "unavailable:unverified" and listed["Mara"] == "ok"


def test_a_changed_v1_file_never_replaces_the_reviewed_state(tmp_path):
    env = Env(tmp_path)
    write(env.v1, NPC, "First.")
    env.rescan()
    first = rows(env.plan().apply().review)[NPC]
    root = env.store.root
    env.store.close()
    secure(root)
    with Device(root) as device:
        api = AppApi(device.api)
        catalog = Catalog(device.api.store, home=env.home, environ={})

        def reimport(text):
            write(env.v1, NPC, text)
            scan = catalog.refresh(env.v1, ARCHIVE)
            plan = catalog.plan(ARCHIVE, scan["generation"], {"whole_library": True},
                                handle=device.api.owner_handle, owner=OWNER)
            review = plan.review() if callable(plan.review) else plan.review
            plan.apply()
            return review

        review = reimport("Second.")
        assert any(r["reason"] == "entity_has_revision" and r["legacy_id"].endswith(NPC) for r in review["unresolved"])
        assert [u["reason"] for u in review["file_coverage"][NPC]["uses"]] == ["source_changed", "source_changed"]
        opened = api.call("chronicle.campaign_state", ARGS)
        assert opened["current_state"] == "First." and base64.b64decode(opened["original"]) == b"First."
        saved = api.call("chronicle.save_campaign_state", {**ARGS, "expected": opened["etag"], "current_state": "Mine.",
                                                           "knows": "", "suspects": "", "use_in_play": True})
        reimport("Third.")
        current = api.call("chronicle.campaign_state", ARGS)
        assert current["current_state"] == "Mine." and current["etag"] == saved["etag"]
        kept = api.call("sources.guidance_original", {"legacy_id": first["legacy_id"], "ref": first["ref"]})
        assert base64.b64decode(kept["bytes"]) == b"First."
