"""Authenticated, bidirectional instruction conflicts use the same heads and owner operations on both peers."""
import base64
import hashlib
import json
import pytest
from grimoire.import_v1 import plan_import
from grimoire.peersync import transfer
from grimoire.textapi import TextApi
from import_fixtures import Env, CLOCK, reviewed_manifest
from peersync_helpers import Device, paired, serving, PHONE, DESKTOP
from store_helpers import OWNER
from test_recovered_scene_import import CHAT
from v1_fixture import CAMPAIGN, write


def send(a, b, name):
    with serving(b) as server:
        return transfer(a.store, a.authority, name, server.address)


def test_source_scoped_edits_merge_and_owner_resolves_genuine_divergence(tmp_path):
    env = Env(tmp_path)
    write(env.v1, "worlds/saltmarch/default_prompt.md", "World origin.")
    write(env.v1, f"{CAMPAIGN}/authors_notes.json", json.dumps({"characters":{"characters:mara":{"text":"Actor origin."}}}))
    desk, phone, _ = paired(tmp_path)
    args = {"chat":str(CHAT),"actor":"characters/mara"}
    def save(api, level, value):
        field = api.call("instructions.read",args)["fields"][level]
        return api.call("instructions.save",{**args,"level":level,"value":value,"expected":field["expected"]})
    try:
        manifest = reviewed_manifest(env.v1,desk.store.root,env.home)
        plan = plan_import(desk.store,env.v1,manifest,handle=desk.handle,owner=OWNER,
                           clock=lambda:CLOCK,home=env.home,environ={})
        env.v1.rename(tmp_path / "offline")
        plan.apply()
        assert send(desk,phone,PHONE).status == "synced"
        desktop, mobile = (TextApi(d.store,d.authority,owner=OWNER) for d in (desk,phone))
        save(desktop,"world_default","World edit.")
        save(mobile,"character_note",{"text":"Actor edit."})
        assert send(phone,desk,DESKTOP).status == "synced"
        for api in (desktop,mobile):
            fields = api.call("instructions.read",args)["fields"]
            assert fields["world_default"]["value"] == "World edit." and fields["character_note"]["value"]["text"] == "Actor edit."
        save(desktop,"world_default","Town dawn.")
        save(mobile,"world_default","Harbor dusk.")
        result = send(desk,phone,PHONE)
        assert result.status == "conflicts"
        view = desktop.call("instructions.read",args)["fields"]
        conflict = view["world_default"]["conflict"]
        assert {v["value"] for v in conflict["versions"]} == {"Town dawn.","Harbor dusk."}
        assert view["character_note"]["value"]["text"] == "Actor edit."
        chosen = next(v["etag"] for v in conflict["versions"] if v["value"] == "Harbor dusk.")
        with serving(phone) as server:
            desktop.peers[PHONE] = server.address
            reply = desktop.call("instructions.resolve",{**args,"level":"world_default","peer":PHONE,
                                 "expected":conflict["expected"],"keep":chosen})
            assert reply["status"] == "resolved"
        again = send(desk,phone,PHONE)
        assert again.status == "synced" and not again.conflicts
        for api in (mobile,desktop):
            assert api.call("instructions.read",args)["fields"]["world_default"]["value"] == "Harbor dusk."
    finally:
        env.store.close()
        desk.close()
        phone.close()


def test_opposing_offline_response_selections_are_presented_and_resolved(tmp_path):
    from test_recovered_scene_import import SCENE, IDENTITY
    from grimoire.textapi import ApiRefused
    from v1_fixture import frontmatter
    env=Env(tmp_path)
    rid="a"*32
    marker=json.dumps({"response_id":rid,"post_id":"b"*32})
    write(env.v1,SCENE,frontmatter([("identity",IDENTITY)],"**You:** Look.\n\n**Mara:** <!-- grimoire-response "+marker+" -->\nA bell.\n"))
    variants=[{"id":str(i),"status":"complete","content":s,"audience":{"characters/mara":True}}
              for i,s in enumerate(("A bell.","A boat.","A kite."))]
    write(env.v1,f"{CAMPAIGN}/responses.json",json.dumps({"scenes":{IDENTITY:{"responses":{
        rid:{"id":rid,"active_variant":"0","actor_ref":"characters:mara","speaker":"Mara","variants":variants}}}}}))
    desk,phone,_=paired(tmp_path)
    args={"chat":str(CHAT),"group":rid}
    try:
        manifest=reviewed_manifest(env.v1,desk.store.root,env.home)
        plan=plan_import(desk.store,env.v1,manifest,handle=desk.handle,owner=OWNER,clock=lambda:CLOCK,home=env.home,environ={})
        env.v1.rename(tmp_path/"offline")
        plan.apply()
        assert send(desk,phone,PHONE).status=="synced"
        phone.close()
        phone = Device.reopen(tmp_path, PHONE)
        desktop,mobile=(TextApi(d.store,d.authority,owner=OWNER) for d in (desk,phone))
        materials = mobile.call("responses.sources", {"chat": str(CHAT)})["files"]
        ledger = next(item for item in materials if item["path"].endswith("/responses.json"))
        original_args = {"chat": str(CHAT), "ref": ledger["ref"], "page": 1}
        received = base64.b64decode(mobile.call("responses.original", original_args)["data"])
        assert hashlib.sha256(received).hexdigest() == ledger["sha256"]
        assert received == base64.b64decode(desktop.call("responses.original", original_args)["data"])
        assert rid in json.loads(received)["scenes"][IDENTITY]["responses"]
        for api,variant in ((desktop,"1"),(mobile,"2")):
            rev=api.call("responses.compare",args)["expected"]
            api.call("responses.activate",{**args,"variant":variant,"expected":rev})
        assert send(desk,phone,PHONE).status=="conflicts"
        view=desktop.call("responses.list",args)["conflict"]
        assert {v["choices"][rid] for v in view["versions"]}=={"1","2"}
        with pytest.raises(ApiRefused):
            desktop.call("responses.activate",{**args,"variant":"0","expected":desktop.call("responses.compare",args)["expected"]})
        chosen=next(v["etag"] for v in view["versions"] if v["choices"][rid]=="2")
        with serving(phone) as server:
            desktop.peers[PHONE]=server.address
            assert desktop.call("responses.resolve",{**args,"expected":view["expected"],"peer":PHONE,"keep":chosen})["status"]=="resolved"
        assert send(phone,desk,DESKTOP).status=="synced"
        for api in (mobile,desktop):
            assert api.call("responses.compare",args)["active"]=="2"
            assert api.call("history.page",{"chat":str(CHAT)})["posts"][-1]["text"]=="A kite."
    finally:
        env.store.close()
        desk.close()
        phone.close()
