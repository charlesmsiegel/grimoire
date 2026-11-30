"""Sprint 093's captured logical NPC request through the real app and scripted transport."""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event as Signal

import pytest

from generation_fixtures import Harness
from scene_fixtures import attach_tamsin, card_library
from store_helpers import OWNER
from test_scene_turn_merge import devices, synced
from textapi_fixtures import DESKTOP, PHONE, Device, say

from grimoire.app.adapter import Adapter
from grimoire.app.adapters import ADAPTERS
from grimoire.app.appapi import AppApi
from grimoire.app.server import AppServer
from grimoire.context import Budget
from grimoire.core import DIRECTOR, Event, Moment, Perception
from grimoire.core.identity import TurnRef
from grimoire.evidencestore import EvidenceLibrary
from grimoire.ledgers import ControlChange
from grimoire.providers import RouteChoice
from grimoire.runtime import GenerationRuntime
from grimoire.store import etag
from grimoire.sync import dismiss, resolve
from grimoire.sync.turns import open_conflicts
from grimoire.testing.fileops import snapshot
from grimoire.textapi import ApiRefused

MISSED = "FERRY-WEIGHT-MARKER"
HEARD = "FERRY-SIGNAL-MARKER"
DIRECTOR_ONLY = "UNSEEN-HARBOR-MARKER"
NEW = "NEW-HARBOR-MARKER"


def history(api, chat, op, **fields):
    return api.call(f"prompt_history.{op}", {"chat": str(chat), "audience": "director", **fields})


def native_bytes(folder):
    return {path: data for path, data in snapshot(folder).items() if not path.startswith("authority/")}


def ledger(device):
    return EvidenceLibrary(device.api.store, device.api.owner_handle, owner=OWNER)


def learning(chat, actor, event, text, sequence):
    moment = Moment(sequence)
    return [Event(chat.campaign_id, event, "A relevant synthetic ferry trace was established.", moment, DIRECTOR),
            Perception(chat.campaign_id, f"saw-{event}", actor, event, "saw", text, moment, DIRECTOR, True)]


def seat(api, chat):
    opening = api.call("continue", {"chat": str(chat)})["state"]["open_turn"]
    if opening is not None:
        api.call("pass", {"chat": str(chat), "turn": opening})


def enable(api, chat):
    assert history(api, chat, "admit")["enabled"] is False
    assert history(api, chat, "configure", enabled=True)["enabled"] is True


def generate(api, chat):
    api.call("post", {"chat": str(chat), "text": '"Which ferry went west?"'})
    return api.call("generate", {"chat": str(chat)})


def refuse(action, reason):
    with pytest.raises(ApiRefused) as caught:
        action()
    assert caught.value.reason == reason, caught.value


def test_historical_prompt_shows_exact_wire_messages_and_original_packing_decisions(tmp_path):
    folder, chat, _ = card_library(tmp_path)
    with Device(folder, [say("I thought the ferry had already gone west.")]) as device:
        api = AppApi(device.api)
        runner = device.api.runner
        seat(api, chat)
        (actor,) = runner.read_scene(chat).npcs
        records = learning(chat, actor, "gate", "A gate was shut.", 1)
        records += learning(chat, actor, "weight", f"{MISSED} " + "The freight remained tied in place. " * 10, 1)
        records += learning(chat, actor, "signal", f"{HEARD} " + "The ferry signal was still clearly marked. " * 10, 1)
        records.append(Event(chat.campaign_id, "secret", DIRECTOR_ONLY, Moment(1), DIRECTOR))
        ledger(device).append(chat.campaign_id, records, chat=chat).commit()
        runner.budget = Budget(1400, {"memory": 22})
        enable(api, chat)
        api.call("post", {"chat": str(chat), "text": f'"{HEARD}"'})
        api.call("generate", {"chat": str(chat)})
        take = runner.read_scene(chat).last.takes[-1]
        assert take.lines and take.calls[0].status == "accepted", take.calls
        (entry,) = history(api, chat, "list")["snapshots"]
        selection = {name: entry[name] for name in ("turn", "take", "actor", "call")}
        captured = history(api, chat, "read", **selection)["snapshot"]
        (sent,) = device.table.harness.transport.sends
        assert captured["messages"] == json.loads(sent.body)["messages"]
        messages = json.dumps(captured["messages"])
        assert MISSED not in messages and HEARD in messages
        selected = captured["pack"]["selected"]
        omitted = captured["pack"]["omitted"]
        assert any("A gate was shut" in item["line"] for item in selected)
        identity = next(item["line"] for item in selected if item["provenance"]["kind"] == "identity")
        assert identity not in messages
        for event in ("weight", "signal"):
            dropped = next(item for item in omitted if item["provenance"].get("record") == f"saw-{event}")
            assert dropped["reason"] == "lane_cap" and "line" not in dropped
        private = json.dumps(captured)
        assert DIRECTOR_ONLY not in private and "primary.example" not in private and "sk-test-0000" not in private
        assert captured["route"] == {"provider_id": "primary", "model": "model-a"}

        ledger(device).append(chat.campaign_id, learning(chat, actor, "new-source", NEW, 2), chat=chat).commit()
        runner.budget = Budget(1400, {"memory": 350})
        before = native_bytes(folder)
        current = api.call("providers.context", {"chat": str(chat), "actor": str(actor)})["context"]
        assert NEW in json.dumps(current)
        assert history(api, chat, "read", **selection)["snapshot"] == captured
        assert native_bytes(folder) == before
        assert len(device.table.harness.transport.sends) == 1


