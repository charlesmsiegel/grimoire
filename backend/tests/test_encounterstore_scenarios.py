"""Sprint 090's tactical decisions through the admitted app and native chat record."""

import hashlib
from dataclasses import replace

import pytest

from chat_fixtures import chat_library
from party_fixtures import C, GRUB, INNKEEPER, SNIK, SPECIES, seed
from scene_fixtures import secure
from store_helpers import OWNER, owner_handle
from sync_helpers import handles, make_pair, put as sync_put
from textapi_fixtures import Device

from grimoire.app.appapi import AppApi
from grimoire.chats import Launch
from grimoire.core.authority import DIRECTOR
from grimoire.core.entity import EntityInstance
from grimoire.core.entity_codec import ENTITY_SCHEMA, instance_to_payload
from grimoire.core.identity import InstanceRef, ScopeRef
from grimoire.effective import chat_snapshot
from grimoire.encounters import KEY, SCHEMA, Decision, Encounter, Seat, decision_payload, encode
from grimoire.ledgers import ControlChange
from grimoire.play.stages import StageBook
from grimoire.scene import Post, TurnRecord
from grimoire.staging import Area, Placement, Stage, Way
from grimoire.store import LibraryStore, RecordEnvelope, Transaction, jsonfmt
from grimoire.store.envelope import scope_record_document
from grimoire.store.layout import address_parts
from grimoire.sync import sync
from grimoire.testing.fileops import snapshot
from grimoire.textapi import ApiRefused


LOOKOUT = InstanceRef(C, "creature", "lookout")
ORDER = (SNIK, GRUB, LOOKOUT)
MODULE = "builtin:grimoire/ruleset/arena-skirmish@r1"


def seed_encounter(store):
    seed(store)
    lookout = EntityInstance(LOOKOUT, SPECIES.ref, local_name="Lookout")
    tx = store.transaction()
    tx.put(RecordEnvelope(LOOKOUT, instance_to_payload(lookout), owner=OWNER,
                          extra={"schema": ENTITY_SCHEMA}), None)
    tx.commit(owner_handle())
    return chat_library(store).start_chat(Launch("premise", premise="The training ring is open."), scope=ScopeRef(C),
                                          actors=[(SPECIES.ref, actor) for actor in ORDER]).commit().chat


def set_control(device, actor, controller):
    device.api.runner.sovereignty.record(C, ControlChange(C, actor.instance_id, controller), device.api.owner_handle)


@pytest.fixture
def arena(tmp_path):
    root = tmp_path / "arena"
    with LibraryStore.create(root) as store:
        chat = seed_encounter(store)
    secure(root)
    with Device(root, runtime=False) as device:
        for actor, controller in zip(ORDER, (OWNER, DIRECTOR, DIRECTOR)):
            set_control(device, actor, controller)
    return root, chat


def view(api, chat, audience="director"):
    return api.call("encounter.inspect", {"chat": str(chat), "audience": audience})


def opening(chat, revision, participants=ORDER, *, module=MODULE, operation="open-ring"):
    return {"chat": str(chat), "audience": "director", "expected": revision, "operation": operation,
            "module": module, "participants": [str(actor) for actor in participants]}


def action(chat, revision, actor, kind, operation, target=None, *, audience=None):
    req = {"chat": str(chat), "audience": audience or ("table" if actor == SNIK else "director"),
           "expected": revision, "operation": operation, "actor": str(actor), "kind": kind}
    if target is not None:
        req["target"] = str(target)
    return req


def refuse(api, op, request, reason):
    with pytest.raises(ApiRefused) as caught:
        api.call(op, request)
    assert caught.value.reason == reason, caught.value


def gameplay(root):
    return {path: data for path, data in snapshot(root).items() if not path.startswith("authority/")}


def put(device, stored, **changes):
    record = replace(stored.record, payload={**stored.record.payload, **changes})
    tx = device.api.store.transaction()
    tx.put(record, stored.etag)
    tx.commit(device.api.owner_handle)


def close_request(chat, state, operation="close-ring"):
    return {"chat": str(chat), "audience": "director", "operation": operation, "expected": state["etag"]}


def empty_native_encounter(chat):
    return Encounter(chat, "open-ring", OWNER, "sha256:" + hashlib.sha256(b"[]").hexdigest(), False,
                     tuple(Seat(actor, "table" if actor == SNIK else "director") for actor in ORDER))


