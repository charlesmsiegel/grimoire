"""Sprint 092's fixed ferry-ledger case through the admitted app and native store."""

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Event as Signal

import pytest

from chat_fixtures import chat_library
from party_fixtures import C, CREW, GRUB, MARA, SNIK, SPECIES, party_library, seed
from scene_fixtures import secure
from store_helpers import OWNER, owner_handle
from textapi_fixtures import DESKTOP, PHONE, Device, pair_devices, phone_library

from grimoire.app.appapi import AppApi
from grimoire.chats import Launch
from grimoire.core import DIRECTOR, Disclosure, Event, Moment, Perception, Proposition, Report
from grimoire.core.entity import EntityInstance
from grimoire.core.entity_codec import ENTITY_SCHEMA, instance_to_payload
from grimoire.core.identity import ChatRef, InstanceRef, KnowledgeRef, ScopeRef
from grimoire.effects import EffectProposal, Op, as_knowledge_event
from grimoire.effectstore import TurnEffectsLibrary
from grimoire.evidencestore import EvidenceLibrary
from grimoire.evidencestore.library import device_batch_tag
from grimoire.ledgers import ControlChange
from grimoire.mysteries import KEY, SCHEMA, MysteryRefused
from grimoire.mysterystore import MysteryLibrary
from grimoire.play.stages import StageBook
from grimoire.scene import Post, TurnRecord
from grimoire.staging import Area, Placement, Stage, Way
from grimoire.store import LibraryStore, RecordEnvelope
from grimoire.store.diskops import DiskOps
from grimoire.store.jsonfmt import thaw
from grimoire.store.layout import address_parts
from grimoire.sync import identify, sync
from grimoire.testing.fileops import snapshot
from grimoire.textapi import ApiRefused


LOOKOUT, QUILL, OTHER, ALIBI = (InstanceRef(C, "creature", role)
                               for role in ("lookout", "quill", "observer", "alibi"))
SUSPECTS = (GRUB, LOOKOUT, QUILL)
CAST = (SNIK, OTHER, *SUSPECTS)
BELLS = ("first-bell", "second-bell", "third-bell")
HIDDEN = "Director only: Grub took the ledger to conceal the missing ferry fees."
RUMOR = "I am certain Quill left with the ledger at first bell."
TRACES = (
    ("ask", GRUB, "The key clerk's signed custody record names Grub as the only key holder."),
    ("ask", LOOKOUT, "The witness kept the stamped delivery ticket. The cut seal was delivered at second bell."),
    ("inspect", GRUB, "The lock held Grub's issued key fragment. The stamped number uniquely identifies his key."),
    ("inspect", LOOKOUT, "The lift counter stopped when the ledger passed it. Its timing drum marks second bell."),
    ("compare", GRUB, "The door log matches the ledger removal to Grub's unique pass number."),
    ("compare", LOOKOUT, "The guard log places the removal between two signals at second bell."),
    ("ask", QUILL, "Quill kept the gate receipt. Its bell stamp dates the recovered ledger's passage to second bell."),
)


def control(device, actor, controller):
    device.api.runner.sovereignty.record(C, ControlChange(C, actor.instance_id, controller), device.api.owner_handle)


def evidence(device):
    return EvidenceLibrary(device.api.store, device.api.owner_handle, owner=OWNER)


def effects(device):
    return TurnEffectsLibrary(device.api.store, device.api.owner_handle, issued=device.api.authority.issued,
                              clock=lambda: "2026-01-01T00:00:00Z", new_id=lambda kind: f"{kind}-fixture", owner=OWNER)


def crew_join(device, library, chat, sequence):
    proposal = EffectProposal(C, chat, Moment(sequence, chat.chat_id, "t1"), "Grub joins the crew.",
                              (Op("begin", "member_of", GRUB, CREW),), "director")
    return library.accept(proposal, controls=device.api.runner.read_scene(chat).controls).commit()


