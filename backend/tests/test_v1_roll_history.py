"""Historical dice and roll decisions must never spend a live approval."""
import base64
import json
from contextlib import closing
from dataclasses import replace

import pytest

from grimoire.app.appapi import AppApi
from grimoire.core.identity import ScopeRef, SourceRef
from grimoire.import_v1 import ImportRefused, Selection
from grimoire.import_v1.story_ledgers import decode, view
from grimoire.store.layout import address_parts
from grimoire.textapi import ApiRefused
from import_fixtures import ARCHIVE, CAMPAIGN_ID, Env
from scene_fixtures import MARA, V1_CHAT, say, secure
from store_helpers import OWNER
from test_v1_catalog_browser import browser, serve  # noqa: F401
from test_v1_play_state_wire import prompts, scenario
from test_v1_portrayal_release import run_tagged, tagged  # noqa: F401
from test_v1_story_ledgers import ARGS, DOWNLOAD, READ
from textapi_fixtures import DESKTOP, Device, pair_devices, phone_library, serving
from v1_fixture import CAMPAIGN, SID, tree_digest, write

ROLLS = CAMPAIGN + "/rolls.json"
PROPOSALS = CAMPAIGN + "/proposals.json"
STATES = ("pending", "resolving", "resolved", "declined", "narrated", "superseded")
PRIVATE = "<script>window.rollSecret=1</script> Fog signal"
WHEN = "2026-01-01T00:00:00Z"


def roll(i=1):
    return {"id": f"r{i}", "scene": SID, "label": PRIVATE, "ts": WHEN,
            "result": {"notation": "1d6", "seed": 1, "dice": [{"value": 2, "rolls": [2], "kept": True}],
                       "modifier": 0, "pool_target": None, "vs": None, "total": 2, "successes": None,
                       "outcome": None}}


def proposals():
    return {f"scene-{i}": {"id": f"pr-{i:032x}", "status": state, "payload": {"check": "notice"},
                           "created": WHEN, "post": 0, "resolution": (
                               {"roll_id": "r1", "result": roll()["result"]} if state == "resolved" else None)}
            for i, state in enumerate(STATES)}


def library(tmp_path):
    env = Env(tmp_path)
    write(env.v1, ROLLS, json.dumps([roll()]))
    write(env.v1, PROPOSALS, json.dumps(proposals()))
    env.rescan()
    return env


def partial(env):
    return env.plan(replace(Selection.proposed(env.manifest),
                            skip=frozenset({f"v1:{ARCHIVE}:{CAMPAIGN}/scenes/{SID}.md"})))


def test_roll_reader_and_cold_peer(tmp_path, tagged):  # noqa: F811
    env = library(tmp_path)
    with closing(env.store):
        expected = run_tagged(tagged, env, """
import json, sys
from grimoire.store import dice, proposals, rolls
cid = sys.argv[2]
for index, code in enumerate(("4d6kh3", "3d10t6", "1d2!", "2d6+2vs8")):
    rolls.append(cid, None, "Offline", dice.roll(code, index), tier="mixed")
rows = [rolls.replay(cid, row["id"]) for row in reversed(rolls.read(cid))]
print(json.dumps([rows, [proposals.get(cid, f"scene-{i}") for i in range(6)]]))
""")
        env.rescan()
        before = tree_digest(env.v1)
        files = {"rolls": (env.v1 / ROLLS).read_bytes(), "proposals": (env.v1 / PROPOSALS).read_bytes()}
        plan = env.plan()
        review = plan.review()
        assert {ROLLS, PROPOSALS}.isdisjoint(r["path"] for r in review["losses"])
        assert review["provider_calls"] == 0
        plan.apply()
        assert not env.plan().preview() and before == tree_digest(env.v1)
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
        for i, (kind, data) in enumerate(files.items()):
            args = {**ARGS, "kind": kind}
            answer = api.call(READ, args)
            assert not answer["issues"]
            rows = answer["rows"]
            if i == 0:
                assert [row["position"] for row in rows] == [5, 4, 3, 2, 1]
                assert all(row["status"] == "match" and orig["match"] for row, orig in zip(rows, expected[i]))
                assert [json.loads(row["record"]) for row in rows] == [x["entry"] for x in expected[i]]
                assert api.call(READ, {**args, "query": "fog"})["total"] == 1
            else:
                assert [json.loads(row["record"]) for row in rows] == expected[i]
                assert api.call(READ, {**args, "status": "resolved"})["rows"][0]["post"] == "0"
            selection = {**args, "edition": answer["selected"]}
            assert base64.b64decode(api.call(DOWNLOAD, selection)["original"]) == data
            for fields in ({"campaign": "another"}, {"audience": "table"}, {"edition": "missing"}):
                for op in (READ, DOWNLOAD):
                    with pytest.raises(ApiRefused):
                        api.call(op, {**selection, **fields})
            page = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": CAMPAIGN + "/" + kind + ".json"})
            assert [u["status"] for u in page["rows"][0]["uses"]] == ["verified", "verified", "pending"]