def test_two_rounds_posture_and_surrender_survive_native_reopen(arena, monkeypatch):
    root, chat = arena
    with Device(root) as device:
        api = AppApi(device.api)
        assert chat_snapshot(device.api.store.load(), chat).scope.world is None
        post = Post(OWNER, SNIK, "action", "I step into the ring.", ORDER)
        prior = TurnRecord(chat, 1, "post", post, passed_by=OWNER)
        device.api.runner.scenes.write(prior, None)
        empty = view(api, chat)
        assert empty["encounter"] is None and empty["module"] == MODULE
        faces = iter((17, 7))
        drawn = []

        def draw(sides):
            drawn.append(sides)
            return next(faces)

        monkeypatch.setattr("grimoire.encounterstore.system_draw", draw)
        before = gameplay(root)
        state = api.call("encounter.start", opening(chat, empty["etag"]))
        assert state["encounter"]["next_actor"] == str(SNIK)
        state = api.call("encounter.act", action(chat, state["etag"], SNIK, "wait", "wait-first"))
        pressed = action(chat, state["etag"], GRUB, "press", "press-first", LOOKOUT)
        state = api.call("encounter.act", pressed)
        assert state["receipt"]["outcome"] == "success" and state["receipt"]["face"] == 17
        assert state["encounter"]["prone"] == [str(LOOKOUT)]
        held = gameplay(root)
        refuse(api, "encounter.act", action(chat, state["etag"], LOOKOUT, "press", "blocked", GRUB), "prone")
        assert gameplay(root) == held and drawn == [20]
        assert device.prompts() == []

    with Device(root) as reopened:
        api = AppApi(reopened.api)
        read = view(api, chat, "table")
        assert read["encounter"]["next_actor"] == str(LOOKOUT)
        assert read["encounter"]["prone"] == [str(LOOKOUT)]
        assert api.call("encounter.act", pressed)["receipt"] == state["receipt"]
        assert gameplay(root) == held and drawn == [20]
        state = api.call("encounter.act", action(chat, read["etag"], LOOKOUT, "rise", "rise-first"))
        assert state["encounter"]["round"] == 2 and state["encounter"]["prone"] == []
        state = api.call("encounter.act", action(chat, state["etag"], SNIK, "press", "miss", GRUB))
        assert state["receipt"]["outcome"] == "failure" and state["encounter"]["prone"] == []
        for actor, operation in ((GRUB, "wait-second"), (LOOKOUT, "wait-third"), (SNIK, "wait-fourth")):
            state = api.call("encounter.act", action(chat, state["etag"], actor, "wait", operation))
        assert state["encounter"]["rounds_completed"] == 2
        state = api.call("encounter.act", action(chat, state["etag"], GRUB, "offer_surrender", "offer", SNIK))
        assert state["encounter"]["pending_surrender"] == {"offered_by": str(GRUB), "recipient": str(SNIK)}
        state = api.call("encounter.act", action(chat, state["etag"], SNIK, "accept_surrender", "accept"))
        assert state["encounter"]["status"] == "surrendered" and state["encounter"]["next_actor"] is None
        settled = gameplay(root)
        refuse(api, "encounter.act", action(chat, state["etag"], SNIK, "press", "late", GRUB), "encounter_closed")
        assert gameplay(root) == settled
        assert drawn == [20, 20] and reopened.prompts() == []

    after = gameplay(root)
    target = "/".join(address_parts(chat))
    assert {path for path in before.keys() | after.keys() if before.get(path) != after.get(path)} == {target}


