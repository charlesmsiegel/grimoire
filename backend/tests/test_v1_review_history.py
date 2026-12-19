"""Private campaign decisions and V1 recovery markers, opened as history only."""
import base64
import json
from contextlib import closing
from dataclasses import replace

import pytest

from grimoire.app.appapi import AppApi
from grimoire.core.identity import SourceRef
from grimoire.import_v1 import Selection
from grimoire.import_v1.review_history import ATTEMPTS as SENDS, CANDIDATES, COMMITS as SAVES, capture, decode
from grimoire.scene_material import read_file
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

COMMITS, ATTEMPTS, CACHE = (CAMPAIGN + "/" + name + ".json" for name in
                            ("commits", "attempts", "continuity_candidates"))
FILES = {"commits": COMMITS, "attempts": ATTEMPTS, "continuity_candidates": CACHE}
PORTABLE = "chronicle.imported_story_portable"
PRIVATE = "<script>window.leak=1</script> Quiet signal"
MARK = "LOCAL_ONLY_TEST_MARKER"


def findings():
    trace = {"version": 1, "run": "first", "task": "compare", "mode": "review", "model": "demo",
             "started": "then", "outcome": "complete", "limit": "", "inspected": ["scene:" + SID],
             "steps": [{"turn": 1, "tool": "search_history", "args": {"query": "harbor", "max": None},
                        "result": {"ok": True, "refs": [], "chars": 2, "truncated": False}},
                       {"turn": 2, "tool": "decide", "args": {"question": "Done?", "options": ["yes", "no"]},
                        "result": {"ok": True, "refs": [], "chars": 2, "truncated": False}},
                       {"turn": 3, "tool": "propose", "args": {"decision": "close", "evidence_scenes": [SID]},
                        "result": {"ok": True, "refs": [], "chars": 0, "truncated": False}}],
             "final": {"decision": "close", "evidence_scenes": [SID]},
             "usage": {"model_turns": 3, "tool_calls": 3, "decisions": 1, "unpriced_calls": 1, "seconds": 0,
                       "cost": {"cost_usd": None, "estimated_usd": None, "modelled_usd": None}}}
    base = {"kind": "possible_thread_closure", "refs": ["thread:bell"], "created": "earlier",
            "fingerprint": "first", "signals": {"reason": "touched"},
            "proposal": {"reason": PRIVATE, "decision": "close", "evidence_scenes": [SID], "investigation": trace}}
    return {"version": 1, "questions": 2, "generated": "then", "generation": "g", "basis": {"embedding_space": MARK},
            "records": {"z": {**base, "dismissed": "previous"},
                        "a": {**base, "kind": "possible_relation", "refs": ["event:1", "commitment:ship"],
                              "signals": {"reason": "temporal", "in_days": 3}, "proposal": {"decision": "unrelated"}},
                        "x": {**base, "kind": "possible_duplicate", "refs": ["thread:a", "thread:b"],
                              "signals": {"shared_scenes": [SID], "title_exact": True}, "proposal": None},
                        "d": {**base, "kind": "possible_commitment_resolution", "refs": ["commitment:ship"],
                              "signals": {"reason": "overdue", "in_days": -1}, "proposal": None}}}


def account():
    source = {"store": MARK + "store", "campaign": MARK + "campaign", "world": MARK + "world", "layer": "world"}
    target = {"kind": "groups", "id": "harbor", "actor": "characters:mara", "token": MARK + "lease", "source": source,
              "copy_receipt": {"token": MARK, "source": source, "owned": dict(source, layer="campaign", world=None)}}
    undo = {"target": {"w": "membership", "token": MARK, "actor_world_root": MARK,
                       "scope": {"store_root": MARK, "campaign_root": MARK, "layer": "campaign"}}}
    progress = {"journalled": [{"label": PRIVATE, "undo": undo}], "membership_targets": {"1": target}}
    return {"v": 2, "tokens": {"old": {"done": False, "sid": SID, "progress": progress,
                                        "membership_targets": {"1": target}}}, "scenes": {SID: 2}}


def library(tmp_path, *, diagnostics=False):
    env = Env(tmp_path)
    cache = findings()
    if diagnostics:
        trace = cache["records"]["z"]["proposal"]["investigation"]
        trace["final"]["diagnostics"] = {"base_url": MARK}
        trace["steps"][0]["args"]["provider_config"] = MARK
    for path, data in [(CACHE, cache), (COMMITS, account()), (ATTEMPTS, {"scene:key:1": "then"})]:
        write(env.v1, path, json.dumps(data))
    env.rescan()
    return env


