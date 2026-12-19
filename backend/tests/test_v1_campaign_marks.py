"""Compare Director campaign choices with the released readers on synthetic files."""
import base64
import json
from contextlib import closing
from dataclasses import replace

import pytest

from grimoire.app.appapi import AppApi
from grimoire.import_v1 import Selection
from grimoire.import_v1.catalog import Catalog
from grimoire.import_v1.story_ledgers import decode
from grimoire.textapi import ApiRefused
from image_fixtures import handle
from import_fixtures import ARCHIVE, CAMPAIGN_ID, Env
from scene_fixtures import MARA, V1_CHAT, say, secure
from store_helpers import OWNER
from test_v1_catalog_browser import browser, serve  # noqa: F401
from test_v1_play_state_wire import prompts, scenario
from test_v1_portrayal_release import run_tagged, tagged  # noqa: F401
from textapi_fixtures import DESKTOP, Device, pair_devices, phone_library, serving
from v1_fixture import CAMPAIGN, SID, tree_digest, write

ARGS = {"campaign": CAMPAIGN_ID, "audience": "director"}
READ = "chronicle.imported_story"
DOWNLOAD = "chronicle.imported_story_original"
PRIVATE = "<script>window.privateMark = 1</script>"
PATHS = {name: f"{CAMPAIGN}/{name}.json" for name in ("played", "notices", "pins", "sync_pins")}


def library(tmp_path):
    env = Env(tmp_path)
    base = {"ref": "lore:key", "scope": "campaign", "mode": "pin", "created": "2026-02-01"}
    scene = dict(base, scope="scene", sid="room", created_posts=10, ttl_posts=3)
    data = {
        "played": {"played": ["one", "one"], "skipped": ["two"], "completed": ["one", "three"]},
        "notices": {"holiday:-42:Rain:night": {"noticed_at": "2026-02-02", "scene": PRIVATE},
                    "event:43:wind": {"noticed_at": "2026-02-03", "scene": SID}},
        "sync_pins": {"characters/mara": True, "items/key": False},
        "pins": {"default": base, "later": dict(base, mode="exclude"), "first": scene,
                 "specific": dict(scene, mode="exclude"), "other": dict(scene, sid="elsewhere"),
                 "literal": dict(base, ref="lore:key ")},
    }
    for name, value in data.items():
        write(env.v1, PATHS[name], json.dumps(value, indent=2))
    env.rescan()
    return env