def test_denials_use_exact_actor_role_opening_and_decision_identity(arena, monkeypatch):
    root, chat = arena
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        drawn = []
        monkeypatch.setattr("grimoire.encounterstore.system_draw", lambda sides: drawn.append(sides))
        initial = view(api, chat)
        opened = opening(chat, initial["etag"])
        set_control(device, INNKEEPER, DIRECTOR)
        before = gameplay(root)
        refuse(api, "encounter.start", opening(chat, initial["etag"], (SNIK, INNKEEPER)), "participant_changed")
        refuse(api, "encounter.start", {**opened, "module": MODULE.replace("@r1", "@r2")}, "unsupported_module")
        assert gameplay(root) == before
        started = api.call("encounter.start", opened)
        stored = gameplay(root)
        assert api.call("encounter.start", opened) == started
        refuse(api, "encounter.start", {**opened, "participants": list(reversed(opened["participants"]))}, "operation_used")
        refuse(api, "encounter.act", action(chat, started["etag"], SNIK, "press", "spoof", GRUB, audience="director"),
               "not_authorized")
        refuse(api, "encounter.act", action(chat, started["etag"], GRUB, "press", "early", SNIK), "out_of_turn")
        refuse(api, "encounter.act", action(chat, initial["etag"], SNIK, "press", "stale", GRUB), "changed")
        refuse(api, "encounter.act", action(chat, started["etag"], INNKEEPER, "wait", "absent"), "not_participant")
        other = InstanceRef("another", SNIK.kind, SNIK.instance_id)
        refuse(api, "encounter.act", action(chat, started["etag"], other, "wait", "other"), "invalid_field")
        refuse(api, "encounter.act", {**action(chat, started["etag"], SNIK, "press", "fake", GRUB), "face": 20},
               "invalid_field")
        assert gameplay(root) == stored and drawn == []

        offer = action(chat, started["etag"], SNIK, "offer_surrender", "answer-me", GRUB)
        pending = api.call("encounter.act", offer)
        held = gameplay(root)
        refuse(api, "encounter.act", action(chat, pending["etag"], LOOKOUT, "accept_surrender", "usurp"),
               "surrender_pending")
        refuse(api, "encounter.act", {**offer, "target": str(LOOKOUT)}, "operation_used")
        assert gameplay(root) == held
        no = api.call("encounter.act", action(chat, pending["etag"], GRUB, "decline_surrender", "no"))
        assert no["encounter"]["next_actor"] == str(GRUB) and no["encounter"]["pending_surrender"] is None
        set_control(device, GRUB, "human:guest")
        refuse(api, "encounter.act", offer, "participant_changed")
        refuse(api, "encounter.inspect", {"chat": str(chat), "audience": "table"}, "participant_changed")
        request = close_request(chat, no)
        ended = api.call("encounter.abort", request)
        assert ended["encounter"]["status"] == "aborted" and ended["encounter"]["receipts"][:-1] == no["encounter"]["receipts"]
        assert api.call("encounter.abort", request) == ended


def test_scene_pause_and_line_changes_leave_only_director_metadata_and_abort(arena):
    root, chat = arena
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        state = api.call("encounter.start", opening(chat, view(api, chat)["etag"]))
        turn = TurnRecord(chat, 1, "post", Post(OWNER, SNIK, "action", "I step back.", ORDER))
        scopes = device.api.runner.scenes
        written = scopes.write(turn, None)
        req = action(chat, state["etag"], SNIK, "wait", "pass")
        refuse(api, "encounter.act", req, "scene_pending")
        scopes.write(replace(turn, paused=True, paused_by=OWNER), written)
        refuse(api, "encounter.act", req, "paused")
        runner = device.api.runner
        runner.resume(chat, device.api.owner_handle)
        runner.pass_turn(chat, device.api.owner_handle)
        refuse(api, "encounter.act", req, "scene_changed")
        assert view(api, chat) == state
        next_turn = replace(turn, number=2, follows=turn.turn_id, paused=True, paused_by=OWNER)
        scopes.write(next_turn, None)
        ended = api.call("encounter.abort", close_request(chat, state))
        assert ended["encounter"]["status"] == "aborted" and ended["encounter"]["receipts"] == [ended["receipt"]]
        assert runner.read_scene(chat).paused


def test_closed_tail_does_not_hide_an_earlier_open_narrative_turn(arena):
    root, chat = arena
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        runner = device.api.runner
        post = Post(OWNER, SNIK, "action", "I take a step.", ORDER)
        first = runner.scenes.write(TurnRecord(chat, 1, "post", post), None)
        last = TurnRecord(chat, 2, "post", post, passed_by=OWNER, follows=first.record.turn_id)
        runner.scenes.write(last, None, after=first)
        assert runner.read_scene(chat).pending is None
        before = gameplay(root)
        refuse(api, "encounter.start", opening(chat, view(api, chat)["etag"]), "scene_pending")
        assert gameplay(root) == before
        closed = runner.scenes.write(replace(first.record, passed_by=OWNER), first)
        state = api.call("encounter.start", opening(chat, view(api, chat)["etag"]))
        runner.scenes.write(first.record, closed)
        before = gameplay(root)
        refuse(api, "encounter.inspect", {"chat": str(chat), "audience": "table"}, "scene_pending")
        refuse(api, "encounter.act", action(chat, state["etag"], SNIK, "press", "blocked", GRUB), "scene_pending")
        assert gameplay(root) == before and view(api, chat) == state
        assert api.call("encounter.abort", close_request(chat, state))["encounter"]["status"] == "aborted"


