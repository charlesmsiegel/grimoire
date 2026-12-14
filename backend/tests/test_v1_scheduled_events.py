"""Compare released scheduled events with the normal V2 Time surface and clock."""

import base64
import json
import os
import shutil
import subprocess
import sys
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

import pytest

from grimoire.app.appapi import AppApi
from grimoire.calendars import CalendarDefinition, CalendarError, Duration
from grimoire.calendarstore import CalendarLibrary
from grimoire.commitments import Commitment
from grimoire.commitmentstore import CommitmentLibrary, Due
from grimoire.context import Budget
from grimoire.core import Event, Moment
from grimoire.core.identity import ScopeRef, SourceRef
from grimoire.downtime import Activity, DowntimeError
from grimoire.downtimestore import DowntimeLibrary
from grimoire.evidencestore import EvidenceLibrary
from grimoire.offscreen import OffscreenError
from grimoire.offscreenstore import OffscreenLibrary
from grimoire.scene_material import SourceFile, file_descriptors
from grimoire.store import LibraryStore, ProcessLocker, StaleWrite
from grimoire.textapi import ApiRefused

from grimoire.store.layout import address_parts
from grimoire.testing import CrashScenario, Invariant, explore_crashes, idempotent_recovery, no_residue
from import_fixtures import ARCHIVE, CAMPAIGN_ID, Env
from scene_fixtures import MARA, SERAPHINE, V1_CHAT, say, secure
from store_helpers import OWNER, drop_empty_dirs, owner_handle
from test_v1_catalog_browser import browser, page_at, serve  # noqa: F401
from test_v1_play_state_wire import prompts, scenario
from test_v1_portrayal_release import run_tagged, tagged  # noqa: F401
from textapi_fixtures import DESKTOP, Device, pair_devices, phone_library, serving
from v1_fixture import CAMPAIGN, SID, tree_digest, write


DIRECTOR = {"campaign": CAMPAIGN_ID, "audience": "director"}
EVENTS = f"{CAMPAIGN}/events.json"
CONFIG = f"{CAMPAIGN}/calendar.json"
SCENE = f"{CAMPAIGN}/scenes/{SID}.md"
PRECEDING_TIME = "91be0d6b5bf4020b1d9ea6fe1ba92b24a52ca95e"


def released_events(tagged, env):
    return run_tagged(tagged, env, """
import json, sys
from grimoire.store import calendars, clock, events
from grimoire.store.campaigns import paths

cid = sys.argv[2]
root = paths.campaign_root(cid)
root.joinpath("calendar.json").write_text(json.dumps({
    "primary": {"provider": "gregorian", "region": "", "custom_holidays": []},
    "secondary": None,
}), encoding="utf-8")
clock.observe(cid, "2041-08-05", "First dated scene")
open_day = events.create(cid, "The Lantern Procession", "2041-08-05", "Private candle note.")
reached = events.create(cid, "The Harbor Gathering", "2041-08-06", "Private quay note.")
clock.advance(cid, to="2041-08-07", reason="The next watch starts")
future = events.create(cid, "The Tide Ceremony", "2041-08-10", "Private tide note.")
overdue = events.create(cid, "The Missed Bell", "2041-08-01")
clock.advance(cid, to="2041-08-04", reason="Return to the earlier scene")
provider = calendars.primary_provider(root)
present = calendars.fixed_of(provider, clock.now(cid))
print(json.dumps({"rows": events.list_events(cid, provider, present),
                  "crossings": events.crossed(cid, provider, present, calendars.fixed_of(provider, "2041-08-10")),
                  "reached": reached, "future": future, "overdue": overdue, "open_day": open_day}))
""")


def test_approved_schedule_matches_the_released_reader_and_an_existing_native_clock(tmp_path, tagged):  # noqa: F811
    env = Env(tmp_path)
    with closing(env.store):
        oracle = released_events(tagged, env)
        raw = (env.v1 / EVENTS).read_bytes()
        before = tree_digest(env.v1)
        env.rescan()
        env.plan().apply()
        offline = env.v1.rename(tmp_path / "disconnected")
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        scope = ScopeRef(CAMPAIGN_ID)
        clock = CalendarLibrary(device.api.store, device.table.owner)
        expected = clock.read(scope)
        assert expected.state.calendar.format(expected.state.now.fixed_day) == "2041-08-04"
        view = api.call("time.imported_events", DIRECTOR)
        assert [(row["original"]["id"], row["original"]["date"], row["original"]["fired"]) for row in view["rows"]] == [
            (row["id"], row["date"], row["fired"]) for row in oracle["rows"]
        ]
        rows = {row["id"]: row for row in view["rows"]}
        assert rows[oracle["overdue"]]["status"] == "overdue"
        assert rows[oracle["reached"]]["status"] == "reached"
        request = {**DIRECTOR, "path": EVENTS, "sha256": sha256(raw).hexdigest()}
        saved = api.call("time.imported_event_original", request)
        assert base64.b64decode(saved["data"]) == raw
        with pytest.raises(ApiRefused, match="director"):
            api.call("time.imported_events", {**DIRECTOR, "audience": "table"})
        move = clock.advance(scope, "cross-the-rest", Duration(6 * 24 * 60), expected=clock.read(scope).etag)
        assert move.preview()
        before_crossing = api.call("time.imported_events", DIRECTOR)["rows"]
        assert not next(row for row in before_crossing if row["id"] == oracle["future"]).get("crossing")
        move.commit()
        after = api.call("time.imported_events", DIRECTOR)["rows"]
        assert {row["id"] for row in after if row.get("crossing")} == {row["id"] for row in oracle["crossings"]}
        assert next(row for row in after if row["id"] == oracle["reached"])["original"]["fired"] == rows[oracle["reached"]]["original"]["fired"]
        assert clock.advance(scope, "cross-the-rest", Duration(6 * 24 * 60), expected=clock.read(scope).etag).already_applied
        report, = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": EVENTS})["rows"]
        coverage = {use["operation"]: use["status"] for use in report["uses"]}
        assert coverage["read_scheduled_event_original"] == coverage["read_scheduled_events"] == "verified", report
        assert coverage["advance_scheduled_events"] == coverage["director_today"] == "supported"
        assert coverage["unfire_scheduled_event"] == "pending"
    assert tree_digest(offline) == before


def _sealed_clock(device):
    scope = ScopeRef(CAMPAIGN_ID)
    clock = CalendarLibrary(device.api.store, device.table.owner)
    previous = clock.read(scope)
    if previous.state is None:
        clock.initialize(scope, "start-test-calendar", CalendarDefinition(), "2041-08-04", expected=previous.etag).commit()
    return scope, clock


def test_approved_event_correction_and_cold_clock_downgrade_keep_exact_event_bytes(tmp_path, tagged):  # noqa: F811
    env = Env(tmp_path)
    with closing(env.store):
        oracle = released_events(tagged, env)
        raw = (env.v1 / EVENTS).read_bytes()
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        scope, clock = _sealed_clock(device)
        api = AppApi(device.api)
        row = next(item for item in api.call("time.imported_events", DIRECTOR)["rows"] if item["id"] == oracle["future"])
        correction = {**DIRECTOR, "event": row["id"], "lifetime": row["lifetime"], "action": "correct",
                      "corrections": {"name": "Revised Tide Ceremony", "date": "2041-08-08"}}
        preview = api.call("time.imported_event_plan", correction)
        before = api.call("time.imported_events", DIRECTOR)["rows"]
        assert next(item for item in before if item["id"] == row["id"])["current"]["name"] == "The Tide Ceremony"
        api.call("time.imported_event_commit", {**correction, "review": preview["review"]})
        with pytest.raises(ApiRefused):
            proposal = preview["proposal"]
            api.call("imports.proposal_apply", {"proposal": proposal["proposal"], "digest": proposal["digest"]})
        updated = next(item for item in api.call("time.imported_events", DIRECTOR)["rows"] if item["id"] == row["id"])
        assert updated["current"]["name"] == "Revised Tide Ceremony" and updated["original"]["date"] == "2041-08-10"
        request = {**DIRECTOR, "operation": "advance", "operation_id": "advance-corrected-event", "minutes": 4 * 1440,
                   "expected": clock.read(scope).etag}
        plan = api.call("chronicle.clock_plan", request)["plan"]
        assert plan["scheduled_crossings"][row["lifetime"]]["due"] == CalendarDefinition().parse("2041-08-08")
        with pytest.raises(ApiRefused, match="Review"):
            api.call("chronicle.clock_commit", request)
        api.call("chronicle.clock_commit", {**request, "schedule_review": plan["schedule_review"]})
    path = root.joinpath(*address_parts(scope))
    protected = json.loads(path.read_bytes())
    downgraded = json.loads(path.read_bytes())
    downgraded["payload"]["calendar"] = downgraded["payload"]["calendar"]["native"]
    path.write_text(json.dumps(downgraded), encoding="utf-8")
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        clock = CalendarLibrary(device.api.store, device.table.owner)
        with pytest.raises(CalendarError, match="verify"):
            clock.advance(scope, "no-downgrade", Duration(1440), expected=device.api.store.read(scope).etag)
        assert api.call("time.imported_events", DIRECTOR)["rows"]
        saved = api.call("time.imported_event_original", {**DIRECTOR, "path": EVENTS, "sha256": sha256(raw).hexdigest()})
        assert base64.b64decode(saved["data"]) == raw
    protected["payload"]["calendar"]["advances"]["advance-corrected-event"]["crossings"].clear()
    path.write_text(json.dumps(protected), encoding="utf-8")
    with Device(root, runtime=False) as device:
        with pytest.raises(CalendarError, match="verify"):
            CalendarLibrary(device.api.store, device.table.owner).read(scope)


