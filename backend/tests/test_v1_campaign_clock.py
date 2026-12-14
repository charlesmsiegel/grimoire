"""Released V1 stored clock through the existing native V2 Chronicle reader."""

import errno
import json
from base64 import b64decode
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

import pytest

from grimoire.app.appapi import AppApi
from grimoire.calendars import CALENDAR_KEY
from grimoire.core.identity import ScopeRef, SourceRef
from grimoire.import_v1 import ImportRefused, Selection, plan_import, read_receipts
from grimoire.import_v1._plan import receipt_source
from grimoire.import_v1.catalog import Catalog
from grimoire.import_v1.clock_archive import address, approval, identity, view
from grimoire.import_v1.clock_input import CLOCK
from grimoire.migrate_v1._fs import Snapshot
from grimoire.peersync import resolve_conflict
from grimoire.scene_material import SourceFile, file_descriptors
from grimoire.store import LibraryStore, PendingRecovery, ScopeRecord, StaleWrite, etag
from grimoire.store.jsonfmt import thaw
from grimoire.store.layout import address_parts, definition_parts, manifest_parts
from grimoire.textapi import ApiRefused
from image_fixtures import handle
from import_fixtures import ARCHIVE, CAMPAIGN_ID, Env, build_two_npc_library
from review_fixtures import Desk, secured
from scene_fixtures import MARA, V1_CHAT, say, secure
from store_helpers import OWNER
from test_v1_catalog_browser import browser, page_at, serve  # noqa: F401
from test_v1_play_state_wire import prompts, scenario
from test_v1_portrayal_release import run_tagged, tagged  # noqa: F401
from textapi_fixtures import DESKTOP, PHONE, Device, keep, pair_devices, phone_library, serving
from v1_fixture import CAMPAIGN, SID, tree_digest, write


CLOCK_FILE = f"{CAMPAIGN}/clock.json"
CALENDAR_FILE = f"{CAMPAIGN}/calendar.json"
DIRECTOR = {"campaign": CAMPAIGN_ID, "audience": "director"}
SCOPE = ScopeRef(CAMPAIGN_ID)


@pytest.mark.parametrize(("provider", "native", "campaign_calendar"), [
    ("gregorian", "+2025-003-0001T4:5", None),
    ("gregorian", "2025-03-01T04:05", {"primary": {}}),
    ("gregorian", "2025-03-01", {"primary": {"region": "GB", "anchor": {"ignored": 17}}}),
    ("hebrew", "+005784-aDaR-005T4:7", {"primary": {"provider": "hebrew", "anchor": {"ignored": 23}}}),
])
def test_native_clock_uses_tagged_fixed_day_for_the_stored_moment(tmp_path, tagged, provider, native, campaign_calendar):  # noqa: F811
    env = Env(tmp_path)
    with closing(env.store):
        history = {"now": native, "log": [
            {"from": "", "to": native, "reason": "Returned to the gate.", "at": "2026-02-16T19:02:00Z"},
            {"from": {"unreadable": "shown as blank"}, "to": native, "reason": "Second entry."},
            None,
        ]}
        write(env.v1, CLOCK_FILE, json.dumps(history))
        earlier = "5784-Adar-04" if provider == "hebrew" else "2025-02-27"
        write(env.v1, f"{CAMPAIGN}/chronicle.json", json.dumps({
            SID: {"id": SID, "date": earlier, "one_line": "The gate opened before dawn."},
        }))
        write(env.v1, "worlds/saltmarch/calendar.json", json.dumps({"primary": {"provider": "hebrew"}}))
        if campaign_calendar is not None:
            write(env.v1, CALENDAR_FILE, json.dumps(campaign_calendar))
        expected = run_tagged(tagged, env, """
import json, sys
from grimoire.store import calendars, chronicle, clock
from grimoire.store.campaigns.paths import campaign_root
cid = sys.argv[2]
state = clock.state(cid)
provider = calendars.primary_provider(campaign_root(cid))
date, _ = calendars.split_native(calendars.normalize(provider, state["now"]))
print(json.dumps({"state": state, "date": date, "fixed_day": calendars.fixed_of(provider, state["now"]),
                  "minute": calendars.minutes_of(state["now"]) or 0, "recap": chronicle.page(cid, 1)[0]}))
""")
        assert expected["state"]["now"] == native
        env.rescan()
        before = tree_digest(env.v1)
        plan = env.plan()
        offline = env.v1.rename(tmp_path / "offline")
        plan.apply()
        assert tree_digest(offline) == before
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        shown = app.call("chronicle.clock", DIRECTOR)
        assert shown["started"] and shown["calendar"]["provider"] == provider
        assert {key: shown["now"][key] for key in ("date", "fixed_day", "minute")} == {
            key: expected[key] for key in ("date", "fixed_day", "minute")
        }
        record = app.call("chronicle.imported_clock", DIRECTOR)
        assert record["stored_now"] == native
        assert record["has_time"] == ("T" in native)
        assert [{key: row[key] for key in ("from", "to", "reason", "at")} for row in record["log"]] == expected["state"]["log"]
        assert [row["position"] for row in record["log"]] == [1, 2]
        recap, = app.call("chronicle.imported_history", DIRECTOR)["recaps"]
        assert recap["original"] == expected["recap"] and recap["original"]["date"] == earlier
        assert recap["chat"].startswith(f"campaign:{CAMPAIGN_ID}#chat/")


