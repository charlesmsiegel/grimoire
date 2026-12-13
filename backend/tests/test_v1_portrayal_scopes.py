"""Independent standalone and campaign reviews read only the selected portrayal families."""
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
from v1_fixture import CAMPAIGN, card, frontmatter, write


def test_file_applicability_survives_preview_offline_apply_and_reopen(tmp_path):
    from grimoire.import_v1.portrayal_sidecars import anchor_fingerprint

    env = Env(tmp_path)
    mara = "worlds/saltmarch/characters/mara/"
    sera = CAMPAIGN + "/characters/seraphine/"
    local = CAMPAIGN + "/characters/mara/"
    anchors = {
        mara + "voice_anchor.md": ("---\nid: fresh\n---\nHold the beat.", "active", "authored text"),
        mara + "tagline.md": ("\r\n", "inactive", "blank"),
        sera + "voice_anchor.md": ("---\ndisabled: true\n---\n", "disabled", "campaign opt-out"),
        sera + "voice_drift.md": ("Keep this direction.", "inactive", "anchor disabled"),
        local + "voice_drift.md": ("---\nanchor: " + anchor_fingerprint("Prior words.", "old")
                                    + "\n---\nObsolete note.", "stale", "anchor fingerprint changed"),
        "worlds/saltmarch/characters/unassigned/tagline.md": ("No actor.", "retained", "unattached actor"),
    }
    for path, (raw, _, _) in anchors.items():
        write(env.v1, path, raw)
    catalog = Catalog(env.store, home=env.home, environ={})
    scan = catalog.refresh(env.v1, ARCHIVE)
    def plan(selection):
        return catalog.plan(ARCHIVE, scan["generation"], selection, handle=handle(), owner=OWNER)
    def summary(rows):
        return {r["legacy_id"].removeprefix(f"v1:{ARCHIVE}:"): (r["applicability"], r["reason"]) for r in rows}
    expected = {p: (a, r) for p, (_, a, r) in anchors.items()}
    pending = plan({"campaigns": [CAMPAIGN_ID]}).review()["mapping"]["portrayal_sidecars"]
    assert summary(pending)[local + "voice_drift.md"] == ("pending", "parent anchor needs review")
    reviewed = plan({"whole_library": True})
    assert summary(reviewed.review()["mapping"]["portrayal_sidecars"]) == expected
    env.v1.rename(tmp_path / "disconnected")
    reviewed.apply()
    root = env.store.root
    env.store.close()
    with Device(root) as device:
        receipt = AppApi(device.api).call("imports.v1_receipts", {"archive_id": ARCHIVE})
        assert summary(receipt["portrayal_files"]["rows"]) == expected


def test_one_standalone_actor_can_move_with_its_sidecars(tmp_path):
    env = Env(tmp_path)
    for aid in ("wisp", "ember"):
        folder = "characters/" + aid
        write(env.v1, folder + "/character.md", frontmatter([("name", aid.title()), ("default_version", "default")]))
        write(env.v1, folder + "/default.json", card(aid.title()))
        write(env.v1, folder + "/tagline.md", "Watches " + aid)
        write(env.v1, folder + "/voice_anchor.md", "---\nid: " + aid + "\n---\nTake a breath.")
    catalog = Catalog(env.store, home=env.home, environ={})
    scan = catalog.refresh(env.v1, ARCHIVE)
    assert {r["id"] for r in scan["standalone"]} >= {"characters/wisp", "characters/ember"}
    plan = catalog.plan(ARCHIVE, scan["generation"], {"standalone": ["characters/wisp"]}, handle=handle(), owner=OWNER)
    env.v1.rename(tmp_path / "unplugged")
    result = plan.apply().review["mapping"]
    assert len(result["definitions"]) == 1
    assert len(result["portrayal_sidecars"]) == 2 and all("characters/wisp/" in s["legacy_id"] for s in result["portrayal_sidecars"])
    root = env.store.root
    env.store.close()
    with Device(root) as device:
        app = AppApi(device.api)
        args = {"ref": result["definitions"][0]["ref"]}
        assert app.call("sources.guidance", {**args, "field": "tagline"})["effective"] == "Watches wisp"
        anchor = app.call("sources.guidance", {**args, "field": "voice_anchor"})
        assert anchor["nonce"] == "wisp" and b"Take a breath." in base64.b64decode(anchor["original"])