@pytest.fixture
def harbor(tmp_path):
    root = tmp_path / "harbor"
    with LibraryStore.create(root) as store:
        seed(store)
        txn = store.transaction()
        for actor in (LOOKOUT, QUILL, OTHER, ALIBI):
            instance = EntityInstance(actor, SPECIES.ref, local_name=actor.instance_id.title())
            txn.put(RecordEnvelope(actor, instance_to_payload(instance), owner=OWNER,
                                   extra={"schema": ENTITY_SCHEMA}), None)
        txn.commit(owner_handle())
        chat = chat_library(store).start_chat(Launch("premise", premise="The ferry ledger has vanished."),
                                              scope=ScopeRef(C), actors=[(SPECIES.ref, actor) for actor in CAST]).commit().chat
    secure(root)
    with Device(root, runtime=False) as device:
        for actor in (*CAST, ALIBI):
            control(device, actor, OWNER if actor == SNIK else DIRECTOR)
        post = Post(OWNER, SNIK, "action", "I arrive to look for the missing ledger.", CAST)
        device.api.runner.scenes.write(TurnRecord(chat, 1, "post", post, passed_by=OWNER), None)
        records = [Event(C, "private-incident", HIDDEN, Moment(20), DIRECTOR, (GRUB,))]
        records.extend(Event(C, f"private-trace-{i}", text, Moment(40 + i), DIRECTOR)
                       for i, (_, _, text) in enumerate(TRACES))
        records += [Proposition(C, "wrong-witness-claim", RUMOR, Moment(60), DIRECTOR),
                    Report(C, "rumor", SNIK, "wrong-witness-claim", "heard", Moment(60), DIRECTOR,
                           True, sender=LOOKOUT, attributed_to=LOOKOUT)]
        evidence(device).append(C, records, chat=chat).commit()
    return root, chat


def pair(suspect, window):
    return {"suspect": str(suspect), "window": window}


def selector(method, subject):
    return {"method": method, "subject": str(subject)}


def case_document(pin, suspects=SUSPECTS):
    clues = []
    for index, (method, subject, text) in enumerate(TRACES):
        possible = ([pair(GRUB, window) for window in BELLS] if index in (0, 2, 4)
                    else [pair(suspect, BELLS[1]) for suspect in suspects])
        clues.append({"selector": selector(method, subject), "source": pin(f"private-trace-{index}"),
                      "observation": text, "possible": possible})
    return {"title": "The ferry ledger", "suspects": [str(suspect) for suspect in suspects],
            "windows": [{"id": name, "sequence": i * 10} for i, name in enumerate(BELLS, 1)],
            "incident": pin("private-incident"), "clues": clues,
            "approaches": [{"label": label, "selectors": [selector(method, actor) for actor in SUSPECTS[:2]]}
                           for method, label in (("ask", "Interview about keys"), ("inspect", "Inspect the lift"),
                                                 ("compare", "Compare the two logs"))]}


def draft(device, suspects=SUSPECTS):
    def pin(event_id):
        ref = KnowledgeRef(C, "event", event_id)
        return {"event": str(ref), "etag": device.api.store.read(ref).etag}

    return case_document(pin, suspects)


def play(api, chat, op, actor=SNIK, **fields):
    return api.call(f"mystery.{op}", {"chat": str(chat), "audience": "table", "actor": str(actor), **fields})


def seal(api, device, chat, case=None):
    current = api.call("mystery.inspect", {"chat": str(chat), "audience": "director"})
    request = {"chat": str(chat), "audience": "director", "expected": current["etag"],
               "case": draft(device) if case is None else case}
    return request, api.call("mystery.seal", request)


def deduce(api, chat, receipts, actor=SNIK, suspect=GRUB, window=BELLS[1]):
    return play(api, chat, "deduce", actor, receipts=receipts, **pair(suspect, window))


def observe(api, chat, method, subject, actor=SNIK):
    result = play(api, chat, "investigate", actor, **selector(method, subject))
    assert result["status"] == "observed"
    return result["observation"]


def refuse(action, reason):
    with pytest.raises(ApiRefused) as refused:
        action()
    assert refused.value.reason == reason, refused.value
    assert "private-" not in str(refused.value) and HIDDEN not in str(refused.value)