def test_mixed_approvals_no_partial_original_even_for_equal_bytes(tmp_path):
    env = library(tmp_path)
    with closing(env.store):
        write(env.v1, ROLLS, "[]")
        env.rescan()
        subset = partial(env)
        refs = {s["path"]: s["ref"] for s in subset.review()["mapping"]["instruction_sources"]}
        assert all(u["status"] == "pending" for u in subset.review()["file_coverage"][ROLLS]["uses"])
        subset.apply()

        def read(edition=None):
            return view(env.store, OWNER, ScopeRef(CAMPAIGN_ID), "rolls", edition, "", "all", 0)
        assert not read()["editions"]
        env.plan(Selection.proposed(env.manifest)).apply()
        first = read()["selected"]
        assert first and not read()["rows"]
        with pytest.raises((ValueError, KeyError)):
            read(refs[ROLLS])
        write(env.v1, ROLLS, json.dumps([roll()]))
        env.rescan()
        skipped = env.plan(replace(Selection.proposed(env.manifest), skip=frozenset({f"v1:{ARCHIVE}:{ROLLS}"})))
        assert ROLLS not in skipped.review()["file_coverage"]
        skipped.apply()
        assert read()["selected"] == first
        changed = partial(env)
        assert all(u["status"] == "pending" for u in changed.review()["file_coverage"][ROLLS]["uses"])
        changed.apply()
        assert read()["selected"] == first and not read()["rows"]


def test_older_verified_witness_needs_a_whole_approval(tmp_path, monkeypatch):
    from grimoire.import_v1 import _instruction_report

    env = library(tmp_path)
    with closing(env.store):
        skip = frozenset({f"v1:{ARCHIVE}:{CAMPAIGN}/appearances.json"})
        selection = replace(Selection.proposed(env.manifest), skip=skip)
        describe = _instruction_report._describe

        def previous(row, data, scenes):
            row.pop("response_only", None)
            return describe(row, data, scenes)

        with monkeypatch.context() as m:
            m.setattr(_instruction_report, "_describe", previous)
            env.plan(selection).apply()

        def editions():
            return view(env.store, OWNER, ScopeRef(CAMPAIGN_ID), "rolls", None, "", "all", 0)["editions"]
        assert not editions()
        env.plan(selection).apply()
        assert not editions()
        env.plan(Selection.proposed(env.manifest)).apply()
        assert len(editions()) == 1


def test_invalid_run_proof_cannot_hide_older_approval(tmp_path, monkeypatch):
    from grimoire.import_v1 import _receipts

    env = library(tmp_path)
    with closing(env.store):
        env.plan().apply()
        partial(env).apply()
        original = _receipts.archived_receipts

        def damaged(*args):
            for receipt, current in original(*args):
                if not current:
                    yield {**receipt, "selection": {"campaigns": None, "skip": []}}, False
                    yield {**receipt, "run_mapping": {"campaigns": None, "instruction_sources": []}}, False
                    yield {**receipt, "run_mapping": {**receipt["run_mapping"],
                                                       "instruction_sources": [None, {"ref": []}]}}, False
                yield receipt, current

        monkeypatch.setattr(_receipts, "archived_receipts", damaged)
        result = view(env.store, OWNER, ScopeRef(CAMPAIGN_ID), "rolls", None, "", "all", 0)
        assert result["rows"][0]["status"] == "match"


