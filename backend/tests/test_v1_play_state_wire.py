"""Which scripted-provider request carries which actor's imported standing state."""
import json

from grimoire.app.appapi import AppApi
from grimoire.context import Budget
from grimoire.generation.brief import director_brief
from grimoire.import_v1.play_state import (
    Sections, director_states, fit_director, render_director, render_speaker, speaker_state,
)
from import_fixtures import CAMPAIGN_ID, Env
from scene_fixtures import MARA, SERAPHINE, SERAPHINE_CARD, SERAPHINE_DIR, V1_CHAT, WINIFRED, hide_response_budget, say, secure
from textapi_fixtures import Device
from v1_fixture import CAMPAIGN, sha, write

MARA_STATE = ("## Current state\nMara keeps the south gate.\n\n## Knows\nThe tide ledger is forged.\n\n"
              "## Suspects\nA rival wants the harbour seal.\n")
SERA_STATE = "Seraphine trims the quay lamps.\n"
PC_STATE = "## Current state\nPlayer canary soaked through.\n\n## Knows\nPlayer knowledge canary.\n"
ARGS = {"campaign": CAMPAIGN_ID, "audience": "director"}


def library(tmp_path, **extra):
    env = Env(tmp_path)
    files = {CAMPAIGN + "/characters/mara/state.md": MARA_STATE, CAMPAIGN + "/characters/seraphine/state.md": SERA_STATE,
             CAMPAIGN + "/pcs/winifred/play/state.md": PC_STATE, **extra}
    for folder in (SERAPHINE_DIR, f"{CAMPAIGN}/characters/seraphine"):
        write(env.v1, folder + "/default.json", SERAPHINE_CARD)
    appearances = json.loads((env.v1 / CAMPAIGN / "appearances.json").read_text(encoding="utf-8"))
    appearances["characters/seraphine"]["base"] = sha(SERAPHINE_CARD)
    write(env.v1, f"{CAMPAIGN}/appearances.json", json.dumps(appearances))
    for path, text in files.items():
        write(env.v1, path, text)
    env.rescan()
    plan = env.plan()
    env.v1.rename(tmp_path / "unplugged")
    plan.apply()
    root = env.store.root
    env.store.close()
    secure(root)
    return root


def entries(store, owner, scene):
    return tuple(entry for entry, _ in director_states(store, owner, scene))


def prompts(device):
    return ["\n".join(m["content"] for m in json.loads(send.body)["messages"])
            for send in device.table.harness.transport.sends]


def scenario(device, chat):
    app = AppApi(device.api)
    etag = app.call("sources.create_source", {"source": "world:prop", "title": "Prop library"})["manifest_etag"]
    made = app.call("sources.create", {"source": "world:prop", "kind": "scenario", "expected": etag,
                                        "fields": {"title": "Fog", "premise": "Fog rolls in."}})
    app.call("play.add_card", {"chat": chat, "ref": made["ref"], "role": "scenario"})
    return app