def test_tagged_records_and_disconnected_phone(tmp_path, tagged):  # noqa: F811
    env = library(tmp_path)
    with closing(env.store):
        expected = run_tagged(tagged, env, """
import json, sys
from grimoire.store import attempts, commits
from grimoire.store.continuity import candidates, pending
from grimoire.store.investigation import trace
cid = sys.argv[2]
commits.reserve(cid, "saving", "fp", "one")
commits.checkpoint(cid, "saving", {"notes": ["Step one"]})
commits.reserve(cid, "saved", "fp2", "two")
commits.record(cid, "saved", {"changes": ["Step two"]}, "fp2", "two")
attempts.remember(cid, "other", "sent")
attempts.forget(cid, "other", "sent")
rows = candidates.records(cid)
last = rows[-1]["proposal"]["investigation"]["steps"][-1]
assert last == trace.step(3, "propose", last["args"], ok=True)
print(json.dumps([commits._read(cid), attempts.retained(cid, "scene", "key:1"),
                  attempts.retained(cid, "other", "sent"), rows,
                  [[pending.model_only(row), pending.settled(row)] for row in rows]]))
""")
        env.rescan()
        before = tree_digest(env.v1)
        raw = (env.v1 / ATTEMPTS).read_bytes()
        plan = env.plan()
        report = plan.review()
        assert not set(FILES.values()).intersection(r["path"] for r in report["losses"])
        assert MARK not in json.dumps(report)
        assert report["provider_calls"] == 0
        plan.apply()
        for row in report["mapping"]["instruction_sources"]:
            if row["path"] in FILES.values():
                assert MARK.encode() not in read_file(env.store, SourceRef.parse(row["ref"]), OWNER)
        assert not env.plan().preview()
        assert tree_digest(env.v1) == before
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
        for kind, path in FILES.items():
            args = {**ARGS, "kind": kind}
            result = api.call(READ, args)
            assert MARK not in json.dumps(result) and not result["issues"]
            selected = {**args, "edition": result["selected"]}
            coverage = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": path})
            assert MARK not in json.dumps(coverage)
            uses = {u["operation"]: u["status"] for u in coverage["rows"][0]["uses"]}
            assert uses["browse_story_ledger"] == "verified" and "pending" in uses.values()
            portable = kind != "attempts"
            allowed, denied = (PORTABLE, DOWNLOAD) if portable else (DOWNLOAD, PORTABLE)
            assert uses["read_story_original"] == ("pending" if portable else "verified")
            if portable:
                assert uses["read_portable_history"] == "verified"
            saved = base64.b64decode(api.call(allowed, selected)["original"])
            assert MARK.encode() not in saved
            with pytest.raises(ApiRefused):
                api.call(denied, selected)
            for op in (allowed, READ):
                for extra in ({"audience": "table"}, {"campaign": "elsewhere"}, {"edition": "wrong"}):
                    with pytest.raises(ApiRefused):
                        api.call(op, {**selected, **extra})
            rows = result["rows"]
            if kind == "attempts":
                assert saved == raw
                for i, pair in enumerate([("scene", "key:1"), ("other", "sent")], 1):
                    page = api.call(READ, {**selected, "identity": pair[0], "attempt": pair[1],
                                           "query": "missing", "offset": 20})
                    assert page["recorded"] == expected[i] and not page["rows"]
            elif kind == "commits":
                tokens = {r["id"]: r for r in rows if r["status"] != "epoch"}
                for key in ("saving", "saved"):
                    assert json.loads(tokens[key]["detail"]) == expected[0]["tokens"][key]
                assert tokens["saving"]["status"] == "unfinished" and tokens["saved"]["status"] == "completed"
                assert "harbor" in tokens["old"]["detail"] and "world" in tokens["old"]["detail"]
                assert {r["id"]: int(r["epoch"]) for r in rows if r["status"] == "epoch"} == expected[0]["scenes"]
            else:
                assert [json.loads(r["detail"]) for r in rows] == expected[3]
                assert [[r["model_only"], r["settled"]] for r in rows] == expected[4]
                assert api.call(READ, {**args, "status": "dismissed"})["rows"][0]["id"] == "z"