@pytest.mark.parametrize("holiday_day", (7, 10, 11))
def test_tagged_scene_day_and_secondary_holiday_match_the_real_director_request(tmp_path, tagged, holiday_day):  # noqa: F811
    env = Env(tmp_path)
    with closing(env.store):
        released_events(tagged, env)
        config = json.loads((env.v1 / CONFIG).read_bytes())
        config["secondary"] = {"provider": "gregorian", "region": "", "custom_holidays": [
            {"name": "Secondary Memorial", "month": 8, "day": holiday_day}]}
        write(env.v1, CONFIG, json.dumps(config))
        src = (env.v1 / SCENE).read_text(encoding="utf-8")
        write(env.v1, SCENE, src.replace("---\n", "---\ntime_history: 2041-08-05\n", 1))
        expected = run_tagged(tagged, env, f"""
import json, sys
from grimoire.store.campaigns.paths import campaign_root
from grimoire.store.context.world_state import _today_data
print(json.dumps(_today_data(sys.argv[2], {SID!r}, campaign_root(sys.argv[2]))))
""")
        assert expected["events_today"] == ["The Lantern Procession"]
        assert expected["upcoming"]["name"] == ("Secondary Memorial" if holiday_day <= 10 else "The Tide Ceremony")
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, [say("Mara listens."), say("The watch changes.")]) as device:
        _sealed_clock(device)
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        device("post", chat=chat, text="What happens today?")
        device("generate", chat=chat, director=True, speakers=[str(MARA)])
        actor, director = prompts(device)
        assert "Today: The Lantern Procession" in director
        assert "Upcoming: " + expected["upcoming"]["name"] in director
        assert all(label not in actor for label in ("The Lantern Procession", "The Tide Ceremony", "Secondary Memorial"))
        assert "Private candle note." not in director and "Private tide note." not in director


@pytest.mark.parametrize("rule_kind", ["fixed", "weekday"])
def test_tagged_event_days_and_numeric_holiday_rules_survive_transfer(tmp_path, tagged, rule_kind):
    from datetime import date

    env = Env(tmp_path)
    with closing(env.store):
        legacy = released_events(tagged, env)
        event = legacy["open_day"]
        day_text = "2041-08-05T25:90"
        events = json.loads((env.v1 / EVENTS).read_bytes())
        events[event]["date"] = day_text
        malformed = "2041-08" if rule_kind == "fixed" else "2041-08-05-01"
        events["malformed-date"] = {**events[event], "name": "Malformed fixed date", "date": malformed}
        write(env.v1, EVENTS, json.dumps(events))
        config = json.loads((env.v1 / CONFIG).read_bytes())
        rule = {"day": "07"} if rule_kind == "fixed" else {"nth": "01", "weekday": str(date(2041, 8, 7).weekday())}
        config["secondary"] = {"provider": "gregorian", "region": "", "custom_holidays": [
            {"name": "Secondary Memorial", "month": "8", **rule}]}
        write(env.v1, CONFIG, json.dumps(config))
        src = (env.v1 / SCENE).read_text(encoding="utf-8")
        write(env.v1, SCENE, src.replace("---\n", "---\ntime_history: 2041-08-05\n", 1))
        expected = run_tagged(tagged, env, f"""
import json, sys
from grimoire.store import calendars, clock, events
from grimoire.store.campaigns.paths import campaign_root
from grimoire.store.context.world_state import _today_data

cid = sys.argv[2]
root = campaign_root(cid)
provider = calendars.primary_provider(root)
starting = calendars.fixed_of(provider, clock.now(cid))
print(json.dumps({{"today": _today_data(cid, {SID!r}, root),
                   "listed": events.list_events(cid, provider, starting),
                   "crossed": events.crossed(cid, provider, starting, calendars.fixed_of(provider, "2041-08-05"))}}))
""")
        assert expected["today"]["events_today"] == ["The Lantern Procession"]
        assert expected["today"]["upcoming"]["name"] == "Secondary Memorial"
        assert {row["id"] for row in expected["crossed"]} == {event}
        assert next(row for row in expected["listed"] if row["id"] == "malformed-date")["date"] == malformed
        env.rescan()
        env.plan().apply()
        env.v1.rename(tmp_path / "offline")
        root = env.store.root
    secure(root)
    with Device(root, [say("Mara listens."), say("The watch changes.")]) as device:
        scope, clock = _sealed_clock(device)
        api = AppApi(device.api)
        imported = {row["id"]: row for row in api.call("time.imported_events", DIRECTOR)["rows"]}
        chosen = imported[event]
        absent = imported["malformed-date"]
        assert absent["status"] == "date_unverified" and absent["original"]["date"] == malformed
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        device("post", chat=chat, text="What happens today?")
        device("generate", chat=chat, director=True, speakers=[str(MARA)])
        actor, director = prompts(device)
        assert "Today: The Lantern Procession" in director
        assert "Upcoming: Secondary Memorial (in 2 days)." in director
        assert all(label not in actor for label in ("The Lantern Procession", "Secondary Memorial"))
        assert chosen["status"] == "upcoming" and chosen["original"]["date"] == day_text
        correction = {**DIRECTOR, "event": event, "lifetime": chosen["lifetime"], "action": "correct",
                      "corrections": {"date": "2041-08-06T25:90"}}
        with pytest.raises(ApiRefused):
            api.call("time.imported_event_plan", correction)
        clock.advance(scope, "stored-event-day", Duration(1440), expected=clock.read(scope).etag).commit()
        rows = api.call("time.imported_events", DIRECTOR)["rows"]
        assert {row["id"] for row in rows if row.get("crossing")} == {row["id"] for row in expected["crossed"]}


@pytest.mark.parametrize("operation", ["advance", "pursue"])
def test_clock_retry_accepts_only_the_committed_schedule_review(tmp_path, tagged, operation):  # noqa: F811
    env = Env(tmp_path)
    with closing(env.store):
        events = released_events(tagged, env)
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        scope, clock = _sealed_clock(device)
        api = AppApi(device.api)
        request = {**DIRECTOR, "operation": operation, "operation_id": "shared-reviewed-advance", "minutes": 6 * 1440}
        if operation == "pursue":
            activities = DowntimeLibrary(device.api.store, device.table.owner)
            activity = Activity("watch", MARA, "study", "Watch the tides", request["minutes"])
            activities.begin(scope, "begin-watch", activity, expected=activities.read(scope).etag).commit()
            request.update(chat=str(V1_CHAT), activity=activity.activity_id, note="")
            endpoint = "time.downtime"
            refusal = DowntimeError

            def prepare(expected):
                return activities.pursue(scope, request["operation_id"], activity.activity_id,
                                          Duration(request["minutes"]), expected=expected)
        else:
            endpoint = "chronicle.clock"
            refusal = CalendarError

            def prepare(expected):
                return clock.advance(scope, request["operation_id"], Duration(request["minutes"]), expected=expected)

        initial = {**request, "expected": clock.read(scope).etag}
        before = api.call(f"{endpoint}_plan", initial)["plan"]
        prepared = prepare(initial["expected"])
        future = next(row for row in api.call("time.imported_events", DIRECTOR)["rows"] if row["id"] == events["future"])
        correction = {**DIRECTOR, "action": "correct", "event": future["id"], "lifetime": future["lifetime"],
                      "corrections": {"date": "2041-08-12"}}
        reviewed = api.call("time.imported_event_plan", correction)["review"]
        api.call("time.imported_event_commit", {**correction, "review": reviewed})
        updated = {**request, "expected": clock.read(scope).etag}
        after = api.call(f"{endpoint}_plan", updated)["plan"]
        assert after["schedule_review"] != before["schedule_review"]
        if operation == "advance":
            assert len(before["scheduled_crossings"]) == 2 and len(after["scheduled_crossings"]) == 1
        committed = {**updated, "schedule_review": after["schedule_review"]}
        assert not api.call(f"{endpoint}_commit", committed)["done"]["already_applied"]
        unchanged = device.api.store.read(scope).etag
        with pytest.raises(ApiRefused) as stale:
            api.call(f"{endpoint}_commit", {**initial, "schedule_review": before["schedule_review"]})
        assert stale.value.reason == "changed"
        with pytest.raises(refusal, match="schedule"):
            prepared.commit()
        retry = api.call(f"{endpoint}_commit", committed)["done"]
        assert retry["already_applied"]
        if operation == "advance":
            assert retry["scheduled_crossings"] == after["scheduled_crossings"]
        assert device.api.store.read(scope).etag == unchanged


@pytest.mark.parametrize("config", [{}, {"primary": None}])
def test_default_calendar_keeps_today_when_holiday_competition_is_unverified(tmp_path, tagged, config):  # noqa: F811
    env = Env(tmp_path)
    with closing(env.store):
        released_events(tagged, env)
        write(env.v1, CONFIG, json.dumps(config))
        scene = (env.v1 / SCENE).read_text(encoding="utf-8")
        write(env.v1, SCENE, scene.replace("---\n", "---\ntime_history: 2041-07-03\n", 1))
        expected = run_tagged(tagged, env, f"""
import json, sys
from grimoire.store import events
from grimoire.store.campaigns.paths import campaign_root
from grimoire.store.context.world_state import _today_data
campaign = sys.argv[2]
events.create(campaign, "Bell festival", "2041-07-03")
events.create(campaign, "Harbor picnic", "2041-07-07")
print(json.dumps(_today_data(campaign, {SID!r}, campaign_root(campaign))))
""")
        assert expected["events_today"] == ["Bell festival"]
        assert expected["upcoming"]["name"] == "Independence Day"
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, [say("Mara listens."), say("The bell sounds.")]) as device:
        _sealed_clock(device)
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        api = scenario(device, chat)
        device("post", chat=chat, text="What happens today?")
        device("generate", chat=chat, director=True, speakers=[str(MARA)])
        actor, director = prompts(device)
        assert "Today: Bell festival" in director and "Upcoming:" not in director
        assert "Bell festival" not in actor and "Harbor picnic" not in actor
        entry, = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": EVENTS})["rows"]
        upcoming = next(use for use in entry["uses"] if use["operation"] == "director_upcoming")
        assert upcoming["status"] == "pending" and upcoming["reason"] == "scheduled_event_holiday_comparison_unverified"