def test_campaign_only_waits_for_world_evidence_and_guards_the_inherited_edit(tmp_path):
    env = Env(tmp_path)
    path = "worlds/saltmarch/characters/mara/voice_anchor.md"
    write(env.v1, path, "---\nid: world\n---\nSpeak to the winds.")
    catalog = Catalog(env.store, home=env.home, environ={})
    scan = catalog.refresh(env.v1, ARCHIVE)
    def plan(selected):
        return catalog.plan(ARCHIVE, scan["generation"], selected, handle=handle(), owner=OWNER)
    local = plan({"campaigns": [CAMPAIGN_ID]}).apply().review
    assert not any(row["legacy_id"].endswith(path) for row in local["mapping"].get("portrayal_sidecars", ()))
    from grimoire.import_v1.portrayal_sidecars import guidance
    pending = guidance(env.store, handle(), OWNER, MARA_DEFAULT_REF, "voice_anchor", CAMPAIGN_ID)
    assert pending["origin"] == "pending parent review" and not pending["effective"]
    world = plan({"worlds": ["saltmarch"]})
    env.v1.rename(tmp_path / "offline")
    world.apply()
    root = env.store.root
    env.store.close()
    secure(root)
    with Device(root) as device:
        api = AppApi(device.api)
        base = {"ref": str(MARA_DEFAULT_REF), "field": "voice_anchor"}
        campaign = {**base, "campaign": CAMPAIGN_ID}
        inherited = api.call("sources.guidance", campaign)
        assert inherited["origin"] == "inherited" and inherited["nonce"] == "world"
        prior = api.call("sources.guidance", base)
        api.call("sources.save_guidance", {**base, "expected": prior["etag"], "text": "Listen for snow."})
        with pytest.raises(ApiRefused) as stale:
            api.call("sources.save_guidance", {**campaign, "expected": inherited["etag"], "text": "Speak to the winds."})
        assert stale.value.reason == "changed"
        assert api.call("sources.guidance", campaign)["effective"] == "Listen for snow."


def test_changed_v1_file_cannot_replace_a_previously_edited_native_field(tmp_path):
    env = Env(tmp_path)
    path = "worlds/saltmarch/characters/mara/tagline.md"
    write(env.v1, path, "First reviewed words.")
    env.rescan()
    env.plan().apply()
    root = env.store.root
    env.store.close()
    secure(root)
    with Device(root) as device:
        api = AppApi(device.api)
        actor = {"ref": str(MARA_DEFAULT_REF), "field": "tagline"}
        first = api.call("sources.guidance", actor)
        api.call("sources.save_guidance", {**actor, "expected": first["etag"], "text": "My native edit."})
        write(env.v1, path, "Later V1 words.")
        catalog = Catalog(device.api.store, home=env.home, environ={})
        scan = catalog.refresh(env.v1, ARCHIVE)
        plan = catalog.plan(ARCHIVE, scan["generation"], {"worlds": ["saltmarch"]},
                            handle=device.api.owner_handle, owner=OWNER)
        env.v1.rename(tmp_path / "unplugged")
        plan.apply()
        current = api.call("sources.guidance", actor)
        assert current["effective"] == "My native edit."
        assert current["original"] == first["original"]


def test_unattached_original_is_downloadable_by_exact_receipt_and_corruption_is_refused(tmp_path):
    from grimoire.core.identity import SourceRef
    from grimoire.store.layout import definition_parts

    env = Env(tmp_path)
    raw = b"Retained, without an actor.\r\n" * 4500
    path = "worlds/saltmarch/characters/no-card/tagline.md"
    write(env.v1, path, raw)
    env.rescan()
    mapping = env.plan().apply().review["mapping"]
    row = next(r for r in mapping["portrayal_sidecars"] if r["legacy_id"].endswith(path))
    assert row["status"] == "unattached"
    root = env.store.root
    env.store.close()
    secure(root)
    with Device(root) as device:
        api = AppApi(device.api)
        args = {"legacy_id": row["legacy_id"], "ref": row["ref"]}
        opened = api.call("sources.guidance_original", args)
        assert base64.b64decode(opened["bytes"]) == raw
        with pytest.raises(ApiRefused):
            api.call("sources.guidance_original", {**args, "legacy_id": row["legacy_id"].replace("no-card", "mara")})
        pin = SourceRef.parse(row["ref"])
        chunks = device.api.store.check_definition(pin).envelope.payload["original"]["chunks"]
        assert len(chunks) > 1
        root.joinpath(*definition_parts(SourceRef.parse(chunks[0]))).write_bytes(b"corrupt")
        with pytest.raises(ApiRefused) as damaged:
            api.call("sources.guidance_original", args)
        assert damaged.value.reason == "guidance_unavailable"


def test_missing_predecessor_refuses_the_current_guidance_and_followup_edit(tmp_path):
    from grimoire.core.identity import SourceRef
    from grimoire.store.layout import definition_parts

    env = Env(tmp_path)
    write(env.v1, "worlds/saltmarch/characters/mara/tagline.md", "Before the crossing.")
    env.rescan()
    env.plan().apply()
    root = env.store.root
    env.store.close()
    secure(root)
    with Device(root) as device:
        api = AppApi(device.api)
        args = {"ref": str(MARA_DEFAULT_REF), "field": "tagline"}
        state = api.call("sources.guidance", args)
        for value in ("After the crossing.", "The next morning."):
            state = api.call("sources.save_guidance", {**args, "expected": state["etag"], "text": value})
        earlier = api.call("sources.guidance", {**args, "history": True})["revisions"][1]["ref"]
        root.joinpath(*definition_parts(SourceRef.parse(earlier))).rename(tmp_path / "disconnected-revision")
        for operation, payload in (("sources.guidance", args),
                                   ("sources.save_guidance", {**args, "expected": state["etag"], "text": "Replace."})):
            with pytest.raises(ApiRefused) as refused:
                api.call(operation, payload)
            assert refused.value.reason == "guidance_unavailable"