def test_explicit_stage_requires_established_sight_and_cannot_disappear_on_reopen(arena):
    root, chat = arena
    with Device(root, runtime=False) as device:
        book = StageBook()
        device.api.runner.stages = book
        door = Way("passage", ("east", "west"), "open", basis="assumed")
        stage = Stage(chat.campaign_id, chat.chat_id, 1, (Area("east"), Area("west")), (door,), ORDER,
                      tuple(Placement(actor, area="east" if actor == SNIK else "west") for actor in ORDER))
        book.put(chat, stage)
        api = AppApi(device.api)
        request = opening(chat, view(api, chat)["etag"])
        before = gameplay(root)
        refuse(api, "encounter.start", request, "visibility_unestablished")
        assert gameplay(root) == before
        book.put(chat, replace(stage, as_of=2, ways=(replace(door, basis="established"),)))
        state = api.call("encounter.start", request)
        assert view(api, chat, "table") == state
        played = action(chat, state["etag"], SNIK, "wait", "fall-back")
        state = api.call("encounter.act", played)

    with Device(root, runtime=False) as reopened:
        api = AppApi(reopened.api)
        before = gameplay(root)
        refuse(api, "encounter.inspect", {"chat": str(chat), "audience": "table"}, "stage_changed")
        refuse(api, "encounter.act", played, "stage_changed")
        refuse(api, "encounter.act", action(chat, state["etag"], GRUB, "wait", "next"), "stage_changed")
        assert gameplay(root) == before
        assert view(api, chat)["encounter"] == state["encounter"]
        assert api.call("encounter.abort", close_request(chat, state))["encounter"]["status"] == "aborted"


@pytest.mark.parametrize("schema,reason", (("grimoire.encounter/999", "unsupported_encounter"),
                                           (SCHEMA, "encounter_unreadable")))
def test_opaque_or_unreadable_native_data_is_preserved(arena, schema, reason):
    root, chat = arena
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        old = device.api.store.read(chat)
        put(device, old, **{KEY: {"schema": schema, "foreign": [1, 2]}, "unrelated": {"native": True}})
        current = device.api.store.read(chat)
        before = gameplay(root)
        refuse(api, "encounter.inspect", {"chat": str(chat), "audience": "director"}, reason)
        refuse(api, "encounter.start", opening(chat, current.etag), reason)
        assert gameplay(root) == before


def test_transplanted_native_encounter_cannot_be_used_in_this_chat(arena):
    root, chat = arena
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        elsewhere = replace(chat, chat_id="another-ring")
        put(device, device.api.store.read(chat), **{KEY: encode(empty_native_encounter(elsewhere))})
        before = gameplay(root)
        req = close_request(chat, {"etag": device.api.store.read(chat).etag})
        refuse(api, "encounter.abort", req, "encounter_unreadable")
        assert gameplay(root) == before


def test_start_reserves_native_byte_room_for_abort(arena, monkeypatch):
    root, chat = arena
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        put(device, device.api.store.read(chat), pad="x" * 5000)
        stored = device.api.store.read(chat)
        tactical = encode(empty_native_encounter(chat))
        candidate = replace(stored.record, payload={**stored.record.payload, KEY: tactical})
        length = len(jsonfmt.render(scope_record_document(candidate, stored.etag)))
        request = opening(chat, stored.etag)
        before = gameplay(root)
        with monkeypatch.context() as small:
            small.setattr(jsonfmt, "MAX_FILE_BYTES", length + 10)
            assert jsonfmt.render(scope_record_document(candidate, stored.etag))
            refuse(api, "encounter.start", request, "too_large")
            assert gameplay(root) == before
        terminal = Decision("z" * 64, "abort", "human:" + "p" * 58, "director")
        with_closure = {**tactical, "decisions": [decision_payload(terminal)]}
        reserve = replace(stored.record, payload={**stored.record.payload, KEY: with_closure})
        limit = len(jsonfmt.render(scope_record_document(reserve, stored.etag)))
        drawn = []
        monkeypatch.setattr("grimoire.encounterstore.system_draw", lambda sides: drawn.append(sides))
        with monkeypatch.context() as small:
            small.setattr(jsonfmt, "MAX_FILE_BYTES", limit)
            state = api.call("encounter.start", request)
            after = gameplay(root)
            refuse(api, "encounter.act", action(chat, state["etag"], SNIK, "press", "would-be-large", GRUB), "too_large")
            assert gameplay(root) == after and drawn == []
            ended = api.call("encounter.abort", close_request(chat, state, operation="z" * 64))
            assert ended["encounter"]["status"] == "aborted"
        assert device.api.store.read(chat).record.payload["pad"] == "x" * 5000