@pytest.mark.parametrize(("budget", "long_spoken"), [(420, False), (590, True), (1500, False)])
def test_director_today_keeps_all_ordered_event_names_within_the_prompt_budget(tmp_path, tagged, monkeypatch,
                                                                            budget, long_spoken):  # noqa: F811
    env = Env(tmp_path)
    with closing(env.store):
        oracle = released_events(tagged, env)
        write(env.v1, f"{CAMPAIGN}/default_prompt.md", "Remember the lighthouse keeper's bell.")
        scene = (env.v1 / SCENE).read_text(encoding="utf-8")
        write(env.v1, SCENE, scene.replace("---\n", "---\ntime_history: 2041-08-05\n", 1))
        expected = run_tagged(tagged, env, f"""
import json, sys
from grimoire.store import events
from grimoire.store.campaigns.paths import campaign_root
from grimoire.store.context.world_state import _today_data
campaign = sys.argv[2]
for number in range(5):
    events.create(campaign, "Festival " + str(number) + " " + "L" * 174, "2041-08-05")
print(json.dumps(_today_data(campaign, {SID!r}, campaign_root(campaign))))
""")
        today = expected["events_today"]
        assert len(today) == 6 and len(", ".join(today)) > 800
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    spoken = ("The stones along the quay were wet, with a pattern of small cracks across each slate tile. " * 5).strip()
    reply = spoken if long_spoken else "Mara listens."
    with Device(root, [say(reply), say("The festival starts.")]) as device:
        _sealed_clock(device)
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        api = scenario(device, chat)
        device.api.runner.budget = Budget(budget)
        device("post", chat=chat, text="What happens today?")
        if long_spoken:
            row = next(row for row in api.call("time.imported_events", DIRECTOR)["rows"] if row["id"] == oracle["future"])
            change = {**DIRECTOR, "action": "correct", "event": row["id"], "lifetime": row["lifetime"],
                      "corrections": {"name": "Changed Tide Ceremony"}}
            approval = api.call("time.imported_event_plan", change)["review"]
            transport = device.table.harness.transport
            connect = transport.connect

            def change_on_narration(*args, **kwargs):
                if len(transport.sends) == 1:
                    api.call("time.imported_event_commit", {**change, "review": approval})
                return connect(*args, **kwargs)

            monkeypatch.setattr(transport, "connect", change_on_narration)
        device("generate", chat=chat, director=True, speakers=[str(MARA)])
        actor, director = prompts(device)
        assert "Remember the lighthouse keeper's bell." in director
        if budget == 1500:
            assert "Today: " + ", ".join(today) in director
        else:
            assert "Today:" not in director and all(name not in director for name in today)
        if long_spoken:
            assert spoken in director and "Upcoming:" not in director
            assert "Changed Tide Ceremony" not in director
        assert all(name not in actor for name in today)


@pytest.mark.parametrize("withheld", ["latest_receipt", "earlier_part"])
def test_cold_pair_lists_and_opens_each_independently_verified_event_original(tmp_path, tagged, withheld):  # noqa: F811
    from grimoire.import_v1._instruction_sources import EVENT_FILE

    env = Env(tmp_path)
    with closing(env.store):
        released_events(tagged, env)
        earlier = (env.v1 / EVENTS).read_bytes()
        env.rescan()
        env.plan().apply()
        run_tagged(tagged, env, """
import json, sys
from grimoire.store import events
events.create(sys.argv[2], "Lantern practice", "2041-08-12")
print(json.dumps(True))
""")
        later = (env.v1 / EVENTS).read_bytes()
        assert earlier != later
        env.rescan()
        plan = env.plan()
        env.v1.rename(tmp_path / "offline")
        plan.apply()
        root = env.store.root
    secure(root)
    phone = phone_library(tmp_path / "phone")
    pair_devices(root, phone)
    with Device(root, runtime=False) as desktop, serving(desktop) as peer:
        with Device(phone, peers={DESKTOP: peer.address}, runtime=False) as receiver:
            assert receiver("sync", peer=DESKTOP)["status"] == "synced"

    def accepted_digests(api):
        return {file["sha256"] for file in api.call("time.imported_event_original", DIRECTOR)["files"]
                if file["path"] == EVENTS}

    def download(api, data):
        request = {**DIRECTOR, "path": EVENTS, "sha256": sha256(data).hexdigest()}
        return base64.b64decode(api.call("time.imported_event_original", request)["data"])

    with Device(phone, runtime=False) as receiver:
        api = AppApi(receiver.api)
        assert accepted_digests(api) == {sha256(earlier).hexdigest(), sha256(later).hexdigest()}
        assert download(api, earlier) == earlier
        assert download(api, later) == later
        if withheld == "latest_receipt":
            missing = SourceRef(f"import:{ARCHIVE}", "receipt", "runs", "r2")
            retained, unavailable = earlier, later
        else:
            source = SourceFile(ARCHIVE, str(ScopeRef(CAMPAIGN_ID)), EVENTS, EVENT_FILE,
                                sha256(earlier).hexdigest(), len(earlier))
            index = receiver.api.store.check_definition(source.pin).envelope
            part = file_descriptors(source.pin, index)[0]
            missing = SourceRef.parse(part["ref"])
            retained, unavailable = later, earlier
    phone.joinpath(*address_parts(missing)).rename(tmp_path / "withheld-record")
    with Device(phone, runtime=False) as receiver:
        api = AppApi(receiver.api)
        assert accepted_digests(api) == {sha256(retained).hexdigest()}
        assert download(api, retained) == retained
        with pytest.raises(ApiRefused) as problem:
            download(api, unavailable)
        assert problem.value.reason == "scheduled_event_original_unavailable"


def test_time_browser_opens_schedule_and_download_even_when_native_clock_witness_is_missing(tmp_path, tagged, browser):  # noqa: F811
    env = Env(tmp_path)
    with closing(env.store):
        released_events(tagged, env)
        authored = json.loads((env.v1 / EVENTS).read_bytes())
        authored["broken-bell"] = 42
        write(env.v1, EVENTS, json.dumps(authored))
        raw = (env.v1 / EVENTS).read_bytes()
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    path = root.joinpath(*address_parts(ScopeRef(CAMPAIGN_ID)))
    document = json.loads(path.read_bytes())
    document["payload"]["calendar"] = document["payload"]["calendar"]["native"]
    path.write_text(json.dumps(document), encoding="utf-8")
    with serve(root) as url:
        page = browser.new_page(accept_downloads=True)
        try:
            page.goto(url)
            page.get_by_role("heading", name="Your characters").wait_for()
            page.evaluate("campaign => location.hash = '#/time/' + campaign + '?audience=director'", CAMPAIGN_ID)
            panel = page.get_by_text("Imported scheduled events", exact=True)
            panel.click()
            page.get_by_text("broken-bell", exact=True).wait_for()
            page.get_by_text("V1 stored this event as a value without event fields.", exact=True).wait_for()
            row = page.get_by_text("The Lantern Procession", exact=True)
            try:
                row.wait_for(timeout=10000)
            except Exception as failure:
                raise AssertionError(page.locator("body").inner_text()) from failure
            with page.expect_download() as downloaded:
                page.get_by_role("button", name="Download events.json", exact=False).click()
            assert downloaded.value.path().read_bytes() == raw
        finally:
            page.close()


def test_director_browser_reviews_a_correction_and_then_the_clock_crosses_it(tmp_path, tagged, browser):  # noqa: F811
    from playwright.sync_api import expect

    env = Env(tmp_path)
    with closing(env.store):
        released_events(tagged, env)
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        _sealed_clock(device)
    with serve(root) as url:
        page = browser.new_page()
        try:
            page.add_init_script("""
                const read = window.fetch.bind(window);
                window.fetch = async (...args) => {
                    const response = await read(...args);
                    if (response.url.endsWith("/api/time.imported_event_original") && !window.releaseEventOriginals) {
                        await new Promise(resolve => {
                            window.releaseEventOriginals = resolve;
                            document.documentElement.setAttribute("data-event-originals-held", "");
                        });
                    }
                    return response;
                };
            """)
            page.goto(url)
            page.get_by_role("heading", name="Your characters").wait_for()
            page.evaluate("campaign => location.hash = '#/time/' + campaign + '?audience=director'", CAMPAIGN_ID)
            page.get_by_text("Imported scheduled events", exact=True).click()
            page.locator("html[data-event-originals-held]").wait_for(state="attached")
            row = page.get_by_role("listitem").filter(has=page.get_by_text("The Tide Ceremony", exact=True))
            row.get_by_text("Correct event", exact=True).click()
            row.get_by_label("Event name").fill("Early Tide Ceremony")
            row.get_by_label("Event date").fill("2041-08-07")
            row.get_by_role("button", name="Preview correction").click()
            apply_update = row.get_by_role("button", name="Apply reviewed event update")
            expect(apply_update).to_be_visible()
            page.evaluate("window.releaseEventOriginals()")
            apply_update.click()
            page.get_by_text("Early Tide Ceremony", exact=True).wait_for()
            page.evaluate("campaign => location.hash = '#/chronicle/' + campaign + '?audience=director'", CAMPAIGN_ID)
            clock = page.get_by_role("region", name="Campaign clock")
            form = clock.get_by_role("group", name="Advance time")
            form.get_by_label("Days").fill("3")
            form.get_by_role("button", name="Review", exact=True).click()
            review = clock.get_by_role("group", name="Review this change")
            expect(review.get_by_text("Scheduled events reached:", exact=False)).to_contain_text("Early Tide Ceremony")
            review.get_by_role("button", name="Make this change").click()
            expect(review).to_have_count(0)
            page.evaluate("campaign => location.hash = '#/time/' + campaign + '?audience=director'", CAMPAIGN_ID)
            page.get_by_text("Imported scheduled events", exact=True).click()
            crossed = page.get_by_role("listitem").filter(has=page.get_by_text("Early Tide Ceremony", exact=True))
            expect(crossed.get_by_text("Reached", exact=True)).to_be_visible()
            landing = crossed.get_by_text("Reached 2041-08-07T00:00", exact=False)
            expect(landing).to_be_visible()
            expect(landing).to_contain_text("Clock advance op-")
        finally:
            page.evaluate("window.releaseEventOriginals?.()")
            page.close()