def test_scoped_review_detects_a_plugin_and_keeps_the_clock_and_exact_config_inspectable(tmp_path, tagged):  # noqa: F811
    env = Env(tmp_path)
    marker = tmp_path / "calendar-plugin-ran"
    with closing(env.store):
        saved = b'{"now":"2025-03-01T04:05","log":[{"reason":"Crossed the quay."}]}'
        config = b'{"primary":{"region":"US"}}'
        write(env.v1, CLOCK_FILE, saved)
        write(env.v1, CALENDAR_FILE, config)
        catalog = Catalog(env.store, home=env.home, environ={})
        inventory = catalog.refresh(env.v1, ARCHIVE)
        write(env.v1, "calendars/synthetic_override.py", """from pathlib import Path
from grimoire.store.calendars.base import register
from grimoire.store.calendars.gregorian import GregorianProvider

Path(__file__).resolve().parents[2].joinpath("calendar-plugin-ran").touch()

class OffsetGregorian(GregorianProvider):
    def parse(self, value):
        return super().parse(value) + 7

register("gregorian", OffsetGregorian, "Synthetic calendar")
""")
        expected = run_tagged(tagged, env, """
import json, sys
from grimoire.store import calendars, clock
from grimoire.store.campaigns.paths import campaign_root
cid = sys.argv[2]
provider = calendars.primary_provider(campaign_root(cid))
print(json.dumps({"name": type(provider).__name__, "now": clock.state(cid)["now"]}))
""")
        assert expected == {"name": "OffsetGregorian", "now": "2025-03-01T04:05"}
        assert marker.exists()
        marker.unlink()
        with pytest.raises(ImportRefused) as stale:
            catalog.plan(ARCHIVE, inventory["generation"], {"campaigns": [CAMPAIGN_ID]}, handle=handle(), owner=OWNER)
        assert stale.value.reason == "source_changed"
        ready = catalog.refresh(env.v1, ARCHIVE)
        plan = catalog.plan(ARCHIVE, ready["generation"], {"campaigns": [CAMPAIGN_ID]}, handle=handle(), owner=OWNER)
        assert any(row["reason"] == "calendar_plugin_override_possible" for row in plan.review()["unresolved"])
        before = tree_digest(env.v1)
        offline = env.v1.rename(tmp_path / "offline")
        plan.apply()
        assert tree_digest(offline) == before and not marker.exists()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        assert not app.call("chronicle.clock", DIRECTOR)["started"]
        shown = app.call("chronicle.imported_clock", DIRECTOR)
        assert shown["stored_now"] == expected["now"]
        assert shown["clock_reason"] == "calendar_plugin_override_possible"
        assert shown["log"][0]["reason"] == "Crossed the quay."
        for path, data in ((CLOCK_FILE, saved), (CALENDAR_FILE, config)):
            original = app.call("chronicle.imported_clock_originals", {**DIRECTOR, "path": path,
                                                                      "sha256": sha256(data).hexdigest()})
            assert b64decode(original["original"]) == data
        with pytest.raises(ApiRefused, match="director"):
            app.call("chronicle.imported_clock", {**DIRECTOR, "audience": "table"})


def test_unreadable_plugin_listing_preserves_typed_clock_history(tmp_path, monkeypatch):
    env = Env(tmp_path)
    with closing(env.store):
        (env.v1 / "calendars").mkdir()
        write(env.v1, CLOCK_FILE, '{"now":"2025-03-01","log":[{"reason":"Read the saved clock."}]}')
        original = Snapshot._fail

        def inaccessible(snapshot, path, operation):
            if path == "calendars" and operation == "list":
                raise OSError(errno.EACCES, "synthetic listing refusal")
            original(snapshot, path, operation)

        monkeypatch.setattr(Snapshot, "_fail", inaccessible)
        catalog = Catalog(env.store, home=env.home, environ={})
        scanned = catalog.refresh(env.v1, ARCHIVE)
        plan = catalog.plan(ARCHIVE, scanned["generation"], {"campaigns": [CAMPAIGN_ID]}, handle=handle(), owner=OWNER)
        plan.apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        shown = app.call("chronicle.imported_clock", DIRECTOR)
        assert shown["clock_reason"] == "calendar_plugin_lookup_unverified"
        assert shown["log"][0]["reason"] == "Read the saved clock."
        assert not app.call("chronicle.clock", DIRECTOR)["started"]


