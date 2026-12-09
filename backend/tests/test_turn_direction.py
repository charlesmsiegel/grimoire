"""Owner-authored steering belongs to only one director generation and survives uncertain replies."""
import pytest

from grimoire.core.authority import DIRECTOR
from grimoire.textapi import ApiRefused
from scene_fixtures import MARA, V1_CHAT, WINIFRED, say
from store_helpers import OWNER
from test_recovered_future_cast import choices, control, imported
from textapi_fixtures import Device


def approve(device):
    control(device, WINIFRED, OWNER)
    control(device, MARA, DIRECTOR)
    chosen = device("history.cast_preview", chat=str(V1_CHAT), bindings=choices(device))
    device("history.cast_apply", chat=str(V1_CHAT), **chosen)


def test_one_owner_instruction_only_reaches_its_director_and_replays_without_charge(tmp_path):
    folder = imported(tmp_path)
    marker = "Pause by the yellow painted cart."
    with Device(folder, [say("Across the lane a latch clicks."), say("I blink."), say("The latch opens.")]) as device:
        approve(device)
        target = device("play.direct_target", chat=str(V1_CHAT))
        request = dict(chat=str(V1_CHAT), **target, request_id="owner-0001", text=marker)
        accepted = device("play.direct", **request)
        assert accepted["state"] == "proposed"
        assert len(device.prompts()) == 1 and marker in device.prompts()[0]
        assert device("play.direct", **request) == accepted
        with pytest.raises(ApiRefused) as changed:
            device("play.direct", **(request | {"text": "Point across the lane."}))
        assert changed.value.reason == "direction_mismatch"
        record = device.table.runner.scenes.turns(V1_CHAT).last.record
        assert record.direction.author == OWNER and record.direction.text == marker
        assert record.direction.turn == record.turn_id and record.direction.take == 1
        assert marker not in str(device("open", chat=str(V1_CHAT)))
        device.api.runner.keep(V1_CHAT, device.table.owner, 1)
        with pytest.raises(ApiRefused) as stale:
            device("play.direct", **(request | {"request_id": "owner-0002"}))
        assert stale.value.reason == "stale_direction"
        device.api.runner.generate(V1_CHAT, device.table.owner, speakers=[MARA], director=True)
        assert len(device.prompts()) == 3
        assert all(marker not in prompt for prompt in device.prompts()[1:])
    with Device(folder) as reopened:
        assert reopened("play.direct", **request)["state"] == "kept"
        assert not reopened.prompts()


def test_network_loss_books_attempt_and_never_resubmits_the_same_instruction(tmp_path):
    from dataclasses import replace
    from grimoire.testing.providers import ReadFail

    folder = imported(tmp_path)
    with Device(folder, [ReadFail(0, "network")]) as device:
        approve(device)
        device.api.runner.policy = replace(device.api.runner.policy, max_attempts_per_call=3)
        target = device("play.direct_target", chat=str(V1_CHAT))
        request = dict(chat=str(V1_CHAT), **target, request_id="disconnect", text="Let the bell sound.")
        result = device("play.direct", **request)
        assert result["state"] == "failed_or_uncertain"
        assert device("play.direct", **request) == result
        call, = device.table.runner.scenes.turns(V1_CHAT).last.record.takes[0].calls
        assert len(call.attempts) == 1 and call.attempts[0].outcome == "failed"
        assert len(device.prompts()) == 1


def test_interrupted_paired_request_stays_uncertain_without_a_second_call(tmp_path, monkeypatch):
    from grimoire.peersync import transfer
    from textapi_fixtures import pair_devices, phone_library, serving

    class ProcessLoss(BaseException):
        pass

    folder = imported(tmp_path)
    phone = phone_library(tmp_path / "phone")
    pair_devices(folder, phone)
    with Device(folder) as desktop, Device(phone) as receiver:
        approve(desktop)
        target = desktop("play.direct_target", chat=str(V1_CHAT))
        request = dict(chat=str(V1_CHAT), **target, request_id="interrupted", text="Lower the lights.")
        def crash(*args, **kwargs):
            raise ProcessLoss()
        monkeypatch.setattr(desktop.api.runner.runtime, "run_turn", crash)
        with pytest.raises(ProcessLoss):
            desktop("play.direct", **request)
        assert desktop("play.direct", **request)["state"] == "pending_or_uncertain"
        with serving(receiver) as server:
            assert transfer(desktop.table.store, desktop.table.authority, "phone", server.address).status == "synced"
    with Device(phone) as receiver:
        assert receiver("play.direct", **request)["state"] == "pending_or_uncertain"
        assert not receiver.prompts()