@pytest.mark.parametrize("operation", ("imported_events", "imported_event_original"), ids=("events", "originals"))
def test_time_browser_ignores_failed_superseded_reads(tmp_path, tagged, browser, operation):
    from playwright.sync_api import expect

    env = Env(tmp_path)
    with closing(env.store):
        released_events(tagged, env)
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with serve(root) as url:
        page = browser.new_page()
        try:
            page.add_init_script("""
                const read = window.fetch.bind(window);
                let held = false;
                window.fetch = async (...args) => {
                    const response = await read(...args);
                    if (!held && response.url.endsWith("/api/time." + __OPERATION__)) {
                        held = true;
                        await new Promise(resolve => {
                            window.releaseStaleEventRead = resolve;
                            document.documentElement.setAttribute("data-stale-event-read-held", "");
                        });
                        return {ok: false, status: 503, json: async () => {
                            setTimeout(() => document.documentElement.setAttribute("data-stale-event-read-handled", ""), 0);
                            return {error: "synthetic_unavailable", message: "The superseded read failed."};
                        }};
                    }
                    return response;
                };
            """.replace("__OPERATION__", json.dumps(operation)))
            page.goto(url)
            page.get_by_role("heading", name="Your characters").wait_for()
            page.evaluate("campaign => location.hash = '#/time/' + campaign + '?audience=director'", CAMPAIGN_ID)
            toggle = page.get_by_text("Imported scheduled events", exact=True)
            toggle.click()
            page.locator("html[data-stale-event-read-held]").wait_for(state="attached")
            toggle.click()
            toggle.click()
            download = page.get_by_role("button", name="Download events.json", exact=False)
            expect(download).to_be_visible()
            row = page.get_by_role("listitem").filter(has=page.get_by_text("The Tide Ceremony", exact=True))
            row.get_by_text("Correct event", exact=True).click()
            name = row.get_by_label("Event name")
            name.fill("An unsubmitted current title")
            page.evaluate("window.releaseStaleEventRead()")
            page.locator("html[data-stale-event-read-handled]").wait_for(state="attached")
            expect(name).to_have_value("An unsubmitted current title")
            expect(download).to_be_visible()
            expect(page.get_by_text("The superseded read failed.", exact=True)).to_have_count(0)
        finally:
            page.evaluate("window.releaseStaleEventRead?.()")
            page.close()



def test_time_browser_waits_for_current_rows_before_editing_on_reopen(tmp_path, tagged, browser):
    from playwright.sync_api import expect

    env = Env(tmp_path)
    with closing(env.store):
        released_events(tagged, env)
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with serve(root) as url:
        page = browser.new_page()
        try:
            page.add_init_script("""
                const read = window.fetch.bind(window);
                let listReads = 0;
                window.fetch = async (...args) => {
                    const response = await read(...args);
                    if (response.url.endsWith("/api/time.imported_events") && ++listReads === 2) {
                        await new Promise(resolve => {
                            window.releasePendingEventRefresh = resolve;
                            document.documentElement.setAttribute("data-event-refresh-held", "");
                        });
                    }
                    return response;
                };
            """)
            page.goto(url)
            page.get_by_role("heading", name="Your characters").wait_for()
            page.evaluate("campaign => location.hash = '#/time/' + campaign + '?audience=director'", CAMPAIGN_ID)
            toggle = page.get_by_text("Imported scheduled events", exact=True)
            toggle.click()
            row = page.get_by_role("listitem").filter(has=page.get_by_text("The Tide Ceremony", exact=True))
            row.get_by_text("Correct event", exact=True).click()
            expect(row.get_by_label("Event name")).to_be_visible()
            toggle.click()
            toggle.click()
            page.locator("html[data-event-refresh-held]").wait_for(state="attached")
            assert row.evaluate("(node) => Boolean(node.closest('[inert]'))")
            expect(page.get_by_role("button", name="Download events.json", exact=False)).to_be_visible()
            page.evaluate("window.releasePendingEventRefresh()")
            row.get_by_text("Correct event", exact=True).click()
            name = row.get_by_label("Event name")
            name.fill("Corrected after refresh")
            row.get_by_role("button", name="Preview correction").click()
            expect(row.get_by_role("button", name="Apply reviewed event update")).to_be_visible()
            expect(name).to_have_value("Corrected after refresh")
        finally:
            page.evaluate("window.releasePendingEventRefresh?.()")
            page.close()


def test_released_schedule_arms_an_existing_clock_and_downtime_crossings_pair(tmp_path, tagged):  # noqa: F811
    env = Env(tmp_path)
    with closing(env.store):
        env.plan().apply()
        scope = ScopeRef(CAMPAIGN_ID)
        clock = CalendarLibrary(env.store, owner_handle())
        clock.initialize(scope, "already-playing", CalendarDefinition(), "2041-08-04", expected=clock.read(scope).etag).commit()
        clock.schedule(scope, "normal-deadline", "meet-the-captain", "2041-08-06", label="Meet the captain",
                       expected=clock.read(scope).etag).commit()
        original_scope = env.store.root.joinpath(*address_parts(scope)).read_bytes()
        oracle = released_events(tagged, env)
        env.rescan()
        env.plan().apply()
        assert clock.read(scope).state.receipt("normal-deadline") is not None
        root = env.store.root
    secure(root)
    phone = phone_library(tmp_path / "phone")
    pair_devices(root, phone)
    with Device(root, runtime=False) as desktop, serving(desktop) as service:
        store = desktop.api.store
        gate = desktop.table.owner
        activities = DowntimeLibrary(store, gate)
        activity = Activity("watch", MARA, "study", "Watch the tides", 6 * 1440)
        activities.begin(scope, "begin-watch", activity, expected=activities.read(scope).etag).commit()
        expected = activities.read(scope).etag
        move = activities.pursue(scope, "study-the-tides", "watch", Duration(6 * 1440), expected=expected)
        move.commit()
        assert activities.pursue(scope, "study-the-tides", "watch", Duration(6 * 1440), expected=expected).already_applied
        migrated = CalendarLibrary(store, gate).read(scope)
        assert migrated.state.deadlines[0].triggered_by == "study-the-tides"
        event = Event(CAMPAIGN_ID, "captain-asks", "The captain asks Mara to chart the tide.",
                      Moment(1, V1_CHAT.chat_id, "turn-1"), "director")
        EvidenceLibrary(store, gate, owner=desktop.api.owner).append(CAMPAIGN_ID, [event]).commit()
        commitments = CommitmentLibrary(store, gate, issued=desktop.table.authority.issued)
        mission = Commitment(CAMPAIGN_ID, "chart", "mission", "Chart the tide for the captain", (MARA,), (SERAPHINE,), "chart-due")
        commitments.offer(scope, "offer-chart", mission, cites=(event.event_id,),
                          due=Due("2041-08-18", "Map is due"), expected=migrated.etag).commit()
        with_deadline = CalendarLibrary(store, gate).read(scope)
        assert with_deadline.event_crossings == migrated.event_crossings
        assert {row.deadline_id for row in with_deadline.state.deadlines} == {"chart-due", "meet-the-captain"}
        with Device(phone, peers={DESKTOP: service.address}, runtime=False) as receiver:
            assert receiver("sync", peer=DESKTOP)["status"] == "synced"
            api = AppApi(receiver.api)
            events = api.call("time.imported_events", DIRECTOR)
            assert {row["id"] for row in events["rows"] if row.get("crossing")} == {row["id"] for row in oracle["crossings"]}
            assert CalendarLibrary(receiver.api.store, receiver.table.owner).read(scope).event_crossings == migrated.event_crossings
        scope_path = root.joinpath(*address_parts(scope))
        protected = scope_path.read_bytes()
        scope_path.write_bytes(original_scope)
        with Device(phone, peers={DESKTOP: service.address}, runtime=False) as receiver:
            assert receiver("sync", peer=DESKTOP)["status"] == "conflicts"
            assert phone.joinpath(*address_parts(scope)).read_bytes() == protected
            offscreen = OffscreenLibrary(receiver.api.store, receiver.table.owner)
            with pytest.raises(OffscreenError) as refusal:
                offscreen.advance(scope, "study-the-tides", budget=1, expected=receiver.api.store.read(scope).etag)
            assert refusal.value.reason == "scope_conflict"


