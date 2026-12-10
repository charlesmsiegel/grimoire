"""A campaign's retained correction follows the exact, still-live anchor standard."""
from hashlib import sha256

import pytest
import json

from grimoire.app.appapi import AppApi
from grimoire.import_v1.catalog import Catalog
from grimoire.textapi import ApiRefused
from image_fixtures import handle
from import_fixtures import ARCHIVE, CAMPAIGN_ID, Env, MARA_DEFAULT_REF
from scene_fixtures import secure
from scene_fixtures import V1_CHAT
from scene_fixtures import say
from store_helpers import OWNER
from textapi_fixtures import Device
from v1_fixture import CAMPAIGN


def test_drift_provenance_survives_a_tagged_legacy_digest_but_retires_on_opt_out(tmp_path):
    env = Env(tmp_path)
    raw = "A drawn-out\n  pause."
    (env.v1 / "worlds/saltmarch/characters/mara/voice_anchor.md").write_text(raw, encoding="utf-8")
    fingerprint = sha256(raw.encode()).hexdigest()
    path = f"{CAMPAIGN}/characters/mara/voice_drift.md"
    (env.v1 / path).write_bytes(f"---\r\nanchor: {fingerprint}\r\nextra: ink\r\n---\r\nUse the silence.\r\n".encode())
    catalog = Catalog(env.store, home=env.home, environ={})
    scan = catalog.refresh(env.v1, ARCHIVE)
    plan = catalog.plan(ARCHIVE, scan["generation"], {"whole_library": True}, handle=handle(), owner=OWNER)
    env.v1.rename(tmp_path / "offline")
    report = plan.apply().review
    row, = (r for r in report["mapping"]["portrayal_sidecars"] if r["legacy_id"].endswith(path))
    assert (row["applicability"], row["reason"]) == ("active", "matching anchor")
    root = env.store.root
    env.store.close()
    secure(root)
    with Device(root) as device:
        app = AppApi(device.api)
        note = {"ref": str(MARA_DEFAULT_REF), "campaign": CAMPAIGN_ID, "field": "voice_drift"}
        anchor = {**note, "field": "voice_anchor"}
        current = app.call("sources.guidance", note)
        assert current["effective"] == "Use the silence." and current["live"]
        assert current["fingerprint"] == fingerprint
        prior = app.call("sources.guidance", anchor)
        off = app.call("sources.save_guidance", {**anchor, "text": "", "expected": prior["etag"]})
        assert not app.call("sources.guidance", note)["live"]
        restored = app.call("sources.save_guidance", {**anchor, "text": raw, "expected": off["etag"]})
        assert restored["nonce"]
        retired = app.call("sources.guidance", note)
        assert retired["local"] == current["local"] and not retired["live"]


def test_scene_review_requires_current_anchor_and_explicit_owner_decision(tmp_path):
    env = Env(tmp_path)
    (env.v1 / "worlds/saltmarch/characters/mara/voice_anchor.md").write_text("Weathered vowels.", encoding="utf-8")
    env.rescan()
    env.plan().apply()
    root = env.store.root
    env.store.close()
    secure(root)
    with Device(root) as device:
        app = AppApi(device.api)
        device("continue", chat=str(V1_CHAT))
        args = {"chat": str(V1_CHAT), "audience": "director"}
        first = app.call("play.drift_review", args)["actors"][0]
        assert first["name"] == "Mara" and first["anchor"] == "Weathered vowels."
        decision = {"actor": first["actor"], "proof": first["proof"], "verdict": "drift", "note": "Lengthen the vowels."}
        with pytest.raises(ApiRefused):
            app.call("play.drift_save", {**args, "decisions": [{**decision, "proof": ""}]})
        assert not app.call("play.drift_review", args)["actors"][0]["prior"]
        app.call("play.drift_save", {**args, "decisions": [decision]})
        current = app.call("play.drift_review", args)["actors"][0]
        assert current["prior"] == decision["note"] and current["live"]
        with pytest.raises(ApiRefused):
            app.call("play.drift_save", {**args, "decisions": [{**decision, "verdict": "in_voice"}]})
        app.call("play.drift_save", {**args, "decisions": [{**decision, "proof": current["proof"], "verdict": "not_enough"}]})
        assert app.call("play.drift_review", args)["actors"][0]["live"]
        app.call("play.drift_save", {**args, "decisions": [{**decision, "proof": current["proof"], "verdict": "in_voice"}]})
        assert not app.call("play.drift_review", args)["actors"][0]["prior"]
        assert not device.table.harness.transport.sends


def test_approved_voice_check_is_billed_once_and_only_stages_a_verdict(tmp_path):
    from grimoire.peersync import transfer
    from peersync_helpers import PHONE
    from textapi_fixtures import pair_devices, phone_library, serving

    env = Env(tmp_path)
    (env.v1 / "worlds/saltmarch/characters/mara/voice_anchor.md").write_text("Speak to {{user}} in storms.", encoding="utf-8")
    env.rescan()
    env.plan().apply()
    root = env.store.root
    env.store.close()
    secure(root)
    phone = phone_library(tmp_path / "phone")
    pair_devices(root, phone)
    with Device(root, [say(json.dumps({"verdict": "drift", "note": "Shorten sentences."}))]) as device:
        api = AppApi(device.api)
        device("continue", chat=str(V1_CHAT))
        args = {"chat": str(V1_CHAT), "audience": "director"}
        row = api.call("play.drift_review", args)["actors"][0]
        target = {**args, "actor": row["actor"], "proof": row["proof"], "request_id": "a1" * 16}
        quote = api.call("play.drift_quote", target)
        assert quote["calls"] == 1 and quote["input_tokens"] > 0 and quote["max_output_tokens"] > 0
        assert not device.table.harness.transport.sends
        with pytest.raises(ApiRefused):
            api.call("play.drift_judge", {**target, "approval": ""})
        draft = api.call("play.drift_judge", {**target, "approval": quote["approval"]})
        assert draft["verdict"] == "drift" and draft["note"] == "Shorten sentences."
        assert draft == api.call("play.drift_judge", {**target, "approval": quote["approval"]})
        sends = device.table.harness.transport.sends
        assert len(sends) == 1
        assert "Speak to {{user}} in storms." in json.loads(sends[0].body)["messages"][-1]["content"]
        assert not api.call("play.drift_review", args)["actors"][0]["prior"]
        approved = {**target, "approval": quote["approval"]}
        apply = {**args, "decisions": [draft]}
        assert api.call("play.drift_save", apply)["changed"] == 1
        assert api.call("play.drift_judge", approved) == draft
        assert len(sends) == 1
        with Device(phone, runtime=False) as receiver:
            with serving(receiver) as server:
                report = transfer(device.table.store, device.table.authority, PHONE, server.address)
            assert report.status == "synced", report.reason
            peer = AppApi(receiver.api)
            assert peer.call("play.drift_judge", approved) == draft
            for forged in ({"actor": "another"}, {"chat": "chat:other/scene"}, {"proof": "0" * 64},
                           {"approval": "0" * 64}, {"audience": "player"}):
                with pytest.raises(ApiRefused):
                    peer.call("play.drift_judge", {**approved, **forged})
            with pytest.raises(ApiRefused) as stale:
                peer.call("play.drift_save", apply)
            assert stale.value.reason == "changed"
            assert not receiver.table.harness.transport.sends