def gameplay(root):
    return {key: data for key, data in snapshot(root).items() if not key.startswith("authority/")}


@pytest.mark.parametrize("method", ["ask", "inspect", "compare"])
def test_every_suggested_route_can_independently_prove_culprit_and_bell(harbor, method):
    root, chat = harbor
    with Device(root) as device:
        api = AppApi(device.api)
        assert play(api, chat, "inspect")["mystery"] is None
        request, sealed = seal(api, device, chat)
        fixed = gameplay(root)
        assert api.call("mystery.seal", request) == sealed
        assert deduce(api, chat, [])["status"] == "inconclusive"
        assert gameplay(root) == fixed
        first = observe(api, chat, method, LOOKOUT)
        assert len(first["possible"]) == len(SUSPECTS)
        assert deduce(api, chat, [first["id"]])["status"] == "inconclusive"
        second = observe(api, chat, method, GRUB)
        held = [first["id"], second["id"]]
        after = gameplay(root)
        assert deduce(api, chat, held, window=BELLS[0]) == {"status": "contradicted", "receipts": held}
        assert deduce(api, chat, held) == {"status": "supported", "receipts": held}
        assert gameplay(root) == after
        assert all(after[path] == data for path, data in fixed.items())
        assert device.prompts() == []


def test_off_lead_proof_survives_reopen_without_changing_old_evidence(harbor):
    root, chat = harbor
    with Device(root) as device:
        api = AppApi(device.api)
        seal(api, device, chat)
        briefing = play(api, chat, "inspect")["mystery"]
        published = json.dumps(briefing)
        assert str(QUILL) in published
        assert all(hint["subject"] != str(QUILL) for route in briefing["approaches"] for hint in route["selectors"])
        assert "private-" not in published and HIDDEN not in published and RUMOR not in published
        before = gameplay(root)
        assert play(api, chat, "investigate", **selector("inspect", QUILL)) == {"status": "no_evidence"}
        refuse(lambda: deduce(api, chat, ["rumor"]), "unheld_clue")
        assert gameplay(root) == before
        off_lead = observe(api, chat, "ask", QUILL)
        assert off_lead["content"] == TRACES[-1][2]
        assert deduce(api, chat, [off_lead["id"]])["status"] == "inconclusive"
        before_reopen = gameplay(root)

    with Device(root) as device:
        api = AppApi(device.api)
        assert play(api, chat, "inspect")["mystery"]["observations"] == [off_lead]
        assert observe(api, chat, "ask", QUILL) == off_lead
        assert gameplay(root) == before_reopen
        other_clue = observe(api, chat, "inspect", GRUB)
        assert deduce(api, chat, [other_clue["id"]])["status"] == "inconclusive"
        proof = [off_lead["id"], other_clue["id"]]
        assert deduce(api, chat, proof)["status"] == "supported"
        current = evidence(device).read(C, requested_by=DIRECTOR)
        received = current.knowledge.evidence_held_by(SNIK)
        assert sum(isinstance(item, Perception) for item in received) == 2
        assert [item.evidence_id for item in received if isinstance(item, Report)] == ["rumor"]
        assert all(gameplay(root)[path] == data for path, data in before.items())
        control(device, SNIK, DIRECTOR)
        control(device, OTHER, OWNER)
        refuse(lambda: play(api, chat, "inspect"), "not_authorized")
        assert play(api, chat, "inspect", OTHER)["mystery"]["observations"] == []
        refuse(lambda: deduce(api, chat, proof, OTHER), "unheld_clue")


def put_extra(device, chat, **extra):
    store = device.api.store
    stored = store.read(chat)
    txn = store.transaction()
    txn.put(replace(stored.record, payload={**stored.record.payload, **extra}), stored.etag)
    txn.commit(device.api.owner_handle)


@pytest.mark.parametrize("schema,reason", [("grimoire.mystery/99", "mystery_unsupported"),
                                           (SCHEMA, "mystery_unreadable")])
