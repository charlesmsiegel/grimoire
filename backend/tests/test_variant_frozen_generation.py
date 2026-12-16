"""Approved frozen context, one dispatch per owner/chat/request, and durable failed-attempt guidance."""
import hashlib
import json
import pytest
from grimoire.textapi import ApiRefused
from grimoire.testing.providers import Status
from import_fixtures import Env
from scene_fixtures import SERAPHINE_CARD, SERAPHINE_DIR, say, secure
from test_recovered_scene_import import CHAT, SCENE, IDENTITY
from textapi_fixtures import Device
from v1_fixture import CAMPAIGN, frontmatter, sha, write


def replay_scene(tmp_path, steps, *, first="Look.", content="Look.", stored="A light.", variant_id="one",
                 split=False, review=False, parent_rewrite=False, new_rewrite=False,
                 between_parts="", after_reply="", knowledge=None, seraphine_voice=False, extra_files=()):
    env = Env(tmp_path)
    if seraphine_voice:
        for folder in (SERAPHINE_DIR, f"{CAMPAIGN}/characters/seraphine"):
            write(env.v1, f"{folder}/default.json", SERAPHINE_CARD)
        appearances = json.loads((env.v1 / CAMPAIGN / "appearances.json").read_text(encoding="utf-8"))
        appearances["characters/seraphine"]["base"] = sha(SERAPHINE_CARD)
        write(env.v1, f"{CAMPAIGN}/appearances.json", json.dumps(appearances))
    rid, pid = "a"*32, "b"*32
    marker = json.dumps({"post_id":pid, "response_id":rid})
    body = "**You:** " + first + "\n\n**Mara:** <!-- grimoire-response " + marker + " -->\n" + stored + "\n"
    if split:
        tail = json.dumps({"post_id":"d"*32,"response_id":rid,"response_part":"resume"})
        body += between_parts + "\n**Mara:** <!-- grimoire-response " + tail + " -->\nThe tide rises.\n"
    body += after_reply
    write(env.v1, SCENE, frontmatter([("identity", IDENTITY)],body))
    frozen = json.dumps({"version":1,"primary_model":"model-a","profiles":{},
        "unprofiled":[[{"role":"system","content":"Frozen silver rule."},{"role":"user","content":content}],None]}).encode()
    pin = rid + "/primary-" + hashlib.sha256(frozen).hexdigest() + ".json"
    write(env.v1, f"{CAMPAIGN}/response-prompts/{pin}", frozen)
    record = {"id":rid, "actor_ref":"characters:mara", "speaker":"Mara", "created":"2026-01-01T00:00:00Z",
              "snapshot_ref":pin, "status":"complete", "active_variant":variant_id,
              "variants":[{"id":variant_id,"status":"complete","content":"A light.","post_id":pid,"handoff":"player"}]}
    if split:
        raw = frozen.replace(b"Frozen silver rule.",b"Exact resume rule.")
        resume = rid + "/resume-" + hashlib.sha256(raw).hexdigest() + ".json"
        write(env.v1, f"{CAMPAIGN}/response-prompts/{resume}", raw)
        record.update(resume_snapshot_ref=resume,settings={"words":50},resume_settings={"words":125})
        record["variants"][0]["content"] += "\n\nThe tide rises."
    if parent_rewrite:
        write(env.v1,f"{CAMPAIGN}/rewrites/{IDENTITY}.json",json.dumps({rid:{"original":"A lantern.","stored":"A light.","rules":["first"],"variant":variant_id}}))
    if new_rewrite:
        write(env.v1,f"{CAMPAIGN}/regex.json",json.dumps({"rules":[{"id":"next","pattern":"sound","replacement":"echo","rewrite_stored":True,"applies":[]}]}))
    if review:
        write(env.v1, SCENE[:-3]+".review.json",json.dumps({"generation":"1"*32,"review":{},"mark":{}}))
    write(env.v1, f"{CAMPAIGN}/responses.json", json.dumps({"scenes":{IDENTITY:{"rounds":{},"responses":{rid:record}}}}))
    if knowledge is not None:
        write(env.v1, f"{CAMPAIGN}/knowledge.json", knowledge)
    for path, data in extra_files:
        write(env.v1, path, data)
    env.rescan()
    p = env.plan()
    env.v1.rename(tmp_path / "offline")
    p.apply()
    dest = env.store.root
    env.store.close()
    secure(dest)
    return Device(dest, steps), rid