@pytest.mark.parametrize("initialized", (False, True))
def test_actual_preceding_calendar_writer_refuses_protected_scope(tmp_path, tagged, initialized):  # noqa: F811
    repo = Path(__file__).resolve().parents[2]
    if subprocess.run(["git", "cat-file", "-e", PRECEDING_TIME + "^{commit}"], cwd=repo, capture_output=True).returncode:
        if os.environ.get("GRIMOIRE_REQUIRE_RELEASED_READER") == "1":
            pytest.fail("The preceding integrated V2 calendar writer is required.")
        pytest.skip("The preceding integrated V2 commit is missing in this shallow checkout.")
    env = Env(tmp_path)
    with closing(env.store):
        released_events(tagged, env)
        if not initialized:
            (env.v1 / CAMPAIGN / "clock.json").unlink()
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        scope = ScopeRef(CAMPAIGN_ID)
        assert (CalendarLibrary(device.api.store, device.table.owner).read(scope).state is not None) is initialized
    path = root.joinpath(*address_parts(scope))
    original = path.read_bytes()
    archive = tmp_path / "previous.zip"
    subprocess.run(["git", "archive", "--format=zip", "-o", str(archive), PRECEDING_TIME, "backend/src", "backend/tests"],
                   cwd=repo, check=True)
    modules = [str(archive / "backend" / name) for name in ("src", "tests")]
    modules.extend(part for part in sys.path if part and Path(part).name == "site-packages")
    subprocess.run([sys.executable, "-S", "-c", """
import sys
from pathlib import Path
import grimoire
from grimoire.calendarstore import CalendarLibrary
from grimoire.calendars import CalendarDefinition, CalendarError, Duration
from grimoire.core.identity import ScopeRef
from scene_fixtures import Table
assert 'previous.zip' in grimoire.__file__
with Table(Path(sys.argv[1])) as table:
    scope = ScopeRef(sys.argv[2])
    try:
        clock = CalendarLibrary(table.store, table.owner)
        revision = table.store.read(scope).etag
        if sys.argv[3] == 'False':
            clock.initialize(scope, 'old-start', CalendarDefinition(), '2041-08-04', expected=revision).commit()
        else:
            clock.advance(scope, 'old-writer', Duration(1440), expected=revision).commit()
    except CalendarError as error:
        assert error.reason in ('invalid_record', 'unsupported_schema')
    else:
        raise AssertionError('The preceding writer accepted the protected calendar.')
""", str(root), CAMPAIGN_ID, str(initialized)], cwd=tmp_path,
                   env={**os.environ, "PYTHONPATH": os.pathsep.join(modules)}, check=True)
    assert path.read_bytes() == original