def test_occupied_unknown_or_malformed_extension_cannot_be_replaced(harbor, schema, reason):
    root, chat = harbor
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        put_extra(device, chat, **{KEY: {"schema": schema, "foreign": [1, 2]}})
        before = gameplay(root)
        request = {"chat": str(chat), "audience": "director", "expected": device.api.store.read(chat).etag,
                   "case": draft(device)}
        refuse(lambda: api.call("mystery.seal", request), reason)
        refuse(lambda: play(api, chat, "inspect"), reason)
        assert gameplay(root) == before


def test_native_revision_and_actor_admission_are_exact(harbor):
    root, chat = harbor
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        etag = device.api.store.read(chat).etag
        request = {"chat": str(chat), "audience": "director", "expected": etag, "case": draft(device)}
        put_extra(device, chat, ordinary_extra={"kept": 3})
        before = gameplay(root)
        refuse(lambda: api.call("mystery.seal", request), "changed")
        refuse(lambda: api.call("mystery.seal", {**request, "expected": 4}), "invalid_field")
        refuse(lambda: api.call("mystery.seal", {**request, "audience": "table"}), "not_authorized")
        refuse(lambda: play(api, chat, "inspect", OTHER), "not_authorized")
        refuse(lambda: play(api, chat, "inspect", InstanceRef("another", "creature", SNIK.instance_id)), "invalid_field")
        forged = InstanceRef(C, "character", SNIK.instance_id)
        refuse(lambda: play(api, chat, "inspect", forged), "not_authorized")
        untrusted = device.api.authority.handle_for(OWNER, trusted=False)
        with pytest.raises(MysteryRefused, match="admitted"):
            MysteryLibrary(device.api.runner, untrusted).inspect(chat, "director", None)
        assert gameplay(root) == before
        valid = {**request, "expected": device.api.store.read(chat).etag}
        api.call("mystery.seal", valid)
        before = gameplay(root)
        refuse(lambda: api.call("mystery.seal", {**valid, "case": {**valid["case"], "title": "Changed"}}),
               "already_sealed")
        refuse(lambda: play(api, chat, "investigate", content="fake", **selector("ask", GRUB)), "invalid_field")
        assert gameplay(root) == before
        assert thaw(device.api.store.read(chat).record.payload)["ordinary_extra"] == {"kept": 3}


def test_seal_retry_validates_json_types_before_comparing(harbor):
    root, chat = harbor
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        request, _ = seal(api, device, chat)
        case = draft(device)
        case["windows"][1]["sequence"] = 20.0
        before = gameplay(root)
        refuse(lambda: api.call("mystery.seal", {**request, "case": case}), "invalid_case")
        assert gameplay(root) == before


def test_stage_gates_access_but_an_offstage_candidate_may_remain_on_the_list(harbor):
    root, chat = harbor
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        book = StageBook()
        device.api.runner.stages = book
        door = Way("passage", ("east", "west"), "open", basis="assumed")
        stage = Stage(C, chat.chat_id, 1, (Area("east"), Area("west")), (door,), CAST,
                      tuple(Placement(actor, area="west" if actor == QUILL else "east") for actor in CAST))
        book.put(chat, stage)
        case = draft(device, (*SUSPECTS, ALIBI))
        before = gameplay(root)
        refuse(lambda: seal(api, device, chat, case), "lead_unavailable")
        assert gameplay(root) == before
        book.put(chat, replace(stage, as_of=2, ways=(replace(door, basis="established"),)))
        seal(api, device, chat, case)
        assert str(ALIBI) in play(api, chat, "inspect")["mystery"]["suspects"]
        # An already-held observation is retained even when a subsequent visit would be refused.
        known = observe(api, chat, "ask", QUILL)
        book.put(chat, replace(stage, as_of=3))
        before = gameplay(root)
        refuse(lambda: play(api, chat, "investigate", **selector("ask", QUILL)), "lead_unavailable")
        assert play(api, chat, "inspect")["mystery"]["observations"] == [known]
        # The live cast no longer matches the stage's membership. Falling back to implicit sight would leak.
        broken = replace(stage, as_of=4, actors=CAST[:-1],
                         placements=tuple(item for item in stage.placements if item.who != QUILL))
        book.put(chat, broken)
        refuse(lambda: play(api, chat, "investigate", **selector("ask", GRUB)), "scene_unreadable")
        assert gameplay(root) == before

    with Device(root, runtime=False) as reopened:
        api = AppApi(reopened.api)
        before = gameplay(root)
        refuse(lambda: play(api, chat, "investigate", **selector("compare", LOOKOUT)), "stage_changed")
        refuse(lambda: play(api, chat, "inspect"), "stage_changed")
        assert gameplay(root) == before
        resumed = StageBook()
        resumed.put(chat, replace(stage, as_of=5))
        reopened.api.runner.stages = resumed
        assert play(api, chat, "inspect")["mystery"]["observations"] == [known]
        refuse(lambda: play(api, chat, "investigate", **selector("ask", QUILL)), "lead_unavailable")