def test_release_and_offline_peer(tmp_path, tagged):  # noqa: F811
    env = library(tmp_path)
    with closing(env.store):
        expected = run_tagged(tagged, env, """
import json, sys
from grimoire.store import playing, notices, pins
from grimoire.store.sync._pins import pinned_refs
cid = sys.argv[2]
print(json.dumps([playing.read_marks(cid), notices.read(cid), pinned_refs(cid),
    [pins.active(cid, 'room', n) for n in (1, 12, 13)]], default=sorted))
""")
        raw = {kind: (env.v1 / path).read_bytes() for kind, path in PATHS.items()}
        before = tree_digest(env.v1)
        catalog = Catalog(env.store, home=env.home, environ={})
        scan = catalog.refresh(env.v1, ARCHIVE)

        def plan():
            return catalog.plan(ARCHIVE, scan["generation"], {"whole_library": True}, handle=handle(), owner=OWNER)

        full = plan()
        assert set(PATHS.values()).isdisjoint(r["path"] for r in full.review()["losses"])
        full.apply()
        assert not plan().preview()
        assert before == tree_digest(env.v1)
        root = env.store.root
    env.v1.rename(tmp_path / "offline")
    secure(root)
    phone = phone_library(tmp_path / "phone")
    pair_devices(root, phone)
    with Device(root) as sender, serving(sender) as service:
        with Device(phone, peers={DESKTOP: service.address}) as receiver:
            assert receiver("sync", peer=DESKTOP)["status"] == "synced"
    with Device(phone) as device:
        api = AppApi(device.api)
        rows = {}
        for kind, path in PATHS.items():
            args = {**ARGS, "kind": kind}
            result = api.call(READ, args)
            rows[kind] = result["rows"]
            assert not result["issues"]
            args["edition"] = result["selected"]
            assert base64.b64decode(api.call(DOWNLOAD, args)["original"]) == raw[kind]
            evidence = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": path})
            assert [u["status"] for u in evidence["rows"][0]["uses"]] == ["verified", "verified", "pending"]
            for op in (READ, DOWNLOAD):
                with pytest.raises(ApiRefused, match="irector"):
                    api.call(op, {**args, "audience": "table"})
        assert {s: sorted(r["id"] for r in rows["played"] if r["status"] == s) for s in expected[0]} == expected[0]
        assert {r["id"]: {k: r[k] for k in ("noticed_at", "scene")} for r in rows["notices"]} == expected[1]
        assert rows["notices"][0]["day"] == "-42" and rows["notices"][0]["subject"] == "Rain:night"
        assert [r["id"] for r in rows["sync_pins"] if r["status"] == "held"] == expected[2]
        pins = {**ARGS, "kind": "pins", "scene": "room"}
        for n, active in zip((1, 12, 13), expected[3]):
            rules = api.call(READ, dict(pins, posts=n))["rows"]
            assert {name: sorted(r["ref"] for r in rules if r["effect"] == "selected" and r["status"] == mode)
                    for name, mode in (("pinned", "pin"), ("excluded", "exclude"))} == active
            assert rules[3]["remaining"] == min(3, 13 - n)
        single = api.call(READ, dict(pins, posts=12, status="pin", query="default"))
        assert single["rows"][0]["effect"] == "shadowed"
        for bad in ({}, {"posts": -1}, {"posts": True}, {"posts": 5, "kind": "played"}, {"posts": 1, "scene": ""}):
            with pytest.raises(ApiRefused):
                api.call(READ, {**pins, **bad})


def test_legacy_and_damaged_siblings():
    assert decode("greeting_progress", b'["a","a"]') == ([{"id": "a", "status": "played"}], [])
    for family in ("notice_history", "context_rules", "world_update_holds"):
        with pytest.raises(ValueError):
            decode(family, b"[]")
    for family, data in (
        ("greeting_progress", br'{"played":{},"skipped":["ok",1,"\ud800"],"completed":[],"completed":["x"]}'),
        ("notice_history", b'{"future:a:b":{"scene":"s","noticed_at":"t"},"event:3:k":42}'),
        ("world_update_holds", b'{"items/a":1,"items/b":true,"items/b":false,"items/c":true}'),
        ("context_rules", b'{"a":{"ref":"pcs:a","mode":"pin","scope":"campaign"},'
                          b'"b":{"mode":"exclude","mode":"pin","scope":"campaign","ref":"pcs:b"},"c":1e400}'),
    ):
        rows, issues = decode(family, data)
        assert len(rows) == 1 and len(issues) >= 2


def test_incomplete_preview_and_page_spanning_override(tmp_path):
    env = library(tmp_path)
    with closing(env.store):
        default = {"ref": "items:key", "scope": "campaign", "mode": "pin"}
        rules = {str(i): dict(default, ref=f"items:{i}") for i in range(19)}
        rules.update(default=default, specific=dict(default, scope="scene", sid="room", mode="exclude"))
        write(env.v1, PATHS["pins"], json.dumps(rules))
        write(env.v1, PATHS["played"], '{"played":["kept"],"completed":false}')
        env.rescan()
        plan = env.plan()
        assert any(r["path"] == PATHS["played"] for r in plan.review()["losses"])
        plan.apply()
        root = env.store.root
    secure(root)
    with Device(root) as device:
        api = AppApi(device.api)
        args = {**ARGS, "kind": "pins", "scene": "room", "posts": 0}
        assert api.call(READ, args)["rows"][-1]["effect"] == "shadowed"
        assert api.call(READ, dict(args, offset=20))["rows"][0]["effect"] == "selected"
        result = api.call(READ, {**ARGS, "kind": "played"})
        assert result["issues"] and result["rows"] == [{"id": "kept", "status": "played"}]
        evidence = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": PATHS["played"]})
        assert [u["status"] for u in evidence["rows"][0]["uses"]] == ["verified", "pending", "pending"]