def test_time_reads_clock_and_schedule_in_one_pass_during_inbound_sync(tmp_path, tagged, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from textapi_fixtures import PHONE

    env = Env(tmp_path)
    with closing(env.store):
        oracle = released_events(tagged, env)
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    phone = phone_library(tmp_path / "phone")
    pair_devices(root, phone)
    scope = ScopeRef(CAMPAIGN_ID)
    event = oracle["future"]
    with Device(root, runtime=False) as desktop, serving(desktop) as desktop_peer:
        _, clock = _sealed_clock(desktop)
        clock.advance(scope, "record-the-crossing", Duration(7 * 1440 + 67), expected=clock.read(scope).etag).commit()
        with Device(phone, peers={DESKTOP: desktop_peer.address}, runtime=False) as receiver, serving(receiver) as phone_peer:
            assert receiver("sync", peer=DESKTOP)["status"] == "synced"
            controller = AppApi(desktop.api)
            incoming = next(row for row in controller.call("time.imported_events", DIRECTOR)["rows"] if row["id"] == event)
            edit = {**DIRECTOR, "event": event, "lifetime": incoming["lifetime"], "action": "correct",
                    "corrections": {"note": "The incoming corrected note."}}
            prepared = controller.call("time.imported_event_plan", edit)
            controller.call("time.imported_event_commit", {**edit, "review": prepared["review"]})
            for device, title in ((desktop, "Desktop chapter"), (receiver, "Phone chapter")):
                store = device.api.store
                record = store.read(scope)
                transaction = store.transaction()
                transaction.put(replace(record.record, payload={**record.record.payload, "title": title}), record.etag)
                transaction.commit(device.table.owner)

            local = receiver.api.store
            existing = local.read(scope).etag
            api = AppApi(receiver.api)
            actual_read = CalendarLibrary.read
            observed = []

            def another_thread_can_write():
                unlocked = local.lock.acquire(blocking=False)
                if unlocked:
                    local.lock.release()
                return unlocked

            with ThreadPoolExecutor(max_workers=1) as writer:
                def read_clock(library, picked):
                    snapshot = actual_read(library, picked)
                    if library.store is local and picked == scope:
                        observed.append(writer.submit(another_thread_can_write).result(timeout=10))
                    return snapshot

                with monkeypatch.context() as patch:
                    patch.setattr(CalendarLibrary, "read", read_clock)
                    before = next(row for row in api.call("time.imported_events", DIRECTOR)["rows"] if row["id"] == event)
            assert observed == [False]
            assert before["current"]["note"] == "Private tide note."
            assert before["crossing"]["moment"] == "2041-08-11T01:07"

            desktop.api.peers[PHONE] = phone_peer.address
            assert desktop("sync", peer=PHONE)["status"] == "conflicts"
            assert local.read(scope).etag == existing
            after = next(row for row in api.call("time.imported_events", DIRECTOR)["rows"] if row["id"] == event)
            assert after["current"]["note"] == "The incoming corrected note."
            assert after["status"] == "clock_unavailable" and "crossing" not in after


def test_saved_scheduled_correction_expires_with_campaign_origin(tmp_path, tagged):
    env = Env(tmp_path)
    with closing(env.store):
        oracle = released_events(tagged, env)
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api, store = AppApi(device.api), device.api.store
        row = next(row for row in api.call("time.imported_events", DIRECTOR)["rows"] if row["id"] == oracle["future"])
        request = {**DIRECTOR, "event": row["id"], "lifetime": row["lifetime"], "action": "correct",
                   "corrections": {"note": "A private correction for this reviewed schedule."}}
        prepared = api.call("time.imported_event_plan", request)["proposal"]
        saved = {"proposal": prepared["proposal"]}
        assert api.call("imports.proposal_get", saved)["report"]["after"]["correction"] == request["corrections"]

        scope = ScopeRef(CAMPAIGN_ID)
        authorized = store.read(scope)
        transaction = store.transaction()
        transaction.put(replace(authorized.record, payload={key: value for key, value in authorized.record.payload.items()
                                                            if key != "v1_import"}), authorized.etag)
        transaction.commit(device.table.owner)
        assert not api.call("time.imported_events", DIRECTOR)["available"]
        with pytest.raises(ApiRefused):
            api.call("imports.proposal_get", saved)

        detached = store.read(scope)
        transaction = store.transaction()
        transaction.put(authorized.record, detached.etag)
        transaction.commit(device.table.owner)
        with pytest.raises(ApiRefused) as stale:
            api.call("imports.proposal_get", saved)
        assert stale.value.reason == "no_proposal"
        with pytest.raises(ApiRefused) as stale:
            api.call("imports.proposal_apply", {**saved, "digest": prepared["digest"]})
        assert stale.value.reason == "no_proposal"
        fresh = api.call("time.imported_event_plan", request)
        api.call("time.imported_event_commit", {**request, "review": fresh["review"]})


def test_native_event_retirement_after_correction_keeps_earlier_crossing_visible(tmp_path, tagged, browser):
    from grimoire.import_v1 import plan_import
    from grimoire.import_v1.scheduled_event_records import address, coordinates
    from import_fixtures import reviewed_manifest
    from review_fixtures import Desk

    env = Env(tmp_path)
    with closing(env.store):
        oracle = released_events(tagged, env)
        original = (env.v1 / EVENTS).read_bytes()
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    event = oracle["future"]
    corrected = "The Director's note stays with the earlier event."
    landing = "2041-08-11T01:07"
    title = "Director schedule source title"
    schedule_source = address(coordinates(ARCHIVE, ScopeRef(CAMPAIGN_ID), CAMPAIGN_ID)).source

    with Device(root, runtime=False) as device:
        scope, clock = _sealed_clock(device)
        api = AppApi(device.api)
        manifest = device.api.store.read_source(schedule_source)
        api.call("sources.rename_source", {"source": schedule_source, "title": title, "expected": manifest.etag})
        row = next(row for row in api.call("time.imported_events", DIRECTOR)["rows"] if row["id"] == event)
        earlier = row["lifetime"]
        request = {**DIRECTOR, "event": event, "lifetime": earlier, "action": "correct", "corrections": {"note": corrected}}
        correction = api.call("time.imported_event_plan", request)
        api.call("time.imported_event_commit", {**request, "review": correction["review"]})
        assert device.api.store.read_source(schedule_source).manifest.title == title
        clock.advance(scope, "complete-the-native-crossing", Duration(7 * 1440 + 67),
                      expected=clock.read(scope).etag).commit()
        active = next(row for row in api.call("time.imported_events", DIRECTOR)["rows"] if row["id"] == event)
        assert active["status"] == "reached" and active["current"]["date"] == "2041-08-10"

    def approve():
        with Desk(root, home=env.home) as desk:
            manifest = reviewed_manifest(env.v1, root, env.home)
            plan = plan_import(desk.store, env.v1, manifest, handle=desk.authority.handle_for(OWNER, trusted=True),
                               owner=OWNER, home=env.home, environ={})
            report = plan.apply().review
            assert not any(row["reason"] == "scheduled_event_destination_unavailable" for row in report["unresolved"])

    approve()
    with Device(root, runtime=False) as device:
        assert device.api.store.read_source(schedule_source).manifest.title == title

    removed = run_tagged(tagged, env, f"""
import json, sys
from grimoire.store import events
print(json.dumps(events.delete(sys.argv[2], {event!r})))
""")
    assert removed
    approve()
    with Device(root, runtime=False) as device:
        view = AppApi(device.api).call("time.imported_events", DIRECTOR)
        assert event not in {row["id"] for row in view["rows"]}
        assert len(view["editions"]) == 2

    returned = run_tagged(tagged, env, """
import json, sys
from grimoire.store import events
print(json.dumps(events.create(sys.argv[2], "The Tide Ceremony", "2041-08-18", "The later event note.")))
""")
    assert returned == event
    approve()
    env.v1.rename(tmp_path / "offline")

    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        candidate = next(row for row in api.call("time.imported_events", DIRECTOR)["rows"] if row["id"] == event)
        request = {**DIRECTOR, "event": event, "lifetime": candidate["lifetime"], "action": "new_lifetime"}
        assert candidate["lifetime"] == earlier and candidate["candidate"]
        plan = api.call("time.imported_event_plan", request)
        api.call("time.imported_event_commit", {**request, "review": plan["review"]})
        view = api.call("time.imported_events", DIRECTOR)
        row = next(row for row in view["rows"] if row["id"] == event)
        assert row["lifetime"] != earlier and row["current"]["note"] == "The later event note."
        assert not row.get("crossing") and row["fired"] is None
        prior, = view["earlier_lifetimes"]
        assert prior["lifetime"] == earlier and prior["current"]["note"] == corrected
        assert prior["original"]["date"] == "2041-08-10"
        assert prior["crossing"]["moment"] == active["crossing"]["moment"] == landing
        assert device.api.store.read_source(schedule_source).manifest.title == title
        saved = api.call("time.imported_event_original", {**DIRECTOR, "path": EVENTS, "sha256": sha256(original).hexdigest()})
        assert base64.b64decode(saved["data"]) == original

    with serve(root) as url:
        page = page_at(browser, url)
        try:
            page.evaluate(f"location.hash = '#/time/{CAMPAIGN_ID}?audience=director'")
            page.get_by_text("Imported scheduled events", exact=True).click()
            page.get_by_text("Earlier event lifetimes", exact=True).click()
            history = page.get_by_role("list", name="Earlier scheduled events", exact=True)
            prior_row = history.get_by_role("listitem").filter(has_text=corrected)
            prior_row.get_by_text(f"Reached {landing}", exact=False).wait_for()
        finally:
            page.close()


def test_reused_source_event_waits_for_a_new_lifetime_and_keeps_old_firing(tmp_path, tagged):  # noqa: F811
    from grimoire.import_v1 import plan_import
    from import_fixtures import reviewed_manifest
    from review_fixtures import Desk
    from store_helpers import OWNER

    env = Env(tmp_path)
    with closing(env.store):
        oracle = released_events(tagged, env)
        raw = (env.v1 / EVENTS).read_bytes()
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    event = oracle["reached"]

    def reapprove():
        with Desk(root, home=env.home) as desk:
            manifest = reviewed_manifest(env.v1, root, env.home)
            handle = desk.authority.handle_for(OWNER, trusted=True)
            return plan_import(desk.store, env.v1, manifest, handle=handle, owner=OWNER, home=env.home, environ={}).apply()

    def events_view():
        with Device(root, runtime=False) as device:
            return AppApi(device.api).call("time.imported_events", DIRECTOR)

    old = next(row for row in events_view()["rows"] if row["id"] == event)
    value = run_tagged(tagged, env, f"""
import json, sys
from grimoire.store import events
print(json.dumps(events.unfire(sys.argv[2], {event!r})))
""")
    assert value is True
    reapprove()
    reset = next(row for row in events_view()["rows"] if row["id"] == event)
    assert reset["fired"] == old["fired"] and reset["lifetime"] == old["lifetime"] and reset["reset_pending"]
    source = json.loads((env.v1 / EVENTS).read_bytes())
    incoming = source.pop(event)
    source["Case-Sensitive"] = {"name": "Morning Watch", "date": "2041-08-12", "fired": {"unknown": True}}
    source["case-sensitive"] = {"name": "Evening Watch", "date": "not a calendar date", "fired": {}}
    write(env.v1, EVENTS, json.dumps(source))
    reapprove()
    now = events_view()
    assert event not in {row["id"] for row in now["rows"]}
    ids = {row["id"]: row for row in now["rows"]}
    assert ids["Case-Sensitive"]["fired"] == {"at": "", "moment": ""}
    assert ids["case-sensitive"]["fired"] is None
    write(env.v1, EVENTS, raw)
    reapprove()
    assert event not in {row["id"] for row in events_view()["rows"]}
    incoming["date"] = "2041-08-18"
    write(env.v1, EVENTS, json.dumps({**source, event: incoming}))
    reapprove()
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        candidate = next(row for row in api.call("time.imported_events", DIRECTOR)["rows"] if row["id"] == event)
        assert candidate["status"] == "retired" and candidate["candidate"] and candidate["lifetime"] == old["lifetime"]
        proposal = api.call("time.imported_event_plan", {**DIRECTOR, "event": event, "lifetime": candidate["lifetime"],
                            "action": "new_lifetime"})["proposal"]
        api.call("imports.proposal_apply", {"proposal": proposal["proposal"], "digest": proposal["digest"]})
        accepted = api.call("time.imported_events", DIRECTOR)
        row = next(row for row in accepted["rows"] if row["id"] == event)
        assert row["lifetime"] != old["lifetime"] and row["fired"] is None and row["current"]["date"] == "2041-08-18"
        prior, = accepted["earlier_lifetimes"]
        assert prior["lifetime"] == old["lifetime"] and prior["fired"] == old["fired"]


@pytest.mark.parametrize("entry", ["manifest", "catalog"])
def test_tagged_literal_events_win_over_a_second_same_inode_spelling(tmp_path, tagged, entry):  # noqa: F811
    from grimoire.import_v1.catalog import Catalog
    from image_fixtures import handle

    env = Env(tmp_path)
    alias = f"{CAMPAIGN}/event\u017f.json"
    with closing(env.store):
        released_events(tagged, env)
        original = (env.v1 / EVENTS).read_bytes()
        distinct = not (env.v1 / alias).exists()
        if distinct:
            (env.v1 / alias).hardlink_to(env.v1 / EVENTS)
        observed = run_tagged(tagged, env, """
import json, sys
from grimoire.store import calendars, clock, events
from grimoire.store.campaigns.paths import campaign_root
campaign = sys.argv[2]
provider = calendars.primary_provider(campaign_root(campaign))
print(json.dumps(events.list_events(campaign, provider, calendars.fixed_of(provider, clock.now(campaign)))))
""")
        assert {row["id"] for row in observed} == set(json.loads(original))
        if entry == "catalog":
            catalog = Catalog(env.store, home=env.home, environ={})
            inventory = catalog.refresh(env.v1, ARCHIVE)
            plan = catalog.plan(ARCHIVE, inventory["generation"], {"campaigns": [CAMPAIGN_ID]},
                                handle=handle(), owner=OWNER)
        else:
            env.rescan()
            plan = env.plan()
        preview = plan.review()
        before = tree_digest(env.v1)
        offline = env.v1.rename(tmp_path / "offline")
        plan.apply()
        assert tree_digest(offline) == before
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        assert {row["id"] for row in api.call("time.imported_events", DIRECTOR)["rows"]} == {
            row["id"] for row in observed
        }
        request = {**DIRECTOR, "path": EVENTS, "sha256": sha256(original).hexdigest()}
        saved = api.call("time.imported_event_original", request)
        assert base64.b64decode(saved["data"]) == original
    if distinct:
        assert preview["file_coverage"][alias]["uses"] == [
            {"operation": "v1_file_lookup", "status": "excluded", "reason": "filename_not_effective"},
        ]


@pytest.mark.parametrize("filename", ["events.json", "Events.json"])
def test_returning_event_bytes_keep_their_approval_across_physical_spellings(tmp_path, tagged, filename):  # noqa: F811
    env = Env(tmp_path)
    with closing(env.store):
        released_events(tagged, env)
        first = (env.v1 / EVENTS).read_bytes()
        env.rescan()
        env.plan().apply()
        latest = {**json.loads(first), "new-watch": {"name": "A later approval", "date": "2041-08-12"}}
        write(env.v1, EVENTS, json.dumps(latest))
        env.rescan()
        env.plan().apply()
        (env.v1 / EVENTS).unlink()
        returning = f"{CAMPAIGN}/{filename}"
        (env.v1 / returning).write_bytes(first)
        observed = run_tagged(tagged, env, """
import json, sys
from grimoire.store import calendars, clock, events
from grimoire.store.campaigns.paths import campaign_root
campaign = sys.argv[2]
provider = calendars.primary_provider(campaign_root(campaign))
print(json.dumps(events.list_events(campaign, provider, calendars.fixed_of(provider, clock.now(campaign)))))
""")
        if observed:
            assert {row["id"] for row in observed} == set(json.loads(first))
        env.rescan()
        proposal = env.plan()
        if observed:
            assert any(row["reason"] == "scheduled_event_earlier_edition_observed" for row in proposal.review()["unresolved"])
        proposal.apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        current = api.call("time.imported_events", DIRECTOR)
        assert len(current["editions"]) == 2
        assert "new-watch" in {row["id"] for row in current["rows"]}
        if observed:
            source = {**DIRECTOR, "path": returning, "sha256": sha256(first).hexdigest()}
            assert base64.b64decode(api.call("time.imported_event_original", source)["data"]) == first
            coverage, = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": returning})["rows"]
            uses = {row["operation"]: row["status"] for row in coverage["uses"]}
            assert uses["read_scheduled_events"] == uses["read_scheduled_event_original"] == "verified"
            assert uses["advance_scheduled_events"] == "pending"


def test_hebrew_dates_share_fixed_days_without_claiming_full_holiday_competition(tmp_path, tagged):  # noqa: F811
    env = Env(tmp_path)
    with closing(env.store):
        expected = run_tagged(tagged, env, """
import json, sys
from grimoire.store import calendars, clock, events
from grimoire.store.campaigns.paths import campaign_root
cid = sys.argv[2]
root = campaign_root(cid)
root.joinpath('calendar.json').write_text(json.dumps({'primary': {'provider': 'hebrew', 'region': 'IL'}, 'secondary': None}), encoding='utf-8')
clock.observe(cid, '5787-Adar1-29', 'First dated scene')
events.create(cid, 'The first gate', '5787-Adar1-29')
events.create(cid, 'Day of the lantern', '5787-Adar-1')
events.create(cid, 'Morning lanterns', '5787-Adar2-01')
provider = calendars.primary_provider(root)
lo = calendars.fixed_of(provider, clock.now(cid))
hi = calendars.fixed_of(provider, '5787-Adar2-01')
print(json.dumps({'lo': lo, 'hi': hi, 'crossings': events.crossed(cid, provider, lo, hi)}))
""")
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        clock = CalendarLibrary(device.api.store, device.table.owner)
        scope = ScopeRef(CAMPAIGN_ID)
        initial = clock.read(scope)
        assert initial.state.now.fixed_day == expected["lo"]
        plan = clock.advance(scope, "hebrew-forward", Duration((expected["hi"] - expected["lo"]) * 1440), expected=initial.etag)
        plan.commit()
        observed = api.call("time.imported_events", DIRECTOR)["rows"]
        assert {row["id"] for row in observed if row.get("crossing")} == {row["id"] for row in expected["crossings"]}
        evidence, = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": EVENTS})["rows"]
        assert next(use for use in evidence["uses"] if use["operation"] == "director_upcoming")["status"] == "pending"


def test_changed_schedule_after_preparing_director_request_never_dispatches_stale_names(tmp_path, tagged, monkeypatch):  # noqa: F811
    env = Env(tmp_path)
    with closing(env.store):
        oracle = released_events(tagged, env)
        scene = (env.v1 / SCENE).read_text(encoding="utf-8")
        write(env.v1, SCENE, scene.replace("---\n", "---\ntime_history: 2041-08-05\n", 1))
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, [say("Mara listens."), say("The tide shifts.")]) as device:
        _sealed_clock(device)
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        api = scenario(device, chat)
        row = next(row for row in api.call("time.imported_events", DIRECTOR)["rows"] if row["id"] == oracle["future"])
        update = {**DIRECTOR, "action": "correct", "event": row["id"], "lifetime": row["lifetime"],
                  "corrections": {"name": "Changed Tide Ceremony"}}
        approved = api.call("time.imported_event_plan", update)["review"]
        device("post", chat=chat, text="What is coming up?")
        transport = device.table.harness.transport
        connect = transport.connect

        def change_on_narration(*args, **kwargs):
            if len(transport.sends) == 1:
                api.call("time.imported_event_commit", {**update, "review": approved})
            return connect(*args, **kwargs)

        monkeypatch.setattr(transport, "connect", change_on_narration)
        answer = device("generate", chat=chat, director=True, speakers=[str(MARA)])
        assert "scheduled_events_changed" in json.dumps(answer)
        actor, = prompts(device)
        assert "The Tide Ceremony" not in actor and "Changed Tide Ceremony" not in actor