@pytest.mark.parametrize("change", ["tamper", "damage", "disclose"])
def test_changed_or_disclosed_native_source_cannot_continue_the_case(harbor, change):
    root, chat = harbor
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        seal(api, device, chat)
        if change == "disclose":
            evidence(device).append(C, [Disclosure(C, "open-trace", "private-trace-0", Moment(61), DIRECTOR)],
                                    chat=chat).commit()
        else:
            path = root.joinpath(*address_parts(KnowledgeRef(C, "event", "private-trace-0")))
            stored = path.read_bytes()
            path.write_bytes(stored.replace(b"only key holder", b"sole key holder") if change == "tamper" else b"{")
        before = gameplay(root)
        refuse(lambda: play(api, chat, "inspect"), "mystery_source")
        refuse(lambda: play(api, chat, "investigate", **selector("ask", GRUB)), "mystery_source")
        refuse(lambda: deduce(api, chat, []), "mystery_source")
        assert gameplay(root) == before


def test_a_revoked_021_bridge_survives_but_cannot_be_a_sealed_trace(harbor):
    root, chat = harbor
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        store = device.api.store
        outcomes = effects(device)
        applied = crew_join(device, outcomes, chat, 61)
        event, etag = outcomes.read(applied.ref, requested_by=DIRECTOR)
        bridged = as_knowledge_event(event)
        evidence(device).append(C, [bridged], chat=chat).commit()
        ref = KnowledgeRef(C, "event", bridged.event_id)
        case = draft(device)
        case["clues"][-1]["source"] = {"event": str(ref), "etag": store.read(ref).etag}
        before = gameplay(root)
        refuse(lambda: seal(api, device, chat, case), "mystery_source")
        assert gameplay(root) == before
        outcomes.revoke(applied.ref, reason="withdrawn", expected=etag).commit()
        assert not outcomes.read(applied.ref, requested_by=DIRECTOR)[0].active
        assert evidence(device).read(C, requested_by=DIRECTOR).knowledge.event(bridged.event_id) == bridged
        before = gameplay(root)
        refuse(lambda: seal(api, device, chat, case), "mystery_source")
        assert gameplay(root) == before
        root.joinpath(*address_parts(applied.ref)).unlink()  # a missing 021 record cannot turn its bridge into a source
        assert evidence(device).read(C, requested_by=DIRECTOR).knowledge.event(bridged.event_id) == bridged
        before = gameplay(root)
        refuse(lambda: seal(api, device, chat, case), "mystery_source")
        assert gameplay(root) == before


@pytest.mark.parametrize("ref,reason", [(ScopeRef(C), "scene_unreadable"), (SNIK, "not_authorized"),
                                        (GRUB, "lead_unavailable")])
def test_unreadable_scope_actor_or_lead_cannot_authorize_a_clue(harbor, ref, reason):
    root, chat = harbor
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        seal(api, device, chat)
        root.joinpath(*address_parts(ref)).write_bytes(b"{")
        before = gameplay(root)
        refuse(lambda: play(api, chat, "investigate", **selector("ask", GRUB)), reason)
        assert gameplay(root) == before