def test_witnessed_pin_alias_is_historical_only(tmp_path):
    from types import SimpleNamespace

    from grimoire.import_v1.tracker_play_inputs import _read

    env = library(tmp_path)
    canonical, alias = PATHS["pins"], CAMPAIGN + "/PINS.JSON"
    with closing(env.store):
        (env.v1 / canonical).rename(env.v1 / alias)
        entries = {row["path"]: row for row in env.rescan()["entries"]}
        rows = env.plan().review()["mapping"]["instruction_sources"]
        assert any(row["path"] == alias for row in rows) == (env.v1 / canonical).exists()
        # Exercise the Windows lookup witness even on a case-sensitive CI host.
        entries[alias]["flat_lower_alias"] = True
        names = {name.casefold(): [name] for name in entries}
        mapper = SimpleNamespace(entries=entries, legacy=str, skipped=lambda _: False,
                                 read=lambda path: (env.v1 / path).read_bytes())
        with pytest.raises(ValueError, match="unverified Tracker input spelling"):
            _read(mapper, names, canonical, {})
        # On case-sensitive storage a second hard link can witness the same
        # bytes, but a literal lowercase file still owns V1's lookup.
        entries[canonical] = dict(entries[alias], path=canonical)
        names[canonical.casefold()].append(canonical)
        mapper.read = lambda path: (env.v1 / alias).read_bytes()
        watch = {}
        assert _read(mapper, names, canonical, watch) == (env.v1 / alias).read_bytes()
        assert set(watch) == {canonical}


def test_scope_and_generation(tmp_path):
    env = library(tmp_path)
    with closing(env.store):
        for path in (CAMPAIGN + "/appearances.json", CAMPAIGN + "/scenes/" + SID + ".md"):
            plan = env.plan(replace(Selection.proposed(env.manifest), skip=frozenset({f"v1:{ARCHIVE}:{path}"})))
            sources = plan.review()["mapping"].get("instruction_sources", ())
            assert set(PATHS.values()).isdisjoint(r["path"] for r in sources)
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, [say("A wind blows."), say("The bell rings.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        device("post", chat=chat, text="Where are we?")
        device("generate", chat=chat, director=True, speakers=[str(MARA)])
        assert len(prompts(device)) == 2 and all(PRIVATE not in p for p in prompts(device))


def test_marks_browser(tmp_path, browser):  # noqa: F811
    env = library(tmp_path)
    with closing(env.store):
        env.plan().apply()
        root = env.store.root
    secure(root)
    with serve(root) as url:
        page = browser.new_page()
        page.goto(url)
        page.get_by_role("heading", name="Your characters").wait_for()
        page.evaluate("(id) => location.hash = '#/chronicle/' + id", CAMPAIGN_ID)
        page.get_by_text("Director view", exact=True).click()
        page.get_by_text("Imported V1 planning and campaign history", exact=True).click()
        page.get_by_role("button", name="Acknowledged notices").click()
        page.get_by_text(PRIVATE, exact=False).first.wait_for()
        assert page.evaluate("typeof window.privateMark") == "undefined"
        page.get_by_role("button", name="Context rules").click()
        page.get_by_label("V1 scene ID").fill("room")
        page.get_by_label("Transcript post count").fill("12")
        page.get_by_label("Search planning history").fill("default")
        page.get_by_role("button", name="Filter history").click()
        page.get_by_text("1 matching records", exact=True).wait_for()
        page.get_by_text("shadowed", exact=False).wait_for()
        page.close()