def test_issue_list_is_bounded_and_extreme_history_is_original_only():
    rows, issues = decode("roll_witness", b"[" + b"0," * 10000 + b"0]")
    assert not rows and len(issues) == 101 and issues[-1] == "9901 more records"
    with pytest.raises(ValueError):
        decode("roll_witness", b"[" + b"0," * 100000 + b"0]")


def test_damaged_and_ambiguous_entries():
    from grimoire.import_v1.roll_history import display_page

    records = [roll(i) for i in range(1, 9)]
    records[1]["result"]["dice"][0]["kept"] = 1
    records[2]["result"]["seed"] = True
    records[3]["result"]["total"] = 999
    records[4]["result"]["seed"] = 2**63
    records[5]["id"] = "r7"
    rows, issues = decode("roll_witness", json.dumps(records + [None]).encode())
    assert issues
    by_position = {row["position"]: row for row in rows}
    assert {i for i, row in by_position.items() if row["status"] == "match"} == {1, 8}
    assert by_position[4]["status"] == "mismatch"
    assert not any("recomputed" in row for row in rows)
    display_page(rows)
    assert json.loads(by_position[4]["recomputed"]) == roll()["result"]
    assert str(2**63) in by_position[5]["record"]
    repeated = json.dumps([roll()]).replace('"seed": 1', '"seed": 0, "seed": 1')
    rows, issues = decode("roll_witness", repeated.encode())
    assert issues and not any(row["status"] == "match" for row in rows)
    rows, issues = decode("proposal_witness", b'{"one":{},"one":{},"two":null}')
    assert issues
    with pytest.raises(ValueError):
        decode("roll_witness", b"{")


def test_malformed_projection_fields_leave_other_decisions_readable():
    cases = proposals()
    decision = cases["scene-2"]
    for i, value in enumerate(({"roll_id": False}, {"line_intent": -1}, {"line_intent": "bad"},
                               {"result": {}}, {"result": {"seed": True}})):
        cases[f"bad-{i}"] = dict(decision, id=f"bad-{i}", status="superseded",
                                 resolution={**decision["resolution"], **value})
    del decision["resolution"]["roll_id"]  # interrupted before V1 wrote its projection
    rows, issues = decode("proposal_witness", json.dumps(cases).encode())
    assert len(issues) == 5
    assert tuple(row["status"] for row in rows) == STATES + ("unavailable",) * 5


def test_pages_and_damaged_or_held_edition(tmp_path, monkeypatch):
    env = library(tmp_path)
    with closing(env.store):
        saved = [roll(i) for i in range(1, 23)]
        saved[1]["result"]["total"] = 99
        write(env.v1, ROLLS, json.dumps(saved))
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root) as device:
        api = AppApi(device.api)
        args = {**ARGS, "kind": "rolls", "offset": 20}
        page = api.call(READ, args)
        assert [r["id"] for r in page["rows"]] == ["r2", "r1"]
        assert json.loads(page["rows"][0]["recomputed"])["total"] == 2
        args["edition"] = page["selected"]
        with monkeypatch.context() as m:
            m.setattr("grimoire.import_v1.story_ledgers.held", lambda store, path: True)
            with pytest.raises(ApiRefused):
                api.call(READ, args)
    root.joinpath(*address_parts(SourceRef.parse(page["selected"]))).write_bytes(b"broken")
    with Device(root) as device:
        with pytest.raises(ApiRefused):
            AppApi(device.api).call(DOWNLOAD, args)