@pytest.mark.parametrize("sequence,moment", [(85, 86), (1_000_061, 61)])
def test_unrelated_accepted_sequence_cannot_prevent_a_native_clue(harbor, sequence, moment):
    root, chat = harbor
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        outcomes = effects(device)
        crew_join(device, outcomes, chat, sequence)
        seal(api, device, chat)
        before = gameplay(root)
        receipt = observe(api, chat, "ask", GRUB)["id"]
        held = evidence(device).read(C, requested_by=DIRECTOR).knowledge.evidence_held_by(SNIK)
        item = next(record for record in held if record.evidence_id == receipt)
        assert item.moment.sequence == moment
        assert all(gameplay(root)[path] == data for path, data in before.items())


def test_case_extension_survives_label_edits_and_stays_out_of_normal_projections_and_copy(harbor):
    root, chat = harbor
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        _, sealed = seal(api, device, chat)
        store = device.api.store
        original = thaw(store.read(chat).record.payload)[KEY]
        device.api.chats.set_label(chat, "A different native title", expected=sealed["etag"]).commit()
        assert thaw(store.read(chat).record.payload)[KEY] == original
        target_chat = device.api.chats.start_chat(Launch("premise", premise="An empty second crossing.")).commit().chat
        standard = {"chat": str(chat), "audience": "director", "target": target_chat.campaign_id}
        scanned = api.call("transfer.scan", standard)
        args = {**standard, "operation_id": "copy-ledger", "cast": {entry["actor"]: "leave" for entry in scanned["cast"]}}
        planned = api.call("transfer.plan", args)["plan"]
        copied = api.call("transfer.commit", {**args, "review": planned["review"]})["done"]["chat"]
        assert not api.call("mystery.inspect", {"chat": copied, "audience": "director"})["sealed"]
        assert KEY not in store.read(ChatRef.parse(copied)).record.payload
        for op, arguments in (("open", {"chat": str(chat)}), ("chats", {})):
            result = json.dumps(api.call(op, arguments))
            assert KEY not in result and HIDDEN not in result and "private-trace" not in result
        put_extra(device, target_chat, **{KEY: original})
        refuse(lambda: api.call("mystery.inspect", {"chat": str(target_chat), "audience": "director"}),
               "mystery_unreadable")


def test_identifying_after_an_observation_retains_its_untagged_native_receipt(harbor):
    root, chat = harbor
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        seal(api, device, chat)
        known = observe(api, chat, "ask", GRUB)
        identify(device.api.store, DESKTOP)
        before = gameplay(root)
        assert observe(api, chat, "ask", GRUB) == known
        assert gameplay(root) == before
        actual = evidence(device).read(C, requested_by=DIRECTOR).knowledge.evidence_held_by(SNIK)
        assert [item.evidence_id for item in actual if isinstance(item, Perception)] == [known["id"]]


def test_offline_same_clue_receipts_sync_without_a_duplicate_native_id(harbor, tmp_path):
    root, chat = harbor
    mobile = phone_library(tmp_path / "phone")
    pair_devices(root, mobile)
    with Device(root, runtime=False) as desktop, Device(mobile, runtime=False) as phone:
        left, right = AppApi(desktop.api), AppApi(phone.api)
        seal(left, desktop, chat)
        stores = (desktop.api.store, phone.api.store)
        handles = {DESKTOP: desktop.api.owner_handle, PHONE: phone.api.owner_handle}
        assert sync(*stores, handles).conflicts == ()
        for actor in CAST:
            control(phone, actor, OWNER if actor == SNIK else DIRECTOR)
        desk = observe(left, chat, "ask", GRUB)
        bell = observe(right, chat, "ask", LOOKOUT)
        mobile_clue = observe(right, chat, "ask", GRUB)
        assert mobile_clue == desk
        assert sync(*stores, handles).conflicts == ()
        for device, api in ((desktop, left), (phone, right)):
            before = gameplay(device.api.store.root)
            known = play(api, chat, "inspect")["mystery"]["observations"]
            assert {item["id"] for item in known} == {desk["id"], bell["id"]}
            assert observe(api, chat, "ask", GRUB) == desk
            assert deduce(api, chat, [desk["id"], bell["id"]])["status"] == "supported"
            actual = evidence(device).read(C, requested_by=DIRECTOR).knowledge.evidence_held_by(SNIK)
            double = [item for item in actual if item.evidence_id.startswith(desk["id"] + "-")]
            assert len({item.evidence_id for item in double}) == len({item.moment.sequence for item in double}) == 2
            assert gameplay(device.api.store.root) == before
        for (device, label) in ((desktop, "desktop"), (phone, "phone")):
            runner = device.api.runner
            previous = runner.read_scene(chat).turns.last.record.turn_id
            post = Post(OWNER, SNIK, "action", f"I check the {label} branch.", CAST)
            runner.scenes.write(TurnRecord(chat, 2, "post", post, passed_by=OWNER,
                                           device=device_batch_tag(device.api.store), follows=previous), None)
        assert sync(*stores, handles).conflicts == ()
        assert desktop.api.runner.read_scene(chat).turns.fork is not None
        refuse(lambda: play(left, chat, "inspect"), "scene_unreadable")
        refuse(lambda: play(right, chat, "investigate", **selector("ask", QUILL)), "scene_unreadable")