@pytest.mark.parametrize("field,extra", [
    ("final", {"diagnostics": {"base_url": MARK}}), ("final", {"reason": [MARK]}),
    ("final", {"evidence_scenes": [{"local": MARK}]}), ("args", {"provider_config": MARK}),
    ("args", {"query": [MARK]}), ("args", {"max": MARK}), ("args", {"scene": MARK}),
])
def test_unrecognized_trace_fields_do_not_travel(field, extra):
    data = findings()
    trace = data["records"]["z"]["proposal"]["investigation"]
    (trace["final"] if field == "final" else trace["steps"][0]["args"]).update(extra)
    saved, subset = capture(CANDIDATES, json.dumps(data).encode())
    rows, issues = decode(CANDIDATES, saved, subset)
    assert subset and issues and MARK.encode() not in saved
    assert rows[-1]["reason"] == PRIVATE and "investigation" not in json.loads(rows[-1]["detail"])["proposal"]


def test_ambiguous_or_unsafe_input_never_grants_custody(tmp_path):
    env = library(tmp_path)
    with closing(env.store):
        write(env.v1, COMMITS, '{"t":{"done":false,"progress":{"journalled":[{"undo":{"target":{"token":"' +
              MARK + '","actor_world_root":"' + MARK + '"}}}]},"progress":{}}}')
        write(env.v1, ATTEMPTS, '{"api_key":"' + MARK + '"}')
        data = findings()
        data["records"]["bad"] = {"unknown": MARK}
        data["records"]["z"]["proposal"]["investigation"]["steps"][0]["args"]["api_key"] = MARK
        write(env.v1, CACHE, json.dumps(data))
        env.rescan()
        plan = env.plan()
        report = plan.review()
        assert set(FILES.values()) <= {r["path"] for r in report["losses"]}
        assert MARK not in json.dumps(report)
        plan.apply()
        sources = [s for s in report["mapping"].get("instruction_sources", ()) if s["path"] in FILES.values()]
        assert [s["path"] for s in sources] == [CACHE]
        assert MARK.encode() not in read_file(env.store, SourceRef.parse(sources[0]["ref"]), OWNER)
        root = env.store.root
    secure(root)
    with Device(root) as device:
        api = AppApi(device.api)
        for kind in ("commits", "attempts"):
            args = {**ARGS, "kind": kind}
            assert not api.call(READ, args)["editions"]
            for op in (DOWNLOAD, PORTABLE):
                with pytest.raises(ApiRefused):
                    api.call(op, {**args, "edition": sources[0]["ref"]})
        result = api.call(READ, {**ARGS, "kind": "continuity_candidates"})
        assert result["issues"] and any(r["id"] == "a" for r in result["rows"])


def test_scope_case_legacy_accounts_and_no_prompt_use(tmp_path):
    env = library(tmp_path)
    with closing(env.store):
        legacy = {k: {"done": False, "progress": {"memo": PRIVATE}} for k in ("v", "tokens", "scenes")}
        alias = CAMPAIGN + "/ATTEMPTS.JSON"
        (env.v1 / ATTEMPTS).rename(env.v1 / alias)
        write(env.v1, COMMITS, json.dumps(legacy))
        env.rescan()

        def retained(path):
            selected = replace(Selection.proposed(env.manifest), skip=frozenset({f"v1:{ARCHIVE}:{path}"}))
            return {s["path"] for s in env.plan(selected).review()["mapping"].get("instruction_sources", ())}

        for path in ("worlds/saltmarch/groups/dock.md", CAMPAIGN + "/events.json", CAMPAIGN + "/commitments.json",
                     CAMPAIGN + "/appearances.json", CAMPAIGN + "/scenes/" + SID + ".md"):
            assert not {CACHE, COMMITS}.intersection(retained(path))
        assert {CACHE, COMMITS} <= retained("campaigns/another/events.json")
        assert alias not in retained(ATTEMPTS)
        plan = env.plan()
        rows = {s["path"]: s for s in plan.review()["mapping"]["instruction_sources"]}
        assert (alias in rows) == (env.v1 / ATTEMPTS).exists()
        plan.apply()
        root = env.store.root
    secure(root)
    with Device(root, [say("The bell."), say("The harbor.")]) as device:
        api = AppApi(device.api)
        result = api.call(READ, {**ARGS, "kind": "commits"})
        assert {r["id"] for r in result["rows"]} == set(legacy) and not result["issues"]
        original = api.call(DOWNLOAD, {**ARGS, "kind": "commits", "edition": result["selected"]})
        assert json.loads(base64.b64decode(original["original"])) == legacy
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        device("post", chat=chat, text="When?")
        device("generate", chat=chat, director=True, speakers=[str(MARA)])
        assert len(prompts(device)) == 2 and all(PRIVATE not in p for p in prompts(device))