def test_old_capture_survives_local_reroll_and_keep_while_other_sessions_start_off(tmp_path):
    folder, chat, other = card_library(tmp_path)
    steps = [say("I remember an earlier crossing."), say("I remember the later crossing.")]
    with Device(folder, steps) as device:
        api = AppApi(device.api)
        seat(api, chat)
        before = native_bytes(folder)
        assert history(api, chat, "list") == {"chat": str(chat), "enabled": False, "snapshots": []}
        refuse(lambda: history(api, chat, "configure", enabled=True), "history_unavailable")
        enable(api, chat)
        assert native_bytes(folder) == before
        generate(api, chat)
        (first,) = history(api, chat, "list")["snapshots"]
        original = history(api, chat, "read", **first)
        api.call("generate", {"chat": str(chat)})
        assert [entry["take"] for entry in history(api, chat, "list")["snapshots"]] == [2, 1]
        api.call("keep", {"chat": str(chat), "turn": TurnRef.parse(first["turn"]).turn_id, "take": 1})
        assert history(api, chat, "read", **first) == original
        assert history(AppApi(device.api), chat, "list")["snapshots"] == []
        assert history(api, other, "list")["snapshots"] == []
        refuse(lambda: api.call("prompt_history.list", {"chat": str(chat), "audience": "table"}), "not_authorized")
        assert history(api, chat, "read", **{**first, "call": "forged"})["status"] == "unavailable"

        scan_args = {"chat": str(chat), "target": other.campaign_id, "audience": "director"}
        cast = api.call("transfer.scan", scan_args)["cast"]
        transfer_args = {**scan_args, "operation_id": "copy-without-diagnostics",
                         "cast": {actor["actor"]: actor["candidates"][0]["actor"] if actor["candidates"] else "new"
                                  for actor in cast}}
        plan = api.call("transfer.plan", transfer_args)["plan"]
        copied = api.call("transfer.commit", {**transfer_args, "review": plan["review"]})["done"]["chat"]
        assert "I remember an earlier crossing." in [item["text"] for item in api.call("open", {"chat": copied})["history"]]
        enable(api, copied)
        assert history(api, copied, "list")["snapshots"] == []
        assert history(api, chat, "read", **first) == original