def test_prior_receipt_repairs_once_and_a_lost_apply_acknowledgement_cannot_replay(tmp_path, monkeypatch):
    from grimoire.import_v1 import _portrayal_sidecars, read_receipts
    from grimoire.store import StaleWrite

    env = Env(tmp_path)
    path = "worlds/saltmarch/characters/mara/tagline.md"
    write(env.v1, path, b"Before the rain.\r\n")
    env.rescan()
    with monkeypatch.context() as old:
        old.setattr(_portrayal_sidecars, "map_sidecars", lambda mapper: None)
        first = env.plan().apply().review
    assert not first["mapping"].get("portrayal_sidecars")
    previous = read_receipts(env.store, ARCHIVE)
    repaired = env.plan()
    repaired.preview()
    batch_type = type(repaired._batch)
    commit = batch_type.commit
    def interrupted(batch, *args, **kwargs):
        commit(batch, *args, **kwargs)
        raise OSError("lost reply")

    with monkeypatch.context() as lost:
        lost.setattr(batch_type, "commit", interrupted)
        with pytest.raises(OSError, match="lost reply"):
            repaired.apply()
    with pytest.raises(StaleWrite):
        repaired.apply()
    assert env.plan().preview() == {}
    current = read_receipts(env.store, ARCHIVE)
    assert current.run == previous.run + 1
    assert len([r for r in current.mapping["portrayal_sidecars"] if r["legacy_id"].endswith(path)]) == 1


def test_a_sidecar_change_between_catalog_refresh_and_review_requires_a_new_scan(tmp_path):
    from grimoire.import_v1 import ImportRefused

    env = Env(tmp_path)
    path = "worlds/saltmarch/characters/mara/voice_anchor.md"
    write(env.v1, path, "Listen first.")
    catalog = Catalog(env.store, home=env.home, environ={})
    generation = catalog.refresh(env.v1, ARCHIVE)["generation"]
    write(env.v1, path, "Answer first.")
    with pytest.raises(ImportRefused) as caught:
        catalog.plan(ARCHIVE, generation, {"worlds": ["saltmarch"]}, handle=handle(), owner=OWNER)
    assert caught.value.reason == "source_changed"


def test_a_previous_file_receipt_gets_its_missing_applicability_once(tmp_path, monkeypatch):
    from grimoire.import_v1 import _portrayal_sidecars, read_receipts

    env = Env(tmp_path)
    write(env.v1, "worlds/saltmarch/characters/mara/tagline.md", "\r\n")
    env.rescan()
    current = _portrayal_sidecars.review_files
    def older(plan, mapping):
        return [{k: v for k, v in row.items() if k not in ("applicability", "reason")} for row in current(plan, mapping)]
    with monkeypatch.context() as old:
        old.setattr(_portrayal_sidecars, "review_files", older)
        env.plan().apply()
    previous = read_receipts(env.store, ARCHIVE)
    upgraded = env.plan()
    assert upgraded.preview()
    upgraded.apply()
    after = read_receipts(env.store, ARCHIVE)
    row, = after.mapping["portrayal_sidecars"]
    assert (row["applicability"], row["reason"]) == ("inactive", "blank")
    assert row["ref"] == previous.mapping["portrayal_sidecars"][0]["ref"] and after.run == previous.run + 1
    assert env.plan().preview() == {}


def test_originals_from_previous_and_newer_selections_stay_pageable(tmp_path, monkeypatch):
    from grimoire.reviewapi import api as reviewapi

    env = Env(tmp_path)
    for wid in ("saltmarch", "realm"):
        write(env.v1, f"worlds/{wid}/characters/stray/tagline.md", b"\xff" + wid.encode())
    catalog = Catalog(env.store, home=env.home, environ={})
    generation = catalog.refresh(env.v1, ARCHIVE)["generation"]
    for wid in ("saltmarch", "realm"):
        catalog.plan(ARCHIVE, generation, {"worlds": [wid]}, handle=handle(), owner=OWNER).apply()
    root = env.store.root
    env.store.close()
    monkeypatch.setattr(reviewapi, "MAX_ROWS", 1)
    with Device(root) as device:
        app = AppApi(device.api)
        args = {"archive_id": ARCHIVE}
        first = app.call("imports.v1_receipts", args)
        assert first["portrayal_files"]["total"] == 2
        begin = first["portrayal_files"]["rows"]
        next_page = app.call("imports.v1_receipts", {**args, "portrayal_offset": 1, "portrayal_run": first["runs"]})
        files = begin + next_page["portrayal_files"]["rows"]
        assert len({row["ref"] for row in files}) == 2
        assert all(row["status"] == "malformed" for row in files)
        for row in files:
            original = app.call("sources.guidance_original", {"ref": row["ref"], "legacy_id": row["legacy_id"]})
            assert base64.b64decode(original["bytes"]).startswith(b"\xff")
        with pytest.raises(ApiRefused) as stale:
            app.call("imports.v1_receipts", {**args, "portrayal_offset": 1, "portrayal_run": first["runs"] - 1})
        assert stale.value.reason == "changed"