def test_strict_account_and_legacy_ids():
    broken = account()
    broken["tokens"]["old"]["membership_targets"]["1"]["source"]["world"] = None
    broken["tokens"]["valid"] = {"done": True}
    saved, subset = capture(SAVES, json.dumps(broken).encode())
    rows, issues = decode(SAVES, saved, subset)
    assert subset and issues and {r["status"] for r in rows} == {"unverified"}
    assert "valid" in {r["id"] for r in rows} and MARK.encode() not in saved
    for bad in (b"{", b'{"v":true}', b'{"v":2,"tokens":{}}', b'{"t":{"done":false,"done":true}}'):
        with pytest.raises(ValueError):
            capture(SAVES, bad)
    markers = {f"scene:{n}:": "then" for n in range(501)}
    saved, subset = capture(SENDS, json.dumps(markers).encode())
    rows, issues = decode(SENDS, saved, subset)
    assert len(rows) == 501 and not issues and not subset


def test_declining_related_history_also_excludes_its_checkpoint(tmp_path):
    env = library(tmp_path)
    with closing(env.store):
        data = account()
        data["tokens"]["old"]["progress"]["relationships"] = [{"before": "hidden checkpoint value"}]
        write(env.v1, COMMITS, json.dumps(data))
        env.rescan()
        for filename in ("relationship_history.json", "APPEARANCES.JSON", f"scenes/{SID}.MD", "provenance.json"):
            skip = frozenset({f"v1:{ARCHIVE}:{CAMPAIGN}/{filename}"})
            plan = env.plan(replace(Selection.proposed(env.manifest), skip=skip))
            report = plan.review()
            assert not any(r["path"] == COMMITS for r in report["mapping"].get("instruction_sources", ()))
            assert "hidden checkpoint value" not in json.dumps(report)


def test_damaged_projection_and_held_account(tmp_path, monkeypatch):
    env = library(tmp_path)
    with closing(env.store):
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root) as device:
        api = AppApi(device.api)
        args = {**ARGS, "kind": "commits"}
        ref = api.call(READ, args)["selected"]
        with monkeypatch.context() as m:
            m.setattr("grimoire.import_v1.story_ledgers.held", lambda *_: True)
            with pytest.raises(ApiRefused):
                api.call(PORTABLE, {**args, "edition": ref})
    root.joinpath(*address_parts(SourceRef.parse(ref))).write_bytes(b"broken")
    with Device(root) as device:
        with pytest.raises(ApiRefused):
            AppApi(device.api).call(READ, args)


def test_review_history_browser(tmp_path, browser):  # noqa: F811
    env = library(tmp_path, diagnostics=True)
    with closing(env.store):
        plan = env.plan()
        report = plan.review()
        assert CACHE in {r["path"] for r in report["losses"]} and MARK not in json.dumps(report)
        plan.apply()
        ref = next(s["ref"] for s in report["mapping"]["instruction_sources"] if s["path"] == CACHE)
        root = env.store.root
    secure(root)
    phone = phone_library(tmp_path / "phone")
    pair_devices(root, phone)
    with Device(root) as sender, serving(sender) as service:
        with Device(phone, peers={DESKTOP: service.address}) as receiver:
            assert receiver("sync", peer=DESKTOP)["status"] == "synced"
    assert MARK.encode() not in phone.joinpath(*address_parts(SourceRef.parse(ref))).read_bytes()
    with serve(phone) as url:
        page = browser.new_page()
        page.goto(url)
        page.get_by_role("heading", name="Your characters").wait_for()
        page.evaluate("(id) => location.hash = '#/chronicle/' + id", CAMPAIGN_ID)
        page.get_by_text("Director view", exact=True).click()
        page.get_by_text("Imported V1 planning and campaign history", exact=True).click()
        page.get_by_role("button", name="Continuity suggestions", exact=True).click()
        page.get_by_text(PRIVATE, exact=True).first.wait_for()
        assert page.evaluate("typeof window.leak") == "undefined"
        with page.expect_download() as download:
            page.get_by_role("button", name="Download portable history").click()
        assert MARK.encode() not in download.value.path().read_bytes()
        page.get_by_role("button", name="Chronicle saves", exact=True).click()
        page.get_by_text("Unfinished save", exact=True).wait_for()
        page.get_by_role("button", name="Retained sends", exact=True).click()
        page.get_by_label("Scene identity").fill("scene")
        page.get_by_label("Attempt ID").fill("key:1")
        page.get_by_role("button", name="Check retained send").click()
        page.get_by_text("Recorded at export", exact=True).wait_for()
        page.close()