def test_two_speakers_capture_only_their_own_knowledge_and_the_earlier_audible_reply(tmp_path):
    folder, chat, _ = card_library(tmp_path)
    line = "FIRST-AUDIBLE-MARKER appears over the pier."
    with Device(folder, [say(line), say("I hear what the watch noticed.")]) as device:
        api = AppApi(device.api)
        seat(api, chat)
        runner = device.api.runner
        second_actor = attach_tamsin(device.api.store, device.api.owner_handle, chat)
        runner.sovereignty.record(chat.campaign_id, ControlChange(chat.campaign_id, second_actor.instance_id, DIRECTOR),
                                  device.api.owner_handle)
        actors = runner.read_scene(chat).npcs
        assert len(actors) == 2
        markers = {str(actor): f"PRIVATE-FERRY-{i}-MARKER" for i, actor in enumerate(actors)}
        records = [item for index, actor in enumerate(actors)
                   for item in learning(chat, actor, f"private-{index}", markers[str(actor)], 1)]
        ledger(device).append(chat.campaign_id, records, chat=chat).commit()
        enable(api, chat)
        generate(api, chat)
        entries = history(api, chat, "list")["snapshots"]
        assert len(entries) == 2
        wire = [json.loads(send.body)["messages"] for send in device.table.harness.transport.sends]
        assert len(wire) == 2 and line not in json.dumps(wire[0]) and line in json.dumps(wire[1])
        captures = [history(api, chat, "read", **entry)["snapshot"] for entry in entries]
        assert {json.dumps(entry["messages"], sort_keys=True) for entry in captures} == {
            json.dumps(messages, sort_keys=True) for messages in wire}
        for captured in captures:
            text = json.dumps(captured)
            assert markers[captured["actor"]] in text
            assert all(marker not in text for actor, marker in markers.items() if actor != captured["actor"])
        first, second = entries
        assert history(api, chat, "read", **{**first, "actor": second["actor"]})["status"] == "unavailable"


@pytest.fixture
def seated_library(tmp_path):
    folder, chat, _ = card_library(tmp_path)
    with Device(folder) as device:
        seat(AppApi(device.api), chat)
    return folder, chat


def test_same_address_peer_replacement_does_not_inherit_the_desktop_capture(seated_library, tmp_path):
    chat = devices(seated_library, tmp_path)
    with (Device(tmp_path / DESKTOP, [say("A westbound ferry.")]) as desk,
          Device(tmp_path / PHONE, [say("An eastbound ferry.")]) as phone):
        api = AppApi(desk.api)
        peer = AppApi(phone.api)
        synced(desk.table, phone.table)
        enable(api, chat)
        enable(peer, chat)
        api.call("post", {"chat": str(chat), "text": '"Which way?"'})
        synced(desk.table, phone.table)
        api.call("generate", {"chat": str(chat)})
        peer.call("generate", {"chat": str(chat)})
        (entry,) = history(api, chat, "list")["snapshots"]
        assert history(peer, chat, "list")["snapshots"] == [entry]
        ref = TurnRef.parse(entry["turn"])
        path = f"campaigns/{chat.campaign_id}/turns/{ref.turn_id}.json"
        assert synced(desk.table, phone.table).conflict(path).code == "concurrent"
        assert history(api, chat, "list")["snapshots"] == []
        expected = {name: etag((tmp_path / name / path).read_bytes()) for name in (DESKTOP, PHONE)}
        resolve(desk.api.store, phone.api.store, path, expected[PHONE], expected,
                {DESKTOP: desk.table.owner, PHONE: phone.table.owner})
        assert desk.api.runner.read_scene(chat).last.takes[0].lines[0].text == "An eastbound ferry."
        assert history(api, chat, "read", **entry) == {"status": "unavailable", "snapshot": None}


