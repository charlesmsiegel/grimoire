"""Linked legacy and modern response comparison on a native reopened chat."""
import json
from itertools import permutations

import pytest

from import_fixtures import Env
from scene_fixtures import secure
from test_recovered_scene_import import CHAT, IDENTITY, SCENE
from textapi_fixtures import Device
from v1_fixture import CAMPAIGN, SID, frontmatter, write


def test_optional_connections_collapse_in_encounter_order():
    from grimoire.scene_responses.legacy import resolve_runs

    def segment(connection=None):
        return {"speaker": "Mara", "content": "A light.", **({"connection": connection} if connection else {})}

    for order in permutations((None, "one", "two")):
        for served in (None, "one", "two"):
            raw = {"anchor": 0, "runs": [{"segments": [segment(c)]} for c in order]}
            posts = [{"role": "assistant", **segment(served)}]
            result = resolve_runs(raw, posts, "", ())
            expected = [None] if not order[0] else [c for c in order if c]
            assert [v["segments"][0].get("connection") for v in result["variants"]] == expected
            assert result["active"] == result["variants"][next(i for i, c in enumerate(expected)
                                                                if not c or not served or c == served)]["id"]


@pytest.fixture
def linked_scene(tmp_path):
    env = Env(tmp_path)
    rid, pid = "a" * 32, "b" * 32
    marker = json.dumps({"post_id": pid, "response_id": rid, "connection": "one"})
    write(env.v1, SCENE, frontmatter([("identity", IDENTITY)],
        f"**You:** Look.\n\n**Mara:** <!-- grimoire-response {marker} -->\nA light.\n"))
    variants = [{"id": "one", "content": "A light.", "status": "complete", "post_id": pid},
                {"id": "two", "content": "A bell.", "status": "complete", "audience": {"characters/mara": True}},
                {"id": "draft", "content": "Unfinished", "status": "pending"}]
    raw = {"scenes": {IDENTITY: {"rounds": {}, "responses": {rid: {"id": rid, "speaker": "Mara",
        "active_variant": "one", "variants": variants}}}}}
    write(env.v1, f"{CAMPAIGN}/responses.json", json.dumps(raw))
    write(env.v1, f"{CAMPAIGN}/scenes/{SID}.alts.json", json.dumps({"anchor": 1, "runs": [
        {"segments": [{"speaker": "Mara", "content": "A lantern."}], "guidance": "Look up."}]}))
    env.rescan()
    env.plan().apply()
    dest = env.store.root
    env.store.close()
    env.v1.rename(tmp_path / "unavailable")
    secure(dest)
    with Device(dest) as screen:
        yield screen, rid


def test_owner_compares_complete_legacy_run_and_modern_ledger_offline(linked_scene):
    screen, rid = linked_scene
    args = {"chat": str(CHAT)}
    view = screen("responses.list", **args)
    assert {group["id"] for group in view["groups"]} == {"legacy", rid}
    assert "Look up." not in str(view)
    assert "Unfinished" not in str(view)
    response = screen("responses.compare", **args, group=rid)
    assert response["active"] == "one"
    assert [v["content"] for v in response["variants"]] == ["A light.", "A bell.", "Unfinished"]
    assert response["variants"][-1]["status"] == "pending"
    legacy = screen("responses.compare", **args, group="legacy")
    assert [v["segments"][0]["content"] for v in legacy["variants"]] == ["A lantern.", "A light."]
    assert legacy["variants"][0]["guidance"] == "Look up."
    assert screen.prompts() == []



def test_activate_and_revise_update_one_canonical_scene(linked_scene):
    from grimoire.textapi import ApiRefused
    screen, rid = linked_scene
    args = {"chat": str(CHAT), "group": rid}
    before = screen("responses.compare", **args)
    with pytest.raises(ApiRefused, match="complete"):
        screen("responses.activate", **args, variant="draft", expected=before["expected"])
    selected = screen("responses.activate", **args, variant="two", expected=before["expected"])
    assert selected["active"] == "two"
    assert "A bell." in str(screen("open", chat=str(CHAT))["history"])
    assert [p["text"] for p in screen("history.page", chat=str(CHAT))["posts"]] == ["Look.", "A bell."]
    with pytest.raises(ApiRefused):
        screen("responses.activate", **args, variant="one", expected=before["expected"])
    edited = screen("responses.revise", **args, variant="two", content="A chime.", expected=selected["expected"])
    assert edited["active"] == "two"
    new = next(v for v in edited["variants"] if v.get("content") == "A chime.")
    assert new["parent"] == "two"
    screen("responses.activate", **args, variant=new["id"], expected=edited["expected"])
    assert screen("history.page", chat=str(CHAT))["posts"][-1]["text"] == "A chime."
    assert screen.prompts() == []


def test_imported_choice_owner_has_an_old_reader_fence(linked_scene):
    screen, _ = linked_scene
    current = screen.table.store.read(CHAT)
    assert current.record.schema == "grimoire.v1-response-chat/1"
    assert screen("open", chat=str(CHAT))["recovered_history"]["playable"]
    assert current.record.extra["response_files"]