@pytest.mark.parametrize(("config", "reason"), [
    (b'{"primary":', "calendar_document"),
    (b'{"primary":{"provider":"synthetic-calendar"}}', "calendar_provider_unavailable"),
])
def test_invalid_calendar_leaves_the_saved_clock_and_both_files_available(tmp_path, config, reason):
    env = Env(tmp_path)
    with closing(env.store):
        write(env.v1, CALENDAR_FILE, config)
        raw = _source(env)
        plan = env.plan()
        assert any(row["reason"] == reason for row in plan.review()["unresolved"])
        env.v1.rename(tmp_path / "offline")
        plan.apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        assert not app.call("chronicle.clock", DIRECTOR)["started"]
        shown = app.call("chronicle.imported_clock", DIRECTOR)
        assert shown["stored_now"] == "2025-03-01T04:05" and shown["clock_reason"] == reason
        assert shown["log"][0]["reason"] == "Crossed the quay."
        for path, data in ((CLOCK_FILE, raw), (CALENDAR_FILE, config)):
            found = app.call("chronicle.imported_clock_originals", {
                **DIRECTOR, "path": path, "sha256": sha256(data).hexdigest(),
            })
            assert b64decode(found["original"]) == data


def _operate(app, operation, operation_id, **fields):
    clock = app.call("chronicle.clock", DIRECTOR)
    args = {**DIRECTOR, "expected": clock["etag"], "operation": operation, "operation_id": operation_id, **fields}
    assert app.call("chronicle.clock_plan", args)["plan"]["files"]
    return app.call("chronicle.clock_commit", args)["clock"]


def _source(env, *, stamp="2025-03-01T04:05", reason="Crossed the quay."):
    data = json.dumps({"now": stamp, "log": [{"to": stamp, "reason": reason}]}).encode()
    write(env.v1, CLOCK_FILE, data)
    env.rescan()
    return data


def test_native_clock_can_advance_and_resolve_competing_advances_on_paired_devices(tmp_path):
    env = Env(tmp_path)
    with closing(env.store):
        original = _source(env)
        env.plan().apply()
        offline = env.v1.rename(tmp_path / "offline")
        before = tree_digest(offline)
        root = env.store.root
    secure(root)
    phone = phone_library(tmp_path / "phone")
    pair_devices(root, phone)
    with Device(root, runtime=False) as desktop, serving(desktop) as service:
        desktop_api = AppApi(desktop.api)
        ordinary = desktop_api.call("chronicle.clock", DIRECTOR)
        with Device(phone, peers={DESKTOP: service.address}, runtime=False) as phone_device:
            phone_api = AppApi(phone_device.api)
            assert phone_device("sync", peer=DESKTOP)["status"] == "synced"
            assert phone_api.call("chronicle.clock", DIRECTOR)["now"] == ordinary["now"]
            file = phone_api.call("chronicle.imported_clock_originals", {**DIRECTOR, "path": CLOCK_FILE,
                                                                       "sha256": sha256(original).hexdigest()})
            assert b64decode(file["original"]) == original
            proof = phone_api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": CLOCK_FILE})["rows"][0]["uses"]
            assert {use["operation"]: use["status"] for use in proof}["use_imported_clock"] == "verified"
            _operate(phone_api, "schedule", "phone-schedule", label="The bell rings", deadline="quay-bell",
                     date="2025-03-01", minute=250)
            advanced = _operate(phone_api, "advance", "phone-advance", minutes=5)
            assert advanced["now"]["time"] == "04:10" and advanced["deadlines"][0]["flagged_by"] == "phone-advance"
            assert phone_device("sync", peer=DESKTOP)["status"] == "synced"
            assert desktop_api.call("chronicle.clock", DIRECTOR)["now"] == advanced["now"]
            desktop_choice = _operate(desktop_api, "advance", "desktop-choice", minutes=13)
            phone_choice = _operate(phone_api, "advance", "phone-choice", minutes=27)
            assert desktop_choice["now"] != phone_choice["now"]
            assert tree_digest(offline) == before
            offline.rename(env.v1)
            _source(env, stamp="2025-03-04T06:20", reason="A later V1 edition.")
            proposed = plan_import(desktop.api.store, env.v1, env.manifest, handle=desktop.table.owner, owner=OWNER,
                                   home=env.home, environ={})
            assert proposed.preview()
            env.v1.rename(offline)
            before = tree_digest(offline)
            path = "/".join(address_parts(SCOPE))
            local_version = desktop.api.store.read_exact(path)
            conflict = phone_device("sync", peer=DESKTOP)
            assert conflict["status"] == "conflicts"
            assert desktop.api.store.read_exact(path) == local_version
            with pytest.raises(StaleWrite, match="held revision"):
                proposed.apply()
            for callable_api in (phone_api, desktop_api):
                with pytest.raises(ApiRefused) as held:
                    callable_api.call("chronicle.clock", DIRECTOR)
                assert held.value.reason == "scope_conflict"
            versions = {name: etag(device.api.store.read_exact(path)) for name, device in (
                (DESKTOP, desktop), (PHONE, phone_device))}
            resolved = resolve_conflict(phone_device.api.store, phone_device.api.authority, DESKTOP, service.address,
                                        path, versions[PHONE], versions)
            assert resolved.status == "resolved"
            assert desktop_api.call("chronicle.clock", DIRECTOR)["now"] == phone_choice["now"]
            assert phone_api.call("chronicle.imported_clock", DIRECTOR)["log"][0]["reason"] == "Crossed the quay."
    assert tree_digest(offline) == before