def test_attempt_landed_during_peer_hold_stays_unavailable_after_dismissal(seated_library, tmp_path, monkeypatch):
    chat = devices(seated_library, tmp_path)
    with (Device(tmp_path / DESKTOP, [say("The ferry is still here.")]) as desk,
          Device(tmp_path / PHONE) as phone):
        api = AppApi(desk.api)
        synced(desk.table, phone.table)
        enable(api, chat)
        api.call("post", {"chat": str(chat), "text": '"Did we miss it?"'})
        turn = desk.api.runner.read_scene(chat).last.turn_id
        path = f"campaigns/{chat.campaign_id}/turns/{turn}.json"
        synced(desk.table, phone.table)
        runtime = desk.api.runner.runtime
        run_turn = runtime.run_turn

        def run_then_hold(*args, **kwargs):
            result = run_turn(*args, **kwargs)
            phone.api.runner.request(chat, phone.api.player_handle, "pause")
            assert synced(desk.table, phone.table).conflict(path).code == "concurrent"
            return result

        monkeypatch.setattr(runtime, "run_turn", run_then_hold)
        api.call("generate", {"chat": str(chat)})
        (take,) = desk.api.runner.scenes.turns(chat).last.record.takes
        assert take.lines[0].text == "The ferry is still here."
        assert take.calls[0].status == "accepted" and take.calls[0].attempts[0].usage is not None
        assert history(api, chat, "list")["snapshots"] == []
        found, complete = open_conflicts(desk.api.store, f"campaigns/{chat.campaign_id}/turns")
        assert complete and len(found[path]) == 1
        dismiss(desk.api.store, PHONE, path, etag(found[path][0]), desk.table.owner)
        assert desk.api.runner.open(chat).turns.conflicted == ()
        assert desk.api.runner.read_scene(chat).last.takes[0] == take
        assert history(api, chat, "list")["snapshots"] == []


def block_provider(device, monkeypatch):
    entered, released = Signal(), Signal()
    transport = device.table.harness.transport
    connect = transport.connect

    def blocked(*args, **kwargs):
        entered.set()
        assert released.wait(30)
        return connect(*args, **kwargs)

    monkeypatch.setattr(transport, "connect", blocked)
    return entered, released


def test_opt_in_preserves_runtime_overrides_with_the_existing_call_signature(tmp_path):
    class ExistingRuntime(GenerationRuntime):
        def run_turn(self, meter, npcs, *, controls, director=None, token=None, cancel=None, scene_voices=(),
                     hears=None, modes=None):
            return super().run_turn(meter, npcs, controls=controls, director=director, token=token, cancel=cancel,
                                    scene_voices=scene_voices, hears=hears, modes=modes)

    folder, chat, _ = card_library(tmp_path)
    with Device(folder, [say("The harbor gate is open.")]) as device:
        harness = device.table.harness
        device.api.runner.runtime = ExistingRuntime(harness.adapter, (RouteChoice("primary", "model-a"),),
                                                    harness.handle)
        api = AppApi(device.api)
        seat(api, chat)
        enable(api, chat)
        generate(api, chat)
        take = device.api.runner.read_scene(chat).last.takes[-1]
        assert take.outcome == "complete" and take.lines[0].text == "The harbor gate is open."
        assert len(harness.transport.sends) == 1
        assert len(history(api, chat, "list")["snapshots"]) == 1


@pytest.mark.parametrize("served", [False, True])
def test_nested_direct_dispatch_uses_its_own_history_even_on_the_same_library(tmp_path, served):
    folder, chat, _ = card_library(tmp_path)
    with Device(folder, [say("The pier is closed.")]) as device:
        independent = AppApi(device.api)

        def inspect_other_dispatcher(_ctx, _args):
            return history(independent, chat, "list")

        probe = Adapter("probe", owner="093", ops={"inspect": inspect_other_dispatcher})
        app_type = AppServer if served else AppApi
        api = app_type(device.api, adapters=(*ADAPTERS, probe))
        try:
            seat(api, chat)
            enable(api, chat)
            generate(api, chat)
            assert len(history(api, chat, "list")["snapshots"]) == 1
            assert api.call("probe.inspect", {}) == {"chat": str(chat), "enabled": False, "snapshots": []}
        finally:
            api.close()


def test_director_can_disable_and_reenable_while_the_actual_provider_is_waiting(tmp_path, monkeypatch):
    folder, chat, _ = card_library(tmp_path)
    with Device(folder, [say("The tide is rising.")]) as device:
        api = AppApi(device.api)
        seat(api, chat)
        enable(api, chat)
        entered, release = block_provider(device, monkeypatch)
        with ThreadPoolExecutor(max_workers=2) as workers:
            run = workers.submit(generate, api, chat)
            try:
                assert entered.wait(20)
                assert workers.submit(history, api, chat, "configure", enabled=False).result(timeout=10)["enabled"] is False
                assert workers.submit(history, api, chat, "configure", enabled=True).result(timeout=10)["enabled"] is True
            finally:
                release.set()
            run.result(timeout=30)
        assert device.api.runner.read_scene(chat).last.takes[-1].lines
        assert history(api, chat, "list")["snapshots"] == []


