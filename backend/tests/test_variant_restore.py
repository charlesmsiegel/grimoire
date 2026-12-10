"""Only the current, source-proven rewrite can be restored under the expected revision."""
import json
import pytest
from grimoire.textapi import ApiRefused
from import_fixtures import Env
from scene_fixtures import secure
from test_recovered_scene_import import CHAT, SCENE, IDENTITY
from textapi_fixtures import Device
from v1_fixture import CAMPAIGN, frontmatter, write


@pytest.mark.parametrize("locked",[False,True])
def test_restore_only_qualified_current_original(tmp_path, locked):
    env = Env(tmp_path)
    rid,pid = "a"*32,"b"*32
    marker = json.dumps({"post_id":pid,"response_id":rid})
    write(env.v1, SCENE, frontmatter([("identity",IDENTITY)], "**You:** Look.\n\n**Mara:** <!-- grimoire-response "+marker+" -->\nA bell.\n"))
    record = {"id":rid,"active_variant":"one","speaker":"Mara","actor_ref":"characters:mara","variants":[
        {"id":v,"content":"A bell.","status":"complete","audience":{"characters/mara":True}} for v in ("one","two")]}
    record["mechanically_locked"] = locked
    write(env.v1, f"{CAMPAIGN}/responses.json", json.dumps({"scenes":{IDENTITY:{"responses":{rid:record}}}}))
    write(env.v1, f"{CAMPAIGN}/rewrites/{IDENTITY}.json", json.dumps({rid:{"original":"A lamp.","stored":"A bell.","rules":["r"],
                                                                   "variant":"one","part":""}}))
    env.rescan()
    env.plan().apply()
    dest = env.store.root
    env.store.close()
    secure(dest)
    with Device(dest) as screen:
        args = {"chat":str(CHAT),"group":rid}
        current = screen("responses.compare",**args)
        action = current["restores"][0]
        assert action["original"] == "A lamp." and action["stored"] == "A bell."
        if locked:
            with pytest.raises(ApiRefused) as err:
                screen("responses.restore",**args,variant="one",key=rid,original="A lamp.",expected=current["expected"])
            assert err.value.reason == "applied_mechanics"
            assert screen("responses.compare",**args)["expected"] == current["expected"]
            return
        elsewhere = screen("responses.activate",**args,variant="two",expected=current["expected"])
        assert not elsewhere["restores"]
        with pytest.raises(ApiRefused):
            screen("responses.restore",**args,variant="one",key=rid,original="A lamp.",expected=elsewhere["expected"])
        back = screen("responses.activate",**args,variant="one",expected=elsewhere["expected"])
        with pytest.raises(ApiRefused):
            screen("responses.restore",**args,variant="one",key=rid,original="Wrong.",expected=back["expected"])
        after = screen("responses.restore",**args,variant="one",key=rid,original="A lamp.",expected=back["expected"])
        assert not after["restores"]
        assert screen("history.page",chat=str(CHAT))["posts"][-1]["text"] == "A lamp."


def test_bare_rewrite_key_belongs_to_first_matching_part():
    from grimoire.scene_responses.rewrites import qualified
    posts = [{"post_id":"p1","response_id":"r","content":"Same."},
             {"post_id":"p2","response_id":"r","response_part":"resume","content":"Same."}]
    records = {"r":{"stored":"Same.","original":"Old."}}
    assert [r["index"] for r in qualified(records,posts,"r","one")] == [0]
    posts[0]["content"] = "Different."
    assert [r["index"] for r in qualified(records,posts,"r","one")] == [1]
    records["r"]["part"] = ""
    assert not qualified(records,posts,"r","one")
