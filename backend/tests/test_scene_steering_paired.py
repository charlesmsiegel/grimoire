"""A cold paired owner edits a transferred hint; the sender's actual scene review uses the edit."""
import json
from grimoire.peersync import transfer
from grimoire.textapi import TextApi
from grimoire.import_v1 import plan_import
from import_fixtures import Env, CLOCK, reviewed_manifest
from peersync_helpers import paired, serving, PHONE, DESKTOP, Device
from store_helpers import OWNER
from test_recovered_scene_import import CHAT
from v1_fixture import CAMPAIGN, SID, write


def test_edited_imported_hint_returns_to_sender_with_its_order(tmp_path):
    env = Env(tmp_path)
    original = [{"text": t} for t in ("first clue", "inspect shutters", "last clue")]
    write(env.v1, f"{CAMPAIGN}/scenes/{SID}.steering.json", json.dumps({"entries": original}))
    desk, phone, _ = paired(tmp_path)
    args = {"chat": str(CHAT)}
    try:
        manifest = reviewed_manifest(env.v1, desk.store.root, env.home)
        plan = plan_import(desk.store, env.v1, manifest, handle=desk.handle, owner=OWNER,
                           clock=lambda: CLOCK, home=env.home, environ={})
        env.v1.rename(tmp_path / "offline")
        plan.apply()
        with serving(phone) as server:
            result = transfer(desk.store, desk.authority, PHONE, server.address)
        assert result.status == "synced", result
        desk.close()
        phone.close()
        phone = Device.reopen(tmp_path, PHONE)
        receiver = TextApi(phone.store, phone.authority, owner=OWNER)
        before = receiver.call("steering.read", args)
        assert before["entries"] == original
        edit = [dict(row) for row in before["entries"]]
        edit[1]["text"] = "inspect latch"
        receiver.call("steering.save", {**args, "entries": edit, "expected": before["expected"]})
        desk = Device.reopen(tmp_path, DESKTOP)
        with serving(desk) as server:
            result = transfer(phone.store, phone.authority, DESKTOP, server.address)
        assert result.status == "synced", result
        sender = TextApi(desk.store, desk.authority, owner=OWNER)
        assert sender.call("scene.end_review", args)["steering"] == ["first clue", "inspect latch", "last clue"]
        assert sender.call("steering.read", args)["original"] == before["original"]
    finally:
        env.store.close()
        desk.close()
        phone.close()