@pytest.mark.parametrize("held", ["chat", "scope", "source", "actor", "lead", "another-lead"])
def test_unresolved_native_kept_versions_hold_the_case(harbor, tmp_path, held):
    root, chat = harbor
    mobile = phone_library(tmp_path / "phone")
    pair_devices(root, mobile)
    with Device(root, runtime=False) as desktop, Device(mobile, runtime=False) as phone:
        api = AppApi(desktop.api)
        _, sealed = seal(api, desktop, chat)
        stores = (desktop.api.store, phone.api.store)
        handles = {DESKTOP: desktop.api.owner_handle, PHONE: phone.api.owner_handle}
        assert sync(*stores, handles).conflicts == ()
        if held == "chat":
            for label, device in (("Desktop title", desktop), ("Phone title", phone)):
                device.api.chats.set_label(chat, label, expected=sealed["etag"]).commit()
            path, reason = address_parts(chat), "chat_conflict"
        elif held == "scope":
            for label, device in (("Desktop scope", desktop), ("Phone scope", phone)):
                put_extra(device, chat.scope, fixture_label=label)
            path, reason = address_parts(chat.scope), "scene_unreadable"
        elif held == "source":
            path = address_parts(KnowledgeRef(C, "event", "private-trace-0"))
            mobile.joinpath(*path).unlink()  # a peer's missing immutable source must stay held, not be adopted
            reason = "mystery_source"
        else:
            actor, reason = {"actor": (SNIK, "not_authorized"), "lead": (GRUB, "lead_unavailable"),
                             "another-lead": (LOOKOUT, None)}[held]
            path = address_parts(actor)
            stored = stores[0].read(actor)
            txn = stores[0].transaction()
            txn.put(replace(stored.envelope, name="Desktop name"), stored.etag)
            txn.commit(desktop.api.owner_handle)
            mobile.joinpath(*path).unlink()  # a live second version of this same identity has deleted it
        assert sync(*stores, handles).conflict("/".join(path)) is not None
        before = gameplay(root)
        if reason is None:
            assert observe(api, chat, "ask", GRUB)["content"] == TRACES[0][2]
        else:
            refuse(lambda: play(api, chat, "investigate", **selector("ask", GRUB)), reason)
            assert gameplay(root) == before


@pytest.mark.parametrize("member,historical", [(SNIK, False), (GRUB, False), (CREW, False), (LOOKOUT, False),
                                                 (GRUB, True)])