def test_selection_and_no_implicit_actor_evidence(tmp_path):
    env = library(tmp_path)
    with closing(env.store):
        for path in (CAMPAIGN + "/appearances.json", "worlds/saltmarch/characters/mara/default.json"):
            subset = env.plan(replace(Selection.proposed(env.manifest), skip=frozenset({f"v1:{ARCHIVE}:{path}"})))
            for name in (ROLLS, PROPOSALS):
                assert all(u["status"] == "pending" for u in subset.review()["file_coverage"][name]["uses"])
                if path.endswith("/appearances.json"):
                    witness, = [s for s in subset.review()["mapping"]["instruction_sources"] if s["path"] == name]
                    assert witness["response_only"] and witness["status"] == "verified_original"
                    assert "responses.activate" in witness["consumers"]
                    assert witness["ref"] in subset.preview()["/".join(address_parts(V1_CHAT))].decode()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, [say("The bell."), say("The harbor.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        device("post", chat=chat, text="When?")
        device("generate", chat=chat, director=True, speakers=[str(MARA)])
        assert len(prompts(device)) == 2 and all(PRIVATE not in p for p in prompts(device))


def test_appearance_skip_preserves_response_safety_and_replay(tmp_path, tagged):  # noqa: F811
    from test_v1_replay_release import _proposal_replay

    env = Env(tmp_path)
    with closing(env.store):
        _proposal_replay(tagged, env, "resolved")
        env.rescan()
        skip = frozenset({f"v1:{ARCHIVE}:{CAMPAIGN}/appearances.json"})
        selection = replace(Selection.proposed(env.manifest), skip=skip)
        choice, = env.plan(selection).review()["replay_candidates"]
        env.plan(replace(selection, replay_bindings=(choice,))).apply()
        for kind in ("rolls", "proposals"):
            assert not view(env.store, OWNER, ScopeRef(CAMPAIGN_ID), kind, None, "", "all", 0)["editions"]


def test_large_witness_fails_closed_but_alias_does_not_block_sibling(tmp_path, monkeypatch):
    from grimoire.migrate_v1._fs import Snapshot, TooLarge

    env = library(tmp_path)
    read = Snapshot.read

    def capped(snapshot, path):
        if path.lower() == ROLLS.lower():
            raise TooLarge(path)
        return read(snapshot, path)

    with closing(env.store):
        monkeypatch.setattr(Snapshot, "read", capped)
        with pytest.raises(ImportRefused, match="verification limit"):
            env.plan()
        alias = CAMPAIGN + "/ROLLS.JSON"
        (env.v1 / ROLLS).rename(env.v1 / alias)
        env.rescan()
        monkeypatch.setattr("grimoire.import_v1._instruction_sources.literal_file_spelling", lambda *args: True)
        review = env.plan().review()
        assert {"legacy_id": f"v1:{ARCHIVE}:{alias}", "reason": "story_file_too_large"} in review["unresolved"]
        assert all(u["status"] == "pending" for u in review["file_coverage"][alias]["uses"])
        assert review["file_coverage"][PROPOSALS]["uses"][0]["status"] == "planned"


def test_alias_is_history_only(tmp_path):
    env = Env(tmp_path)
    with closing(env.store):
        env.plan().apply()
        before = env.store.read(V1_CHAT).etag
        alias = CAMPAIGN + "/ROLLS.JSON"
        write(env.v1, alias, json.dumps([roll()]))
        env.rescan()
        skipped = env.plan(replace(Selection.proposed(env.manifest),
                                   skip=frozenset({f"v1:{ARCHIVE}:{ROLLS}"})))
        assert not any(s["path"] == alias for s in skipped.review()["mapping"].get("instruction_sources", ()))
        plan = env.plan()
        aliases = [s for s in plan.review()["mapping"].get("instruction_sources", ()) if s["path"] == alias]
        assert bool(aliases) == (env.v1 / ROLLS).exists()
        assert all("responses.activate" not in s["consumers"] for s in aliases)
        assert not plan.review().get("replay_candidates")
        plan.apply()
        assert env.store.read(V1_CHAT).etag == before


def test_roll_browser(tmp_path, browser):  # noqa: F811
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
        page.get_by_role("button", name="Roll history", exact=True).click()
        page.get_by_text("Replay matched", exact=True).wait_for()
        page.get_by_text(PRIVATE, exact=True).first.wait_for()
        assert page.evaluate("typeof window.rollSecret") == "undefined"
        with page.expect_download() as download:
            page.get_by_role("button", name="Download rolls.json").click()
        assert download.value.path().read_bytes() == (env.v1 / ROLLS).read_bytes()
        page.get_by_role("button", name="Roll proposals", exact=True).click()
        page.locator("li strong", has_text="resolved").first.wait_for()
        page.close()