@pytest.mark.parametrize("preexisting", [False, True])
def test_a_previous_native_clock_survives_refresh_and_deliberate_removal(tmp_path, preexisting):
    env = Env(tmp_path)
    with closing(env.store):
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        if preexisting:
            initial = _operate(app, "initialize", "owner-start", provider="gregorian", date="2031-01-01", minute=10)
        else:
            initial = None

        def approve():
            plan_import(device.table.store, env.v1, env.manifest, handle=device.table.owner, owner=OWNER,
                        home=env.home, environ={}).apply()

        _source(env)
        approve()
        observed = app.call("chronicle.imported_clock", DIRECTOR)
        assert observed["initialization"] == ("preexisting" if preexisting else "initialized")
        if initial:
            assert app.call("chronicle.clock", DIRECTOR)["now"] == initial["now"]
        advances = _operate(app, "advance", "owner-travel", minutes=25)
        scope_path = "/".join(address_parts(SCOPE))
        unchanged = device.api.store.read_exact(scope_path)
        _source(env, stamp="2025-03-21T05:00", reason="A source advance.")
        approve()
        assert device.api.store.read_exact(scope_path) == unchanged
        shown = app.call("chronicle.imported_clock", DIRECTOR)
        assert len(shown["editions"]) == 2 and app.call("chronicle.clock", DIRECTOR)["now"] == advances["now"]
        with pytest.raises(ApiRefused, match="approved clock history"):
            app.call("chronicle.imported_clock", {**DIRECTOR, "offset": 1, "expected": observed["expected"]})
        archived = app.call("chronicle.imported_clock", {**DIRECTOR, "edition": observed["selected"]})
        assert archived["stored_now"] == observed["stored_now"]
        prior = device.api.store.read(SCOPE)
        fields = thaw(prior.record.payload)
        del fields[CALENDAR_KEY]
        tx = device.api.store.transaction()
        tx.put(ScopeRecord(SCOPE, prior.record.schema, fields, owner=prior.record.owner, extra=prior.record.extra), prior.etag)
        tx.commit(device.table.owner)
        _source(env, stamp="2025-03-22T05:00", reason="A separate source advance.")
        approve()
        assert not app.call("chronicle.clock", DIRECTOR)["started"]
        newest = app.call("chronicle.imported_clock", DIRECTOR)
        assert newest["initialization"] == observed["initialization"] and len(newest["editions"]) == 3
        assert newest["log"][0]["reason"] == "A separate source advance."