def test_extend_and_reroll_keep_frozen_context_and_replay_identity(tmp_path):
    screen,rid = replay_scene(tmp_path,[say("A bell."), say("The gate stirs.")])
    with screen:
        args = {"chat":str(CHAT),"group":rid,"variant":"one","request_id":"first-request","guidance":"listen"}
        screen("continue", chat=str(CHAT))
        before = screen("responses.list", chat=str(CHAT))["expected"]
        result = screen("responses.extend", **args, expected=before)
        assert result["status"] == "complete"
        assert screen("responses.extend", **args, expected=before) == result
        assert len(screen.prompts()) == 1
        wire = json.loads(screen.table.harness.transport.sends[0].body)["messages"]
        assert wire[0]["content"] == "Frozen silver rule."
        assert {"role":"assistant","content":"A light."} in wire
        assert "listen" in wire[-1]["content"]
        assert screen("history.page",chat=str(CHAT))["posts"][-1]["text"] == "A light.\n\nA bell."
        with pytest.raises(ApiRefused):
            screen("responses.reroll", **args, expected=before)
        current = screen("responses.compare",chat=str(CHAT),group=rid)
        second = screen("responses.reroll",chat=str(CHAT),group=rid,variant=current["active"],
                        request_id="second-request",guidance="lift the latch")
        assert second["status"] == "complete"
        assert "Frozen silver rule." in screen.prompts()[1]
        assert screen("responses.extend", **args, expected=before) == result
        assert screen("scene.end_review",chat=str(CHAT))["steering"] == ["listen", "lift the latch"]


@pytest.mark.parametrize("speaker", ["\u2063Scene", "\u2063Note"])
def test_continue_ignores_synthetic_rows_after_the_last_response(tmp_path, speaker):
    screen, rid = replay_scene(tmp_path, [say("A bell.")], after_reply=f"\n**{speaker}:** An aside.\n")
    with screen:
        screen("continue", chat=str(CHAT))
        reply = screen("responses.extend", chat=str(CHAT), group=rid, variant="one", request_id="trailing")
        assert reply["status"] == "complete"
        assert len(screen.prompts()) == 1


def test_continue_refuses_a_player_post_between_response_parts(tmp_path):
    screen, rid = replay_scene(tmp_path, [say("A bell.")], split=True, between_parts="\n**You:** Wait.\n")
    with screen:
        screen("continue", chat=str(CHAT))
        with pytest.raises(ApiRefused) as refused:
            screen("responses.extend", chat=str(CHAT), group=rid, variant="one", request_id="interleaved")
        assert refused.value.reason == "not_last_response"
        assert not screen.prompts()


def test_preflight_refusal_has_no_hint_and_post_dispatch_failure_replays_once(tmp_path):
    screen,rid = replay_scene(tmp_path,[Status(400)])
    with screen:
        args = {"chat":str(CHAT),"group":rid,"variant":"one","guidance":"listen"}
        with pytest.raises(ApiRefused):
            screen("responses.extend", **args, request_id="before", expected="stale")
        assert not screen("steering.read",chat=str(CHAT))["entries"]
        screen("continue", chat=str(CHAT))
        failed = screen("responses.extend", **args, request_id="sent")
        assert failed["status"] == "failed"
        assert failed == screen("responses.extend", **args, request_id="sent")
        assert len(screen.prompts()) == 1
        assert screen("responses.compare",chat=str(CHAT),group=rid)["active"] == "one"
        assert screen("scene.end_review",chat=str(CHAT))["steering"] == ["listen"]


def test_continue_owner_trim_preserves_exact_parent_without_creating_a_false_active_source_candidate(tmp_path):
    screen, rid = replay_scene(tmp_path, [say("A shift.")], stored="A trimmed line.")
    with screen:
        args = {"chat":str(CHAT),"group":rid}
        screen("continue",chat=str(CHAT))
        view = screen("responses.compare",**args)
        assert view["active"] is None
        parent = view["current_edit"]["id"]
        assert view["current_edit"]["content"] == "A trimmed line."
        done = screen("responses.extend",**args,variant=parent,expected=view["expected"],request_id="extend-trim")
        assert done["status"] == "complete"
        assert "A trimmed line." in screen.prompts()[0]
        choices = screen("responses.compare",**args)
        selected = next(v for v in choices["variants"] if v["id"] == done["variant"])
        assert selected["extends"] == parent and selected["content"] == "A trimmed line.\n\nA shift."
        assert any(v["id"] == parent for v in choices["variants"])


