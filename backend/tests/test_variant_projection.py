"""Use the recorded serving connection across native history, the wire, exports, and the stored edit base."""
import json
from grimoire.core.identity import SourceRef
from import_fixtures import Env
from scene_fixtures import MARA, say, secure
from test_recovered_scene_import import CHAT, SCENE, IDENTITY
from textapi_fixtures import Device
from v1_fixture import CAMPAIGN, frontmatter, write


def rule(id, pattern, replacement, **fields):
    return {"id":id, "pattern":pattern, "replacement":replacement, **fields}


def test_role_depth_layers_and_bounded_failures():
    from grimoire.scene_responses.regex import transformed
    docs = [(dict(rules=[rule("conn", "bell", "lamp"), rule("off", "lamp", "bad")]), {"off"}),
            (dict(rules=[rule("common", "(lamp)", "$1 light"), rule("slow", "(a+)+$", "BAD")]), set()),
            (dict(rules=[rule("recent", "light", "flame", max_depth=0)]), set())]
    done, fired, failed = transformed("bell", docs, role="model", phase="display", depth=0)
    assert done == "lamp flame" and fired == ["conn","common","recent"]
    assert failed == ["slow"]
    assert transformed("bell", docs, role="user", phase="display", depth=0)[0] == "bell"
    assert transformed("bell", docs, role="model", phase="display", depth=1)[0] == "lamp light"


def test_connection_role_depth_all_consumers(tmp_path):
    env = Env(tmp_path)
    head = json.dumps({"post_id": "a"*32, "connection": "one"})
    write(env.v1, SCENE, frontmatter([("identity", IDENTITY)], "**You:** bell\n\n**Mara:** <!-- grimoire-response "+head+" -->\nbell\n"))
    write(env.v1, "llm_connections/one.md", "---\nid: one\napi_key: CREDENTIAL-CANARY\n---\n")
    write(env.v1, "llm_connections/one.regex.json", json.dumps({"rules":[rule("serving","bell","lamp")]}))
    write(env.v1, "regex.json", json.dumps({"rules":[rule("global","lamp","light")]}))
    write(env.v1, "worlds/saltmarch/regex.json", json.dumps({"rules":[rule("world","light","lantern")]}))
    write(env.v1, f"{CAMPAIGN}/regex.json", json.dumps({"rules":[rule("show","lantern","display lantern",applies=["display"]),
                                                                  rule("send","lantern","prompt lantern",applies=["prompt"])]}))
    env.rescan()
    plan = env.plan()
    env.v1.rename(tmp_path / "offline")
    plan.apply()
    dest = env.store.root
    env.store.close()
    secure(dest)
    with Device(dest,[say("Another bell rang.")]) as screen:
        args = {"chat":str(CHAT)}
        views = screen("history.page", **args)["posts"]
        assert [p["text"] for p in views] == ["bell","display lantern"]
        assert "display lantern" in str(screen("open", **args)["history"])
        for fmt in ("markdown","text"):
            exported = screen("responses.export", **args, format=fmt)
            assert "display lantern" in exported["content"]
        raw = screen("responses.export", **args, format="json")
        assert [p["content"] for p in json.loads(raw["content"])] == ["bell","bell"]
        screen("continue", **args)
        screen("generate", **args, speakers=[str(MARA)])
        assert "prompt lantern" in screen.prompts()[0]
        assert "display lantern" not in screen.prompts()[0] and "CREDENTIAL-CANARY" not in str(views)


def test_malformed_regex_filters_name_the_rule_and_preserve_working_neighbors():
    from grimoire.scene_responses.regex import transformed
    bad = {"id":"broken-rule","pattern":"x","targets":None}
    good = {"id":"second","pattern":"x","replacement":"y"}
    value, fired, failed = transformed("x",[({"rules":[bad,good]},set())],role="model",phase="display",depth=0)
    assert value == "y" and fired == ["second"] and failed == ["broken-rule"]