def test_held_party_presence_follows_exact_investigator_and_lead_memberships(harbor, tmp_path, member, historical):
    root, chat = harbor
    mobile = phone_library(tmp_path / "phone")
    pair_devices(root, mobile)
    with Device(root, runtime=False) as desktop, Device(mobile, runtime=False) as phone:
        api = AppApi(desktop.api)
        seal(api, desktop, chat)
        stores = (desktop.api.store, phone.api.store)
        handles = {DESKTOP: desktop.api.owner_handle, PHONE: phone.api.owner_handle}
        party = party_library(stores[0], handles[DESKTOP])
        if member == CREW:
            party.join(CREW, GRUB, at=Moment(61), provenance=DIRECTOR).commit()
        party.join(MARA, member, at=Moment(62), provenance=DIRECTOR).commit()
        reserved = party.store_in_reserve(member, at=Moment(63), provenance=DIRECTOR).commit().added
        if historical:
            party.withdraw(member, at=Moment(64), provenance=DIRECTOR).commit()
        assert sync(*stores, handles).conflicts == ()
        if not historical:
            party.withdraw(member, at=Moment(64), provenance=DIRECTOR).commit()
        for store, device in ((stores[0], DESKTOP), (stores[1], PHONE)):
            if device == DESKTOP and not historical:
                continue
            alternate = store.read(reserved)
            txn = store.transaction()
            txn.put(replace(alternate.record, extra={**alternate.record.extra, "fixture_note": device}), alternate.etag)
            txn.commit(handles[device])
        assert sync(*stores, handles).conflict("/".join(address_parts(reserved))) is not None
        assert SNIK in desktop.api.runner.read_scene(chat).on_stage and GRUB in desktop.api.runner.read_scene(chat).on_stage
        before = gameplay(root)
        if member == LOOKOUT or historical:
            assert observe(api, chat, "ask", GRUB)["content"] == TRACES[0][2]
        else:
            reason = "not_authorized" if member == SNIK else "lead_unavailable"
            refuse(lambda: play(api, chat, "investigate", **selector("ask", GRUB)), reason)
            assert gameplay(root) == before


@pytest.mark.parametrize("after_commit_point", [False, True])
def test_failed_native_investigation_acknowledges_nothing_and_retries(harbor, monkeypatch, after_commit_point):
    root, chat = harbor
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        seal(api, device, chat)
        real_replace = DiskOps.replace

        def fail(ops, src, dst):
            if Path(dst) == root / ".txn" / "journal.json" and b"/evidence/" in Path(src).read_bytes():
                if after_commit_point:
                    real_replace(ops, src, dst)
                raise OSError("synthetic unavailable fixture device")
            return real_replace(ops, src, dst)

        reason = "CommitIncomplete" if after_commit_point else "mystery_write"
        with monkeypatch.context() as fault:
            fault.setattr(DiskOps, "replace", fail)
            refuse(lambda: play(api, chat, "investigate", **selector("ask", GRUB)), reason)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        recovered = play(api, chat, "inspect")["mystery"]["observations"]
        before = gameplay(root)
        clue = observe(api, chat, "ask", GRUB)
        if after_commit_point:
            assert recovered == [clue] and gameplay(root) == before
        else:
            assert recovered == []
        assert play(api, chat, "inspect")["mystery"]["observations"] == [clue]


def test_native_scene_writer_cannot_land_between_admission_and_observation(harbor, monkeypatch):
    root, chat = harbor
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        seal(api, device, chat)
        runner = device.api.runner
        original = runner.read_scene(chat).turns.last
        ready, released, writing = Signal(), Signal(), Signal()
        append = EvidenceLibrary.append

        def gated(library, *args, **kwargs):
            ready.set()
            assert released.wait(15)
            return append(library, *args, **kwargs)

        def write_scene():
            writing.set()
            return runner.scenes.write(replace(original.record, passed_by=None), original)

        monkeypatch.setattr(EvidenceLibrary, "append", gated)
        with ThreadPoolExecutor(max_workers=2) as pool:
            observation = pool.submit(observe, api, chat, "ask", GRUB)
            try:
                assert ready.wait(15)
                writer = pool.submit(write_scene)
                assert writing.wait(15)
                acquired = device.api.store.lock.acquire(blocking=False)
                if acquired:
                    device.api.store.lock.release()
                assert not acquired
                assert not writer.done()
            finally:
                released.set()
            known = observation.result(timeout=15)
            assert writer.result(timeout=15).record.open
        assert known["content"] == TRACES[0][2]
        before = gameplay(root)
        refuse(lambda: play(api, chat, "investigate", **selector("ask", LOOKOUT)), "scene_pending")
        assert gameplay(root) == before