@pytest.mark.parametrize("reuse_launcher", [False, True])
def test_server_shutdown_invalidates_inflight_capture_even_when_reusing_the_library(tmp_path, monkeypatch,
                                                                                  reuse_launcher):
    folder, chat, _ = card_library(tmp_path)
    with Device(folder, [say("The harbor bell is late.")]) as device:
        server = AppServer(device.api)
        seat(server, chat)
        enable(server, chat)
        entered, release = block_provider(device, monkeypatch)
        with ThreadPoolExecutor(max_workers=1) as workers:
            run = workers.submit(generate, server, chat)
            try:
                assert entered.wait(20)
                server.close()
                replacement = AppServer(server.app_api if reuse_launcher else device.api)
            finally:
                release.set()
            run.result(timeout=30)
        try:
            assert device.api.runner.read_scene(chat).last.takes[-1].lines
            assert history(replacement, chat, "list") == {"chat": str(chat), "enabled": False, "snapshots": []}
        finally:
            replacement.close()


def test_a_disabled_session_cannot_reply_with_a_snapshot_while_native_read_is_blocked(tmp_path, monkeypatch):
    from grimoire.app.adapters import prompt_history as adapter

    folder, chat, _ = card_library(tmp_path)
    with Device(folder, [say("The ferry has a new route.")]) as device:
        api = AppApi(device.api)
        seat(api, chat)
        enable(api, chat)
        generate(api, chat)
        (entry,) = history(api, chat, "list")["snapshots"]
        entered, released = Signal(), Signal()
        read_turns = adapter.native_turns

        def blocked(*args):
            entered.set()
            assert released.wait(30)
            return read_turns(*args)

        monkeypatch.setattr(adapter, "native_turns", blocked)
        with ThreadPoolExecutor(max_workers=2) as workers:
            reading = workers.submit(history, api, chat, "read", **entry)
            try:
                assert entered.wait(20)
                # Serialized history validation owns the native lock, while configure needs only session state.
                acquired = device.api.store.lock.acquire(blocking=False)
                if acquired:
                    device.api.store.lock.release()
                assert not acquired
                assert workers.submit(history, api, chat, "configure", enabled=False).result(timeout=10)["enabled"] is False
            finally:
                released.set()
            assert reading.result(timeout=30) == {"status": "unavailable", "snapshot": None}


@pytest.mark.parametrize("failure", ["approval", "stale", "write"])
def test_unpublished_calls_and_stale_or_failed_native_writes_have_no_capture(tmp_path, monkeypatch, failure):
    folder, chat, _ = card_library(tmp_path)
    with Device(folder, [say("I checked the ferry gate.")]) as device:
        api = AppApi(device.api)
        runner = device.api.runner
        seat(api, chat)
        enable(api, chat)
        with monkeypatch.context() as patch:
            if failure == "approval":
                denied = Harness([say("This reply is never sent.")], approve=True)
                denied.runtime._approvals = None
                patch.setattr(runner, "runtime", denied.runtime)
                generate(api, chat)
                assert not denied.transport.sends
                assert runner.read_scene(chat).last.takes[-1].calls[0].status == "refused"
            elif failure == "stale":
                real = runner.runtime.run_turn

                def stale(*args, **kwargs):
                    result = real(*args, **kwargs)
                    runner.fence.claim(str(chat))
                    return result

                patch.setattr(runner.runtime, "run_turn", stale)
                generate(api, chat)
                assert runner.read_scene(chat).last.takes[-1].state == "stale"
            else:
                real_write = runner.scenes.write

                def fail(record, base, **kwargs):
                    if kwargs.get("landing"):
                        raise OSError("synthetic refused native write")
                    return real_write(record, base, **kwargs)

                patch.setattr(runner.scenes, "write", fail)
                with pytest.raises(OSError, match="synthetic refused native write"):
                    generate(api, chat)
                assert runner.read_scene(chat).last.running is not None
        assert history(api, chat, "list")["snapshots"] == []
