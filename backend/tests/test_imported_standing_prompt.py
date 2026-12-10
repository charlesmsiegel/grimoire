"""Transfer and independently edit each standing level; compose actor-owned notes at tagged boundaries."""
import json
import pytest

from grimoire.textapi import ApiRefused
from import_fixtures import Env
from scene_fixtures import MARA, say, secure
from test_recovered_scene_import import CHAT, SCENE, IDENTITY
from textapi_fixtures import Device
from v1_fixture import CAMPAIGN, frontmatter, write


def test_imported_note_scopes_and_live_edit(tmp_path):
    env = Env(tmp_path)
    write(env.v1, SCENE, frontmatter([("identity", IDENTITY), ("focus", "The shutters.")],
        "**You:** Look.\n\n**Mara:** I listen.\n"))
    write(env.v1, "worlds/saltmarch/default_prompt.md", "Repeat.")
    write(env.v1, f"{CAMPAIGN}/default_prompt.md", "Repeat.")
    write(env.v1, "worlds/saltmarch/characters/mara/voice_anchor.md", "Keep a measured cadence.")
    write(env.v1, f"{CAMPAIGN}/characters/mara/voice_drift.md", "Return to clipped sentences.")
    raw = {"campaign":{"text":"Campaign note.", "depth": 0, "every": 1},
           "scenes":{IDENTITY:{"text":"Scene note.", "depth": 4, "every": 2}},
           "characters":{"characters:mara":{"text":"Private actor note."}, "characters:foreign":{"text":"Foreign."}}}
    write(env.v1, f"{CAMPAIGN}/authors_notes.json", json.dumps(raw))
    env.rescan()
    plan = env.plan()
    env.v1.rename(tmp_path / "offline")
    plan.apply()
    dest = env.store.root
    env.store.close()
    secure(dest)
    with Device(dest, [say("The bell rings."),say("A door opens.")]) as screen:
        args = {"chat": str(CHAT)}
        fields = screen("instructions.read", **args)["fields"]
        assert fields["world_default"]["value"] == fields["campaign_default"]["value"] == "Repeat."
        assert fields["focus"]["value"] == "The shutters."
        assert fields["scene_note"]["value"]["every"] == 2
        assert "Private actor note." not in str(fields)
        mara = screen("instructions.read", **args, actor="characters/mara")["fields"]["character_note"]
        assert mara["value"] == {"text":"Private actor note.", "every":1, "depth":4}
        with pytest.raises(ApiRefused):
            screen("instructions.read", **args, actor="characters/foreign")
        for level in ("campaign_default", "world_default"):
            assert screen("instructions.save", **args, level=level, expected=fields[level]["expected"],
                          value=level)["fields"][level]["value"] == level
        with pytest.raises(ApiRefused):
            screen("instructions.save", **args, level="world_default", expected=fields["world_default"]["expected"],
                   value="Stale")
        assert screen.prompts() == []
        screen("continue", **args)
        screen("generate", **args, speakers=[str(MARA)])
        body = json.loads(screen.table.harness.transport.sends[0].body)
        wire = body["messages"]
        assert "campaign_default" in wire[0]["content"] and "world_default" in wire[0]["content"]
        assert "Keep a measured cadence." in wire[0]["content"]
        assert wire[-1]["role"] == "system" and "Return to clipped sentences." in wire[-1]["content"]
        assert any(m["role"] == "system" and "Private actor note." in m["content"] for m in wire[1:])
        assert any(m["role"] == "system" and "Campaign note." in m["content"] for m in wire[1:])
        assert "Scene note." not in str(wire)
        assert "Foreign." not in str(wire)
        result = screen("scene.generate_opener", **args, mode="adapt", seed="A brass gate.")
        opener = json.loads(screen.table.harness.transport.sends[-1].body)["messages"]
        assert "A brass gate." in str(opener) and "Campaign note." in str(opener)
        assert "Return to clipped sentences." not in str(opener)
        assert "Private actor note." not in str(opener) and "Scene note." not in str(opener)
        assert result["state"]["keepable"][-1] == 2
        with pytest.raises(ApiRefused):
            screen("scene.generate_offscreen", **args, speaker=str(MARA))
        assert len(screen.table.harness.transport.sends) == 2