@pytest.mark.parametrize("malformed", [False, True])
def test_director_chronicle_opens_history_and_downloads_while_v1_is_offline(tmp_path, browser, malformed):  # noqa: F811
    env = Env(tmp_path)
    with closing(env.store):
        config = b'{"primary":{"region":"GB"}}'
        write(env.v1, CALENDAR_FILE, config)
        raw = _source(env)
        if malformed:
            raw = b'{"now":"2025-03-01T04:05","log":{"unexpected":"shape"}}'
            write(env.v1, CLOCK_FILE, raw)
            env.rescan()
        plan = env.plan()
        env.v1.rename(tmp_path / "offline")
        plan.apply()
        root = env.store.root
    secure(root)
    with serve(root) as url:
        page = page_at(browser, url)
        try:
            page.evaluate(f"location.hash = '#/chronicle/{CAMPAIGN_ID}?audience=director'")
            page.get_by_text("2025-03-01 04:05", exact=True).wait_for()
            page.get_by_text("Imported clock history", exact=True).click()
            marker = "The recorded movement log needs review." if malformed else "Crossed the quay."
            page.get_by_text(marker, exact=True).wait_for()
            if malformed:
                assert not page.get_by_text("This edition has no saved movements.", exact=True).count()
            for name, data in (("clock.json", raw), ("calendar.json", config)):
                page.get_by_role("button", name=f"Get original {name}").click()
                with page.expect_download() as downloaded:
                    page.get_by_role("link", name=f"Download {name}", exact=True).click()
                assert downloaded.value.path().read_bytes() == data
            if not malformed:
                review = page.get_by_role("group", name="Review this change")
                deadline = page.get_by_role("group", name="Schedule a deadline")
                deadline.get_by_label("What is due").fill("Quay bell")
                deadline.get_by_label("Due date").fill("2025-03-01")
                deadline.get_by_label("Due time").fill("04:10")
                deadline.get_by_role("button", name="Review").click()
                review.get_by_role("button", name="Make this change").click()
                page.get_by_text("Quay bell", exact=True).wait_for()
                advance = page.get_by_role("group", name="Advance time")
                advance.get_by_label("Minutes").fill("5")
                advance.get_by_role("button", name="Review").click()
                review.get_by_role("button", name="Make this change").click()
                page.get_by_text("2025-03-01 04:10", exact=True).wait_for()
                page.get_by_text("Flagged", exact=True).wait_for()
        finally:
            page.close()


def test_cold_device_reads_the_clock_and_originals_with_independent_approval(tmp_path):
    env = Env(tmp_path)
    with closing(env.store):
        raw = _source(env)
        config = b'{"primary":{"region":"GB"}}'
        write(env.v1, CALENDAR_FILE, config)
        env.rescan()
        env.plan().apply()
        env.v1.rename(tmp_path / "offline")
        root = env.store.root
    secure(root)
    phone = phone_library(tmp_path / "phone")
    pair_devices(root, phone)
    with Device(root, runtime=False) as desktop, serving(desktop) as service:
        with Device(phone, peers={DESKTOP: service.address}, runtime=False) as receiver:
            assert receiver("sync", peer=DESKTOP)["status"] == "synced"
    with Device(phone, runtime=False) as receiver:
        app = AppApi(receiver.api)
        assert app.call("chronicle.imported_clock", DIRECTOR)["stored_now"] == "2025-03-01T04:05"
        digest = sha256(raw).hexdigest()
        original_request = {**DIRECTOR, "path": CLOCK_FILE, "sha256": digest}
        pin = SourceFile(ARCHIVE, str(SCOPE), CLOCK_FILE, CLOCK, digest, len(raw)).pin
        envelope = receiver.api.store.check_definition(pin).envelope
        chunk, = file_descriptors(pin, envelope)
        raw_path = phone.joinpath(*definition_parts(SourceRef.parse(chunk["ref"])))
        exact_chunk = raw_path.read_bytes()
        raw_path.unlink()
        with pytest.raises(ApiRefused, match="approved clock original"):
            app.call("chronicle.imported_clock_originals", original_request)
        assert app.call("chronicle.imported_clock", DIRECTOR)["log"][0]["reason"] == "Crossed the quay."
        raw_path.write_bytes(exact_chunk)
        receipt_path = phone.joinpath(*manifest_parts(receipt_source(ARCHIVE)))
        exact_receipt = receipt_path.read_bytes()
        receipt_path.unlink()
        with pytest.raises(ApiRefused, match="approved clock original"):
            app.call("chronicle.imported_clock_originals", original_request)
        assert app.call("chronicle.imported_clock", DIRECTOR)["log"][0]["reason"] == "Crossed the quay."
        receipt_path.write_bytes(exact_receipt)
        index = address(identity(ARCHIVE, SCOPE, CAMPAIGN_ID))
        proof = approval(index)
        selector = receiver.api.store.read_source(index.source).manifest
        pinned = proof.at(selector.heads[f"{proof.kind}/{proof.entity_id}"])
        phone.joinpath(*definition_parts(pinned)).unlink()
        with pytest.raises(ApiRefused, match="approved clock history"):
            app.call("chronicle.imported_clock", DIRECTOR)
        assert app.call("chronicle.clock", DIRECTOR)["now"]["time"] == "04:05"
        assert b64decode(app.call("chronicle.imported_clock_originals", original_request)["original"]) == raw
        calendar = {**DIRECTOR, "path": CALENDAR_FILE, "sha256": sha256(config).hexdigest()}
        assert b64decode(app.call("chronicle.imported_clock_originals", calendar)["original"]) == config
        with pytest.raises(ApiRefused):
            app.call("chronicle.imported_clock_originals", {**calendar, "campaign": "other-campaign"})


