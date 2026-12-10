"""The campaign editor follows the released voice-anchor lifecycle across device-local reopen."""
from grimoire.app.appapi import AppApi
from grimoire.import_v1.catalog import Catalog
from image_fixtures import handle
from import_fixtures import ARCHIVE, CAMPAIGN_ID, Env, MARA_DEFAULT_REF
from scene_fixtures import secure
from store_helpers import OWNER
from textapi_fixtures import Device


def test_inherited_anchor_nonce_and_campaign_opt_out(tmp_path):
    env = Env(tmp_path)
    root = env.store.root
    card = "worlds/saltmarch/characters/mara/voice_anchor.md"
    (env.v1 / card).write_bytes(b"---\r\nid: first\r\nextra: preserved\r\n---\r\nA measured pause.\r\n")
    catalog = Catalog(env.store, home=env.home, environ={})
    offer = catalog.refresh(env.v1, ARCHIVE)
    plan = catalog.plan(ARCHIVE, offer["generation"], {"whole_library": True}, handle=handle(), owner=OWNER)
    env.v1.rename(tmp_path / "offline")
    plan.apply()
    env.store.close()
    secure(root)
    actor = {"ref": str(MARA_DEFAULT_REF), "field": "voice_anchor"}
    local = {**actor, "campaign": CAMPAIGN_ID}
    with Device(root) as device:
        app = AppApi(device.api)
        def save(args, text):
            current = app.call("sources.guidance", args)
            return app.call("sources.save_guidance", {**args, "expected": current["etag"], "text": text})
        initial = app.call("sources.guidance", local)
        assert (initial["effective"], initial["origin"], initial["nonce"]) == ("A measured pause.", "inherited", "first")
        assert save(local, "A\nmeasured  pause.") == initial
        off = save(local, "")
        assert (off["effective"], off["origin"], off["nonce"]) == ("", "disabled", "")
        assert save(actor, "")["origin"] == "cleared"
        assert save(local, "")["origin"] == "disabled"
        world = save(actor, "A measured pause.")
        assert world["nonce"] and world["nonce"] != "first"
        assert app.call("sources.guidance", local)["origin"] == "disabled"
        restored = save(local, "A measured pause.")
        assert restored["effective"] == world["effective"] and restored["nonce"] not in ("", "first", world["nonce"])
        assert save(local, "A new pause.")["nonce"] == restored["nonce"]
    with Device(root) as device:
        state = AppApi(device.api).call("sources.guidance", local)
        assert (state["effective"], state["nonce"]) == ("A new pause.", restored["nonce"])
        revisions = AppApi(device.api).call("sources.guidance", {**local, "history": True})["revisions"]
        assert [r["text"] for r in revisions[:2]] == ["A new pause.", "A measured pause."]
        assert any(r["disabled"] for r in revisions)