@pytest.mark.parametrize("edit_original", [False, True], ids=["imported", "native-edit"])
@pytest.mark.parametrize("with_checkpoint", [False, True], ids=["legacy-cast", "recorded"])
def test_switched_response_parts_restore_only_their_own_stage(tmp_path_factory, edit_original, with_checkpoint):
    import hashlib
    tmp_path = tmp_path_factory.mktemp("rsp")
    env = Env(tmp_path)
    rid, old, new = "a"*32, "c"*32, "d"*32
    pid = "b"*32
    state = {"actors": [{"ref": "characters:mara", "version_id": "default"}], "location_id": "original-quay"}
    token = hashlib.sha256(json.dumps([IDENTITY, state], sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    folder = f"{CAMPAIGN}/scene-history/{IDENTITY}"
    write(env.v1, f"{folder}/{token}.json", json.dumps({"format": 1, "state": state}))
    manual = {"actors": {"characters:mara": {"hidden": True}}, "background": "none"}
    write(env.v1, f"{folder}/presentation.json", json.dumps({"format": 1, "posts": {pid: {"revision": rid, **manual}}}))
    marker = json.dumps({"post_id": pid, "response_id": rid, **({"scene_state_token": token} if with_checkpoint else {})})
    write(env.v1,SCENE,frontmatter([("identity",IDENTITY)],f"**You:** Look.\n\n**Mara:** <!-- grimoire-response {marker} -->\nOld.\n"))
    parts = []
    for i in range(2):
        state = {"actors":[{"ref":"characters:mara","version_id":"default"}],"location_id":"quay-"+str(i)}
        token = hashlib.sha256(json.dumps([IDENTITY,state],sort_keys=True,separators=(",",":")).encode()).hexdigest()
        write(env.v1,f"{CAMPAIGN}/scene-history/{IDENTITY}/{token}.json",json.dumps({"format":1,"state":state}))
        parts.append({"post_id":str(i+1)*32,"response_part":str(i+1),"content":"Same.","scene_state_token":token,
                      "audience":{"characters/mara":True}})
    parts[0].pop("response_part")  # The primary can reuse the original post ID without sharing its presentation.
    parts[0]["post_id"] = pid
    variants = [{"id":old,"content":"Old.","post_id":pid,"status":"complete"},
                {"id":new,"content":"Same.\n\nSame.","posts":parts,"status":"complete"}]
    write(env.v1,f"{CAMPAIGN}/responses.json",json.dumps({"scenes":{IDENTITY:{"rounds":{},"responses":{
        rid:{"id":rid,"speaker":"Mara","actor_ref":"characters:mara","active_variant":old,"variants":variants}}}}}))
    env.rescan()
    env.plan().apply()
    dest = env.store.root
    env.store.close()
    env.v1.rename(tmp_path / "offline")
    secure(dest)
    with Device(dest,runtime=False) as screen:
        args = {"chat":str(CHAT),"group":rid}
        first = screen("history.page", chat=str(CHAT))["posts"][-1]
        assert first["stage"]["override"] == manual
        changed = {"actors": {"characters:mara": {"hidden": False}}, "background": "none"}
        if edit_original:
            screen("history.edit_stage", chat=str(CHAT), page=1, ordinal=first["ordinal"], post_id=pid,
                   source=first["stage"]["source"], expected=first["stage"]["revision"], **changed)
        screen("responses.activate",**args,variant=new,expected=screen("responses.compare",**args)["expected"])
        page = screen("history.page", chat=str(CHAT))
        posts = page["posts"][-2:]
        assert [p["text"] for p in posts] == ["Same.","Same."]
        assert [p["stage"]["location_id"] for p in posts] == ["quay-0","quay-1"]
        second = posts[1]
        edit = {"chat": str(CHAT), "page": 1, "selection": page["etag"], "ordinal": second["ordinal"],
                "post_id": second["original_id"], "source": second["stage"]["source"],
                "expected": second["stage"]["revision"], "actors": {}, "background": "none"}
        edited = screen("history.edit_stage", **edit)["posts"][-2:]
        assert edited[1]["stage"]["override"]["background"] == "none"
        assert edited[0]["stage"]["override"]["background"] is None
        screen("responses.activate", **args, variant=old, expected=screen("responses.compare", **args)["expected"])
        original = screen("history.page", chat=str(CHAT))["posts"][-1]["stage"]
        assert original["status"] == ("recorded" if with_checkpoint else "legacy_cast")
        assert original["location_id"] == ("original-quay" if with_checkpoint else None)
        assert original["override"] == (changed if edit_original else manual)
        from grimoire.textapi import ApiRefused
        with pytest.raises(ApiRefused):
            screen("history.edit_stage", **{**edit, "expected": edited[1]["stage"]["revision"]})
        screen("responses.activate", **args, variant=new, expected=screen("responses.compare", **args)["expected"])
        restored = screen("history.page", chat=str(CHAT))
        assert restored["posts"][-1]["stage"]["override"]["background"] == "none"
        reset = screen("history.edit_stage", **{**edit, "selection": restored["etag"],
                       "expected": restored["posts"][-1]["stage"]["revision"], "background": None})
        assert reset["posts"][-1]["stage"]["override"]["background"] is None
