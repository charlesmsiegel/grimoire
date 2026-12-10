"""Synthetic V1 sidecars exercised through ordinary owner and play interfaces."""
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
from v1_fixture import CAMPAIGN


def test_world_tagline_picker_and_campaign_edit_after_disconnection(tmp_path):
    env = Env(tmp_path)
    raw = "  Marée on the tide.\r\n".encode()
    world_path = "worlds/saltmarch/characters/mara/tagline.md"
    local_path = f"{CAMPAIGN}/characters/mara/tagline.md"
    (env.v1 / world_path).write_bytes(raw)
    (env.v1 / local_path).write_bytes(b" \r\n")
    catalog = Catalog(env.store, home=env.home, environ={})
    inventory = catalog.refresh(env.v1, ARCHIVE)
    plan = catalog.plan(ARCHIVE, inventory["generation"], {"whole_library": True}, handle=handle(), owner=OWNER)
    env.v1.rename(tmp_path / "disconnected")
    result = plan.apply()
    paths = {r["legacy_id"].split(":", 2)[-1] for r in result.review["mapping"].get("portrayal_sidecars", [])}
    assert {world_path, local_path} <= paths
    root = env.store.root
    env.store.close()
    secure(root)
    with Device(root) as device:
        api = AppApi(device.api)
        entries = api.call("play.sources", {})["characters"]
        tags = {r["tagline"] for r in entries if r["ref"].startswith("world:saltmarch/character/mara.")}
        assert tags == {"Marée on the tide."}
        actor = {"ref": str(MARA_DEFAULT_REF), "field": "tagline"}
        parent = api.call("sources.guidance", actor)
        assert base64.b64decode(parent["original"]) == raw
        local = {**actor, "campaign": CAMPAIGN_ID}
        inherited = api.call("sources.guidance", local)
        assert (inherited["origin"], inherited["effective"]) == ("inherited", "Marée on the tide.")
        assert base64.b64decode(inherited["original"]) == b" \r\n"
        edited = api.call("sources.save_guidance", {**local, "expected": inherited["etag"], "text": "Campaign only."})
        assert edited["effective"] == "Campaign only."
        assert api.call("sources.guidance", actor)["effective"] == "Marée on the tide."
        with pytest.raises(ApiRefused, match="changed"):
            api.call("sources.save_guidance", {**local, "expected": inherited["etag"], "text": "Stale."})
        restored = api.call("sources.save_guidance", {**local, "expected": edited["etag"], "text": "  "})
        assert (restored["effective"], restored["original"]) == (parent["effective"], inherited["original"])