@pytest.mark.parametrize("skip", [
    f"{CAMPAIGN}/scenes/{SID}.md",
    "worlds/saltmarch/characters/seraphine/default.json",
    CALENDAR_FILE,
])
def test_narrower_review_keeps_the_prior_clock_and_custody(tmp_path, skip):
    env = Env(tmp_path)
    with closing(env.store):
        write(env.v1, CALENDAR_FILE, '{"primary":{"region":"GB"}}')
        raw = _source(env)
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        selected = app.call("chronicle.imported_clock", DIRECTOR)["selected"]
        before = device.api.store.read_exact("/".join(address_parts(SCOPE)))
        _source(env, stamp="2025-03-02T05:00")
        selection = replace(Selection.proposed(env.manifest), skip=frozenset({f"v1:{ARCHIVE}:{skip}"}))
        reviewed = plan_import(device.api.store, env.v1, env.manifest, selection=selection, handle=device.table.owner,
                               owner=OWNER, home=env.home, environ={})
        assert any(row["reason"] == "whole_file_excluded_by_selection" for row in reviewed.review()["unresolved"])
        reviewed.apply()
        assert device.api.store.read_exact("/".join(address_parts(SCOPE))) == before
        assert app.call("chronicle.imported_clock", DIRECTOR)["selected"] == selected
        original = app.call("chronicle.imported_clock_originals", {**DIRECTOR, "path": CLOCK_FILE,
                                                                   "sha256": sha256(raw).hexdigest()})
        assert b64decode(original["original"]) == raw


def test_interrupted_clock_publication_recovers_one_native_initialization(tmp_path, monkeypatch):
    source = build_two_npc_library(tmp_path / "v1")
    write(source, CLOCK_FILE, '{"now":"2025-03-01T04:05","log":[{"reason":"First clock setting."}]}')
    before = tree_digest(source)
    root = secured(tmp_path / "lib")
    scope_file = root.joinpath(*address_parts(SCOPE))
    with Desk(root, home=tmp_path) as desk:
        inventory = desk("v1.catalog_refresh", archive_id=ARCHIVE, source=str(source))
        preview = desk("v1.catalog_preview", archive_id=ARCHIVE, generation=inventory["generation"],
                       selection={"whole_library": True})
        reviewed = {"proposal": preview["proposal"], "digest": preview["digest"]}
        ops = desk.store._access.ops
        replace_file = ops.replace

        class Interrupted(BaseException):
            pass

        def interrupt(start, destination):
            replace_file(start, destination)
            if Path(start).name.startswith("rec") and Path(destination) == scope_file:
                raise Interrupted

        monkeypatch.setattr(ops, "replace", interrupt)
        with pytest.raises(Interrupted):
            desk("proposal.apply", **reviewed)
        with LibraryStore.open(root, writable=False) as reader, pytest.raises(PendingRecovery):
            view(reader, OWNER, SCOPE)
    with Desk(root, home=tmp_path) as desk:
        status = desk("v1.status", operation_id=reviewed["proposal"])
        assert status["state"] == "applied"
        assert desk("proposal.apply", **reviewed)["result"]["receipt"] == status["receipt"]
        assert read_receipts(desk.store, ARCHIVE).run == 1
        assert view(desk.store, OWNER, SCOPE)["initialization"] == "initialized"
    with Device(root, runtime=False) as device:
        clock = AppApi(device.api).call("chronicle.clock", DIRECTOR)
        assert clock["operations"] == 1 and clock["now"]["time"] == "04:05"
    assert tree_digest(source) == before


def test_played_campaign_keeps_its_native_turns_and_clock_history_is_absent_from_generation(tmp_path):
    env = Env(tmp_path)
    with closing(env.store):
        env.plan().apply()
        root = env.store.root
    secure(root)
    chat = {"chat": str(V1_CHAT)}
    with Device(root, [say("The lamps sway."), say("The wind returns.")]) as device:
        device("continue", **chat)
        scenario(device, chat["chat"])
        device("post", **chat, text="Can we reach the quay?")
        device("generate", **chat, director=True, speakers=[str(MARA)])
        keep(device, chat["chat"])
    reason = "The confidential clock log includes a hidden signal."
    _source(env, reason=reason)
    source_before = tree_digest(env.v1)
    folders = [path for path in (root / "campaigns" / CAMPAIGN_ID).iterdir() if path.is_dir()]
    prior = {path: tree_digest(path) for path in folders}
    with Device(root, [say("The sky clears."), say("A dock comes into sight.")]) as device:
        plan_import(device.api.store, env.v1, env.manifest, handle=device.table.owner, owner=OWNER,
                    home=env.home, environ={}).apply()
        assert tree_digest(env.v1) == source_before
        assert {path: tree_digest(path) for path in folders} == prior
        assert not prompts(device)
        assert AppApi(device.api).call("chronicle.imported_clock", DIRECTOR)["log"][0]["reason"] == reason
        device("post", **chat, text="What can we see?")
        device("generate", **chat, director=True, speakers=[str(MARA)])
        assert len(prompts(device)) == 2 and all(reason not in prompt for prompt in prompts(device))