def test_crossing_and_clock_retry_survive_a_partial_native_write(tmp_path, tagged):  # noqa: F811
    seed = tmp_path / "seed"
    seed.mkdir()
    env = Env(seed)
    scope = ScopeRef(CAMPAIGN_ID)
    with closing(env.store):
        oracle = released_events(tagged, env)
        env.rescan()
        env.plan().apply()
        assert CalendarLibrary(env.store, owner_handle()).read(scope).state is not None
    locator = "/".join(("lib", *address_parts(scope)))
    expected = len(oracle["crossings"])
    locker = ProcessLocker()

    def setup(_ops, root):
        shutil.copytree(seed / "v2", root / "lib")

    def advance(ops, root):
        with LibraryStore.open(root / "lib", ops=ops, locker=locker) as store:
            clock = CalendarLibrary(store, owner_handle())
            clock.advance(scope, "crashable-crossing", Duration(6 * 1440), expected=clock.read(scope).etag).commit()

    def unchanged_once(outcome):
        payload = json.loads(outcome.recovered[locator])["payload"]["calendar"]
        if set(payload["advances"]) != {"crashable-crossing"}:
            return "recovery did not keep exactly one scheduled advance"
        if len(payload["advances"]["crashable-crossing"]["crossings"]) != expected or len(payload["native"]["receipts"]) != 2:
            return "recovery and retry lost or repeated a crossing or clock receipt"
        return None

    report = explore_crashes(CrashScenario("protected scheduled-event advance", setup, advance, advance,
                                          (Invariant("cross once", unchanged_once), idempotent_recovery(),
                                           no_residue("lib/.txn/*.new", "lib/.txn/journal.json")),
                                          normalize=drop_empty_dirs), tmp_path / "faults", torn=False, errors=False)
    report.assert_ok()
    assert report.points_explored > 0


def test_typed_crossing_survives_missing_original_chunks(tmp_path, tagged):  # noqa: F811
    env = Env(tmp_path)
    with closing(env.store):
        expected = released_events(tagged, env)
        raw = (env.v1 / EVENTS).read_bytes()
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        scope, clock = _sealed_clock(device)
        move = clock.advance(scope, "full-cross", Duration(6 * 1440), expected=clock.read(scope).etag)
        move.commit()
        source = SourceFile(ARCHIVE, str(scope), EVENTS, "scheduled_events_source", sha256(raw).hexdigest(), len(raw))
        index = device.api.store.check_definition(source.pin)
        chunk, = file_descriptors(source.pin, index.envelope)
        root.joinpath(*address_parts(SourceRef.parse(chunk["ref"]))).unlink()
        assert len(clock.read(scope).event_crossings) == len(expected["crossings"])
        api = AppApi(device.api)
        view = api.call("time.imported_events", DIRECTOR)["rows"]
        assert {row["id"] for row in view if row.get("crossing")} == {row["id"] for row in expected["crossings"]}
        with pytest.raises(ApiRefused):
            api.call("time.imported_event_original", {**DIRECTOR, "path": EVENTS, "sha256": source.sha256})


@pytest.mark.parametrize("withheld_original", [None, "calendar", "events"])
def test_archived_schedule_survives_current_index_loss_and_stages_no_stale_import(tmp_path, tagged, withheld_original):  # noqa: F811
    from grimoire.import_v1.scheduled_event_records import _part_key, address, coordinates, open_edition, open_selection, selection_pins

    env = Env(tmp_path)
    with closing(env.store):
        released_events(tagged, env)
        initial = json.loads((env.v1 / EVENTS).read_bytes())
        initial.update({"z-earlier": {"name": "Earlier bell", "date": "2041-08-03"},
                        "a-later": {"name": "Later bell", "date": "2041-08-15"}, "missing-bell": 42})
        write(env.v1, EVENTS, json.dumps(initial))
        first = (env.v1 / EVENTS).read_bytes()
        env.rescan()
        env.plan().apply()
        scope = ScopeRef(CAMPAIGN_ID)
        coords = coordinates(ARCHIVE, scope, CAMPAIGN.split("/")[1])
        selected, _ = open_selection(env.store, coords, OWNER)
        edition = open_edition(env.store, coords, OWNER, selected["current"])
        missing = SourceRef.parse(edition["members"][_part_key(edition["source"], "missing-bell")])
        second = json.loads(first)
        second["observe"] = {"name": "Watch the moon", "date": "2041-09-01"}
        write(env.v1, EVENTS, json.dumps(second))
        write(env.v1, CONFIG, json.dumps({"primary": {"provider": "custom-guild-calendar"}}))
        env.rescan()
        env.plan().apply()
        second["new"] = {"name": "A new note", "date": "2041-09-04"}
        write(env.v1, EVENTS, json.dumps(second))
        env.rescan()
        proposal = env.plan()
        header = env.store.read_source(address(coords).source)
        _, approval = selection_pins(coords, header)
        proof = env.store.root.joinpath(*address_parts(approval))
        proof.unlink()
        with pytest.raises(StaleWrite):
            proposal.apply()
        root = env.store.root
        root.joinpath(*address_parts(missing)).rename(tmp_path / "withheld-event")
        if withheld_original:
            locator = edition["calendar" if withheld_original == "calendar" else "source"]
            original = SourceFile(ARCHIVE, str(scope), **locator)
            index = env.store.check_definition(original.pin).envelope
            part = SourceRef.parse(file_descriptors(original.pin, index)[0]["ref"])
            root.joinpath(*address_parts(part)).rename(tmp_path / "withheld-original")
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        view = api.call("time.imported_events", DIRECTOR)
        assert view["current_unavailable"] and not view["rows"] and len(view["editions"]) == 2
        first_edition, = (row for row in view["editions"] if row["source"]["sha256"] == sha256(first).hexdigest())
        earlier = api.call("time.imported_events", {**DIRECTOR, "edition": first_edition["edition"]})
        rows = earlier["rows"]
        indexed = {row["id"]: row for row in rows}
        assert any(row.get("original", {}).get("name") == "The Lantern Procession" for row in rows)
        if withheld_original == "calendar":
            assert all("fixed_day" not in row for row in rows)
        else:
            assert [row["id"] for row in rows if row["id"] in ("a-later", "z-earlier")] == ["z-earlier", "a-later"]
            assert indexed["a-later"]["fixed_day"] - indexed["z-earlier"]["fixed_day"] == 12
        assert indexed["missing-bell"]["reason"] == "scheduled_event_member_unavailable"
        assert all(row["status"] in ("archived", "source_unavailable") for row in rows)


def test_unknown_v1_calendar_cannot_use_a_preexisting_native_date(tmp_path, tagged):  # noqa: F811
    env = Env(tmp_path)
    with closing(env.store):
        env.plan().apply()
        scope = ScopeRef(CAMPAIGN_ID)
        clock = CalendarLibrary(env.store, owner_handle())
        clock.initialize(scope, "native-before-source", CalendarDefinition(), "2041-08-04", expected=clock.read(scope).etag).commit()
        released_events(tagged, env)
        write(env.v1, CONFIG, json.dumps({"primary": {"provider": "custom-guild-calendar"}}))
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        schedule = api.call("time.imported_events", DIRECTOR)
        assert any(row["status"] == "date_unverified" for row in schedule["rows"])
        assert all("fixed_day" not in row for row in schedule["rows"])
        assert CalendarLibrary(device.api.store, device.table.owner).read(scope).state.calendar == CalendarDefinition()