@pytest.mark.parametrize("op",["extend","reroll"])
@pytest.mark.parametrize("when",["before","after"])
def test_cancelled_requests_record_only_dispatched_hints_and_replay(tmp_path,monkeypatch,op,when):
    from grimoire.testing.providers import CancelAt
    screen,rid = replay_scene(tmp_path, [CancelAt(2)])
    with screen:
        screen("continue",chat=str(CHAT))
        target = {"chat":str(CHAT),"request_id":"cancel-me"}
        if when == "before":
            original = screen.api.runtime.send_frozen
            def cancel_then_run(*args, **kwargs):
                assert screen("responses.cancel",**target)["status"] == "cancelling"
                return original(*args,**kwargs)
            monkeypatch.setattr(screen.api.runtime,"send_frozen",cancel_then_run)
        args = {**target,"group":rid,"variant":"one","guidance":"Check the latch."}
        done = screen("responses."+op,**args)
        assert done["status"] == "cancelled"
        assert screen("responses."+op,**args) == done
        assert len(screen.table.harness.transport.sends) == (when == "after")
        assert screen("scene.end_review",chat=str(CHAT))["steering"] == (["Check the latch."] if when == "after" else [])
        assert screen("responses.compare",chat=str(CHAT),group=rid)["active"] == "one"


def test_local_assistant_prefill_capability_round_trips_and_reaches_real_wire(tmp_path):
    from dataclasses import replace
    from grimoire.app.config import parse_model_config, config_json
    from grimoire.providers import ProviderRegistry
    config = parse_model_config({"provider_id":"primary","base_url":"https://primary.example/v1","model":"model-a",
                                 "assistant_prefill":True})
    assert config_json(config)["assistant_prefill"] is True
    screen,rid = replay_scene(tmp_path, [say(" a sound.")])
    with screen:
        runtime = screen.api.runtime
        existing = runtime._adapter._registry.get("primary")
        runtime._adapter._registry = ProviderRegistry([replace(existing, assistant_prefill=config.endpoint.assistant_prefill)])
        screen("continue",chat=str(CHAT))
        args = {"chat":str(CHAT),"group":rid,"variant":"one","request_id":"prefill","guidance":"Listen."}
        done = screen("responses.extend",**args)
        assert done["status"] == "complete"
        wire = json.loads(screen.table.harness.transport.sends[0].body)["messages"]
        assert wire[-1] == {"role":"assistant","content":"A light."}
        assert "Listen." in wire[-2]["content"]
        choices = screen("responses.compare",chat=str(CHAT),group=rid)
        assert next(c["made_by"]["mode"] for c in choices["variants"] if c["id"]==done["variant"])=="prefill"


def test_split_extend_freezes_resume_context_word_setting_and_just_the_last_part(tmp_path):
    screen,rid = replay_scene(tmp_path,[say("The dock sinks.")],split=True)
    with screen:
        screen("continue",chat=str(CHAT))
        done = screen("responses.extend",chat=str(CHAT),group=rid,variant="one",request_id="split",guidance="Watch the dock.")
        assert done["status"] == "complete"
        wire = json.loads(screen.table.harness.transport.sends[0].body)["messages"]
        assert wire[0]["content"] == "Exact resume rule."
        assert [m["content"] for m in wire if m["role"]=="assistant"] == ["The tide rises."]
        assert "125" in wire[-1]["content"] and "Watch the dock." in wire[-1]["content"]
        view = screen("responses.compare",chat=str(CHAT),group=rid)
        new = next(v for v in view["variants"] if v["id"]==done["variant"])
        assert new["extends"]=="one" and new["made_by"]["phase"]=="resume" and new["handoff"]=="player"
        assert new["content"]=="A light.\n\nThe tide rises.\n\nThe dock sinks."