def test_a_native_clock_edit_after_preview_refuses_the_old_clock_import(tmp_path):
    env = Env(tmp_path)
    with closing(env.store):
        env.plan().apply()
        root = env.store.root
    secure(root)
    _source(env)
    with Device(root, runtime=False) as device:
        proposed = plan_import(device.api.store, env.v1, env.manifest, handle=device.table.owner, owner=OWNER,
                               home=env.home, environ={})
        assert proposed.preview()
        app = AppApi(device.api)
        native = _operate(app, "initialize", "local-clock-start", provider="gregorian", date="2035-01-01", minute=12)
        raw = tree_digest(env.v1)
        with pytest.raises(StaleWrite, match="clock approval or native scope changed"):
            proposed.apply()
        assert app.call("chronicle.clock", DIRECTOR)["now"] == native["now"]
        assert not app.call("chronicle.imported_clock", DIRECTOR)["available"]
        assert tree_digest(env.v1) == raw


def test_tagged_lowercase_lookup_controls_admission_of_case_aliases(tmp_path, tagged):  # noqa: F811
    env = Env(tmp_path)
    names = [f"{CAMPAIGN}/Clock.JSON", f"{CAMPAIGN}/Calendar.JSON"]
    raw = b'{"now":"5784-Adar-03"}'
    with closing(env.store):
        write(env.v1, names[0], raw)
        write(env.v1, names[1], '{"primary":{"provider":"hebrew"}}')
        expected = run_tagged(tagged, env, """
import json, sys
from grimoire.store import calendars, clock
from grimoire.store.campaigns.paths import campaign_root
cid = sys.argv[2]
moment = clock.read(cid)["now"]
provider = calendars.primary_provider(campaign_root(cid))
print(json.dumps({"now": moment, "fixed": calendars.fixed_of(provider, moment) if moment else None}))
""")
        catalog = Catalog(env.store, home=env.home, environ={})
        scan = catalog.refresh(env.v1, ARCHIVE)
        plan = catalog.plan(ARCHIVE, scan["generation"], {"campaigns": [CAMPAIGN_ID]}, handle=handle(), owner=OWNER)
        plan.apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        native = app.call("chronicle.clock", DIRECTOR)
        proof = app.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": names[0]})["rows"][0]["uses"]
        status = {use["operation"]: use["status"] for use in proof}
        if expected["now"]:
            assert native["now"]["fixed_day"] == expected["fixed"]
            assert status["use_imported_clock"] == "verified"
            restored = app.call("chronicle.imported_clock_originals", {**DIRECTOR, "path": names[0],
                                                                       "sha256": sha256(raw).hexdigest()})
            assert b64decode(restored["original"]) == raw
        else:
            assert not native["started"]
            assert status == {"read_clock_history": "excluded"}
    if expected["now"]:
        _verify_skipped_clock_alias_leaves_an_existing_native_clock_untouched(tmp_path / "skip", names[1])


def test_literal_clock_and_calendar_win_when_case_aliases_name_the_same_file(tmp_path, tagged):  # noqa: F811
    env = Env(tmp_path)
    clock = f"{CAMPAIGN}/clock.json"
    calendar = f"{CAMPAIGN}/calendar.json"
    with closing(env.store):
        write(env.v1, clock, '{"now":"5784-Adar-03"}')
        write(env.v1, calendar, '{"primary":{"provider":"hebrew"}}')
        inert = []
        for path in (clock, calendar):
            literal = env.v1 / path
            alias = literal.with_name(literal.name.upper())
            if not alias.exists():
                alias.hardlink_to(literal)
                inert.append(f"{CAMPAIGN}/{alias.name}")
        expected = run_tagged(tagged, env, """
import json, sys
from grimoire.store import calendars, clock
from grimoire.store.campaigns.paths import campaign_root
cid = sys.argv[2]
print(json.dumps(calendars.fixed_of(calendars.primary_provider(campaign_root(cid)), clock.read(cid)["now"])))
""")
        catalog = Catalog(env.store, home=env.home, environ={})
        scan = catalog.refresh(env.v1, ARCHIVE)
        plan = catalog.plan(ARCHIVE, scan["generation"], {"campaigns": [CAMPAIGN_ID]}, handle=handle(), owner=OWNER)
        reviewed = plan.review()["file_coverage"]
        for path in inert:
            assert reviewed[path]["uses"] == [
                {"operation": "read_clock_history", "status": "excluded", "reason": "filename_not_effective"}]
        assert any(use["operation"] == "use_imported_clock" and use["status"] == "planned"
                   for use in reviewed[clock]["uses"])
        plan.apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        assert AppApi(device.api).call("chronicle.clock", DIRECTOR)["now"]["fixed_day"] == expected