@pytest.mark.parametrize("denial,reason", (("grant", "WriteDenied"), ("number", "ImpreciseNumber")))
def test_native_preflight_refuses_before_drawing(arena, monkeypatch, denial, reason):
    root, chat = arena
    with Device(root, runtime=False) as device:
        store = device.api.store
        api = AppApi(device.api)
        api.call("encounter.start", opening(chat, view(api, chat)["etag"]))
        if denial == "grant":
            device.api.authority.revoke_grant("owner-campaigns")
        else:
            put(device, store.read(chat), fraction=0.1)
            file = root.joinpath(*address_parts(chat))
            data = file.read_bytes()
            assert b'"fraction": 0.1' in data
            file.write_bytes(data.replace(b'"fraction": 0.1', b'"fraction": 0.1000000000000000000000000001', 1))
        drawn = []
        monkeypatch.setattr("grimoire.encounterstore.system_draw", lambda sides: drawn.append(sides))
        before = gameplay(root)
        req = action(chat, store.read(chat).etag, SNIK, "press", "would-draw", GRUB)
        refuse(api, "encounter.act", req, reason)
        assert gameplay(root) == before and drawn == []


def test_durable_roll_is_read_back_if_the_commit_reply_is_lost(arena, monkeypatch):
    root, chat = arena
    drawn = []

    def draw(sides):
        drawn.append(sides)
        return 17

    monkeypatch.setattr("grimoire.encounterstore.system_draw", draw)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        state = api.call("encounter.start", opening(chat, view(api, chat)["etag"]))
        request = action(chat, state["etag"], SNIK, "press", "lost", GRUB)
        path = "/".join(address_parts(chat))
        original = Transaction.commit

        def interrupted(transaction, *args, **kwargs):
            result = original(transaction, *args, **kwargs)
            if path in result.etags:
                raise OSError("lost response after native commit")
            return result

        with monkeypatch.context() as failure:
            failure.setattr(Transaction, "commit", interrupted)
            with pytest.raises(OSError, match="lost response"):
                api.call("encounter.act", request)
        saved = gameplay(root)

    with Device(root, runtime=False) as recovered:
        api = AppApi(recovered.api)
        result = api.call("encounter.act", request)
        assert result["receipt"]["face"] == 17 and result["encounter"]["prone"] == [str(GRUB)]
        assert result["encounter"]["next_actor"] == str(GRUB) and len(result["encounter"]["receipts"]) == 1
        assert drawn == [20] and gameplay(root) == saved


def test_impossible_face_never_advances_a_slot(arena, monkeypatch):
    root, chat = arena
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        state = api.call("encounter.start", opening(chat, view(api, chat)["etag"]))
        monkeypatch.setattr("grimoire.encounterstore.system_draw", lambda sides: True)
        before = gameplay(root)
        req = action(chat, state["etag"], SNIK, "press", "invalid-face", GRUB)
        refuse(api, "encounter.act", req, "invalid_draw")
        assert gameplay(root) == before and view(api, chat) == state


def test_held_chat_conflict_refuses_even_director_abort(tmp_path):
    desktop, phone = make_pair(tmp_path)
    root = desktop.root
    try:
        chat = seed_encounter(desktop)
        old = desktop.read(chat)
        sync_put(desktop, replace(old.record, payload={**old.record.payload, KEY: encode(empty_native_encounter(chat))}),
                 old.etag)
        pair = handles()
        sync(desktop, phone, pair)
        for side, label in ((desktop, "mine"), (phone, "theirs")):
            old = side.read(chat)
            sync_put(side, replace(old.record, payload={**old.record.payload, "test_note": label}), old.etag)
        assert sync(desktop, phone, pair).conflict("/".join(address_parts(chat))) is not None
    finally:
        desktop.close()
        phone.close()
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        revision = device.api.store.read(chat).etag
        before = gameplay(root)
        refuse(api, "encounter.inspect", {"chat": str(chat), "audience": "director"}, "chat_conflict")
        refuse(api, "encounter.start", opening(chat, revision), "chat_conflict")
        refuse(api, "encounter.abort", close_request(chat, {"etag": revision}), "chat_conflict")
        assert gameplay(root) == before