def test_unarmed_correction_refuses_when_pair_holds_unchanged_local_selector(tmp_path, tagged):  # noqa: F811
    from grimoire.import_v1.scheduled_event_records import address, coordinates, manifest_path

    env = Env(tmp_path)
    with closing(env.store):
        released_events(tagged, env)
        write(env.v1, CONFIG, json.dumps({"primary": {"provider": "custom-guild-calendar"}}))
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    phone = phone_library(tmp_path / "phone")
    pair_devices(root, phone)
    scope = ScopeRef(CAMPAIGN_ID)
    ref = address(coordinates(ARCHIVE, scope, CAMPAIGN.split("/")[1]))
    with Device(root, runtime=False) as desktop, serving(desktop) as service:
        with Device(phone, peers={DESKTOP: service.address}, runtime=False) as receiver:
            assert receiver("sync", peer=DESKTOP)["status"] == "synced"
            for device, title in ((desktop, "Desktop schedule label"), (receiver, "Phone schedule label")):
                store = device.api.store
                current = store.read_source(ref.source)
                transaction = store.transaction()
                transaction.put(replace(current.manifest, title=title), current.etag)
                transaction.commit(device.table.owner)
            api = AppApi(receiver.api)
            row = next(item for item in api.call("time.imported_events", DIRECTOR)["rows"] if item["status"] == "date_unverified")
            correction = {**DIRECTOR, "action": "correct", "event": row["id"], "lifetime": row["lifetime"],
                          "corrections": {"note": "Check the tide at dusk."}}
            review = api.call("time.imported_event_plan", correction)["review"]
            before = receiver.api.store.read_exact(manifest_path(ref))
            assert receiver("sync", peer=DESKTOP)["status"] == "conflicts"
            assert before == receiver.api.store.read_exact(manifest_path(ref))
            with pytest.raises(ApiRefused):
                api.call("time.imported_event_commit", {**correction, "review": review})


def test_importing_a_saved_clock_rechecks_the_existing_pending_schedule_arm(tmp_path, tagged):  # noqa: F811
    from grimoire.import_v1.scheduled_event_records import address, arm_ref, coordinates

    env = Env(tmp_path)
    with closing(env.store):
        released_events(tagged, env)
        input_clock = env.v1 / CAMPAIGN / "clock.json"
        raw_clock = input_clock.read_bytes()
        input_clock.unlink()
        env.rescan()
        env.plan().apply()
        scope = ScopeRef(CAMPAIGN_ID)
        clock = CalendarLibrary(env.store, owner_handle())
        assert clock.read(scope).state is None and clock.read(scope).schedule_armed
        canonical = env.store.root.joinpath(*address_parts(scope))
        before = canonical.read_bytes()
        input_clock.write_bytes(raw_clock)
        env.rescan()
        preview = env.plan()
        ref = arm_ref(address(coordinates(ARCHIVE, scope, CAMPAIGN.split("/")[1])))
        source = env.store.read_source(ref.source)
        proof = env.store.root.joinpath(*address_parts(ref.at(source.manifest.heads[f"{ref.kind}/{ref.entity_id}"])))
        saved = proof.read_bytes()
        proof.unlink()
        with pytest.raises(StaleWrite):
            preview.apply()
        assert canonical.read_bytes() == before
        proof.write_bytes(saved)
        env.plan().apply()
        assert clock.read(scope).state.calendar.format(clock.read(scope).state.now.fixed_day) == "2041-08-04"


@pytest.mark.parametrize("scene_day,last_day", ((True, 30), (True, 31), (False, 30)))
def test_director_prompt_respects_the_released_thirty_day_window_and_absent_scene_date(tmp_path, tagged, scene_day, last_day):  # noqa: F811
    env = Env(tmp_path)
    with closing(env.store):
        released_events(tagged, env)
        late = "2041-09-04" if last_day == 30 else "2041-09-05"
        write(env.v1, EVENTS, json.dumps({"distant-watch": {"name": "Distant Watch", "date": late}}))
        if scene_day:
            scene = (env.v1 / SCENE).read_text(encoding="utf-8")
            write(env.v1, SCENE, scene.replace("---\n", "---\ntime_history: 2041-08-05\n", 1))
        expected = run_tagged(tagged, env, f"""
import json, sys
from grimoire.store.campaigns.paths import campaign_root
from grimoire.store.context.world_state import _today_data
print(json.dumps({{'scene': _today_data(sys.argv[2], {SID!r}, campaign_root(sys.argv[2]))}}))
""")["scene"]
        included = expected is not None and expected["upcoming"] is not None
        assert included is (scene_day and last_day == 30)
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, [say("Mara looks around."), say("The tide is turning.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        device("post", chat=chat, text="What is coming up?")
        device("generate", chat=chat, director=True, speakers=[str(MARA)])
        actor, director = prompts(device)
        assert "Distant Watch" not in actor
        assert ("Upcoming: Distant Watch (in 30 days)." in director) is included
        assert ("Upcoming:" in director) is included


def test_cold_receiving_browser_corrects_event_and_advances_it_back_to_desktop(tmp_path, tagged, browser):  # noqa: F811
    from playwright.sync_api import expect

    env = Env(tmp_path)
    with closing(env.store):
        oracle = released_events(tagged, env)
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    phone = phone_library(tmp_path / "phone")
    pair_devices(root, phone)
    with Device(root, runtime=False) as desktop, serving(desktop) as peer:
        with Device(phone, peers={DESKTOP: peer.address}, runtime=False) as receiver:
            assert receiver("sync", peer=DESKTOP)["status"] == "synced"
        with serve(phone) as url:
            page = browser.new_page()
            try:
                page.goto(url)
                page.get_by_role("heading", name="Your characters").wait_for()
                page.evaluate("campaign => location.hash = '#/time/' + campaign + '?audience=director'", CAMPAIGN_ID)
                page.get_by_text("Imported scheduled events", exact=True).click()
                row = page.get_by_role("listitem").filter(has=page.get_by_text("The Tide Ceremony", exact=True))
                row.get_by_text("Correct event", exact=True).click()
                row.get_by_label("Event name").fill("Receiver Tide Ceremony")
                row.get_by_label("Event date").fill("2041-08-06")
                row.get_by_role("button", name="Preview correction").click()
                row.get_by_role("button", name="Apply reviewed event update").click()
                expect(page.get_by_text("Receiver Tide Ceremony", exact=True)).to_be_visible()
            finally:
                page.close()
        with Device(phone, peers={DESKTOP: peer.address}, runtime=False) as receiver:
            scope, clock = _sealed_clock(receiver)
            clock.advance(scope, "receiver-clock-move", Duration(2 * 1440), expected=clock.read(scope).etag).commit()
            after = AppApi(receiver.api).call("time.imported_events", DIRECTOR)["rows"]
            expected = next(row for row in after if row["id"] == oracle["future"])
            assert expected["crossing"]["operation"] == "receiver-clock-move"
            assert receiver("sync", peer=DESKTOP)["status"] == "synced"
        on_desktop = AppApi(desktop.api).call("time.imported_events", DIRECTOR)["rows"]
        actual = next(row for row in on_desktop if row["id"] == oracle["future"])
        assert (actual["original"], actual["current"], actual["crossing"]) == (
            expected["original"], expected["current"], expected["crossing"])


def test_a_missing_current_edition_proof_keeps_prior_live_rows_and_the_archive_picker(tmp_path, tagged):  # noqa: F811
    from grimoire.import_v1.scheduled_event_records import address, coordinates, open_selection
    from store_helpers import OWNER

    env = Env(tmp_path)
    with closing(env.store):
        old = released_events(tagged, env)
        previous = (env.v1 / EVENTS).read_bytes()
        env.rescan()
        env.plan().apply()
        events = json.loads(previous)
        events[old["reached"]] = 42
        events["new-malformed"] = 43
        write(env.v1, EVENTS, json.dumps(events))
        env.rescan()
        env.plan().apply()
        scope = ScopeRef(CAMPAIGN_ID)
        coords = coordinates(ARCHIVE, scope, CAMPAIGN.split("/")[1])
        selected, _ = open_selection(env.store, coords, OWNER)
        approval = selected["current"]["approval"]
        env.store.root.joinpath(*address_parts(SourceRef.parse(approval))).unlink()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        view = api.call("time.imported_events", DIRECTOR)
        prior = next(row for row in view["rows"] if row["id"] == old["reached"])
        assert prior["original"]["name"] == "The Harbor Gathering" and prior["fired"] is not None
        assert next(row for row in view["rows"] if row["id"] == "new-malformed")["status"] == "source_unavailable"
        earlier, = (row for row in view["editions"] if row["source"]["sha256"] == sha256(previous).hexdigest())
        assert len(api.call("time.imported_events", {**DIRECTOR, "edition": earlier["edition"]})["rows"]) == 4


def test_unavailable_unarmed_member_is_reported_without_erasing_director_events(tmp_path, tagged):  # noqa: F811
    from grimoire.import_v1.scheduled_event_records import coordinates, open_edition, open_selection
    from store_helpers import OWNER

    env = Env(tmp_path)
    with closing(env.store):
        released_events(tagged, env)
        events = json.loads((env.v1 / EVENTS).read_bytes())
        events["broken-bell"] = 42
        write(env.v1, EVENTS, json.dumps(events))
        scene = (env.v1 / SCENE).read_text(encoding="utf-8")
        write(env.v1, SCENE, scene.replace("---\n", "---\ntime_history: 2041-08-05\n", 1))
        env.rescan()
        env.plan().apply()
        coords = coordinates(ARCHIVE, ScopeRef(CAMPAIGN_ID), CAMPAIGN.split("/")[1])
        state, _ = open_selection(env.store, coords, OWNER)
        key, = state["problem_members"]
        edition = open_edition(env.store, coords, OWNER, state["current"])
        env.store.root.joinpath(*address_parts(SourceRef.parse(edition["members"][key]))).unlink()
        root = env.store.root
    secure(root)
    with Device(root, [say("Mara looks around."), say("The tide is turning.")]) as device:
        rows = AppApi(device.api).call("time.imported_events", DIRECTOR)["rows"]
        assert next(row for row in rows if row["id"] == "broken-bell")["status"] == "source_unavailable"
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        device("post", chat=chat, text="What is happening today?")
        device("generate", chat=chat, director=True, speakers=[str(MARA)])
        actor, director = prompts(device)
        assert "Today: The Lantern Procession" in director
        assert "The Lantern Procession" not in actor