def _verify_skipped_clock_alias_leaves_an_existing_native_clock_untouched(root, alias):
    root.mkdir()
    env = Env(root)
    with closing(env.store):
        env.plan().apply()
        store_root = env.store.root
    secure(store_root)
    with Device(store_root, runtime=False) as device:
        app = AppApi(device.api)
        existing = _operate(app, "initialize", "owner-clock", provider="gregorian", date="2030-01-01", minute=15)
        write(env.v1, alias, '{"primary":{"provider":"hebrew"}}')
        env.rescan()
        selection = replace(Selection.proposed(env.manifest), skip=frozenset({f"v1:{ARCHIVE}:{alias}"}))
        plan = plan_import(device.api.store, env.v1, env.manifest, handle=device.table.owner, owner=OWNER,
                           selection=selection, home=env.home, environ={})
        assert not any(row["reason"] == "clock_inputs_unavailable" for row in plan.review()["unresolved"])
        manifest = "/".join(manifest_parts(address(identity(ARCHIVE, SCOPE, CAMPAIGN_ID)).source))
        assert manifest not in plan.preview()
        plan.apply()
        assert not app.call("chronicle.imported_clock", DIRECTOR)["available"]
        assert app.call("chronicle.clock", DIRECTOR)["now"] == existing["now"]


@pytest.mark.parametrize("stamp", ["2025-03-01T04:05", "9999999999999999999999-1-1"])
def test_a_movement_too_large_for_native_storage_keeps_other_evidence(tmp_path, monkeypatch, stamp):
    from grimoire.import_v1 import clock_archive
    from grimoire.store.jsonfmt import DocumentTooLarge

    env = Env(tmp_path)
    with closing(env.store):
        raw = json.dumps({"now": stamp, "log": [{"reason": "a huge movement"}, {"reason": "second movement"}]}).encode()
        write(env.v1, CLOCK_FILE, raw)
        env.rescan()
        render = clock_archive.render

        def one_movement_too_large(body):
            if isinstance(body, dict) and body.get("reason") == "a huge movement":
                raise DocumentTooLarge("synthetic renderer size limit")
            return render(body)

        monkeypatch.setattr(clock_archive, "render", one_movement_too_large)
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        clock = app.call("chronicle.clock", DIRECTOR)
        shown = app.call("chronicle.imported_clock", DIRECTOR)
        assert clock["started"] == stamp.startswith("2025")
        assert shown["clock_reason"] == (None if clock["started"] else "stored_moment_unverified")
        rows = shown["log"]
        assert rows[0]["position"] == 1 and rows[0]["problems"] == ["unrepresentable_movement"]
        assert rows[1]["position"] == 2 and rows[1]["reason"] == "second movement"
        file = app.call("chronicle.imported_clock_originals", {**DIRECTOR, "path": CLOCK_FILE,
                                                             "sha256": sha256(raw).hexdigest()})
        assert b64decode(file["original"]) == raw


@pytest.mark.parametrize("wrong_type", [False, True])
def test_full_review_observes_a_native_clock_without_readable_v1_clock_input(tmp_path, wrong_type):
    env = Env(tmp_path)
    with closing(env.store):
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        _operate(app, "initialize", "existing-clock", provider="gregorian", date="2037-01-01", minute=10)
        if wrong_type:
            (env.v1 / CLOCK_FILE).mkdir()
            env.rescan()

        def approve():
            plan = plan_import(device.api.store, env.v1, env.manifest, handle=device.table.owner, owner=OWNER,
                               home=env.home, environ={})
            plan.apply()
            return plan.review()

        report = approve()
        if wrong_type:
            assert any(row["reason"] == "clock_inputs_unavailable" for row in report["unresolved"])
        assert app.call("chronicle.imported_clock", DIRECTOR)["initialization"] == "preexisting"
        assert not app.call("chronicle.imported_clock_originals", DIRECTOR)["originals"]
        prior = device.api.store.read(SCOPE)
        fields = thaw(prior.record.payload)
        del fields[CALENDAR_KEY]
        tx = device.api.store.transaction()
        tx.put(ScopeRecord(SCOPE, prior.record.schema, fields, owner=prior.record.owner, extra=prior.record.extra), prior.etag)
        tx.commit(device.table.owner)
        if wrong_type:
            (env.v1 / CLOCK_FILE).rmdir()
        _source(env)
        approve()
        assert not app.call("chronicle.clock", DIRECTOR)["started"]
        assert app.call("chronicle.imported_clock", DIRECTOR)["initialization"] == "preexisting"
