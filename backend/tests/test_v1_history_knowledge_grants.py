"""The released reader and an ordinary V2 actor request agree about exact named statements."""

import json
from base64 import b64decode
from contextlib import closing
from dataclasses import replace
from hashlib import sha256

import pytest

from grimoire.app.appapi import AppApi
from grimoire.store.layout import address_parts, manifest_parts
from grimoire.textapi import ApiRefused
from grimoire.voice.fragment import SecretFact
from import_fixtures import ARCHIVE, CAMPAIGN_ID, SCENE_WITH_SERAPHINE, Env
from scene_fixtures import MARA, SERAPHINE, SERAPHINE_CARD, SERAPHINE_DIR, V1_CHAT, say, secure
from test_v1_history_knowledge_release import KNOWLEDGE_FILE, document, statement
from test_v1_play_state_wire import library, prompts, scenario
from test_v1_portrayal_release import run_tagged, tagged  # noqa: F401
from test_variant_frozen_generation import replay_scene
from textapi_fixtures import DESKTOP, Device, pair_devices, phone_library, serving
from v1_fixture import CAMPAIGN, SID, sha, write


def test_named_post_access_matches_released_classification_on_the_actor_wire(tmp_path, tagged):  # noqa: F811
    env = Env(tmp_path)
    with closing(env.store):
        path = f"{CAMPAIGN}/appearances.json"
        for folder in (SERAPHINE_DIR, f"{CAMPAIGN}/characters/seraphine"):
            write(env.v1, folder + "/default.json", SERAPHINE_CARD)
        appearances = json.loads((env.v1 / path).read_text(encoding="utf-8"))
        appearances["characters/seraphine"]["base"] = sha(SERAPHINE_CARD)
        for row in appearances.values():
            row["presence"] = {SID: [{"start": 1, "end": None}]}
        write(env.v1, path, json.dumps(appearances))
        scene = f"{CAMPAIGN}/scenes/{SID}.md"
        route = "/api/worlds/saltmarch/characters/mara/versions/default/images/avatar"
        original = (env.v1 / scene).read_text(encoding="utf-8")
        write(env.v1, scene, original.replace("I knock on the door.",
              f"I knock on the door. Night code canary. ![Hidden compass caption]({route})"))
        write(env.v1, f"{CAMPAIGN}/regex.json", json.dumps({"rules": [
            {"id": "omit-code", "pattern": r" Night code canary\.", "replacement": "", "targets": ["user"],
             "applies": ["prompt"]},
        ]}))
        oracle = run_tagged(tagged, env, r'''
import json
from grimoire.store import knowledge as k, knowledge_scene as ks
from grimoire.store.context.epistemic import _classification as c

cid = %r
sid = %r
identity, messages, facts = ks.current(cid, sid)
audiences = ks.audiences_for(cid)
actor = "characters:seraphine"
mara = "characters:mara"
positions = [next(i for i, m in enumerate(messages) if text in m["content"])
             for text in ("I knock on the door.", "The door opens.", "Someone waits inside.")]

def row(i, status, who=actor):
    return {"audience": who, "audience_name": "Seraphine" if who == actor else "Unknown",
            "status": status, "note": "Private ledger canary.", "source": "manual",
            "created": "2026-01-01T00:00:00Z",
            "subject": {"kind": "posts", "scene": identity,
                        "posts": [k.fingerprint(messages[positions[i]], {})]}}

entries = {"k-00000001": row(0, "unaware", "groups:unknown"), "k-00000002": row(0, "knows"),
           "k-00000003": row(1, "knows"), "k-00000004": row(1, "suspects"),
           "k-00000005": row(2, "unaware"), "k-00000006": row(2, "knows")}
presence = {actor.replace(":", "/"): {"presence": {sid: [{"start": 1}]}},
            mara.replace(":", "/"): {"presence": {sid: [{"start": 1}]}}}
source = c._Source(cid, True, presence, entries, audiences, {}, {})
scene = c._Scene(sid, identity, messages, (), (), {}, (), {}, facts, "", None, True)
checked = c._Env(source, scene, c._overrides(entries, audiences, identity))
print(json.dumps({"classes": [c._post_class(checked, actor, i)[0] for i in positions],
                  "ledger": {"version": 1, "entries": entries}}))
''' % (CAMPAIGN_ID, SID))
        assert oracle["classes"] == ["known", "suspected", "narrator_only"]
        write(env.v1, KNOWLEDGE_FILE, json.dumps(oracle["ledger"]))
        env.rescan()
        transfer = env.plan()
        env.v1.rename(tmp_path / "offline")
        transfer.apply()
        root = env.store.root
    secure(root)
    with Device(root, [say("Mara listens."), say("Seraphine listens."), say("A bell sounds.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        device("post", chat=chat, text="What happened?")
        device("generate", chat=chat, speakers=[str(MARA), str(SERAPHINE)], director=True)
        mara, = (wire for wire in prompts(device) if "You are Mara" in wire)
        sera, = (wire for wire in prompts(device) if "You are Seraphine" in wire)
        assert "Known from a reviewed V1 post" in sera and "I knock on the door." in sera
        assert "Suspected from a reviewed V1 post" in sera and "The door opens." in sera
        assert sera.count("The door opens.") == 1
        assert "Someone waits inside." not in sera
        assert "I knock on the door." not in mara and "The door opens." in mara
        director, = (wire for wire in prompts(device) if wire not in (mara, sera))
        assert "Known from a reviewed V1 post" not in director and "Suspected from a reviewed V1 post" not in director
        assert all(canary not in wire for wire in prompts(device)
                   for canary in ("Private ledger canary.", "Night code canary.", "Hidden compass caption"))
        api = AppApi(device.api)
        asked = {"campaign": CAMPAIGN_ID, "audience": "director"}
        ledger = api.call("chronicle.v1_knowledge", asked)["ledger"]
        assert {row["id"] for row in ledger["rows"] if row["applicability"] == "actor_context"} == {"k-00000002", "k-00000004"}
        report, = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": KNOWLEDGE_FILE})["rows"]
        named = next(use for use in report["uses"] if use["operation"] == "use_named_post_knowledge")
        assert named["status"] == "partial" and set(named["entries"]) == {"k-00000002", "k-00000004"}


@pytest.mark.parametrize("hold", ("manifest-title", "manifest-metadata", "manifest-type", "receipt-head"))
def test_cold_paired_actor_reads_labeled_knowledge_then_a_held_receipt_prevents_dispatch(tmp_path, monkeypatch, hold):
    from grimoire.core.identity import SourceRef
    from grimoire.import_v1._receipts import RECEIPT_ENTITY, RECEIPT_KIND
    from grimoire.sync.turns import open_conflicts

    ready = statement(status="suspects")
    ready["subject"]["posts"][0]["digest"] = sha256(b"The door opens.").hexdigest()[:16]
    root = library(tmp_path, **{KNOWLEDGE_FILE: document(ready)})
    phone = phone_library(tmp_path / "telephone")
    pair_devices(root, phone)
    with Device(root, runtime=False) as desktop, serving(desktop) as peer:
        with Device(phone, [say("Seraphine listens."), say("She waits.")], peers={DESKTOP: peer.address}) as receiver:
            assert receiver("sync", peer=DESKTOP)["status"] == "synced"
            chat = str(V1_CHAT)
            receiver("continue", chat=chat)
            receiver("post", chat=chat, text="What happened?")
            answer = receiver("generate", chat=chat, speakers=[str(SERAPHINE)])
            wire, = prompts(receiver)
            assert "Suspected from a reviewed V1 post: The door opens." in wire
            assert "Director ledger canary." not in wire
            rows, use = _knowledge_reports(receiver)
            assert rows == {"k-00000000"} and use["status"] == "verified"
            receiver("keep", chat=chat, take=1, turn=answer["state"]["open_turn"])
            receiver("post", chat=chat, text="What do you suspect?")
            source = f"import:{ARCHIVE}"
            store = receiver.api.store
            receipt = "/".join(manifest_parts(source))
            scene = "/".join(address_parts(V1_CHAT))
            manifest = store.read_source(source).manifest
            receipt_key = f"{RECEIPT_KIND}/{RECEIPT_ENTITY}"
            receipt_parts = address_parts(SourceRef(source, RECEIPT_KIND, RECEIPT_ENTITY, manifest.heads[receipt_key]))
            exact_receipt = "/".join(receipt_parts)
            if hold == "receipt-head":
                original_receipt = store.read_exact(exact_receipt)
                root.joinpath(*receipt_parts).write_bytes(original_receipt + b" \n")
            else:
                for device, title, flag in ((desktop, "Desktop archive title", True), (receiver, "Phone archive title", 1)):
                    local = device.api.store
                    prior = local.read_source(source)
                    label = flag if hold == "manifest-type" else title
                    changed = (replace(prior.manifest, title=title) if hold == "manifest-title" else
                               replace(prior.manifest, extra={**prior.manifest.extra, "device_review": label}))
                    tx = local.transaction()
                    tx.put(changed, prior.etag)
                    tx.commit(device.table.owner)
            held_path = exact_receipt if hold == "receipt-head" else receipt
            witnesses = {path: store.read_exact(path) for path in (receipt, exact_receipt, scene)}
            transport = receiver.table.harness.transport
            connect = transport.connect

            def sync_at_send(*args, **kwargs):
                assert receiver("sync", peer=DESKTOP)["status"] == "conflicts"
                keeps, complete = open_conflicts(store, held_path, (held_path,), require_kept=True)
                assert complete and held_path in keeps
                assert {path: store.read_exact(path) for path in witnesses} == witnesses
                return connect(*args, **kwargs)

            monkeypatch.setattr(transport, "connect", sync_at_send)
            refused = receiver("generate", chat=chat, speakers=[str(SERAPHINE)])
            assert "knowledge_changed" in json.dumps(refused)
            rows, use = _knowledge_reports(receiver)
            assert rows == set() and use["status"] == "pending"
            assert prompts(receiver) == [wire]
            ledger, inspect = _knowledge_custody(receiver)
            if hold == "manifest-title":
                assert b64decode(ledger["original"]) == document(ready).encode()
                assert ledger["rows"][0]["note"] == ready["note"] and inspect == "verified"
            else:
                assert ledger["original"] is None and ledger["rows"] == [] and inspect == "unavailable"


@pytest.mark.parametrize("returned_to_director", (False, True))
def test_control_change_at_connect_stops_a_prepared_actor_grant(tmp_path, monkeypatch, returned_to_director):
    ready = statement(status="suspects")
    ready["subject"]["posts"][0]["digest"] = sha256(b"The door opens.").hexdigest()[:16]
    root = library(tmp_path, **{KNOWLEDGE_FILE: document(ready)})
    with Device(root, [say("Seraphine listens.")]) as device:
        chat, actor = str(V1_CHAT), str(SERAPHINE)
        device("continue", chat=chat)
        scenario(device, chat)
        device("post", chat=chat, text="What happened?")
        api = AppApi(device.api)
        scope = {"campaign": CAMPAIGN_ID, "audience": "director"}
        assert api.call("chronicle.v1_knowledge", scope)["ledger"]["rows"][0]["applicability"] == "actor_context"
        transport = device.table.harness.transport
        connect = transport.connect

        def change_control(*args, **kwargs):
            device("seat", chat=chat, actor=actor, player=device.api.owner)
            assert api.call("chronicle.v1_knowledge", scope)["ledger"]["rows"][0]["applicability"] == "pending"
            if returned_to_director:
                device("seat", chat=chat, actor=actor, player="director")
            return connect(*args, **kwargs)

        monkeypatch.setattr(transport, "connect", change_control)
        result = device("generate", chat=chat, speakers=[actor])
        assert "knowledge_changed" in json.dumps(result)
        assert prompts(device) == []


@pytest.mark.parametrize("sibling_matches", (True, False))
def test_selected_response_parts_are_atomic_and_an_independent_grant_still_applies(tmp_path, sibling_matches):
    key, variant = "r-" + "a" * 32, "1" * 32

    def part(name, text):
        return {"key": key, "variant": variant, "part": name, "digest": sha256(text.encode()).hexdigest()[:16]}

    main = part("", "A light.")
    tail = part("resume", "The tide rises.")
    both = statement(status="knows", key=key)
    both["subject"]["posts"] = [main, tail if sibling_matches else part("resume", "The older tide.")]
    single = statement(status="knows", key=key)
    single["subject"]["posts"] = [tail]
    device, _ = replay_scene(tmp_path, [say("Seraphine considers the light.")], split=True,
                             variant_id=variant, knowledge=document(both, single), seraphine_voice=True)
    with device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        device("post", chat=chat, text="What did you learn?")
        device("generate", chat=chat, speakers=[str(SERAPHINE)])
        wire, = prompts(device)
        assert ("Known from a reviewed V1 post: A light." in wire) is sibling_matches
        assert "Known from a reviewed V1 post: The tide rises." in wire


def test_current_actor_rename_stales_positive_text_and_keeps_named_withholding(tmp_path):
    hearsay = statement(status="suspects")
    hearsay["subject"]["posts"][0]["digest"] = sha256(b"The door opens.").hexdigest()[:16]
    withheld = statement(key="p-" + "0" * 30 + "13")
    root = library(tmp_path, **{KNOWLEDGE_FILE: document(hearsay, withheld)})
    with Device(root, [say("The watch continues.")]) as device:
        store = device.api.store
        actor = store.read(SERAPHINE)
        transaction = store.transaction()
        transaction.put(replace(actor.envelope, payload={**actor.envelope.payload, "local_name": "Serafina"}), actor.etag)
        transaction.commit(device.table.owner)
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        device("post", chat=chat, text='"What have you heard?"')
        device("generate", chat=chat, speakers=[str(SERAPHINE)])
        wire, = prompts(device)
        assert "You are Serafina" in wire
        assert "Suspected from a reviewed V1 post" not in wire
        assert "The door opens." in wire and "Someone waits inside." not in wire


def test_owned_response_revision_does_not_inherit_a_grant_and_remains_withheld_where_named(tmp_path):
    key, variant = "r-" + "a" * 32, "1" * 32
    stale = statement(status="knows", key=key)
    stale["subject"]["posts"][0].update(variant=variant, digest=sha256(b"A light.").hexdigest()[:16])
    denial = statement("characters:mara", status="unaware", key=key)
    denial["audience_name"] = "Mara"
    device, group = replay_scene(tmp_path, [say("Mara looks up."), say("Seraphine looks away.")],
                                variant_id=variant, knowledge=document(stale, denial), seraphine_voice=True)
    with device:
        chat = str(V1_CHAT)
        choice = device("responses.compare", chat=chat, group=group)
        reviewed = device("responses.revise", chat=chat, group=group, variant=variant,
                          expected=choice["expected"], content="The lamp has changed.")
        replacement, = (row["id"] for row in reviewed["variants"] if row["id"] != variant)
        device("responses.activate", chat=chat, group=group, variant=replacement, expected=reviewed["expected"])
        device("continue", chat=chat)
        device("post", chat=chat, text="What changed?")
        device("generate", chat=chat, speakers=[str(MARA), str(SERAPHINE)])
        mara, = (wire for wire in prompts(device) if "You are Mara" in wire)
        sera, = (wire for wire in prompts(device) if "You are Seraphine" in wire)
        assert "The lamp has changed." not in mara
        assert "Known from a reviewed V1 post" not in sera and "A light." not in sera


@pytest.mark.parametrize("status", ("unaware", "suspects"))
def test_whole_scene_withholding_still_applies_to_unkeyed_dialogue(tmp_path, status):
    row = statement(status=status)
    row["subject"] = {"kind": "scene", "scene": row["subject"]["scene"], "digest": "0" * 64}
    marker = ' <!-- grimoire-response {"post_id": "00000000000000000000000000000011"} -->'
    scene = SCENE_WITH_SERAPHINE.replace(marker, "")
    root = library(tmp_path, **{KNOWLEDGE_FILE: document(row), f"{CAMPAIGN}/scenes/{SID}.md": scene})
    with Device(root, [say("Mara waits."), say("Seraphine waits.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        device("post", chat=chat, text='"What happened?"')
        device("generate", chat=chat, speakers=[str(MARA), str(SERAPHINE)])
        mara, = (wire for wire in prompts(device) if "You are Mara" in wire)
        sera, = (wire for wire in prompts(device) if "You are Seraphine" in wire)
        assert "I knock on the door." in mara
        assert "I knock on the door." not in sera and "The door opens." not in sera


def test_atomic_grant_rejects_an_image_only_sibling_but_keeps_single_post_grants(tmp_path):
    image = "![A private image caption](/api/worlds/saltmarch/characters/mara/versions/default/images/avatar)"
    scene = SCENE_WITH_SERAPHINE.replace("Someone waits inside.", image)
    first = statement(status="knows")
    first["subject"]["posts"][0]["digest"] = sha256(b"The door opens.").hexdigest()[:16]
    sibling = statement(key="p-" + "0" * 30 + "13")["subject"]["posts"][0]
    sibling["digest"] = sha256(image.encode()).hexdigest()[:16]
    first["subject"]["posts"].append(sibling)
    independent = statement(status="suspects", key="p-" + "0" * 30 + "11")
    independent["subject"]["posts"][0]["digest"] = sha256(b"I knock on the door.").hexdigest()[:16]
    root = library(tmp_path, **{KNOWLEDGE_FILE: document(first, independent), f"{CAMPAIGN}/scenes/{SID}.md": scene})
    with Device(root, [say("Seraphine looks up.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        device("post", chat=chat, text='"What happened?"')
        device("generate", chat=chat, speakers=[str(SERAPHINE)])
        wire, = prompts(device)
        assert "Known from a reviewed V1 post: The door opens." not in wire
        assert "Suspected from a reviewed V1 post: I knock on the door." in wire


@pytest.mark.parametrize("independently_granted", (False, True))
def test_native_secret_screen_withholds_all_parts_of_an_atomic_grant(tmp_path, independently_granted):
    both = statement(status="knows")
    both["subject"]["posts"][0]["digest"] = sha256(b"The door opens.").hexdigest()[:16]
    sibling = statement(key="p-" + "0" * 30 + "13")["subject"]["posts"][0]
    sibling["digest"] = sha256(b"Someone waits inside.").hexdigest()[:16]
    both["subject"]["posts"].append(sibling)
    single = statement(status="suspects", key="p-" + "0" * 30 + "11")
    single["subject"]["posts"][0]["digest"] = sha256(b"I knock on the door.").hexdigest()[:16]
    fallback = statement(status="knows")
    fallback["created"] = "2025-12-31T00:00:00Z"
    fallback["subject"]["posts"][0]["digest"] = both["subject"]["posts"][0]["digest"]
    ledger = document(both, single, fallback) if independently_granted else document(both, single)
    root = library(tmp_path, **{KNOWLEDGE_FILE: ledger})
    with Device(root, [say("Seraphine waits.")]) as device:
        device.api.runner.secrets = (SecretFact("door", ("Someone waits inside",)),)
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        device("post", chat=chat, text='"What happened?"')
        device("generate", chat=chat, speakers=[str(SERAPHINE)])
        wire, = prompts(device)
        assert ("Known from a reviewed V1 post: The door opens." in wire) is independently_granted
        assert "Someone waits inside." not in wire
        assert "Suspected from a reviewed V1 post: I knock on the door." in wire
        from grimoire.testing.fileops import snapshot

        before = snapshot(root)
        expected = {"k-00000001"}
        if independently_granted:
            expected.add("k-00000002")
        rows, use = _knowledge_reports(device)
        assert rows == expected and set(use["entries"]) == expected
        assert use["status"] == "partial"
        assert snapshot(root) == before and prompts(device) == [wire]
        device.api.runner.secrets = ()
        rows, _ = _knowledge_reports(device)
        assert {"k-00000000", "k-00000001"} <= rows



@pytest.mark.parametrize("length", (1470, 2898))
def test_knowledge_reports_credit_only_the_exact_grant_that_fits(tmp_path, length):
    duplicate = ("A flag was left on the roof. " * 120)[:length - 20] + " The copper pennant."
    scene = f"{CAMPAIGN}/scenes/{SID}.md"
    history = SCENE_WITH_SERAPHINE.replace("The door opens.", duplicate).replace("Someone waits inside.", duplicate)
    older = statement(status="knows")
    newer = statement(status="knows", key="p-" + "0" * 30 + "13")
    for row in (older, newer):
        row["subject"]["posts"][0]["digest"] = sha256(duplicate.encode()).hexdigest()[:16]
    root = library(tmp_path, **{KNOWLEDGE_FILE: document(older, newer), scene: history})
    applied = {"k-00000001"} if length < 2400 else set()
    with Device(root, [say("Seraphine looks up.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        device("post", chat=chat, text="What do you remember?")
        device("generate", chat=chat, speakers=[str(SERAPHINE)])
        wire, = prompts(device)
        assert wire.count("Known from a reviewed V1 post:") == len(applied)
        rows, use = _knowledge_reports(device)
        assert rows == applied
        assert set(use["entries"]) == applied
        assert use["status"] == ("partial" if applied else "pending")



def test_knowledge_reports_use_the_brief_rebuilt_to_fit_standing_instructions(tmp_path):
    from grimoire.context import Budget

    marker = "The white pennant is folded beneath the lantern. "
    quote = (marker * 22).strip()
    grant = statement(status="knows")
    grant["subject"]["posts"][0]["digest"] = sha256(quote.encode()).hexdigest()[:16]
    root = library(tmp_path, **{
        KNOWLEDGE_FILE: document(grant),
        f"{CAMPAIGN}/scenes/{SID}.md": SCENE_WITH_SERAPHINE.replace("The door opens.", quote),
        f"{CAMPAIGN}/default_prompt.md": "Listen for the evening bell.",
    })
    with Device(root, [say("Seraphine listens."), say("She holds up the lantern.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        device("post", chat=chat, text='"Can you hear the bell?"')
        runner = device.api.runner
        for tokens in range(60, 1150, 5):
            runner.budget = Budget(tokens)
            try:
                reply = device("generate", chat=chat, speakers=[str(SERAPHINE)])
            except ApiRefused as refused:
                assert refused.reason == "budget_too_small"
            else:
                break
        else:
            pytest.fail("No ordinary request fit the input budget.")
        wire, = prompts(device)
        assert "Listen for the evening bell." in wire
        assert "Known from a reviewed V1 post:" not in wire
        rows, use = _knowledge_reports(device)
        assert rows == set() and use["status"] == "pending"
        device("keep", chat=chat, take=1, turn=reply["state"]["open_turn"])
        device("post", chat=chat, text='"What else do you remember?"')
        runner.budget = Budget(4000)
        device("generate", chat=chat, speakers=[str(SERAPHINE)])
        assert "Known from a reviewed V1 post: " + marker in prompts(device)[1]
        rows, use = _knowledge_reports(device)
        assert rows == {"k-00000000"} and use["status"] == "verified"


def test_failed_native_stage_and_standalone_review_leave_positive_coverage_pending(tmp_path, monkeypatch):
    from grimoire.reviewapi import ReviewApi
    from grimoire.testing.fileops import snapshot

    grant = statement(status="knows")
    grant["subject"]["posts"][0]["digest"] = sha256(b"The door opens.").hexdigest()[:16]
    root = library(tmp_path, **{KNOWLEDGE_FILE: document(grant)})
    with Device(root, [say("Seraphine listens.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        device("post", chat=chat, text="What do you remember?")
        assert device.api.runner.read_scene(V1_CHAT).stage is None
        rows, use = _knowledge_reports(device)
        assert rows == {"k-00000000"} and use["status"] == "verified"

        class FailedStage:
            def latest(self, _chat):
                raise OSError("synthetic unavailable native Stage")

        before = snapshot(root)
        with monkeypatch.context() as patch:
            patch.setattr(device.api.runner, "stages", FailedStage())
            rows, use = _knowledge_reports(device)
            assert rows == set() and use["status"] == "pending"
            with pytest.raises(ApiRefused) as refused:
                device("generate", chat=chat, speakers=[str(SERAPHINE)])
            assert refused.value.reason == "stage_unreadable"
        assert snapshot(root) == before and prompts(device) == []

        detached = ReviewApi(device.api.store, device.api.authority, owner=device.api.owner, handle=device.api.owner_handle)
        report, = detached.call("v1.file_coverage", {"archive_id": ARCHIVE, "path": KNOWLEDGE_FILE})["rows"]
        by_operation = {use["operation"]: use for use in report["uses"]}
        assert by_operation["inspect_knowledge"]["status"] == "verified"
        assert by_operation["use_named_post_knowledge"]["status"] == "pending"
        rows, use = _knowledge_reports(device)
        assert rows == {"k-00000000"} and use["status"] == "verified"
        assert snapshot(root) == before and prompts(device) == []


@pytest.mark.parametrize("phase", ("actor", "decision", "planning", "retry", "fallback"))
def test_native_stage_change_withholds_a_prepared_actor_knowledge_request(tmp_path, monkeypatch, phase):
    from grimoire.core.inference import InferenceStage
    from grimoire.decisionstore import DecisionLibrary
    from grimoire.play.stages import StageBook
    from grimoire.staging import Absence, Area, Placement, Stage
    from grimoire.testing.providers import ConnectFail
    from test_play_decisions import tactics

    grant = statement(status="knows")
    grant["subject"]["posts"][0]["digest"] = sha256(b"The door opens.").hexdigest()[:16]
    root = library(tmp_path, **{KNOWLEDGE_FILE: document(grant)})
    retry = phase in ("retry", "fallback")
    steps = ([ConnectFail("timeout")] if retry else []) + [say("2"), say("Seraphine listens.")]
    with Device(root, steps) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        runner = device.api.runner
        runner.stages = book = StageBook()
        if phase == "decision":
            runner.policy = replace(runner.policy, per_turn_call_caps={InferenceStage.DECISION: 1})
            runner.decisions = DecisionLibrary(device.api.store, device.api.authority,
                device.api.authority.handle_for("app:decisions", trusted=True))
            runner.set_agendas([tactics(SERAPHINE)])
        if phase == "planning":
            runner.policy = replace(runner.policy, per_turn_call_caps={InferenceStage.PLANNING: 1})
        if retry:
            runner.policy = replace(runner.policy, max_attempts_per_call=2)
        if phase == "fallback":
            route, = runner.runtime._routes
            runner.runtime._routes = (route, replace(route, model="reviewed-fallback"))
        cast = runner.read_scene(V1_CHAT).cast
        here = Stage(CAMPAIGN_ID, V1_CHAT.chat_id, 1, (Area("hall"),), (), cast,
                     tuple(Placement(actor, area="hall") for actor in cast), ())
        book.put(V1_CHAT, here)
        device("post", chat=chat, text='"What happened?"')
        rows, use = _knowledge_reports(device)
        assert rows == {"k-00000000"} and use["status"] == "verified"
        transport = device.table.harness.transport
        connect = transport.connect

        def change_stage(*args, **kwargs):
            connection = connect(*args, **kwargs)
            moved = replace(here, as_of=2, placements=tuple(Placement(actor, area="hall") for actor in cast
                            if actor != SERAPHINE), absences=(Absence(SERAPHINE),))
            book.put(V1_CHAT, moved)
            return connection

        with monkeypatch.context() as patch:
            patch.setattr(transport, "connect", change_stage)
            device("generate", chat=chat, speakers=[str(SERAPHINE)])
        assert not transport.sends
        expected = {"decision": InferenceStage.DECISION, "planning": InferenceStage.PLANNING}.get(
            phase, InferenceStage.NPC_GENERATION)
        calls = runner.scenes.turns(V1_CHAT).last.record.takes[-1].calls
        call, = [call for call in calls if call.stage is expected]
        assert call.attempts[-1].outcome == "not_sent"
        assert call.attempts[-1].usage.input_tokens == call.attempts[-1].usage.output_tokens == 0
        if retry:
            assert len(transport.connects) == 2
            model = "reviewed-fallback" if phase == "fallback" else runner.runtime._routes[0].model
            assert call.attempts[-1].route.endswith(model)
        rows, use = _knowledge_reports(device)
        assert rows == set() and use["status"] == "pending"
        with pytest.raises(ApiRefused) as refused:
            device("generate", chat=chat, speakers=[str(SERAPHINE)])
        assert refused.value.reason == "not_on_stage"
        assert not transport.sends


def test_knowledge_reports_wait_for_the_whole_cast_to_be_seated(tmp_path):
    from v1_fixture import STAMP, frontmatter

    previous = "002--the-previous-watch"
    second = f"{CAMPAIGN}/scenes/{previous}.md"
    grant = statement(status="knows")
    grant["subject"]["posts"][0]["digest"] = sha256(b"The door opens.").hexdigest()[:16]
    env = Env(tmp_path)
    with closing(env.store):
        for folder in (SERAPHINE_DIR, f"{CAMPAIGN}/characters/seraphine"):
            write(env.v1, folder + "/default.json", SERAPHINE_CARD)
        appearances_path = f"{CAMPAIGN}/appearances.json"
        appearances = json.loads((env.v1 / appearances_path).read_text(encoding="utf-8"))
        seraphine = appearances["characters/seraphine"]
        seraphine["base"] = sha(SERAPHINE_CARD)
        seraphine["scenes"].append(previous)
        seraphine["presence"][previous] = [{"start": 0, "end": None}]
        write(env.v1, appearances_path, json.dumps(appearances))
        write(env.v1, KNOWLEDGE_FILE, document(grant))
        write(env.v1, second, frontmatter(
            [("title", "The previous watch"), ("model", "''"), ("created", STAMP), ("updated", STAMP),
             ("identity", "00000000000000000000000000000042")],
            '**Seraphine:** <!-- grimoire-response {"post_id": "00000000000000000000000000000043"} -->\n'
            "The previous window opened.\n"))
        env.rescan()
        plan = env.plan()
        sibling, = [row["chat"] for row in plan.review()["mapping"]["scenes"] if row["legacy_id"].endswith(second)]
        env.v1.rename(tmp_path / "offline")
        plan.apply()
        root = env.store.root
    secure(root)
    with Device(root, [say("Seraphine listens.")]) as device:
        device("continue", chat=sibling)
        chat = str(V1_CHAT)
        before = device.api.runner.read_scene(V1_CHAT).controls
        assert device.api.runner.read_scene(V1_CHAT).controller(MARA) is None
        rows, use = _knowledge_reports(device)
        assert rows == set() and use["status"] == "pending"
        with pytest.raises(ApiRefused) as refused:
            device("generate", chat=chat, speakers=[str(SERAPHINE)])
        assert refused.value.reason == "unassigned_actor"
        assert device.api.runner.read_scene(V1_CHAT).controls == before and prompts(device) == []
        device("continue", chat=chat)
        device("post", chat=chat, text='"What happened?"')
        rows, use = _knowledge_reports(device)
        assert rows == {"k-00000000"} and use["status"] == "verified"
        device("generate", chat=chat, speakers=[str(SERAPHINE)])
        assert "Known from a reviewed V1 post: The door opens." in prompts(device)[0]


def test_knowledge_reports_wait_for_a_framed_action_to_be_decided(tmp_path):
    from types import SimpleNamespace

    from grimoire.core import Event, Moment, Perception
    from grimoire.evidencestore import EvidenceLibrary
    from grimoire.testing.fileops import snapshot
    from grimoire.textapi import TextApi
    from store_helpers import OWNER
    from test_scene_labelling import HINDERED, judged

    grant = statement(status="knows")
    grant["subject"]["posts"][0]["digest"] = sha256(b"The door opens.").hexdigest()[:16]
    root = library(tmp_path, **{KNOWLEDGE_FILE: document(grant)})
    with judged(root, HINDERED, steps=[say("Seraphine notices.")]) as table:
        api = TextApi(table.store, table.authority, owner=OWNER, runtime=table.harness.runtime)
        api.runner = table.runner
        device = SimpleNamespace(api=api)
        chat = str(V1_CHAT)
        api.call("continue", {"chat": chat})
        player = table.runner.read_scene(V1_CHAT).persona
        records = []
        for number, description in enumerate(("The lowest rope holds weight.", "The upper rigging is wet."), 1):
            event = f"e-rigging-{number}"
            moment = Moment(number)
            records.extend((
                Event(CAMPAIGN_ID, event, description, moment, "director"),
                Perception(CAMPAIGN_ID, f"p-rigging-{number}", player, event, "witnessed", description,
                           moment, "director", confirmed=True),
            ))
        EvidenceLibrary(table.store, table.owner, owner=OWNER).append(CAMPAIGN_ID, records).commit()
        table.runner.post(V1_CHAT, table.owner, "*I climb the rigging*")
        label = table.runner.label(V1_CHAT, table.owner)
        assert label.state == "proposed", label.reason
        assert table.runner.confirm(V1_CHAT, table.owner) is None
        prior = snapshot(root)
        rows, use = _knowledge_reports(device)
        assert rows == set() and use["status"] == "pending"
        assert snapshot(root) == prior and table.harness.prompts() == []
        with pytest.raises(ApiRefused) as refused:
            api.call("generate", {"chat": chat, "speakers": [str(SERAPHINE)]})
        assert refused.value.reason == "undecided_attempt"
        table.runner.decide(V1_CHAT, table.owner, "partial", cites=("f1", "f2"), consequences=("s1",))
        rows, use = _knowledge_reports(device)
        assert rows == {"k-00000000"} and use["status"] == "verified"
        api.call("generate", {"chat": chat, "speakers": [str(SERAPHINE)]})
        assert "Known from a reviewed V1 post: The door opens." in table.harness.prompts()[0]


@pytest.mark.parametrize("failure_timing", ("before", "connect"))
def test_incomplete_native_evidence_withholds_only_the_reviewed_grant(tmp_path, monkeypatch, failure_timing):
    grant = statement(status="knows")
    grant["subject"]["posts"][0]["digest"] = sha256(b"The door opens.").hexdigest()[:16]
    root = library(tmp_path, **{KNOWLEDGE_FILE: document(grant)})
    stray = root / "campaigns" / CAMPAIGN_ID / "evidence" / "belief" / "notes.txt"
    with Device(root, [say("Seraphine looks up."), say("Seraphine thinks.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        device("post", chat=chat, text='"What happened?"')
        rows, use = _knowledge_reports(device)
        assert rows == {"k-00000000"} and use["status"] == "verified"
        transport = device.table.harness.transport
        connect = transport.connect

        def break_evidence():
            stray.parent.mkdir(parents=True, exist_ok=True)
            stray.write_text("An unclassified synthetic note.", encoding="utf-8")
            assert len(device.api.runner._knowledge(V1_CHAT)[0].problems) == 1
            rows, use = _knowledge_reports(device)
            assert rows == set() and use["status"] == "pending"

        def break_on_connect(*args, **kwargs):
            connection = connect(*args, **kwargs)
            break_evidence()
            return connection

        with monkeypatch.context() as patch:
            if failure_timing == "before":
                break_evidence()
            else:
                patch.setattr(transport, "connect", break_on_connect)
            device("generate", chat=chat, speakers=[str(SERAPHINE)])
        if failure_timing == "connect":
            assert not transport.sends
            device("generate", chat=chat, speakers=[str(SERAPHINE)])
        wire, = prompts(device)
        assert "Known from a reviewed V1 post: The door opens." not in wire


def test_healthy_native_memory_correction_at_connect_revokes_prepared_grant(tmp_path, monkeypatch):
    from grimoire.core import DIRECTOR, Moment
    from grimoire.memory import MemoryCorrection
    from test_scene_intentions import WATCH, establish, warn

    grant = statement(status="knows")
    grant["subject"]["posts"][0]["digest"] = sha256(b"The door opens.").hexdigest()[:16]
    root = library(tmp_path, **{KNOWLEDGE_FILE: document(grant)})
    with Device(root, [say("Seraphine looks up."), say("Seraphine looks down.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        device("post", chat=chat, text='"What happened?"')
        device.api.runner.secrets = (SecretFact(WATCH, ("The door opens.",)),)
        establish(device.table, V1_CHAT, WATCH, "tower-watch")
        warn(device.table, V1_CHAT, SERAPHINE, WATCH, sequence=2)
        warn(device.table, V1_CHAT, SERAPHINE, "tower-watch", sequence=3)
        rows, use = _knowledge_reports(device)
        assert rows == {"k-00000000"} and use["status"] == "verified"
        transport = device.table.harness.transport
        connect = transport.connect

        def correct_on_connect(*args, **kwargs):
            connection = connect(*args, **kwargs)
            device.api.memory.correct(MemoryCorrection(
                "new-watch", SERAPHINE, (WATCH + "-told",), ("tower-watch-told",), Moment(3),
                "The earlier report was corrected."), requested_by=DIRECTOR)
            assert device.api.runner._knowledge(V1_CHAT)[0].problems == ()
            rows, use = _knowledge_reports(device)
            assert rows == set() and use["status"] == "pending"
            return connection

        with monkeypatch.context() as patch:
            patch.setattr(transport, "connect", correct_on_connect)
            device("generate", chat=chat, speakers=[str(SERAPHINE)])
        assert not transport.sends
        device("generate", chat=chat, speakers=[str(SERAPHINE)])
        wire, = prompts(device)
        assert "Known from a reviewed V1 post: The door opens." not in wire


@pytest.mark.parametrize("connection", ("first-actor", "director"))
def test_one_actors_reviewed_grant_does_not_hold_unrelated_requests(tmp_path, monkeypatch, connection):
    from grimoire.play.stages import StageBook
    from grimoire.staging import Absence, Area, Placement, Stage

    grant = statement(status="knows")
    grant["subject"]["posts"][0]["digest"] = sha256(b"The door opens.").hexdigest()[:16]
    root = library(tmp_path, **{KNOWLEDGE_FILE: document(grant)})
    with Device(root, [say("Mara lights a lamp."), say("Seraphine looks up."), say("A bell sounds.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        runner = device.api.runner
        runner.stages = book = StageBook()
        cast = runner.read_scene(V1_CHAT).cast
        here = Stage(CAMPAIGN_ID, V1_CHAT.chat_id, 1, (Area("hall"),), (), cast,
                     tuple(Placement(actor, area="hall") for actor in cast), ())
        book.put(V1_CHAT, here)
        device("post", chat=chat, text='"What happened?"')
        transport = device.table.harness.transport
        connect = transport.connect
        move_at = 1 if connection == "first-actor" else 3

        def change_stage(*args, **kwargs):
            connection = connect(*args, **kwargs)
            if len(transport.connects) == move_at:
                moved = replace(here, as_of=2, placements=tuple(Placement(actor, area="hall") for actor in cast
                                if actor != SERAPHINE), absences=(Absence(SERAPHINE),))
                book.put(V1_CHAT, moved)
            return connection

        with monkeypatch.context() as patch:
            patch.setattr(transport, "connect", change_stage)
            device("generate", chat=chat, speakers=[str(MARA), str(SERAPHINE)], director=True)
        wires = prompts(device)
        assert "You are Mara" in wires[0] and "Known from a reviewed V1 post:" not in wires[0]
        take = runner.scenes.turns(V1_CHAT).last.record.takes[-1]
        assert any(line.text == "Mara lights a lamp." for line in take.lines)
        if connection == "first-actor":
            assert len(wires) == 1
            assert any(call.actor_id == SERAPHINE.instance_id and call.attempts[-1].outcome == "not_sent"
                       for call in take.calls if call.attempts)
        else:
            assert len(wires) == 3 and "Known from a reviewed V1 post:" in wires[1]
            assert "Known from a reviewed V1 post:" not in wires[-1]
        rows, use = _knowledge_reports(device)
        assert rows == set() and use["status"] == "pending"


def _knowledge_reports(device):
    api = AppApi(device.api)
    ledger = api.call("chronicle.v1_knowledge", {"campaign": CAMPAIGN_ID, "audience": "director"})["ledger"]
    report, = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": KNOWLEDGE_FILE})["rows"]
    visible = {row["id"] for row in ledger["rows"] if row["applicability"] == "actor_context"}
    use = next(use for use in report["uses"] if use["operation"] == "use_named_post_knowledge")
    return visible, use

def _knowledge_custody(device):
    api = AppApi(device.api)
    ledger = api.call("chronicle.v1_knowledge", {"campaign": CAMPAIGN_ID, "audience": "director"})["ledger"]
    report, = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": KNOWLEDGE_FILE})["rows"]
    inspect = next(use["status"] for use in report["uses"] if use["operation"] == "inspect_knowledge")
    return ledger, inspect


def test_a_terminal_sibling_denial_survives_screening_of_a_newer_grant(tmp_path):
    def membership(index, text):
        post = statement(key="p-" + "0" * 30 + index)["subject"]["posts"][0]
        return {**post, "digest": sha256(text.encode()).hexdigest()[:16]}

    first = membership("11", "I knock on the door.")
    second = membership("12", "The door opens.")
    third = membership("13", "Someone waits inside.")
    earlier, denial, later = statement(status="knows"), statement(status="unaware"), statement(status="knows")
    for rank, (row, parts) in enumerate(((earlier, [first, second]), (denial, [second]), (later, [second, third])), 1):
        row["created"] = f"2026-01-0{rank}T00:00:00Z"
        row["subject"]["posts"] = parts
    root = library(tmp_path, **{KNOWLEDGE_FILE: document(earlier, denial, later)})
    with Device(root, [say("Seraphine waits.")]) as device:
        device.api.runner.secrets = (SecretFact("door", ("Someone waits inside",)),)
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        device("post", chat=chat, text='"What happened?"')
        device("generate", chat=chat, speakers=[str(SERAPHINE)])
        wire, = prompts(device)
        assert all(text not in wire for text in ("I knock on the door.", "The door opens.", "Someone waits inside."))


def test_imported_branch_grants_reach_actor_only_for_accepted_posts(tmp_path, tagged):  # noqa: F811
    from grimoire.import_v1 import Selection
    from grimoire.import_v1.history_knowledge import original_posts
    from test_v1_replay_release import ACCEPTED, HELD, SCENE, STAGED, WAITING, _released_replay

    env = Env(tmp_path)
    with closing(env.store):
        for folder in (SERAPHINE_DIR, f"{CAMPAIGN}/characters/seraphine"):
            write(env.v1, folder + "/default.json", SERAPHINE_CARD)
        appearances = json.loads((env.v1 / CAMPAIGN / "appearances.json").read_text(encoding="utf-8"))
        appearances["characters/seraphine"]["base"] = sha(SERAPHINE_CARD)
        write(env.v1, f"{CAMPAIGN}/appearances.json", json.dumps(appearances))
        _released_replay(tagged, env)
        rows = {}
        for text, post in ((post.content, post) for post in original_posts((env.v1 / SCENE).read_bytes())):
            if text in (ACCEPTED, STAGED, WAITING):
                assert post.post_id
                access = statement(status="knows", key=f"p-{post.post_id}")
                access["subject"]["posts"][0]["digest"] = sha256(text.encode()).hexdigest()[:16]
                rows[text] = access
        assert ACCEPTED in rows and WAITING in rows
        write(env.v1, KNOWLEDGE_FILE, document(*rows.values()))
        env.rescan()
        proposal, = env.plan().review()["replay_candidates"]
        env.plan(replace(Selection.proposed(env.manifest), replay_bindings=(proposal,))).apply()
        root = env.store.root
    secure(root)
    with Device(root, [say("Seraphine watches the bell.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        device("post", chat=chat, text='"What happened?"')
        device("generate", chat=chat, speakers=[str(SERAPHINE)])
        wire, = prompts(device)
        assert f"Known from a reviewed V1 post: {ACCEPTED}" in wire
        assert all(text not in wire for text in (STAGED, WAITING, HELD, "Director ledger canary."))


@pytest.mark.parametrize(("same_instance", "lose_original"), ((True, False), (False, False), (True, True)))
def test_late_entrant_uses_campaign_appearance_without_inheriting_attendance(tmp_path, same_instance, lose_original):
    from grimoire.core.identity import ChatRef, SourceRef
    from grimoire.history_original import _index
    from grimoire.import_v1 import chat_id_of, read_receipts
    from grimoire.play.historical_pages import history_record

    env = Env(tmp_path)
    another = "002--the-previous-watch"
    previous = ChatRef(CAMPAIGN_ID, chat_id_of(f"v1:{ARCHIVE}:{CAMPAIGN}/campaign.md", "00000000000000000000000000000002"))
    with closing(env.store):
        for folder in (SERAPHINE_DIR, f"{CAMPAIGN}/characters/seraphine"):
            write(env.v1, folder + "/default.json", SERAPHINE_CARD)
        appearances_path = f"{CAMPAIGN}/appearances.json"
        appearances = json.loads((env.v1 / appearances_path).read_bytes())
        for row in appearances.values():
            row["scenes"] = [*row["scenes"], another]
            row["presence"][another] = [{"end": None, "start": 0}]
        seraphine = appearances["characters/seraphine"]
        seraphine["scenes"] = [another]
        seraphine["presence"].pop(SID)
        seraphine["base"] = sha(SERAPHINE_CARD)
        write(env.v1, appearances_path, json.dumps(appearances))
        write(env.v1, f"{CAMPAIGN}/scenes/{another}.md", SCENE_WITH_SERAPHINE.replace(
            "00000000000000000000000000000001", "00000000000000000000000000000002"))
        write(env.v1, f"{CAMPAIGN}/scenes/{SID}.md", SCENE_WITH_SERAPHINE.split("**Seraphine:**")[0])
        ready = statement(status="suspects")
        ready["subject"]["posts"][0]["digest"] = sha256(b"The door opens.").hexdigest()[:16]
        write(env.v1, KNOWLEDGE_FILE, document(ready))
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, [say("Seraphine listens.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=str(previous))
        device("continue", chat=chat)
        scen = scenario(device, chat)
        store = device.api.store
        prior = store.read(SERAPHINE)
        instance = prior.envelope
        pin = SourceRef.parse(instance.payload["source"])
        if same_instance:
            change = device.api.chats.attach_source(V1_CHAT, pin, "actor", actor=SERAPHINE, expected=store.read(V1_CHAT).etag)
            change.commit()
            actor = SERAPHINE
            receipt = read_receipts(store, ARCHIVE)
            assert receipt.written["/".join(address_parts(actor))] == prior.etag
            assert store.read(actor).etag != prior.etag  # pinned existing actor art as part of the join
            assert any(row["ref"] == str(actor) and row["derives_from"] == str(pin)
                       for row in receipt.mapping["actors"]), receipt.mapping["actors"]
        else:
            change = device.api.chats.attach_source(V1_CHAT, pin, "character", expected=store.read(V1_CHAT).etag)
            change.commit()
            actor, = change.new_actors
            assert actor != SERAPHINE
            device("continue", chat=chat)
        if lose_original:
            imported = history_record(store.read(V1_CHAT).record, V1_CHAT)
            chunk = SourceRef.parse(_index(store, V1_CHAT, imported.source, device.api.owner)[0]["ref"])
            store.root.joinpath(*address_parts(chunk)).unlink()
        applies = same_instance and not lose_original
        ledger = scen.call("chronicle.v1_knowledge", {"campaign": CAMPAIGN_ID, "audience": "director"})["ledger"]
        assert (ledger["rows"][0]["applicability"] == "actor_context") is applies
        device("post", chat=chat, text="What happened?")
        if lose_original:
            with pytest.raises(ApiRefused) as refused:
                device("generate", chat=chat, speakers=[str(actor)])
            assert refused.value.reason == "original_unavailable"
            assert not prompts(device)
            return
        device("generate", chat=chat, speakers=[str(actor)])
        request, = prompts(device)
        assert ("Suspected from a reviewed V1 post: The door opens." in request) is applies
        assert "I knock on the door." not in request


@pytest.mark.parametrize("change", ("removed", "same-id-edit"))
def test_knowledge_reports_validate_another_actors_open_turn_decision(tmp_path, change):
    from grimoire.testing.fileops import snapshot
    from test_play_decisions import tactics

    grant = statement(status="knows")
    grant["subject"]["posts"][0]["digest"] = sha256(b"The door opens.").hexdigest()[:16]
    root = library(tmp_path, **{KNOWLEDGE_FILE: document(grant)})
    with Device(root, [say("Mara considers the cargo."), say("Seraphine listens."),
                       say("Seraphine watches.")]) as device:
        chat = str(V1_CHAT)
        runner = device.api.runner
        device("continue", chat=chat)
        device("post", chat=chat, text="What happens in the harbor?")
        agenda = tactics(MARA)
        runner.set_agendas([agenda])
        device("generate", chat=chat, speakers=[str(MARA)])
        turn = runner.read_scene(V1_CHAT).pending.ref
        saved = runner.decisions.get(turn, MARA).record
        assert saved.method == "policy"
        assert _knowledge_reports(device)[0] == {"k-00000000"}

        if change == "removed":
            runner.set_agendas([])
        else:
            edited = replace(agenda, goals=(replace(agenda.goals[0], aim="Find another course"),))
            runner.set_agendas([edited])

        before = snapshot(root)
        transport = device.table.harness.transport
        count = len(transport.connects), len(transport.sends)
        for actor in (MARA, SERAPHINE):
            with pytest.raises(ApiRefused) as refused:
                device("generate", chat=chat, speakers=[str(actor)])
            assert refused.value.reason == "agenda_changed"
        rows, use = _knowledge_reports(device)
        assert rows == set() and use["status"] == "pending"
        report, = AppApi(device.api).call("imports.v1_file_coverage", {
            "archive_id": ARCHIVE, "path": KNOWLEDGE_FILE,
        })["rows"]
        assert next(row["status"] for row in report["uses"] if row["operation"] == "inspect_knowledge") == "verified"
        assert runner.decisions.get(turn, MARA).record == saved
        assert (len(transport.connects), len(transport.sends)) == count and snapshot(root) == before

        runner.set_agendas([agenda])
        assert _knowledge_reports(device)[0] == {"k-00000000"}
        device("generate", chat=chat, speakers=[str(SERAPHINE)])
        assert len(transport.sends) == count[1] + 1
        assert "Known from a reviewed V1 post: The door opens." in prompts(device)[-1]
        pending = runner.read_scene(V1_CHAT).pending
        assert runner.decisions.get(turn, MARA).record == saved
        device("keep", chat=chat, turn=pending.turn_id, take=pending.takes[-1].take)

        runner.set_agendas([])
        device("post", chat=chat, text='"What do you notice now?"')
        assert _knowledge_reports(device)[0] == {"k-00000000"}
        device("generate", chat=chat, speakers=[str(SERAPHINE)])
        assert "Known from a reviewed V1 post: The door opens." in prompts(device)[-1]


def test_actor_knowledge_coverage_waits_when_the_open_turn_has_no_take_room(tmp_path):
    from base64 import b64decode

    from grimoire.scene import MAX_TAKES
    from grimoire.testing.fileops import snapshot

    grant = statement(status="knows")
    grant["subject"]["posts"][0]["digest"] = sha256(b"The door opens.").hexdigest()[:16]
    raw = document(grant)
    root = library(tmp_path, **{KNOWLEDGE_FILE: raw})
    with Device(root, [say("Seraphine studies the quay.") for _ in range(MAX_TAKES + 1)]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        device("post", chat=chat, text='"What do you see?"')
        args = {"chat": chat, "speakers": [str(SERAPHINE)]}
        for _ in range(MAX_TAKES - 1):
            device("generate", **args)
        rows, use = _knowledge_reports(device)
        assert rows == {"k-00000000"} and use["status"] == "verified"
        device("generate", **args)
        pending = device.api.runner.read_scene(V1_CHAT).pending
        assert len(pending.takes) == MAX_TAKES
        assert "Known from a reviewed V1 post: The door opens." in prompts(device)[-1]

        before = snapshot(root)
        transport = device.table.harness.transport
        issued = len(transport.connects), len(transport.sends)
        with pytest.raises(ApiRefused) as refused:
            device("generate", **args)
        assert refused.value.reason == "too_many_takes"
        rows, use = _knowledge_reports(device)
        assert rows == set() and use["status"] == "pending"
        ledger = AppApi(device.api).call("chronicle.v1_knowledge", {"campaign": CAMPAIGN_ID, "audience": "director"})["ledger"]
        assert b64decode(ledger["original"]) == raw.encode()
        assert snapshot(root) == before and (len(transport.connects), len(transport.sends)) == issued

        device("keep", chat=chat, turn=pending.turn_id, take=MAX_TAKES)
        device("post", chat=chat, text='"What do you notice now?"')
        rows, use = _knowledge_reports(device)
        assert rows == {"k-00000000"} and use["status"] == "verified"
        device("generate", **args)
        assert len(transport.sends) == MAX_TAKES + 1
        assert "Known from a reviewed V1 post: The door opens." in prompts(device)[-1]


@pytest.mark.parametrize("case", ("accepted", "waiting", "changed-digest", "proof-at-connect"))
def test_named_grants_use_only_proven_accepted_replay_response_parts(tmp_path, tagged, monkeypatch, case):  # noqa: F811
    from grimoire.core.identity import SourceRef
    from grimoire.import_v1 import Selection
    from grimoire.import_v1.replay_archive import MARKER
    from grimoire.import_v1.replay_safety import dispatch_basis
    from grimoire.scene_material import file_descriptors
    from test_v1_replay_release import SPLIT_AFTER, SPLIT_BEFORE, _released_split_response

    env = Env(tmp_path)
    with closing(env.store):
        for folder in (SERAPHINE_DIR, f"{CAMPAIGN}/characters/seraphine"):
            write(env.v1, folder + "/default.json", SERAPHINE_CARD)
        appearances_path = f"{CAMPAIGN}/appearances.json"
        appearances = json.loads((env.v1 / appearances_path).read_bytes())
        appearances["characters/seraphine"]["base"] = sha(SERAPHINE_CARD)
        write(env.v1, appearances_path, json.dumps(appearances))
        observed = _released_split_response(tagged, env, "waiting" if case == "waiting" else "accepted")
        fingerprints = run_tagged(tagged, env, f"""
import json, sys
from grimoire.store import knowledge, knowledge_scene, responses
cid, sid = sys.argv[2], {SID!r}
identity, messages, facts = knowledge_scene.current(cid, sid)
variants = responses.variants_by_response(cid, sid, token=identity)
print(json.dumps([knowledge.fingerprint(message, variants) for message in messages
                  if message.get("response_id") == {observed["rid"]!r}]))
""")
        assert [part["part"] for part in fingerprints] == ["before", "after"]
        assert {part["variant"] for part in fingerprints} == {observed["variant"]}
        if case == "changed-digest":
            fingerprints[-1]["digest"] = "f" * 16
        row = statement(status="suspects", scene=observed["scene_id"])
        row["subject"]["posts"] = fingerprints
        raw = document(row).encode()
        write(env.v1, KNOWLEDGE_FILE, raw)
        env.rescan()
        choice, = env.plan().review()["replay_candidates"]
        plan = env.plan(replace(Selection.proposed(env.manifest), replay_bindings=(choice,)))
        env.v1.rename(tmp_path / "offline")
        plan.apply()
        root = env.store.root
    secure(root)

    with Device(root, [say("Seraphine watches the channel."), say("Seraphine listens again.")]) as device:
        chat = str(V1_CHAT)
        parts = (SPLIT_BEFORE, SPLIT_AFTER)
        store = device.api.store
        visible = dispatch_basis(store, V1_CHAT)
        assert visible.qualified and visible.accepted == observed["saved"]["mark"]
        history = device("history.page", chat=chat)["posts"]
        assert tuple(post["text"] for post in history if post["text"] in parts) == (() if case == "waiting" else parts)
        device("continue", chat=chat)
        device("post", chat=chat, text="What might have happened?")
        args = {"chat": chat, "speakers": [str(SERAPHINE)]}
        active = case in ("accepted", "proof-at-connect")
        transport = device.table.harness.transport

        if case == "proof-at-connect":
            record = store.read(V1_CHAT).record
            pin = SourceRef.parse(record.extra[MARKER]["binding"]["responses"]["pin"])
            chunk, = file_descriptors(pin, store.check_definition(pin).envelope)
            file = root.joinpath(*address_parts(SourceRef.parse(chunk["ref"])))
            held = tmp_path / "accepted-response-proof"
            connect = transport.connect
            assert _knowledge_reports(device)[0] == {"k-00000000"}

            def remove_response_proof(*args, **kwargs):
                connection = connect(*args, **kwargs)
                file.rename(held)
                return connection

            with monkeypatch.context() as patch:
                patch.setattr(transport, "connect", remove_response_proof)
                device("generate", **args)
            take = device.api.runner.read_scene(V1_CHAT).pending.takes[-1]
            call, = take.calls
            attempt = call.attempts[-1]
            assert not transport.sends and not take.lines and attempt.outcome == "not_sent"
            assert attempt.usage.input_tokens == attempt.usage.output_tokens == 0
            rows, use = _knowledge_reports(device)
            assert rows == set() and use["status"] == "pending"
            ledger, inspect = _knowledge_custody(device)
            assert b64decode(ledger["original"]) == raw and inspect == "verified"
            assert ledger["rows"][0]["applicability"] == "pending"
            held.rename(file)

        device("generate", **args)
        wire, = prompts(device)
        projected = [f"Suspected from a reviewed V1 post: {part}" in wire for part in parts]
        assert projected == [active, active]
        if case == "waiting":
            assert all(part not in wire for part in parts)
        assert "Director ledger canary." not in wire
        rows, use = _knowledge_reports(device)
        assert rows == ({"k-00000000"} if active else set())
        assert use["status"] == ("verified" if active else "pending")
        ledger, inspect = _knowledge_custody(device)
        assert b64decode(ledger["original"]) == raw and inspect == "verified"