def test_each_speaker_gets_only_its_own_state_and_the_director_no_suspicions_beside_a_player(tmp_path):
    root = library(tmp_path)
    # Mara repeats a line of her own state aloud: hers to say, so the copied-guidance screen must not object.
    with Device(root, [say("Mara keeps the south gate."), say("Evening."), say("The fog lifts.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        app = scenario(device, chat)
        before = len(device.table.harness.transport.sends)
        app.call("chronicle.campaign_states", ARGS)
        app.call("chronicle.campaign_state", {**ARGS, "actor": str(MARA)})
        assert len(device.table.harness.transport.sends) == before  # reading costs nothing
        device("post", chat=chat, text="Who is watching?")
        result = device("generate", chat=chat, director=True, speakers=[str(MARA), str(SERAPHINE)])
        assert "copied_guidance" not in json.dumps(result) and "Mara keeps the south gate." in json.dumps(result)
        sent = prompts(device)
        mara, = (p for p in sent if "You are Mara" in p)
        sera, = (p for p in sent if "You are Seraphine" in p)
        director, = (p for p in sent if "You are Mara" not in p and "You are Seraphine" not in p)
        assert "# Your state carried from earlier scenes" in mara
        for line in ("Current state: Mara keeps the south gate.", "What you know: The tide ledger is forged.",
                     "What you suspect: A rival wants the harbour seal."):
            assert line in mara
        assert "Seraphine trims the quay lamps." in sera
        # Seraphine heard Mara say her line aloud; nothing else of Mara's state reaches her.
        assert "Current state: Mara" not in sera and "forged" not in sera and "harbour seal" not in sera
        assert "quay lamps" not in mara
        assert "Character state:" in director and "Mara: Mara keeps the south gate." in director
        assert "  Knows: The tide ledger is forged." in director and "Seraphine: Seraphine trims the quay lamps." in director
        assert "harbour seal" not in director  # a player is on stage
        assert all("canary" not in p for p in sent)  # the player character's state reaches no call


def test_switching_a_state_off_or_breaking_it_leaves_the_sibling(tmp_path):
    from grimoire.core.identity import SourceRef
    from grimoire.store.layout import definition_parts

    root = library(tmp_path)
    with Device(root, [say("Three."), say("Evening.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        app = AppApi(device.api)
        mara = {**ARGS, "actor": str(MARA)}
        opened = app.call("chronicle.campaign_state", mara)
        app.call("chronicle.save_campaign_state", {
            **mara, "expected": opened["etag"], "current_state": opened["current_state"], "knows": opened["knows"],
            "suspects": opened["suspects"], "use_in_play": False})
        assert app.call("chronicle.campaign_state", mara)["knows"] == "The tide ledger is forged."
        device("post", chat=chat, text="Who is watching?")
        device("generate", chat=chat)
        sent = prompts(device)
        assert all("south gate" not in p and "forged" not in p for p in sent)
        assert any("Seraphine trims the quay lamps." in p for p in sent)
    with Device(root, [say("Four."), say("Night.")]) as device:
        store, owner = device.api.store, device.api.owner
        scene = device.api.runner.open(V1_CHAT)
        assert speaker_state(store, owner, scene, MARA) == ("", "")
        assert speaker_state(store, owner, scene, WINIFRED) == ("", "")  # a player's actor, and a PC file
        assert "quay lamps" in speaker_state(store, owner, scene, SERAPHINE)[0]
        assert entries(store, owner, scene) == ("Seraphine: Seraphine trims the quay lamps.",)
        # Damage Seraphine's stored original: her section disappears, nothing else fails.
        sera = AppApi(device.api).call("chronicle.campaign_state", {**ARGS, "actor": str(SERAPHINE)})
        assert sera["original"]
        from grimoire.import_v1._plan import read_receipts
        receipt = read_receipts(store, "fixture")
        pin = next(SourceRef.parse(r["ref"]) for r in receipt.mapping["portrayal_sidecars"]
                   if r["legacy_id"].endswith("seraphine/state.md"))
        chunk = SourceRef.parse(store.check_definition(pin).envelope.payload["original"]["chunks"][0])
        root.joinpath(*definition_parts(chunk)).write_bytes(b"corrupt")
        listed = {r["actor"]: r["status"] for r in AppApi(device.api).call("chronicle.campaign_states", ARGS)["characters"]}
        assert listed[str(SERAPHINE)].startswith("unavailable") and listed[str(MARA)] == "ok"
        assert speaker_state(store, owner, scene, SERAPHINE) == ("", "")
        assert entries(store, owner, scene) == ()


def test_a_tight_pack_drops_the_whole_speaker_block(tmp_path):
    root = library(tmp_path)
    with Device(root, [say("Three."), say("Evening.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        hide_response_budget(device, chat)
        device.api.runner.budget = Budget(24)
        device("post", chat=chat, text="Who is watching?")
        device("generate", chat=chat)
        sent = prompts(device)
        assert len(sent) == 2 and all("carried from earlier scenes" not in p for p in sent)


def test_rendering_and_fitting_rules():
    full = Sections("Here.", "A fact.", "A doubt.")
    assert render_speaker(Sections()) == ""
    assert render_speaker(Sections(knows="Only this.")) == "# Your state carried from earlier scenes\n\nWhat you know: Only this."
    assert render_director("Mara", full, suspicions=True) == "Mara: Here.\n  Knows: A fact.\n  Suspects: A doubt."
    assert render_director("Mara", full, suspicions=False) == "Mara: Here.\n  Knows: A fact."
    assert render_director("Mara", Sections(suspects="Only a doubt."), suspicions=False) == ""
    assert len(render_speaker(Sections("x" * 5000))) < 1600
    entries = ["A: " + "a" * 100, "B: " + "b" * 400, "C: c"]
    count = lambda text: len(text) // 4  # noqa: E731
    assert fit_director(entries, 10_000, count)[1] == tuple(entries)
    assert fit_director(entries, 10_000, count, max_chars=200)[1] == (entries[0],)  # the smaller third is not pulled forward
    assert fit_director(entries, 40, count)[1] == (entries[0],)  # within the characters, over the tokens
    assert fit_director(entries, 5, count) == ("", ())


def test_director_brief_drops_an_entry_that_states_a_hidden_fact():
    from grimoire.core import DIRECTOR
    from grimoire.core.authority import ControlAssignment
    from grimoire.voice.fragment import SecretFact

    controls = (ControlAssignment("c", "mara", DIRECTOR),)
    secrets = (SecretFact("vault", ("the vault code is nine",)),)
    long = "x" * 40
    states = (("Mara: waits.", "waits."), ("Sera: knows the vault code is nine.", "knows the vault code is nine."),
              ("Odo: the vault code is…", "the vault code is nine, " + long))  # clipped inside the secret's spelling
    brief = director_brief("A quiet quay.", campaign_id="c", present=["mara"], controls=controls, names={"mara": "Mara"},
                           secrets=secrets, states=states, fit_states=lambda kept: "Character state:\n" + "\n".join(kept))
    assert brief.directory == ("Character state:\nMara: waits.",)
    plain = director_brief("A quiet quay.", campaign_id="c", present=["mara"], controls=controls, names={"mara": "Mara"},
                           secrets=secrets)
    assert plain.directory == ()


def test_current_control_decides_who_reads_a_state(tmp_path):
    from dataclasses import replace

    from grimoire.core import DIRECTOR
    from grimoire.core.model import ControlAssignment

    root = library(tmp_path)
    with Device(root) as device:
        store, owner = device.api.store, device.api.owner
        device("continue", chat=str(V1_CHAT))
        scene = device.api.runner.open(V1_CHAT)
        human = scene.controller(WINIFRED)
        assert human not in (None, DIRECTOR)

        def controls(**who):
            return tuple(ControlAssignment(CAMPAIGN_ID, name, controller) for name, controller in who.items())

        # Nobody but the director on stage: V1's full disclosure, and an imported PC file still reaches no call.
        alone = replace(scene, controls=controls(winifred=DIRECTOR, mara=DIRECTOR, seraphine=DIRECTOR))
        found = entries(store, owner, alone)
        assert found[0] == ("Mara: Mara keeps the south gate.\n  Knows: The tide ledger is forged.\n"
                              "  Suspects: A rival wants the harbour seal.")
        assert len(found) == 2 and speaker_state(store, owner, alone, WINIFRED) == ("", "")
        # The same Mara handed to a player: her state leaves both calls and suspicions leave the director's.
        handed = replace(scene, controls=controls(winifred=DIRECTOR, mara=human, seraphine=DIRECTOR))
        assert speaker_state(store, owner, handed, MARA) == ("", "")
        assert entries(store, owner, handed) == ("Seraphine: Seraphine trims the quay lamps.",)
        # Unresolved control counts as a player being present and never as director control.
        unresolved = replace(scene, controls=controls(winifred=DIRECTOR, seraphine=DIRECTOR))
        assert speaker_state(store, owner, unresolved, MARA) == ("", "")
        assert entries(store, owner, unresolved) == ("Seraphine: Seraphine trims the quay lamps.",)
        # Off stage: nothing.
        away = replace(scene, cast=tuple(a for a in scene.cast if a != MARA), stage=None)
        assert speaker_state(store, owner, away, MARA) == ("", "")


def test_the_unclipped_state_is_what_the_hidden_fact_screen_reads():
    from grimoire.generation.brief import leaks
    from grimoire.voice.fragment import SecretFact

    secret = (SecretFact("vault", ("the vault code is nine",)),)
    sections = Sections("y" * 1480 + " the vault code is nine")
    shown = render_speaker(sections)
    assert leaks(shown, secret, ()) is None  # the cut removed the end of the spelling from what would be sent
    assert leaks(sections.current_state, secret, ()) == "vault"  # which is why the source is screened too


def test_a_suspicion_written_inside_unstructured_prose_is_withheld_beside_a_player(tmp_path):
    from dataclasses import replace

    from grimoire.core import DIRECTOR
    from grimoire.core.model import ControlAssignment

    root = library(tmp_path, **{CAMPAIGN + "/characters/mara/state.md":
                                "Mara waits.\n\n## Suspects\nThe harbour master took the seal.\n"})
    with Device(root) as device:
        store, owner = device.api.store, device.api.owner
        device("continue", chat=str(V1_CHAT))
        scene = device.api.runner.open(V1_CHAT)
        assert "harbour master" in speaker_state(store, owner, scene, MARA)[0]  # her own call still has all of it
        assert entries(store, owner, scene) == ("Seraphine: Seraphine trims the quay lamps.",)
        alone = replace(scene, controls=tuple(ControlAssignment(CAMPAIGN_ID, name, DIRECTOR)
                                              for name in ("winifred", "mara", "seraphine")))
        assert "harbour master" in entries(store, owner, alone)[0]


def test_state_is_left_out_before_a_full_prompt_budget_refuses_the_turn(tmp_path):
    from grimoire.textapi import ApiRefused

    root = library(tmp_path, **{CAMPAIGN + "/default_prompt.md": "Listen for the bell."})
    with Device(root, [say("Three.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        runner = device.api.runner
        offered = []
        original = runner._carried_state

        def spy(*args):
            offered.append(original(*args))
            return offered[-1]

        runner._carried_state = spy
        sent = []
        for tokens in range(60, 2000, 5):  # the smallest budget the standing prompt fits at all
            runner.budget = Budget(tokens)
            offered.clear()
            try:
                device("generate", chat=chat, speakers=[str(MARA)])
            except ApiRefused as refused:
                assert refused.reason == "budget_too_small"
                continue
            sent = prompts(device)
            break
        assert len(sent) == 1 and "Listen for the bell." in sent[0]
        # The pack had room, the complete prompt did not: the state was dropped and the turn went ahead.
        assert offered and offered[-1][0] and "carried from earlier scenes" not in sent[0]