def test_wire_message_cadence_and_boundaries():
    from grimoire.scene_instructions.standing import compose, normalized_note, note_turn
    assert normalized_note({"text":"x"*2500,"depth":True,"every":0}) == {"text":"x"*2000,"depth":4,"every":1}
    transcript = [{"role":"user","excluded":True},{"kind":"note","role":"system"},{"role":"assistant"}]
    assert note_turn(transcript) == 2
    history = [("assistant","A"),("user","B"),("user","C"),("assistant","D")]
    values = {"world_default":"Twice", "campaign_default":"Twice", "focus":"Focus",
              "scene_note":{"text":"scene","depth":1,"every":2},
              "campaign_note":{"text":"campaign","depth":2,"every":1},
              "character_note":{"text":"actor","depth":0,"every":1}}
    system, wire = compose(values,"Mara",history,2)
    assert system.count("Twice") == 2 and system.count("Focus") == 1
    assert [r for r,_ in wire] == ["assistant","system","system","user","assistant","system"]
    assert "campaign" in wire[1][1] and "scene" in wire[2][1] and "actor" in wire[-1][1]
    _, opener = compose(values,"",[],0)
    assert len(opener) == 1 and "campaign" in opener[0][1]


@pytest.mark.parametrize("speaker",["director",str(MARA)])
def test_offscreen_generated_speaker_receives_only_its_own_standing_notes(tmp_path,speaker):
    env = Env(tmp_path)
    ledger = json.loads((env.v1 / CAMPAIGN / "appearances.json").read_text(encoding="utf-8"))
    write(env.v1, f"{CAMPAIGN}/appearances.json", json.dumps({k:v for k,v in ledger.items() if not k.startswith("pcs/")}))
    write(env.v1, SCENE, frontmatter([("identity",IDENTITY)], "**Mara:** The road is quiet.\n"))
    write(env.v1, f"{CAMPAIGN}/authors_notes.json", json.dumps({"campaign":{"text":"Watch the road."},
            "characters":{"characters:mara":{"text":"Mara counts birds."}}}))
    env.rescan()
    env.plan().apply()
    dest = env.store.root
    env.store.close()
    secure(dest)
    with Device(dest, [say("A bird leaves.")]) as screen:
        screen("continue",chat=str(CHAT))
        done = screen("scene.generate_offscreen",chat=str(CHAT),speaker=speaker)
        assert done["state"]["keepable"]
        wire = json.loads(screen.table.harness.transport.sends[0].body)["messages"]
        assert "Watch the road." in str(wire)
        assert ("Mara counts birds." in str(wire)) == (speaker == str(MARA))


def test_unverified_cadence_omits_only_affected_rule_and_reports_why(tmp_path, monkeypatch):
    env=Env(tmp_path)
    write(env.v1,SCENE,frontmatter([("identity",IDENTITY)],"**You:** Look.\n\n**Unknown speaker:** A line.\n\n**Mara:** The road.\n"))
    write(env.v1,f"{CAMPAIGN}/authors_notes.json",json.dumps({"campaign":{"text":"Always visible."},
        "scenes":{IDENTITY:{"text":"Cadence uncertain.","every":2}}}))
    env.rescan()
    env.plan().apply()
    dest=env.store.root
    env.store.close()
    secure(dest)
    with Device(dest,[say("The road turns.")]) as screen:
        args={"chat":str(CHAT)}
        # Exercise the same canonical projection supplied by a cast-repaired chat whose earlier role remains unknown.
        from grimoire.scene_responses import library
        original = library.scene_posts
        def uncertain(*call):
            header, rows = original(*call)
            return header, [{**row,"role":"unresolved"} if row["label"]=="Unknown speaker" else row for row in rows]
        monkeypatch.setattr(library,"scene_posts",uncertain)
        view=screen("instructions.read",**args)
        assert view["omissions"]=={"scene_note":"cadence_unverified"}
        screen("continue",**args)
        screen("generate",**args,speakers=[str(MARA)])
        assert "Always visible." in screen.prompts()[0] and "Cadence uncertain." not in screen.prompts()[0]


def test_combined_serving_budget_refuses_before_sending_any_model_call(tmp_path):
    from grimoire.context import Budget
    env=Env(tmp_path)
    write(env.v1,f"{CAMPAIGN}/default_prompt.md","Listen for the bell.")
    env.rescan()
    env.plan().apply()
    dest=env.store.root
    env.store.close()
    secure(dest)
    with Device(dest,[say("Unused.")]) as screen:
        screen.api.runner.budget=Budget(75)
        screen("continue",chat=str(CHAT))
        with pytest.raises(ApiRefused) as error:
            screen("generate",chat=str(CHAT),speakers=[str(MARA)])
        assert error.value.reason=="budget_too_small"
        assert not screen.prompts()