def test_review_waiting_on_this_scene_blocks_frozen_generation_without_spend(tmp_path):
    screen,rid = replay_scene(tmp_path,[say("Unused.")],review=True)
    with screen:
        screen("continue",chat=str(CHAT))
        with pytest.raises(ApiRefused) as error:
            screen("responses.extend",chat=str(CHAT),group=rid,variant="one",request_id="pending",guidance="Quiet.")
        assert error.value.reason=="review_pending"
        assert not screen.prompts() and not screen("steering.read",chat=str(CHAT))["entries"]


def test_fallback_attempt_switches_from_prefill_to_instruction_without_duplicate_hint(tmp_path):
    from grimoire.core.inference import InferencePolicy
    from grimoire.providers import ProviderEndpoint,ProviderRegistry,RouteChoice
    screen,rid=replay_scene(tmp_path,[Status(503),say("A boat returns.")])
    with screen:
        runtime=screen.api.runtime
        runtime._adapter._registry=ProviderRegistry([ProviderEndpoint("primary","https://one.example/v1",needs_key=False,assistant_prefill=True),
                ProviderEndpoint("backup","https://two.example/v1",needs_key=False)])
        runtime._routes=(RouteChoice("primary","model-a"),RouteChoice("backup","model-b"))
        screen.api.runner.policy=InferencePolicy({"director_generation":1},max_attempts_per_call=2)
        screen("continue",chat=str(CHAT))
        args={"chat":str(CHAT),"group":rid,"variant":"one","request_id":"fallback","guidance":"Watch."}
        result=screen("responses.extend",**args)
        assert result["status"]=="complete"
        first,second=[json.loads(s.body)["messages"] for s in screen.table.harness.transport.sends]
        assert first[-1]=={"role":"assistant","content":"A light."}
        assert second[-1]["role"]=="user" and "Watch." in second[-1]["content"]
        current=screen("responses.compare",chat=str(CHAT),group=rid)
        v=next(c for c in current["variants"] if c["id"]==result["variant"])
        assert v["connection"]=="backup" and v["mode"]=="instruction"
        assert screen("scene.end_review",chat=str(CHAT))["steering"]==["Watch."]


@pytest.mark.parametrize("new_rewrite",[True,False])
def test_extend_keeps_restorable_original_if_only_parent_or_both_parts_were_rewritten(tmp_path,new_rewrite):
    screen,rid=replay_scene(tmp_path,[say("A sound.")],parent_rewrite=True,new_rewrite=new_rewrite)
    with screen:
        screen("continue",chat=str(CHAT))
        args={"chat":str(CHAT),"group":rid}
        done=screen("responses.extend",**args,variant="one",request_id="keep-rewritten")
        view=screen("responses.compare",**args)
        action=view["restores"][0]
        assert action["original"]=="A lantern.\n\nA sound."
        assert action["stored"]=="A light.\n\n"+("A echo." if new_rewrite else "A sound.")
        screen("responses.restore",**args,variant=done["variant"],expected=view["expected"],key=action["key"],original=action["original"])
        assert screen("history.page",chat=str(CHAT))["posts"][-1]["text"]=="A lantern.\n\nA sound."


def test_frozen_picture_replay_dispatches_only_preceding_actor_visible_source(tmp_path):
    from grimoire.mediaapi import MediaSyncApi
    url = "/api/worlds/saltmarch/characters/mara/versions/default/images/avatar"
    parts = [{"type":"text","text":"Look "},
             {"type":"image_ref","url":url,"alt":"lantern","carried":False},
             {"type":"image_ref","url":url.replace("avatar","missing"),"alt":"missing","carried":False},
             {"type":"text","text":" here."}]
    device,rid = replay_scene(tmp_path,[say("A bell.")],first=f"Look ![lantern]({url}).",content=parts)
    with device:
        MediaSyncApi(device.api).call("media.save_picture_settings", {"expected":None,"send_images":"on","send_images_limit":2})
        device.api.runner.runtime.reads_post_images = lambda route: route.provider_id == "primary"
        device("continue",chat=str(CHAT))
        result = device("responses.extend",chat=str(CHAT),group=rid,variant="one",request_id="frozen-art")
        assert result["status"] == "complete"
        sends = device.table.harness.transport.sends
        assert len(sends) == 1
        wire = json.loads(sends[0].body)["messages"][1]["content"]
        assert [part.get("text") for part in wire] == ["Look ",None," here."]
        assert wire[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
