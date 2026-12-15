"""Exercise the released cut-and-stage workflow and V2's normal story readers."""
from base64 import b64decode, b64encode
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import re
import subprocess
import zipfile

import pytest

from grimoire.app.appapi import AppApi
from grimoire.core.identity import ScopeRef, SourceRef
from grimoire.import_v1 import ImportRefused, Selection, plan_import, read_receipts
from grimoire.import_v1.catalog import Catalog
from grimoire.import_v1.history_knowledge import dispatch_guard, guard_basis
from grimoire.import_v1.replay_archive import address, coordinates, read_replay
from grimoire.import_v1.replay_safety import dispatch_basis
from grimoire.peersync import resolve_conflict
from grimoire.scene_material import SourceFile, file_descriptors
from grimoire.store import LibraryStore, PendingRecovery, etag
from grimoire.store.layout import address_parts, definition_parts, manifest_parts
from grimoire.sync import DismissRefused, dismiss
from grimoire.textapi import ApiRefused
from image_fixtures import handle
from import_fixtures import ARCHIVE, CAMPAIGN_ID, Env
from scene_fixtures import MARA, V1_CHAT, say, secure
from review_fixtures import Desk, secured
from store_helpers import OWNER
from test_v1_catalog_browser import browser, page_at, serve  # noqa: F401
from test_v1_play_state_wire import prompts, scenario
from test_v1_portrayal_previous_client import run_previous
from test_v1_portrayal_release import run_tagged, tagged  # noqa: F401
from textapi_fixtures import DESKTOP, PHONE, Device, pair_devices, phone_library, serving
from v1_fixture import CAMPAIGN, SID, tree_digest, write


DIRECTOR = {"campaign": CAMPAIGN_ID, "audience": "director"}
REPLAY = f"{CAMPAIGN}/replay.json"
SCENE = f"{CAMPAIGN}/scenes/{SID}.md"
ACCEPTED = "The accepted bell rang."
STAGED = "The original second plea."
HELD = "The held answer under glass."
WAITING = "A waiting replacement beyond the gate."
PRECEDING_V2 = "4ea35c4e977ee75fe165c33d072f8bc74426573b"
PRE_ATTESTATION_WRITER = "b13fba895fc6bae827b6a0867862d9a34831524b"


@pytest.fixture(scope="module")
def preceding(tmp_path_factory):
    return _v2_build(tmp_path_factory, PRECEDING_V2, "before-replay")


@pytest.fixture(scope="module")
def previous_receipt_writer(tmp_path_factory):
    return _v2_build(tmp_path_factory, PRE_ATTESTATION_WRITER, "before-attestation")


def _v2_build(tmp_path_factory, revision, label):
    repo = Path(__file__).resolve().parents[2]
    if subprocess.run(["git", "cat-file", "-e", revision + "^{commit}"], cwd=repo,
                      capture_output=True).returncode:
        if os.environ.get("GRIMOIRE_REQUIRE_RELEASED_READER") == "1":
            pytest.fail("The preceding integrated V2 reader is required.")
        pytest.skip("The preceding integrated V2 commit is unavailable in this checkout.")
    root = tmp_path_factory.mktemp(label)
    raw = subprocess.check_output(["git", "archive", "--format=zip", revision, "--", "backend/src/grimoire"], cwd=repo)
    with zipfile.ZipFile(io.BytesIO(raw)) as bundle:
        bundle.extractall(root)
    return root


def _released_replay(tagged, env, *, unkeyed=False):
    return run_tagged(tagged, env, f"unkeyed = {unkeyed!r}\n" + """
import json, sys
from grimoire.store import replay, scenes

cid = sys.argv[2]
sid = "001--the-tide-comes-in"
cut = len(scenes.read_scene(cid, sid)["messages"])
scenes.append_reply(cid, sid, [{"speaker": "Mara", "content": "The first original."}])
scenes.append_message(cid, sid, "user", "The original second plea.")
scenes.append_reply(cid, sid, [{"speaker": "Mara", "content": "A hidden kept line.", "excluded": True}])
scenes.append_reply(cid, sid, [{"speaker": "Mara", "content": "The held answer under glass."}])
if unkeyed:
    from grimoire.store.frontmatter import dump_frontmatter, parse_frontmatter
    from grimoire.store.scenes.paths import _scene_path
    from grimoire.store.scenes.serialize import _serialize_messages

    path = _scene_path(cid, sid)
    metadata, _ = parse_frontmatter(path.read_text(encoding="utf-8"))
    messages = scenes.read_scene(cid, sid)["messages"]
    for message in messages:
        if message["content"] in ("The original second plea.", "A hidden kept line."):
            if unkeyed == "invalid":
                message["post_id"] = "old invalid identity"
            else:
                message.pop("post_id")
    path.write_text(dump_frontmatter(metadata, _serialize_messages(messages)), encoding="utf-8")
replay.begin(cid, sid, cut)
replay.stage(cid)
scenes.append_reply(cid, sid, [{"speaker": "Mara", "content": "The accepted bell rang."}])
replay.accept(cid)
replay.stage(cid)
scenes.append_reply(cid, sid, [{"speaker": "Mara", "content": "A waiting replacement beyond the gate."}])
print(json.dumps({"state": replay.state(cid), "record": replay.read(cid), "held": replay.held(cid, sid),
                  "landed": len(scenes.read_scene(cid, sid)["messages"]),
                  "staged_post_id": next(message["post_id"] for message in scenes.read_scene(cid, sid)["messages"]
                                         if message["content"] == "The original second plea.")}))
""")


@pytest.mark.parametrize("unkeyed", [False, True, "invalid"])
def test_director_can_read_released_replay_while_ordinary_history_withholds_unproven_slots(tmp_path, tagged, unkeyed):
    env = Env(tmp_path)
    with closing(env.store):
        released = _released_replay(tagged, env, unkeyed=unkeyed)
        original = (env.v1 / REPLAY).read_bytes()
        state, recorded = released["state"], released["record"]
        assert state["pending"] and state["staged"] and state["done"] == 1 and state["turns_left"] == 1
        assert recorded["cut"] < recorded["mark"] < released["landed"]
        assert [step["kind"] for step in recorded["steps"]] == ["generation", "verbatim", "kept", "generation"]
        staged = recorded["steps"][1]["messages"][0]
        if unkeyed == "invalid":
            assert staged["post_id"] == "old invalid identity"
        else:
            assert staged.get("post_id") == (None if unkeyed else released["staged_post_id"])
        assert re.fullmatch(r"[0-9a-f]{32}", released["staged_post_id"])
        assert [message["content"] for message in released["held"]] == [
            STAGED, "A hidden kept line.", HELD,
        ]
        env.rescan()
        before = tree_digest(env.v1)
        plan = env.plan()
        offered, = plan.review()["replay_candidates"]
        assert offered["scene_path"] == SCENE
        offline = env.v1.rename(tmp_path / "offline")
        plan.apply()
        assert tree_digest(offline) == before
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        history = app.call("forks.imported_replay", DIRECTOR)
        assert history["available"] and history["binding"] is None
        edition = SourceRef.parse(history["selected"])
        with pytest.raises(ApiRefused) as generic_read:
            app.call("sources.read", {"ref": str(edition)})
        assert generic_read.value.reason == "history_attachment"
        assert app.call("sources.catalog", {"source": edition.source})["entries"] == []
        assert history["summary"] == {**state, "pending": None, "gone": None}
        assert [row["original"]["content"] for row in history["rows"] if "original" in row] == [
            "The first original.", STAGED, "A hidden kept line.", HELD,
        ]
        original_request = {**DIRECTOR, "path": history["file"]["path"], "sha256": history["file"]["sha256"]}
        assert b64decode(app.call("forks.imported_replay_original", original_request)["data"]) == original
        assert all(row["path"] != REPLAY for row in device("responses.sources", chat=str(V1_CHAT))["files"])
        ordinary = device("history.page", chat=str(V1_CHAT))
        assert all(text not in str(ordinary) for text in (ACCEPTED, STAGED, WAITING, HELD))
        assert device("open", chat=str(V1_CHAT))["recovered_history"]["original_requires_director"]
        for request in ({}, {"audience": "table"}):
            with pytest.raises(ApiRefused, match="Director history"):
                device("history.original", chat=str(V1_CHAT), **request)
        exact = device("history.original", chat=str(V1_CHAT), audience="director")
        assert b64decode(exact["data"]) == (offline / SCENE).read_bytes()
        with pytest.raises(ApiRefused, match="director"):
            app.call("forks.imported_replay", {**DIRECTOR, "audience": "table"})


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16"])
def test_release_unreadable_replay_preserves_exact_bytes_without_ordinary_admission(tmp_path, tagged, encoding):
    env = Env(tmp_path)
    with closing(env.store):
        _released_replay(tagged, env)
        file = env.v1 / REPLAY
        original = file.read_text(encoding="utf-8").encode(encoding)
        file.write_bytes(original)
        state = run_tagged(tagged, env, """
import json, sys
from grimoire.store import replay
try:
    print(json.dumps(replay.state(sys.argv[2])))
except UnicodeError:
    print(json.dumps(None))
""")
        assert state is None
        env.rescan()
        plan = env.plan()
        review = plan.review()
        assert review["replay_candidates"] == []
        assert any(row["reason"] == "replay_archive_unavailable" for row in review["unresolved"])
        before = tree_digest(env.v1)
        offline = env.v1.rename(tmp_path / "offline")
        plan.apply()
        assert tree_digest(offline) == before
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        assert not api.call("forks.imported_replay", DIRECTOR)["available"]
        assert device("history.page", chat=str(V1_CHAT))["posts"] == []
        item, = api.call("forks.imported_replay_original", DIRECTOR)["files"]
        assert item["path"] == REPLAY and item["sha256"] == sha256(original).hexdigest()
        request = {**DIRECTOR, "path": REPLAY, "sha256": item["sha256"]}
        assert b64decode(api.call("forks.imported_replay_original", request)["data"]) == original


def test_browser_steps_and_selected_editions_identify_the_matching_exact_original(tmp_path, tagged, browser):
    env = Env(tmp_path)
    first_text = "The earlier staged reply."
    second_text = "The later staged reply."
    originals = {}
    with closing(env.store):
        _released_replay(tagged, env)
        file = env.v1 / REPLAY
        payload = json.loads(file.read_bytes())
        generation = payload["steps"][0]["gen"]
        for text in (first_text, second_text):
            payload["steps"][0]["messages"][0]["content"] = text
            originals[text] = json.dumps(payload).encode("utf-8")
            file.write_bytes(originals[text])
            env.rescan()
            env.plan().apply()
        root = env.store.root
        chunks = {}
        for edition_text, raw in originals.items():
            source = SourceFile(ARCHIVE, str(ScopeRef(CAMPAIGN_ID)), REPLAY, "replay_source", sha256(raw).hexdigest(), len(raw))
            part, = file_descriptors(source.pin, env.store.check_definition(source.pin).envelope)
            chunks[edition_text] = root.joinpath(*definition_parts(SourceRef.parse(part["ref"])))
        env.v1.rename(tmp_path / "offline")
    secure(root)
    earlier_chunk = chunks[first_text].rename(tmp_path / "held-original.json")
    with serve(root) as url:
        page = page_at(browser, url)
        try:
            page.evaluate("""
                const read = window.fetch.bind(window);
                let held = false;
                window.fetch = async (...args) => {
                    const response = await read(...args);
                    if (!held && response.url.endsWith("/api/forks.imported_replay_original")) {
                        held = true;
                        const body = await response.clone().json();
                        window.heldReplayDigests = body.files.map(file => file.sha256);
                        await new Promise(resolve => {
                            window.releaseReplayOriginals = resolve;
                            document.documentElement.setAttribute("data-replay-originals-held", "");
                        });
                        const json = response.json.bind(response);
                        response.json = async () => {
                            const body = await json();
                            setTimeout(() => document.documentElement.setAttribute("data-replay-originals-read", ""), 0);
                            return body;
                        };
                    }
                    return response;
                };
            """)
            page.evaluate(f"location.hash = '#/forks/{CAMPAIGN_ID}?audience=director'")
            panel = page.get_by_text("V1 replay history", exact=True)
            panel.click()
            page.locator("html[data-replay-originals-held]").wait_for(state="attached")
            assert page.evaluate("window.heldReplayDigests") == [sha256(originals[second_text]).hexdigest()]
            earlier_chunk.rename(chunks[first_text])
            earlier = page.get_by_role("button", name="Open replay edition 1", exact=True)
            earlier.click()
            page.get_by_role("button", name="Open replay edition 1", pressed=True, exact=True).wait_for()
            panel.click()
            panel.click()
            selected = page.get_by_role("button", name="Download original for this replay edition", exact=True)
            with page.expect_download() as saved:
                selected.click()
            assert saved.value.path().read_bytes() == originals[first_text]
            page.evaluate("window.releaseReplayOriginals()")
            page.locator("html[data-replay-originals-read]").wait_for(state="attached")
            with page.expect_download() as saved:
                selected.click(timeout=3000)
            assert saved.value.path().read_bytes() == originals[first_text]
            for index, text in enumerate((first_text, second_text), 1):
                page.get_by_role("button", name=f"Open replay edition {index}", exact=True).click()
                page.get_by_role("button", name=f"Open replay edition {index}", pressed=True, exact=True).wait_for()
                step = page.locator("summary").filter(has_text=re.compile(rf"^Step 1 · .*V1 generation group {generation}")).first
                step.click()
                page.get_by_text(text, exact=True).wait_for()
                button = page.get_by_role("button", name="Download original for this replay edition", exact=True)
                with page.expect_download() as saved:
                    button.click()
                assert saved.value.path().read_bytes() == originals[text]

            chunks[second_text].unlink()

            page.reload()
            page.get_by_text("V1 replay history", exact=True).click()
            page.get_by_role("button", name="Open replay edition 2", pressed=True, exact=True).wait_for()
            unavailable = page.get_by_text("The original for this replay edition is unavailable.", exact=True)
            unavailable.wait_for()
            selected = page.get_by_role("button", name="Download original for this replay edition", exact=True)
            assert not selected.is_visible()
            with page.expect_download() as remaining:
                page.get_by_role("button", name="Download another replay original", exact=True).click()
            assert remaining.value.path().read_bytes() == originals[first_text]

            page.get_by_role("button", name="Open replay edition 1", exact=True).click()
            page.get_by_role("button", name="Open replay edition 1", pressed=True, exact=True).wait_for()
            assert not unavailable.is_visible()
            with page.expect_download() as remaining:
                selected.click()
            assert remaining.value.path().read_bytes() == originals[first_text]
        finally:
            page.evaluate("window.releaseReplayOriginals?.()")
            page.close()


def test_approved_empty_replay_prefix_is_distinct_from_missing_review(tmp_path, tagged):
    env = Env(tmp_path)
    with closing(env.store):
        oracle = run_tagged(tagged, env, """
import json, sys
from grimoire.store import replay, scenes
cid, sid = sys.argv[2], "001--the-tide-comes-in"
replay.begin(cid, sid, 0)
replay.stage(cid)
scenes.append_reply(cid, sid, [{"speaker": "Mara", "content": "The first reply is still waiting."}])
print(json.dumps({"mark": replay.read(cid)["mark"], "pending": replay.state(cid)["pending"]}))
""")
        assert oracle == {"pending": True, "mark": 0}
        env.rescan()
        choice, = env.plan().review()["replay_candidates"]
        selection = replace(Selection.proposed(env.manifest), replay_bindings=(choice,))
        env.plan(selection).apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        view = AppApi(device.api).call("forks.imported_replay", DIRECTOR)
        assert view["binding"]["chat"] == str(V1_CHAT) and view["counts"]["mark"] == 0
        ordinary = device("history.page", chat=str(V1_CHAT))
        assert ordinary["posts"] == [] and not ordinary.get("replay_review_required")


def test_import_page_assigns_replay_and_director_downloads_both_originals(tmp_path, tagged, browser):  # noqa: F811
    env = Env(tmp_path)
    with closing(env.store):
        released = _released_replay(tagged, env)
        provisional = "I wait for them to answer."
        run_tagged(tagged, env, """
import json, sys
from grimoire.store import scenes
scenes.append_message(sys.argv[2], %r, "user", %r)
print(json.dumps(True))
""" % (SID, provisional))
        write(env.v1, f"{CAMPAIGN}/authors_notes.json", json.dumps({
            "campaign": {"text": "A note on even turns only.", "depth": 0, "every": 2},
            "scenes": {"00000000000000000000000000000001": {
                "text": "A note on every third turn.", "depth": 0, "every": 3,
            }},
        }))
        source = {path: (env.v1 / path).read_bytes() for path in (REPLAY, SCENE)}
        before = tree_digest(env.v1)
        root = env.store.root
    secure(root)
    with serve(root) as url:
        page = page_at(browser, url)
        try:
            page.get_by_label("Grimoire 0.2.1 library folder", exact=True).fill(str(env.v1))
            page.get_by_role("button", name="Scan library", exact=True).click()
            page.get_by_role("checkbox", name=re.compile(CAMPAIGN_ID)).check()
            page.get_by_role("button", name="Preview import", exact=True).click()
            page.get_by_role("button", name=f"Use {SCENE} for this replay", exact=True).click()
            page.get_by_text(f"{SCENE} is assigned in this preview.", exact=True).wait_for()
            offline = env.v1.rename(tmp_path / "offline")
            page.get_by_role("button", name="Approve and write").click()
            page.get_by_role("dialog").get_by_role("button", name=re.compile("^Write ")).click()
            page.get_by_role("heading", name="Import report: fixture, run 1").wait_for()
            page.evaluate(f"location.hash = '#/forks/{CAMPAIGN_ID}?audience=director'")
            original_lists = []
            page.route("**/api/forks.imported_replay_original", lambda route: original_lists.append(route), times=1)
            page.get_by_text("V1 replay history", exact=True).click()
            page.get_by_text("Scene has unaccepted posts", exact=False).wait_for()
            page.locator("summary").filter(has_text=re.compile("^Step 2 ·")).click()
            page.get_by_text(re.compile("^Step 2, message 1 · .* · Staged original$")).wait_for()
            page.get_by_text(STAGED, exact=True).wait_for()
            page.locator("summary").filter(has_text=re.compile("^Step 3 ·")).click()
            page.get_by_text("Step 3, message 1 · Mara · hidden in V1 · Staged original", exact=True).wait_for()
            page.get_by_text("A hidden kept line.", exact=True).wait_for()
            page.locator("summary").filter(has_text=re.compile("^Step 4 ·")).click()
            page.get_by_text("Step 4, message 1 · Mara · Held original", exact=True).wait_for()
            page.get_by_text(HELD, exact=True).wait_for()
            unaccepted = page.get_by_text(re.compile("^Unaccepted scene post "))
            assert unaccepted.count() == 2
            unaccepted.nth(0).click()
            page.get_by_text(WAITING, exact=True).wait_for()
            unaccepted.nth(1).click()
            page.get_by_text(provisional, exact=True).wait_for()
            with page.expect_download() as scene_download:
                page.get_by_role("button", name="Download original scene", exact=True).click()
            assert scene_download.value.path().read_bytes() == source[SCENE]
            original_list, = original_lists
            original_list.continue_()
            with page.expect_download() as replay_download:
                page.get_by_role("button", name="Download original replay.json", exact=True).click()
            assert replay_download.value.path().read_bytes() == source[REPLAY]
            page.evaluate("chat => { location.hash = '#/chat/' + encodeURIComponent(chat) + '?history=1'; }", str(V1_CHAT))
            director_link = page.get_by_role("link", name="Director history", exact=True)
            director_link.wait_for()
            original_button = page.get_by_role("button", name="Save original Markdown", exact=True)
            assert not original_button.is_visible()
            director_link.click()
            with page.expect_download() as scene_download:
                original_button.click()
            assert scene_download.value.path().read_bytes() == source[SCENE]
        finally:
            page.close()
    assert tree_digest(offline) == before
    with Device(root, [say("The tide turns."), say("There is another bell.")]) as device:
        app = AppApi(device.api)
        replay = app.call("forks.imported_replay", DIRECTOR)
        assert replay["summary"] == released["state"] and replay["binding"]["chat"] == str(V1_CHAT)
        ordinary = device("history.page", chat=str(V1_CHAT))
        assert ordinary["posts"][-1]["text"] == ACCEPTED
        assert all(text not in str(ordinary) for text in (STAGED, WAITING, HELD, provisional, "A hidden kept line."))
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        device("post", chat=chat, text='"Who heard the bell?"')
        device("generate", chat=chat, director=True, speakers=[str(MARA)])
        actor, director = prompts(device)
        assert "You are Mara" in actor and "You are Mara" not in director
        assert ACCEPTED in actor and ACCEPTED in director
        assert all("A note on even turns only." in wire for wire in (actor, director))
        assert all(text not in wire for wire in (actor, director)
                   for text in (STAGED, WAITING, HELD, "A hidden kept line.", "A note on every third turn."))
        sent = len(prompts(device))
        with pytest.raises(ApiRefused, match="accepted V1 replay history"):
            device("responses.reroll", chat=chat, request_id="held", group="unverified", variant="a")
        assert len(prompts(device)) == sent


@pytest.mark.parametrize("unkeyed", [False, True])
@pytest.mark.parametrize("keep_minted", [False, True])
def test_still_held_posts_cannot_be_counted_in_the_accepted_prefix(tmp_path, tagged, unkeyed, keep_minted):
    env = Env(tmp_path)
    with closing(env.store):
        released = _released_replay(tagged, env, unkeyed=unkeyed)
        queue = released["record"]
        assert queue["staged"] and queue["done"]
        assert ("post_id" in queue["steps"][queue["done"]]["messages"][0]) is not unkeyed
        env.rescan()
        assert env.plan().review()["replay_candidates"]
        if not keep_minted:
            run_tagged(tagged, env, f"""
import json
from grimoire.store import scenes
from grimoire.store.frontmatter import dump_frontmatter, parse_frontmatter
from grimoire.store.scenes.paths import _scene_path
from grimoire.store.scenes.serialize import _serialize_messages
path = _scene_path({CAMPAIGN_ID!r}, {SID!r})
metadata, _ = parse_frontmatter(path.read_text(encoding="utf-8"))
messages = scenes.read_scene({CAMPAIGN_ID!r}, {SID!r})["messages"]
for message in messages:
    if message["content"] in ("The original second plea.", "A hidden kept line."):
        message.pop("post_id")
path.write_text(dump_frontmatter(metadata, _serialize_messages(messages)), encoding="utf-8")
print(json.dumps(True))
""")
        queue["mark"] += queue["staged"]
        queue.update(staged=0, staged_steps=0)
        write(env.v1, REPLAY, json.dumps(queue))
        env.rescan()
        plan = env.plan()
        assert not plan.review()["replay_candidates"]
        plan.apply()
        env.v1.rename(tmp_path / "offline")
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        assert not device("history.page", chat=str(V1_CHAT))["posts"]
        replay = AppApi(device.api).call("forks.imported_replay", DIRECTOR)
        assert replay["available"] and replay["binding"] is None
        assert STAGED in str(replay["rows"]) and HELD in str(replay["rows"])


@pytest.mark.parametrize("extension", ["oversized", "repeated_unknown"])
def test_queue_metadata_keeps_the_original_boundary_witness(tmp_path, tagged, extension):
    env = Env(tmp_path)

    def serialize(queue):
        body = json.dumps(queue)
        if extension == "repeated_unknown":
            body = body.replace('"DUPLICATE_SENTINEL"', '{"older":"x","older":"y"}')
        return body.encode()

    with closing(env.store):
        released = _released_replay(tagged, env)
        queue = released["record"]
        for step in queue["steps"][queue["done"]:queue["done"] + queue["staged_steps"]]:
            for message in step["messages"]:
                message["extension"] = "a" * 220_000 if extension == "oversized" else "DUPLICATE_SENTINEL"
        write(env.v1, REPLAY, serialize(queue))
        env.rescan()
        assert env.plan().review()["replay_candidates"]
        queue["mark"] += queue["staged"]
        queue.update(staged=0, staged_steps=0)
        raw = serialize(queue)
        write(env.v1, REPLAY, raw)
        env.rescan()
        plan = env.plan()
        assert not plan.review()["replay_candidates"]
        plan.apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        assert not device("history.page", chat=str(V1_CHAT))["posts"]
        api = AppApi(device.api)
        replay = api.call("forks.imported_replay", DIRECTOR)
        assert replay["available"] and replay["binding"] is None
        unplaced = next(row for row in replay["rows"] if row.get("original", {}).get("content") == STAGED)
        assert unplaced["metadata_in_original"] and "extension" not in unplaced["original"]
        request = {**DIRECTOR, "path": REPLAY, "sha256": sha256(raw).hexdigest()}
        head = api.call("forks.imported_replay_original", request)
        downloaded = b64decode(head["data"]) + b"".join(
            b64decode(api.call("forks.imported_replay_original", {**request, "page": page})["data"])
            for page in range(2, head["pages"] + 1)
        )
        assert downloaded == raw


def test_approved_boundary_survives_release_cancel_without_restore(tmp_path, tagged):
    env = Env(tmp_path)
    with closing(env.store):
        _released_replay(tagged, env)
        env.rescan()
        candidate, = env.plan().review()["replay_candidates"]
        selection = Selection.proposed(env.manifest)
        selection = Selection(selection.worlds, selection.campaigns, replay_bindings=(candidate,))
        env.plan(selection).apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        def approve(selection=None):
            return plan_import(device.api.store, env.v1, env.manifest, handle=device.table.owner, owner=OWNER,
                               selection=selection, home=env.home, environ={})

        unchanged = (env.v1 / SCENE).read_bytes()
        assert run_tagged(tagged, env, """
import json, sys
from grimoire.store import replay
replay.cancel(sys.argv[2], restore=False)
print(json.dumps(replay.state(sys.argv[2])))
""") is None
        assert (env.v1 / SCENE).read_bytes() == unchanged and not (env.v1 / REPLAY).exists()
        env.rescan()
        with pytest.raises(ImportRefused, match="assignment"):
            approve(selection)
        before = tree_digest(env.v1)
        approve().apply()
        assert tree_digest(env.v1) == before
        history = device("history.page", chat=str(V1_CHAT))
        assert history["posts"][-1]["text"] == ACCEPTED
        assert WAITING not in str(history) and STAGED not in str(history)
        assert AppApi(device.api).call("forks.imported_replay", DIRECTOR)["available"]


def test_upgrade_of_played_import_keeps_native_turns_and_preceding_client_refuses_protected_history(
        tmp_path, tagged, preceding):
    env = Env(tmp_path)
    with closing(env.store):
        _released_replay(tagged, env)
        env.rescan()
        folder = env.store.root
    original = tree_digest(env.v1)
    prepared = run_previous(preceding, env, """
import json, sys
from pathlib import Path
from grimoire.import_v1.catalog import Catalog
from grimoire.store import LibraryStore
from image_fixtures import handle
from store_helpers import OWNER
from scene_fixtures import say, secure
from textapi_fixtures import Device

root, home, source, archive, chat = sys.argv[1:]
with LibraryStore.open(Path(root)) as store:
    catalog = Catalog(store, home=Path(home), environ={})
    current = catalog.refresh(Path(source), archive)
    catalog.plan(archive, current["generation"], {"whole_library": True}, handle=handle(), owner=OWNER).apply()
secure(Path(root))
with Device(Path(root), [say("We held a second meeting.")]) as device:
    history = device("history.page", chat=chat)
    device("continue", chat=chat)
    device("post", chat=chat, text='"We meet again."')
    turn = device("generate", chat=chat)
    device("keep", chat=chat, take=1, turn=turn["state"]["open_turn"])
    print(json.dumps(history))
""", folder, env.home, env.v1, ARCHIVE, V1_CHAT)
    assert WAITING in str(prepared)
    with Device(folder, runtime=False) as device:
        store = device.api.store
        current_roster = store.read(V1_CHAT).record.payload["roster"]
        current_scope = store.read(ScopeRef(CAMPAIGN_ID)).record.payload
        paths = ["/".join(address_parts(ref)) for ref in store.campaign_turns(CAMPAIGN_ID).records]
        original_turns = {path: store.read_exact(path) for path in paths}
        rows = plan_import(store, env.v1, env.manifest, handle=device.table.owner, owner=OWNER,
                           home=env.home, environ={})
        choice, = rows.review()["replay_candidates"]
        selection = replace(Selection.proposed(env.manifest), replay_bindings=(choice,))
        plan_import(store, env.v1, env.manifest, handle=device.table.owner, owner=OWNER,
                    selection=selection, home=env.home, environ={}).apply()
        assert original_turns and {path: store.read_exact(path) for path in paths} == original_turns
        assert store.read(V1_CHAT).record.payload["roster"] == current_roster
        assert store.read(ScopeRef(CAMPAIGN_ID)).record.payload == current_scope
        protected = device("history.page", chat=str(V1_CHAT))
        assert ACCEPTED in str(protected) and all(text not in str(protected) for text in (STAGED, WAITING))
    assert tree_digest(env.v1) == original
    result = run_previous(preceding, env, """
import json, sys
from pathlib import Path
from grimoire.textapi import ApiRefused
from textapi_fixtures import Device

folder, chat = sys.argv[1:]
with Device(Path(folder), runtime=False) as device:
    results = {}
    for operation in ("scene", "history.page", "continue", "post"):
        try:
            answer = device(operation, chat=chat, **({"text": "Do not append."} if operation == "post" else {}))
        except ApiRefused as error:
            results[operation] = error.reason
        else:
            results[operation] = answer
    print(json.dumps(results))
""", folder, V1_CHAT)
    assert all(text not in str(result) for text in (STAGED, WAITING, ACCEPTED))
    assert isinstance(result["continue"], str) and isinstance(result["post"], str)


def test_cold_paired_device_reads_approved_prefix_with_independent_archive_and_exact_proofs(tmp_path, tagged):
    env = Env(tmp_path)
    with closing(env.store):
        _released_replay(tagged, env)
        env.rescan()
        original = (env.v1 / REPLAY).read_bytes()
        choice, = env.plan().review()["replay_candidates"]
        selection = replace(Selection.proposed(env.manifest), replay_bindings=(choice,))
        env.plan(selection).apply()
        env.v1.rename(tmp_path / "offline")
        folder = env.store.root
    secure(folder)
    phone = phone_library(tmp_path / "phone")
    pair_devices(folder, phone)
    with Device(folder, runtime=False) as desktop, serving(desktop) as peer:
        with Device(phone, peers={DESKTOP: peer.address}, runtime=False) as receiver:
            assert receiver("sync", peer=DESKTOP)["status"] == "synced"
    with Device(phone, runtime=False) as receiver:
        api = AppApi(receiver.api)
        store = receiver.api.store
        view = api.call("forks.imported_replay", DIRECTOR)
        assert view["binding"]["chat"] == str(V1_CHAT)
        assert receiver("history.page", chat=str(V1_CHAT))["posts"][-1]["text"] == ACCEPTED
        digest = sha256(original).hexdigest()
        request = {**DIRECTOR, "path": REPLAY, "sha256": digest}
        assert b64decode(api.call("forks.imported_replay_original", request)["data"]) == original
        scope = ScopeRef(CAMPAIGN_ID)
        pin = SourceFile(ARCHIVE, str(scope), REPLAY, "replay_source", digest, len(original)).pin
        part, = file_descriptors(pin, store.check_definition(pin).envelope)
        chunk = phone.joinpath(*definition_parts(SourceRef.parse(part["ref"])))
        raw = chunk.read_bytes()
        chunk.unlink()
        with pytest.raises(ApiRefused, match="original replay file"):
            api.call("forks.imported_replay_original", request)
        assert api.call("forks.imported_replay", DIRECTOR)["summary"] == view["summary"]
        assert receiver("history.page", chat=str(V1_CHAT))["posts"][-1]["text"] == ACCEPTED
        chunk.write_bytes(raw)
        transcript, = store.chat_transcript(V1_CHAT).records.keys()
        physical = phone.joinpath(*address_parts(transcript))
        native_bytes = physical.read_bytes()
        physical.unlink()
        with pytest.raises(ApiRefused, match="historical page"):
            receiver("history.page", chat=str(V1_CHAT))
        replay_only = api.call("forks.imported_replay", DIRECTOR)
        assert replay_only["available"] and replay_only["binding"] is None
        assert replay_only["scene_original"]["chat"] == str(V1_CHAT)
        assert b64decode(api.call("forks.imported_replay_original", request)["data"]) == original
        row, = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": REPLAY})["rows"]
        uses = {item["operation"]: item["status"] for item in row["uses"]}
        assert uses["use_replay_prefix"] == "unavailable" and uses["open_imported_replay"] == "verified"
        with pytest.raises(ApiRefused, match="Director history"):
            receiver("history.original", chat=str(V1_CHAT), audience="table")
        scene = receiver("history.original", chat=str(V1_CHAT), audience="director")
        assert b64decode(scene["data"]) == (tmp_path / "offline" / SCENE).read_bytes()
        physical.write_bytes(native_bytes)
        ref = address(coordinates(ARCHIVE, scope, CAMPAIGN_ID))
        manifest = store.read_source(ref.source).manifest
        identity = SourceRef.parse(view["selected"]).entity_id
        approval = "a-" + identity.removeprefix("e-")
        proof = SourceRef(ref.source, "approval", approval, manifest.heads[f"approval/{approval}"])
        phone.joinpath(*definition_parts(proof)).unlink()
        assert b64decode(api.call("forks.imported_replay_original", request)["data"]) == original
        with pytest.raises(ApiRefused, match="approved replay history"):
            api.call("forks.imported_replay", DIRECTOR)
        assert receiver("history.page", chat=str(V1_CHAT))["posts"] == []


@pytest.mark.parametrize("withheld", [REPLAY, SCENE])
def test_cold_pair_offers_only_complete_replay_and_scene_originals(tmp_path, tagged, withheld):
    from grimoire.history_original import CHUNK_BYTES, descriptors
    from grimoire.play.historical_pages import history_record

    env = Env(tmp_path)
    with closing(env.store):
        _released_replay(tagged, env)
        replay_path = env.v1 / REPLAY
        replay = json.loads(replay_path.read_bytes())
        replay["padding"] = "x" * (CHUNK_BYTES + 6)
        replay_path.write_text(json.dumps(replay), encoding="utf-8")
        scene_path = env.v1 / SCENE
        scene_path.write_bytes(scene_path.read_bytes() + b"\n" * (CHUNK_BYTES + 6))
        replay_raw = replay_path.read_bytes()
        env.rescan()
        choice, = env.plan().review()["replay_candidates"]
        plan = env.plan(replace(Selection.proposed(env.manifest), replay_bindings=(choice,)))
        env.v1.rename(tmp_path / "offline")
        plan.apply()
        root = env.store.root
    secure(root)
    phone = phone_library(tmp_path / "phone")
    pair_devices(root, phone)
    with Device(root, runtime=False) as desktop, serving(desktop) as peer:
        with Device(phone, peers={DESKTOP: peer.address}, runtime=False) as receiver:
            assert receiver("sync", peer=DESKTOP)["status"] == "synced"
    with Device(phone, runtime=False) as receiver:
        api = AppApi(receiver.api)
        initial = api.call("forks.imported_replay", DIRECTOR)
        assert initial["binding"]["chat"] == initial["scene_original"]["chat"] == str(V1_CHAT)
        assert api.call("forks.imported_replay_original", DIRECTOR)["files"]
        store = receiver.api.store
        if withheld == REPLAY:
            source = SourceFile(ARCHIVE, str(V1_CHAT.scope), REPLAY, "replay_source", sha256(replay_raw).hexdigest(),
                                len(replay_raw))
            parts = file_descriptors(source.pin, store.check_definition(source.pin).envelope)
        else:
            history = history_record(store.read(V1_CHAT).record, V1_CHAT)
            source = history.source
            pin = source.original_ref(V1_CHAT)
            parts = descriptors(pin, store.check_definition(pin).envelope.payload, V1_CHAT, source)
        assert len(parts) == 2
        missing = SourceRef.parse(parts[1]["ref"])
    phone.joinpath(*definition_parts(missing)).rename(tmp_path / "unavailable-part")
    with Device(phone, runtime=False) as receiver:
        api = AppApi(receiver.api)
        typed = api.call("forks.imported_replay", DIRECTOR)
        assert typed["rows"] == initial["rows"] and typed["binding"] == initial["binding"]
        assert bool(typed["scene_original"]) == (withheld != SCENE)
        files = api.call("forks.imported_replay_original", DIRECTOR)["files"]
        assert bool(files) == (withheld != REPLAY)
        assert receiver("history.page", chat=str(V1_CHAT))["posts"][-1]["text"] == ACCEPTED


def test_warm_peer_hold_closes_unprotected_history_and_refuses_old_side(tmp_path, tagged):
    env = Env(tmp_path)
    with closing(env.store):
        _released_replay(tagged, env)
        isolated = (env.v1 / REPLAY).rename(tmp_path / "queue")
        env.rescan()
        env.plan().apply()
        isolated.rename(env.v1 / REPLAY)
        env.rescan()
        desktop_root = env.store.root
    secure(desktop_root)
    phone_root = phone_library(tmp_path / "phone")
    pair_devices(desktop_root, phone_root)
    with Device(desktop_root, runtime=False) as desktop, serving(desktop) as peer:
        with Device(phone_root, peers={DESKTOP: peer.address}, runtime=False) as phone:
            assert phone("sync", peer=DESKTOP)["status"] == "synced"
            store = phone.api.store
            chat = str(V1_CHAT)
            current = store.read(V1_CHAT)
            scope = ScopeRef(CAMPAIGN_ID)
            current_scope = store.read(scope)
            tx = store.transaction()
            tx.put(replace(current.record, payload={**current.record.payload, "label": "Phone's scene title"}), current.etag)
            tx.put(replace(current_scope.record, extra={**current_scope.record.extra, "phone_note": "Owner's note"}),
                   current_scope.etag)
            tx.commit(phone.table.owner)
            assert WAITING in str(phone("history.page", chat=chat))
            saved = dispatch_basis(store, V1_CHAT)
            check = dispatch_guard(store, V1_CHAT, guard_basis(store, V1_CHAT), replay=saved)
            location = "/".join(address_parts(V1_CHAT))
            unchanged = store.read_exact(location)
            scope_location = "/".join(address_parts(scope))
            original_scope = store.read_exact(scope_location)
            plan = plan_import(desktop.api.store, env.v1, env.manifest, handle=desktop.table.owner, owner=OWNER,
                               home=env.home, environ={})
            plan.apply()
            assert phone("sync", peer=DESKTOP)["status"] == "conflicts"
            assert store.read_exact(location) == unchanged
            assert store.read_exact(scope_location) == original_scope
            assert phone("history.page", chat=chat)["posts"] == []
            with pytest.raises(ApiRefused, match="replay evidence changed"):
                with check():
                    pytest.fail("A pre-conflict request could dispatch.")
            versions = {device: etag(library.api.store.read_exact(location))
                        for device, library in ((DESKTOP, desktop), (PHONE, phone))}
            with pytest.raises(DismissRefused, match="supplies V1 replay protection"):
                dismiss(store, DESKTOP, location, versions[DESKTOP], phone.table.owner)
            rejected = resolve_conflict(store, phone.api.authority, DESKTOP, peer.address,
                                        location, versions[PHONE], versions)
            assert rejected.status == "refused" and "replay closure" in rejected.reason
            assert phone("history.page", chat=chat)["posts"] == []


def test_held_transcript_path_with_unchanged_local_approved_bytes_invalidates_dispatch(tmp_path, tagged):
    from grimoire.peersync.pairing import pairing_ended, unpair
    from grimoire.sync.turns import open_conflicts

    env = Env(tmp_path)
    with closing(env.store):
        _released_replay(tagged, env)
        env.rescan()
        choice, = env.plan().review()["replay_candidates"]
        env.plan(replace(Selection.proposed(env.manifest), replay_bindings=(choice,))).apply()
        env.v1.rename(tmp_path / "offline")
        root = env.store.root
    secure(root)
    phone_root = phone_library(tmp_path / "phone")
    pair_devices(root, phone_root)
    with Device(root, runtime=False) as desktop, serving(desktop) as peer:
        with Device(phone_root, peers={DESKTOP: peer.address}, runtime=False) as phone:
            assert phone("sync", peer=DESKTOP)["status"] == "synced"
            store = phone.api.store
            chat = str(V1_CHAT)
            assert phone("history.page", chat=chat)["posts"][-1]["text"] == ACCEPTED
            replay = dispatch_basis(store, V1_CHAT)
            check = dispatch_guard(store, V1_CHAT, guard_basis(store, V1_CHAT), replay=replay)
            transcript, = store.chat_transcript(V1_CHAT).records.keys()
            parts = address_parts(transcript)
            path = "/".join(parts)
            unchanged = store.read_exact(path)
            disputed = root.joinpath(*parts)
            edited = json.loads(disputed.read_bytes())
            edited["payload"]["posts"][0]["text"] = WAITING
            disputed.write_text(json.dumps(edited), encoding="utf-8")
            assert phone("sync", peer=DESKTOP)["status"] == "conflicts"
            assert store.read_exact(path) == unchanged
            conflicts, complete = open_conflicts(store, path.rpartition("/")[0], (path,), require_kept=True)
            assert complete and path in conflicts
            assert phone("history.page", chat=chat)["posts"] == []
            with pytest.raises(ApiRefused, match="replay evidence changed"):
                with check():
                    pytest.fail("The held transcript was eligible for dispatch.")
            typed = AppApi(phone.api).call("forks.imported_replay", DIRECTOR)
            assert typed["available"] and typed["scene_original"]["chat"] == chat and typed["binding"] is None
            unpair(store, phone.api.authority, DESKTOP)
            assert pairing_ended(store, DESKTOP) and store.read_exact(path) == unchanged
            assert phone("history.page", chat=chat)["posts"][-1]["text"] == ACCEPTED


def test_held_receipt_with_unchanged_approval_bytes_closes_prefix_and_raw_but_preserves_typed_steps(tmp_path, tagged):
    env = Env(tmp_path)
    with closing(env.store):
        _released_replay(tagged, env)
        env.rescan()
        choice, = env.plan().review()["replay_candidates"]
        env.plan(replace(Selection.proposed(env.manifest), replay_bindings=(choice,))).apply()
        root = env.store.root
    secure(root)
    phone_root = phone_library(tmp_path / "phone")
    pair_devices(root, phone_root)
    with Device(root, runtime=False) as desktop, serving(desktop) as peer:
        with Device(phone_root, peers={DESKTOP: peer.address}, runtime=False) as phone:
            assert phone("sync", peer=DESKTOP)["status"] == "synced"
            store = phone.api.store
            app = AppApi(phone.api)
            assert phone("history.page", chat=str(V1_CHAT))["posts"][-1]["text"] == ACCEPTED
            source = f"import:{ARCHIVE}"
            path = "/".join(manifest_parts(source))
            for label, device in (("Phone", phone), ("Desktop", desktop)):
                local = device.api.store
                existing = local.read_source(source)
                edited = replace(existing.manifest, extra={**existing.manifest.extra, "device_review": label})
                tx = local.transaction()
                tx.put(edited, existing.etag)
                tx.commit(device.table.owner)
            unchanged = store.read_exact(path)
            guard = dispatch_guard(store, V1_CHAT, guard_basis(store, V1_CHAT), replay=dispatch_basis(store, V1_CHAT))
            assert phone("sync", peer=DESKTOP)["status"] == "conflicts"
            assert store.read_exact(path) == unchanged
            assert phone("history.page", chat=str(V1_CHAT))["posts"] == []
            with pytest.raises(ApiRefused, match="replay evidence changed"):
                with guard():
                    pytest.fail("A request using a held import receipt was allowed.")
            typed = app.call("forks.imported_replay", DIRECTOR)
            assert typed["available"] and typed["binding"] is None and HELD in str(typed["rows"])
            with pytest.raises(ApiRefused) as blocked:
                app.call("forks.imported_replay_original", DIRECTOR)
            assert blocked.value.reason == "replay_original_unavailable"


def test_earlier_replay_original_survives_missing_latest_receipt_on_cold_peer(tmp_path, tagged):
    env = Env(tmp_path)
    with closing(env.store):
        _released_replay(tagged, env)
        first = (env.v1 / REPLAY).read_bytes()
        env.rescan()
        choice, = env.plan().review()["replay_candidates"]
        env.plan(replace(Selection.proposed(env.manifest), replay_bindings=(choice,))).apply()
        document = json.loads(first)
        document["created"] = "2026-01-02T03:04:05"
        second = json.dumps(document).encode()
        write(env.v1, REPLAY, second)
        env.rescan()
        choice, = env.plan().review()["replay_candidates"]
        env.plan(replace(Selection.proposed(env.manifest), replay_bindings=(choice,))).apply()
        root = env.store.root
        env.v1.rename(tmp_path / "offline")
    secure(root)
    phone_root = phone_library(tmp_path / "phone")
    pair_devices(root, phone_root)
    with Device(root, runtime=False) as desktop, serving(desktop) as peer:
        with Device(phone_root, peers={DESKTOP: peer.address}, runtime=False) as phone:
            assert phone("sync", peer=DESKTOP)["status"] == "synced"
    with Device(phone_root, runtime=False) as phone:
        app = AppApi(phone.api)
        archives = app.call("forks.imported_replay_original", DIRECTOR)["files"]
        assert {row["sha256"] for row in archives} == {sha256(first).hexdigest(), sha256(second).hexdigest()}
        receipt = SourceRef(f"import:{ARCHIVE}", "receipt", "runs", "r2")
        phone_root.joinpath(*definition_parts(receipt)).unlink()
        kept, = app.call("forks.imported_replay_original", DIRECTOR)["files"]
        assert kept == {"path": REPLAY, "sha256": sha256(first).hexdigest(), "size": len(first)}
        assert b64decode(app.call("forks.imported_replay_original", {**DIRECTOR, **kept})["data"]) == first
        with pytest.raises(ApiRefused) as blocked:
            app.call("forks.imported_replay_original", {**DIRECTOR, "path": REPLAY, "sha256": sha256(second).hexdigest()})
        assert blocked.value.reason == "replay_original_unavailable"
        assert not dispatch_basis(phone.api.store, V1_CHAT).qualified



@pytest.mark.parametrize("boundary", ("forged", "multipart", "splits_group", "untracked", "cut_through", "waiting_player_post"))
def test_first_replay_assignment_requires_tagged_generation_boundary(tmp_path, tagged, boundary):
    env = Env(tmp_path)
    with closing(env.store):
        use_multipart = boundary in ("multipart", "splits_group", "cut_through")
        accepted = boundary in ("multipart", "cut_through")
        player_post = "The player has not approved this waiting message."
        released = run_tagged(tagged, env, f"""
import json, sys
from grimoire.store import replay, scenes

cid, sid = sys.argv[2], {SID!r}
cut = len(scenes.read_scene(cid, sid)["messages"])
if {boundary == "cut_through"!r}:
    scenes.append_reply(cid, sid, [{{"speaker": "Mara", "content": "Earlier kept fragment."}},
                                  {{"speaker": "Mara", "content": "Original tail cut in the same group."}}])
    cut += 1
for index in range(4):
    scenes.append_reply(cid, sid, [{{"speaker": "Mara", "content": f"Original reply {{index}}."}}])
replay.begin(cid, sid, cut)
replay.stage(cid)
reply = [{{"speaker": "Mara", "content": {ACCEPTED!r}}}]
if {use_multipart!r}:
    reply.append({{"speaker": "Mara", "content": {WAITING!r}}})
scenes.append_reply(cid, sid, reply)
replay.accept(cid)
replay.stage(cid)
if {boundary == "waiting_player_post"!r}:
    scenes.append_message(cid, sid, "user", {player_post!r})
if not {use_multipart!r}:
    scenes.append_reply(cid, sid, [{{"speaker": "Mara", "content": {WAITING!r}}}])
print(json.dumps({{"replay": replay.read(cid), "state": replay.state(cid),
                  "sizes": scenes.get_turn_sizes(cid, sid), "landed": len(scenes.read_scene(cid, sid)["messages"])}}))
""")
        record = released["replay"]
        assert record["done"] == 1 and released["state"]["pending"] == (not use_multipart)
        assert released["sizes"] == ([2] if use_multipart else [1, 1])
        assert released["landed"] == record["cut"] + 2 + int(boundary == "waiting_player_post")
        if boundary == "forged":
            write(env.v1, REPLAY, json.dumps({**record, "mark": released["landed"]}))
        elif boundary == "waiting_player_post":
            write(env.v1, REPLAY, json.dumps({**record, "mark": record["mark"] + 1}))
        elif boundary == "splits_group":
            write(env.v1, REPLAY, json.dumps({**record, "mark": record["mark"] - 1}))
        elif boundary == "untracked":
            raw_scene = (env.v1 / SCENE).read_bytes()
            without_sizes, replacements = re.subn(rb"(?m)^turn_sizes: [^\r\n]*\r?\n", b"", raw_scene)
            assert replacements == 1
            write(env.v1, SCENE, without_sizes)
            write(env.v1, REPLAY, json.dumps({**record, "mark": released["landed"]}))
        exact = {path: (env.v1 / path).read_bytes() for path in (REPLAY, SCENE)}
        env.rescan()
        plan = env.plan()
        report = plan.review()
        if accepted:
            choice, = report["replay_candidates"]
            plan = env.plan(replace(Selection.proposed(env.manifest), replay_bindings=(choice,)))
        else:
            assert not report["replay_candidates"]
            assert any(row["reason"] == "replay_acceptance_unverified" for row in report["unresolved"])
        plan.apply()
        root = env.store.root
        offline = env.v1.rename(tmp_path / "offline")
        assert all((offline / path).read_bytes() == data for path, data in exact.items())
    secure(root)
    with Device(root, [say("Mara watches."), say("The quay falls still.")]) as device:
        api = AppApi(device.api)
        chat = str(V1_CHAT)
        replay, = api.call("forks.imported_replay_original", DIRECTOR)["files"]
        assert b64decode(api.call("forks.imported_replay_original", {**DIRECTOR, **replay})["data"]) == exact[REPLAY]
        source = api.call("history.original", {"chat": chat, "audience": "director", "page": 1})
        assert b64decode(source["data"]) == exact[SCENE]
        seen = device("history.page", chat=chat)
        native = dispatch_basis(device.api.store, V1_CHAT)
        assert native.qualified == accepted
        assert (WAITING in str(seen["posts"])) == native.qualified
        assert player_post not in str(seen["posts"])
        device("continue", chat=chat)
        scenario(device, chat)
        device("post", chat=chat, text="What changed at the quay?")
        device("generate", chat=chat, speakers=[str(MARA)], director=True)
        actor, director = prompts(device)
        assert all((WAITING in body) == native.qualified for body in (actor, director))
        assert all(player_post not in body for body in (actor, director))




SPLIT_BEFORE = "The approved reply before the roll."
SPLIT_AFTER = "The approved reply after the roll."
SPLIT_GAP = "A waiting post between the response parts."


def _released_split_response(tagged, env, case):
    prefix = "A previously accepted character response."
    first, last, unrelated = SPLIT_BEFORE, SPLIT_AFTER, SPLIT_GAP
    return run_tagged(tagged, env, f"""
import json, sys
from grimoire.store import replay, responses, scenes

cid, sid = sys.argv[2], {SID!r}
actor = "characters:mara"
frozen = {{"version":1, "primary_model":"model-a", "profiles":{{}},
           "unprofiled":[[{{"role":"system","content":"Act as Mara."}},{{"role":"user","content":"Speak."}}],None]}}
def response():
    turn = responses.new_round(cid, sid, eligible=[{{"ref": actor}}], automatic=False,
                               post=len(scenes.read_scene(cid, sid)["messages"]), run_id="synthetic", actor_ref=actor)
    rid = responses.prepare(cid, sid, turn["id"], actor, "Mara", frozen)["id"]
    return turn["id"], rid

prior = None
if {case in ("earlier-different-part", "earlier-approved", "earlier-waiting")!r}:
    turn, prior = response()
    responses.save_variant(cid, sid, prior, {prefix!r}, "complete")
    responses.update_round(cid, sid, turn, status="complete", completed_response=prior)
cut = len(scenes.read_scene(cid, sid)["messages"])
for index in range(3):
    scenes.append_reply(cid, sid, [{{"speaker":"Mara", "content":f"Original response {{index}}."}}])
replay.begin(cid, sid, cut)
replay.stage(cid)
turn, rid = response()
responses.save_variant(cid, sid, rid, {first!r}, "incomplete", part="before")
if {case == "gap"!r}:
    scenes.append_message(cid, sid, "user", {unrelated!r})
variant = responses.save_variant(cid, sid, rid, {last!r}, "complete", part="after")
responses.update_round(cid, sid, turn, status="complete", completed_response=rid)
if {case not in ("waiting", "earlier-waiting")!r}:
    replay.accept(cid)
    replay.stage(cid)
if {case == "forged-group-tail"!r}:
    accepted = replay.read(cid)["mark"]
    scenes.edit_message(cid, sid, accepted - 1, {last!r} + "\\n\\n**Mara:** " + {unrelated!r})
scene = scenes.read_scene(cid, sid)["messages"]
print(json.dumps({{"saved": replay.read(cid), "state": replay.state(cid), "sizes": scenes.get_turn_sizes(cid, sid),
                   "scene_id": scenes.scene_identity(cid, sid), "landed": len(scene), "variant": variant["id"],
                   "rid": rid, "previous": prior,
                   "parts": [m for m in scene if m.get("response_id") == rid]}}))
""")


@pytest.mark.parametrize("case", ("accepted", "waiting", "split-mark", "wrong-part", "earlier-different-part",
                                  "earlier-approved", "gap", "forged-group-tail"))
def test_replay_split_response_uses_only_exact_active_approved_parts(tmp_path, tagged, case):
    env = Env(tmp_path)
    first, last, unrelated = SPLIT_BEFORE, SPLIT_AFTER, SPLIT_GAP
    path = f"{CAMPAIGN}/responses.json"
    with closing(env.store):
        observed = _released_split_response(tagged, env, case)
        assert observed["sizes"][-2:] == ([1, 2] if case == "forged-group-tail" else [1, 1])
        assert [row["response_part"] for row in observed["parts"]] == ["before", "after"]
        assert len({row["post_id"] for row in observed["parts"]}) == 2
        assert observed["state"]["pending"] == (case in ("waiting", "forged-group-tail"))
        if case == "forged-group-tail":
            replay = observed["saved"]
            write(env.v1, REPLAY, json.dumps({**replay, "mark": observed["landed"]}))
        elif case == "split-mark":
            replay = observed["saved"]
            write(env.v1, REPLAY, json.dumps({**replay, "mark": replay["mark"] - 1}))
        elif case in ("wrong-part", "earlier-different-part"):
            ledger = json.loads((env.v1 / path).read_bytes())
            rid = observed["previous"] if case == "earlier-different-part" else observed["rid"]
            row = ledger["scenes"][observed["scene_id"]]["responses"][rid]
            active = next(variant for variant in row["variants"] if variant["id"] == row["active_variant"])
            active["posts"][0]["post_id"] = "a" * 32
            write(env.v1, path, json.dumps(ledger))
        originals = {name: (env.v1 / name).read_bytes() for name in (REPLAY, SCENE)}
        env.rescan()
        plan = env.plan()
        candidates = plan.review()["replay_candidates"]
        if case in ("accepted", "waiting", "earlier-approved"):
            choice, = candidates
            plan = env.plan(replace(Selection.proposed(env.manifest), replay_bindings=(choice,)))
        else:
            assert not candidates
        plan.apply()
        root = env.store.root
        env.v1.rename(tmp_path / "offline")
    secure(root)
    with Device(root, [say("Mara watches."), say("The quay quietens.")]) as device:
        app = AppApi(device.api)
        chat = str(V1_CHAT)
        found = device("history.page", chat=chat)
        admitted = case in ("accepted", "earlier-approved")
        assert all((phrase in str(found["posts"])) == admitted for phrase in (first, last))
        assert unrelated not in str(found["posts"])
        saved, = app.call("forks.imported_replay_original", DIRECTOR)["files"]
        assert b64decode(app.call("forks.imported_replay_original", {**DIRECTOR, **saved})["data"]) == originals[REPLAY]
        assert b64decode(device("history.original", chat=chat, audience="director")["data"]) == originals[SCENE]
        device("continue", chat=chat)
        scenario(device, chat)
        device("post", chat=chat, text="What happened at the quay?")
        device("generate", chat=chat, speakers=[str(MARA)], director=True)
        wires = prompts(device)
        assert len(wires) == 2
        assert all((phrase in wire) == admitted for phrase in (first, last) for wire in wires)
        assert all(unrelated not in wire for wire in wires)


def _proposal_replay(tagged, env, case):
    before = "" if case.startswith("no-intro") else SPLIT_BEFORE
    declined = case in ("declined", "declined-no-origin", "no-intro-declined")
    return run_tagged(tagged, env, f"""
import json, sys
from grimoire.store import dice, proposals, replay, responses, scenes

cid, sid = sys.argv[2], {SID!r}
actor = "characters:mara"
other = "characters:seraphine"
scenes.append_message(cid, sid, "user", "Check the outer harbor.")
cut = len(scenes.read_scene(cid, sid)["messages"])
for index in range(3):
    scenes.append_reply(cid, sid, [{{"speaker":"Mara", "content":f"Original {{index}}."}}])
replay.begin(cid, sid, cut)
replay.stage(cid)
turn = responses.new_round(cid, sid, eligible=[{{"ref": actor}}], automatic=False,
                           post={{"declined-no-origin": None, "nonplayer-origin": cut - 2,
                                 "nonexistent-origin": 9999}}.get({case!r}, cut - 1), run_id="synthetic", actor_ref=actor)
frozen = {{"version":1, "primary_model":"model-a", "profiles":{{}},
           "unprofiled":[[{{"role":"system","content":"Act as Mara."}},{{"role":"user","content":"Speak."}}],None]}}
rid = responses.prepare(cid, sid, turn["id"], actor, "Mara", frozen)["id"]
proposal = proposals.new(cid, sid, {{"actor": other, "check": "notice"}}, turn["post"])
pid = proposal["id"]
responses.update_round(cid, sid, turn["id"], status="paused", pending_response=rid,
                       actor_ref=actor, proposal_id=pid)
responses.save_variant(cid, sid, rid, {before!r}, "incomplete", reasoning="Private before reasoning.")
roll_line = None
if {not declined!r}:
    assert proposals.claim(cid, sid, pid)
    resolution = {{"actor": other, "actor_label": "Seraphine", "check_label": "Notice", "difficulty": 6,
                   "result": dice.roll("2d6", seed=11), "tier": "success"}}
    assert proposals.transition(cid, sid, pid, ("resolving",), "resolved", resolution)
    projected = proposals.project(cid, sid, pid)
    roll_line = scenes.read_scene(cid, sid)["messages"][projected["line_intent"]]["content"]
else:
    assert proposals.transition(cid, sid, pid, ("pending",), "declined")
assert proposals.commit_narration(cid, sid, pid, lambda: responses.save_variant(
    cid, sid, rid, {SPLIT_AFTER!r}, "complete", part=pid, reasoning="Private after reasoning."))
responses.update_round(cid, sid, turn["id"], used=[actor], status="complete",
                       pending_response=None, actor_ref=None, completed_response=rid)
if {case != "waiting"!r}:
    replay.accept(cid)
    replay.stage(cid)
posts = scenes.read_scene(cid, sid)["messages"]
print(json.dumps({{"file": replay.read(cid), "turn_sizes": scenes.get_turn_sizes(cid, sid),
                   "proposal": pid, "line": roll_line, "parts": [p for p in posts if p.get("response_id") == rid]}}))
""")


@pytest.mark.parametrize("case", ("resolved", "declined", "declined-no-origin", "waiting", "roll-tier",
                                  "duplicated-roll", "fake-slot", "forged-roll-role", "wrong-origin",
                                  "nonplayer-origin", "nonexistent-origin", "no-intro-declined",
                                  "no-intro-resolved", "no-intro-fake-roll"))
def test_replay_uses_the_actual_tagged_proposal_continuation_prefix(tmp_path, tagged, case):
    env = Env(tmp_path)
    no_intro = case.startswith("no-intro")
    admitted = case in ("resolved", "declined", "declined-no-origin", "no-intro-declined", "no-intro-resolved")
    with closing(env.store):
        observed = _proposal_replay(tagged, env, case)
        if no_intro:
            after, = observed["parts"]
            assert observed["turn_sizes"][-1] == 1
            assert observed["file"]["mark"] - observed["file"]["cut"] == (1 if case == "no-intro-declined" else 2)
        else:
            assert observed["turn_sizes"][-2:] == [1, 1]
            before, after = observed["parts"]
            assert not before.get("response_part") and before["response_thinking"] != after["response_thinking"]
        assert after["response_part"] == observed["proposal"]
        assert observed["file"]["done"] == int(case != "waiting")
        if case in ("roll-tier", "duplicated-roll"):
            path = f"{CAMPAIGN}/rolls.json"
            rows = json.loads((env.v1 / path).read_bytes())
            roll, = [row for row in rows if row.get("proposal") == observed["proposal"]]
            if case == "roll-tier":
                roll["tier"] = "mixed"
            else:
                rows.append({**roll, "id": "r9999"})
            write(env.v1, path, json.dumps(rows))
        if case in ("fake-slot", "no-intro-fake-roll"):
            raw = (env.v1 / SCENE).read_text(encoding="utf-8")
            assert observed["line"] in raw
            write(env.v1, SCENE, raw.replace(observed["line"], "An unrelated waiting roll."))
        if case == "forged-roll-role":
            raw = (env.v1 / SCENE).read_text(encoding="utf-8")
            marker = "**\u2063Roll:**"
            assert marker in raw
            write(env.v1, SCENE, raw.replace(marker, "**You (\u2063Roll):**", 1))
        if case == "wrong-origin":
            path = f"{CAMPAIGN}/proposals.json"
            rows = json.loads((env.v1 / path).read_bytes())
            rows[SID]["post"] += 1
            write(env.v1, path, json.dumps(rows))
        originals = {name: (env.v1 / name).read_bytes() for name in (REPLAY, SCENE)}
        env.rescan()
        plan = env.plan()
        candidates = plan.review()["replay_candidates"]
        if admitted or case == "waiting":
            choice, = candidates
            plan = env.plan(replace(Selection.proposed(env.manifest), replay_bindings=(choice,)))
        else:
            assert candidates == []
        plan.apply()
        root = env.store.root
        env.v1.rename(tmp_path / "offline")
    secure(root)
    with Device(root, [say("Mara watches the channel."), say("The quay quietens.")]) as device:
        chat = str(V1_CHAT)
        app = AppApi(device.api)
        history = str(device("history.page", chat=chat)["posts"])
        assert (SPLIT_AFTER in history) == admitted
        assert (SPLIT_BEFORE in history) == (admitted and not no_intro)
        assert not any(phrase in history for phrase in ("Private before reasoning.", "Private after reasoning."))
        saved, = app.call("forks.imported_replay_original", DIRECTOR)["files"]
        assert b64decode(app.call("forks.imported_replay_original", {**DIRECTOR, **saved})["data"]) == originals[REPLAY]
        assert b64decode(device("history.original", chat=chat, audience="director")["data"]) == originals[SCENE]
        device("continue", chat=chat)
        scenario(device, chat)
        device("post", chat=chat, text='"What happened at the quay?"')
        device("generate", chat=chat, speakers=[str(MARA)], director=True)
        wired = prompts(device)
        assert len(wired) == 2
        assert all((SPLIT_AFTER in wire) == admitted for wire in wired)
        assert all((SPLIT_BEFORE in wire) == (admitted and not no_intro) for wire in wired)
        assert all("Private before reasoning." not in wire and "Private after reasoning." not in wire for wire in wired)


def test_waiting_response_originals_require_director_in_the_affected_campaign(tmp_path, tagged, browser):
    from playwright.sync_api import expect

    from grimoire.core.identity import ChatRef

    env = Env(tmp_path)
    path = f"{CAMPAIGN}/responses.json"
    with closing(env.store):
        sibling = run_tagged(tagged, env, f"""
import json, sys
from grimoire.store.branch import branch_scene
print(json.dumps(branch_scene(sys.argv[2], {SID!r}, 0, title="Independent sibling")))
""")
        _released_split_response(tagged, env, "waiting")
        raw = (env.v1 / path).read_bytes()
        assert all(phrase.encode() in raw for phrase in (SPLIT_BEFORE, SPLIT_AFTER))
        env.rescan()
        first = env.plan()
        choice, = first.review()["replay_candidates"]
        plan = env.plan(replace(Selection.proposed(env.manifest), replay_bindings=(choice,)))
        sibling_chat, = [row["chat"] for row in plan.review()["mapping"]["scenes"]
                          if row["legacy_id"].endswith(f"/{sibling}.md")]
        plan.apply()
        root = env.store.root
        env.v1.rename(tmp_path / "offline")
    secure(root)
    with Device(root, runtime=False) as device:
        assert dispatch_basis(device.api.store, ChatRef.parse(sibling_chat)).accepted is None
        for chat in (str(V1_CHAT), sibling_chat):
            for reading_as in ({}, {"audience": "table"}):
                assert device("responses.sources", chat=chat, **reading_as) == {"files": [], "director_required": True}
            exact = next(row for row in device("responses.sources", chat=chat, audience="director")["files"]
                         if row["path"] == path)
            with pytest.raises(ApiRefused) as withheld:
                device("responses.original", chat=chat, ref=exact["ref"])
            assert withheld.value.reason == "original_requires_director"
            fetched = device("responses.original", chat=chat, ref=exact["ref"], audience="director")
            assert b64decode(fetched["data"]) == raw
            table = device("history.page", chat=chat)
            assert all(phrase not in str(table) for phrase in (SPLIT_BEFORE, SPLIT_AFTER))

    with serve(root) as url:
        page = browser.new_page(accept_downloads=True)
        try:
            page.goto(url)
            page.get_by_role("heading", name="Your characters").wait_for()
            page.evaluate("chat => { location.hash = '#/chat/' + encodeURIComponent(chat) + '?history=1'; }",
                          sibling_chat)
            source_files = page.get_by_role("button", name="Source files", exact=True)
            source_files.click()
            director = page.get_by_role("link", name="Open Director source files", exact=True)
            expect(director).to_be_visible()
            archive = page.get_by_role("button", name=path, exact=True)
            expect(archive).to_have_count(0)
            director.click()
            source_files.click()
            with page.expect_download() as saved:
                archive.click()
            assert saved.value.path().read_bytes() == raw
        finally:
            page.close()


@pytest.mark.parametrize("extra_loss", ("none", "selector", "chat", "selector-and-chat"))
def test_previous_scope_does_not_release_a_sibling_response_archive(tmp_path, tagged, extra_loss):
    env = Env(tmp_path)
    response_path = f"{CAMPAIGN}/responses.json"
    scope = ScopeRef(CAMPAIGN_ID)
    with closing(env.store):
        sibling = run_tagged(tagged, env, f"""
import json, sys
from grimoire.store.branch import branch_scene
print(json.dumps(branch_scene(sys.argv[2], {SID!r}, 0, title="Independent sibling")))
""")
        _released_split_response(tagged, env, "waiting")
        original = (env.v1 / response_path).read_bytes()
        assert SPLIT_BEFORE.encode() in original and SPLIT_AFTER.encode() in original
        parked = (env.v1 / REPLAY).rename(tmp_path / "before-replay.json")
        env.rescan()
        earlier = env.plan()
        sibling_chat, = [row["chat"] for row in earlier.review()["mapping"]["scenes"]
                          if row["legacy_id"].endswith(f"/{sibling}.md")]
        earlier.apply()
        root = env.store.root
        scope_path = root.joinpath(*address_parts(scope))
        chat_path = root.joinpath(*address_parts(V1_CHAT))
        previous_scope, previous_chat = scope_path.read_bytes(), chat_path.read_bytes()
        parked.rename(env.v1 / REPLAY)
        env.rescan()
        choice, = env.plan().review()["replay_candidates"]
        env.plan(replace(Selection.proposed(env.manifest), replay_bindings=(choice,))).apply()
        env.v1.rename(tmp_path / "offline")
    secure(root)
    scope_path.write_bytes(previous_scope)
    if extra_loss in ("selector", "selector-and-chat"):
        source = address(coordinates(ARCHIVE, scope, CAMPAIGN_ID)).source
        root.joinpath(*manifest_parts(source)).rename(tmp_path / "latest-replay-manifest.json")
    if extra_loss in ("chat", "selector-and-chat"):
        chat_path.write_bytes(previous_chat)

    with Device(root, [say("Mara watches the quay."), say("The fog clears.")]) as device:
        chat = str(V1_CHAT)
        assert dispatch_basis(device.api.store, V1_CHAT).accepted == 0
        history = device("history.page", chat=chat)
        assert all(phrase not in str(history) for phrase in (SPLIT_BEFORE, SPLIT_AFTER))
        with pytest.raises(ApiRefused) as markdown:
            device("history.original", chat=chat)
        assert markdown.value.reason == "original_requires_director"
        listed = device("responses.sources", chat=sibling_chat)
        assert listed == {"files": [], "director_required": True}
        exact = next(row for row in device("responses.sources", chat=sibling_chat, audience="director")["files"]
                     if row["path"] == response_path)
        with pytest.raises(ApiRefused) as held:
            device("responses.original", chat=sibling_chat, ref=exact["ref"])
        assert held.value.reason == "original_requires_director"
        archived = device("responses.original", chat=sibling_chat, ref=exact["ref"], audience="director")
        assert b64decode(archived["data"]) == original
        if extra_loss == "chat":
            device("continue", chat=chat)
            scenario(device, chat)
            device("post", chat=chat, text="What is out on the quay?")
            device("generate", chat=chat, director=True, speakers=[str(MARA)])
            actor, director = prompts(device)
            assert all(phrase not in wire for phrase in (SPLIT_BEFORE, SPLIT_AFTER) for wire in (actor, director))


@pytest.mark.parametrize("restore", ("older-sibling", "previous-writer", "missing-scope", "missing-manifests"))
def test_stale_or_missing_replay_scope_cannot_reopen_ordinary_waiting_history(tmp_path, tagged, restore, request):
    env = Env(tmp_path)
    scope = ScopeRef(CAMPAIGN_ID)
    chat = str(V1_CHAT)
    with closing(env.store):
        sibling = run_tagged(tagged, env, f"""
import json, sys
from grimoire.store.branch import branch_scene
print(json.dumps(branch_scene(sys.argv[2], {SID!r}, 0, title="Earlier replay scene")))
""")
        _released_split_response(tagged, env, "waiting")
        later_queue = (env.v1 / REPLAY).read_bytes()
        run_tagged(tagged, env, f"""
import json, sys
from grimoire.store import replay, scenes
cid, sid = sys.argv[2], {sibling!r}
replay.cancel(cid, restore=False)
cut = len(scenes.read_scene(cid, sid)["messages"])
scenes.append_reply(cid, sid, [{{"speaker":"Mara", "content":"An earlier, independent reply."}}])
replay.begin(cid, sid, cut)
replay.stage(cid)
print(json.dumps(True))
""")

        def review(path):
            env.rescan()
            candidate, = [row for row in env.plan().review()["replay_candidates"] if row["scene_path"] == path]
            env.plan(replace(Selection.proposed(env.manifest), replay_bindings=(candidate,))).apply()

        earlier_queue = (env.v1 / REPLAY).read_bytes()
        review(f"{CAMPAIGN}/scenes/{sibling}.md")
        assert chat not in env.store.read(scope).record.extra["v1_replay"]["chats"]
        root = env.store.root
        scope_path = root.joinpath(*address_parts(scope))
        chat_path = root.joinpath(*address_parts(V1_CHAT))
        previous_scope, previous_chat = scope_path.read_bytes(), chat_path.read_bytes()
        write(env.v1, REPLAY, later_queue)
        review(SCENE)
        assert chat in env.store.read(scope).record.extra["v1_replay"]["chats"]
        assert dispatch_basis(env.store, V1_CHAT).accepted > 0
        approved_scope = scope_path.read_bytes()
    if restore == "previous-writer":
        write(env.v1, "worlds/realm/lore/elsewhere.md", "A separate world.")
        assert run_previous(request.getfixturevalue("previous_receipt_writer"), env, """
import json, sys
from pathlib import Path
from grimoire.import_v1 import read_receipts
from grimoire.import_v1.catalog import Catalog
from grimoire.store import LibraryStore
from image_fixtures import handle
from store_helpers import OWNER

root, home, source = map(Path, sys.argv[1:4])
archive, path = sys.argv[4:]
with LibraryStore.open(root) as store:
    catalog = Catalog(store, home=home, environ={})
    observed = catalog.refresh(source, archive)
    catalog.plan(archive, observed["generation"], {"worlds": ["realm"]}, handle=handle(), owner=OWNER).apply()
    receipt = read_receipts(store, archive)
    print(json.dumps({"run": receipt.run, "scope": receipt.written[path],
                      "attestation": "replay_scope_attestations" in receipt.report}))
""", root, env.home, env.v1, ARCHIVE, "/".join(address_parts(scope))) == {
            "run": 3, "scope": etag(approved_scope), "attestation": False,
        }
    offline = env.v1.rename(tmp_path / "offline")
    secure(root)
    chat_path.write_bytes(previous_chat)
    if restore == "missing-scope":
        scope_path.rename(tmp_path / "missing-scope.json")
    else:
        scope_path.write_bytes(previous_scope)
    if restore == "missing-manifests":
        replay_source = address(coordinates(ARCHIVE, scope, CAMPAIGN_ID)).source
        root.joinpath(*manifest_parts(replay_source)).rename(tmp_path / "missing-replay-manifest.json")
        root.joinpath(*manifest_parts(f"import:{ARCHIVE}")).rename(tmp_path / "missing-import-manifest.json")

    with Device(root, [say("Mara listens."), say("A bell sounds.")]) as device:
        assert dispatch_basis(device.api.store, V1_CHAT).accepted == 0
        table = device("history.page", chat=chat)
        assert all(phrase not in str(table) for phrase in (SPLIT_BEFORE, SPLIT_AFTER))
        with pytest.raises(ApiRefused) as markdown:
            device("history.original", chat=chat)
        assert markdown.value.reason == "original_requires_director"
        if restore in ("older-sibling", "previous-writer"):
            device("continue", chat=chat)
            scenario(device, chat)
            device("post", chat=chat, text='"What happened at the gate?"')
            device("generate", chat=chat, director=True, speakers=[str(MARA)])
            actor, director = prompts(device)
            assert all(phrase not in wire for phrase in (SPLIT_BEFORE, SPLIT_AFTER) for wire in (actor, director))
            offline.rename(env.v1)
            write(env.v1, REPLAY, earlier_queue)
            resumed = Catalog(device.api.store, home=env.home, environ={})
            observed = resumed.refresh(env.v1, ARCHIVE)
            with pytest.raises(ImportRefused) as refused:
                resumed.plan(ARCHIVE, observed["generation"], {"whole_library": True},
                             owner=device.api.owner, handle=device.api.owner_handle)
            assert refused.value.reason == "replay_scope_conflict"
            assert dispatch_basis(device.api.store, V1_CHAT).accepted == 0



def test_empty_replay_scope_can_be_reapproved_when_a_deleted_scene_returns(tmp_path, tagged):
    env = Env(tmp_path)
    scope = ScopeRef(CAMPAIGN_ID)
    with closing(env.store):
        _released_replay(tagged, env)
        transcript = (env.v1 / SCENE).read_bytes()
        replay = (env.v1 / REPLAY).read_bytes()
        run_tagged(tagged, env, f"""
import json, sys
from grimoire.store import scenes
scenes.delete_scene(sys.argv[2], {SID!r})
print(json.dumps(True))
""")
        assert not (env.v1 / SCENE).exists()
        assert (env.v1 / REPLAY).read_bytes() == replay
        env.rescan()
        empty = env.plan()
        assert empty.review()["replay_candidates"] == []
        empty.apply()
        assert env.plan().review()["replay_candidates"] == []

        write(env.v1, SCENE, transcript)
        env.rescan()
        choice, = env.plan().review()["replay_candidates"]
        env.plan(replace(Selection.proposed(env.manifest), replay_bindings=(choice,))).apply()
        witness = env.store.read(scope).record.extra["v1_replay"]["chats"][str(V1_CHAT)]
        assert witness["binding"]["chat"] == str(V1_CHAT)
        assert dispatch_basis(env.store, V1_CHAT).accepted > 0
        root = env.store.root
        env.v1.rename(tmp_path / "offline")
    secure(root)
    with Device(root, runtime=False) as device:
        display = str(device("history.page", chat=str(V1_CHAT)))
        assert ACCEPTED in display and WAITING not in display
        app = AppApi(device.api)
        exact, = app.call("forks.imported_replay_original", DIRECTOR)["files"]
        assert b64decode(app.call("forks.imported_replay_original", {**DIRECTOR, **exact})["data"]) == replay



@pytest.mark.parametrize("writer", ("current", "previous"))
def test_returning_scene_after_replay_cancellation_holds_waiting_history(tmp_path, tagged, writer, request):
    env = Env(tmp_path)
    appearances = f"{CAMPAIGN}/appearances.json"
    with closing(env.store):
        _released_replay(tagged, env)
        root = env.store.root
        originals = {name: (env.v1 / name).read_bytes() for name in (SCENE, REPLAY, appearances)}
        run_tagged(tagged, env, f"""
import json, sys
from grimoire.store import scenes
scenes.delete_scene(sys.argv[2], {SID!r})
print(json.dumps(True))
""")
        env.rescan()
        assert env.plan().review()["replay_candidates"] == []
        env.plan().apply()
        for name in (SCENE, appearances):
            write(env.v1, name, originals[name])
        run_tagged(tagged, env, """
import json, sys
from grimoire.store import replay
replay.cancel(sys.argv[2], restore=False)
print(json.dumps(True))
""")
        assert not (env.v1 / REPLAY).exists()
        assert (env.v1 / SCENE).read_bytes() == originals[SCENE]
        assert WAITING.encode() in originals[SCENE]
        if writer == "current":
            env.rescan()
            env.plan().apply()
    if writer == "previous":
        result = run_previous(request.getfixturevalue("previous_receipt_writer"), env, """
import json, sys
from pathlib import Path
from grimoire.import_v1 import read_receipts
from grimoire.import_v1.catalog import Catalog
from grimoire.store import LibraryStore
from image_fixtures import handle
from store_helpers import OWNER

root, home, source = map(Path, sys.argv[1:4])
archive = sys.argv[4]
with LibraryStore.open(root) as store:
    catalog = Catalog(store, home=home, environ={})
    observed = catalog.refresh(source, archive)
    catalog.plan(archive, observed["generation"], {"whole_library": True}, handle=handle(), owner=OWNER).apply()
    receipt = read_receipts(store, archive)
    print(json.dumps({"run": receipt.run, "scenes": [row["chat"] for row in receipt.mapping["scenes"]]}))
""", root, env.home, env.v1, ARCHIVE)
        assert result == {"run": 2, "scenes": [str(V1_CHAT)]}
    env.v1.rename(tmp_path / "offline")
    secure(root)
    phone = phone_library(tmp_path / "phone")
    pair_devices(root, phone)
    with Device(root, runtime=False) as desktop, serving(desktop) as remote:
        with Device(phone, [say("Mara lights a lamp."), say("Rain begins.")],
                    peers={DESKTOP: remote.address}) as device:
            assert device("sync", peer=DESKTOP)["status"] == "synced"
            chat = str(V1_CHAT)
            assert dispatch_basis(device.api.store, V1_CHAT).accepted == 0
            assert WAITING not in str(device("history.page", chat=chat))
            with pytest.raises(ApiRefused) as withheld:
                device("history.original", chat=chat)
            assert withheld.value.reason == "original_requires_director"
            exact_scene = device("history.original", chat=chat, audience="director")
            assert b64decode(exact_scene["data"]) == originals[SCENE]
            app = AppApi(device.api)
            original, = app.call("forks.imported_replay_original", DIRECTOR)["files"]
            archived = app.call("forks.imported_replay_original", {**DIRECTOR, **original})
            assert b64decode(archived["data"]) == originals[REPLAY]
            device("continue", chat=chat)
            scenario(device, chat)
            device("post", chat=chat, text="What do you see across the quay?")
            device("generate", chat=chat, speakers=[str(MARA)], director=True)
            requests = prompts(device)
            assert len(requests) == 2
            assert all(WAITING not in text for text in requests)


@pytest.mark.parametrize("episode", ("direct", "unreadable", "unlinked", "skipped"))
def test_outside_replay_scene_requires_evidence_for_each_observed_queue(tmp_path, tagged, episode):
    from grimoire.core.identity import ChatRef

    env = Env(tmp_path)
    with closing(env.store):
        first, second = run_tagged(tagged, env, f"""
import json, sys
from grimoire.store.branch import branch_scene
from grimoire.store import replay, scenes
cid, main = sys.argv[2], {SID!r}
first = branch_scene(cid, main, 0, title="A second scene")
second = branch_scene(cid, main, 0, title="An unaffected scene")
scenes.append_reply(cid, second, [{{"speaker":"Mara", "content":"The dry dock is empty."}}])
cut = len(scenes.read_scene(cid, first)["messages"])
scenes.append_reply(cid, first, [{{"speaker":"Mara", "content":"The dock workers are at dinner."}}])
replay.begin(cid, first, cut)
replay.stage(cid)
scenes.append_reply(cid, first, [{{"speaker":"Mara", "content":"The second scene has an answer."}}])
print(json.dumps([first, second]))
""")
        path_b, path_c = (f"{CAMPAIGN}/scenes/{sid}.md" for sid in (first, second))
        original_b = (env.v1 / path_b).read_bytes()
        later_queue = (env.v1 / REPLAY).read_bytes()
        run_tagged(tagged, env, """
import json, sys
from grimoire.store import replay
replay.cancel(sys.argv[2], restore=False)
print(json.dumps(True))
""")
        _released_replay(tagged, env)
        root = env.store.root
        scope = ScopeRef(CAMPAIGN_ID)
        coords = coordinates(ARCHIVE, scope, CAMPAIGN_ID)
        replay_path = "/".join(manifest_parts(address(coords).source))

        def approve(path):
            env.rescan()
            selection = Selection.proposed(env.manifest)
            plan = env.plan(selection)
            if plan.review()["replay_candidates"]:
                selected, = [choice for choice in plan.review()["replay_candidates"] if choice["scene_path"] == path]
                plan = env.plan(replace(selection, replay_bindings=(selected,)))
            return {row["legacy_id"].rpartition(":")[2]: row["chat"] for row in plan.apply().review["mapping"]["scenes"]}

        if episode == "unlinked":
            env.rescan()
            initial = env.plan().apply().review["mapping"]["scenes"]
            sibling, = [row["chat"] for row in initial if row["legacy_id"].endswith(path_c)]
            assert dispatch_basis(env.store, ChatRef.parse(sibling)).accepted == 0
        imported = approve(SCENE)
        chat_b, chat_c = (ChatRef.parse(imported[path]) for path in (path_b, path_c))
        assert all(dispatch_basis(env.store, chat).accepted is None for chat in (chat_b, chat_c))
        if episode == "skipped":
            from grimoire.core.identity import LegacyId

            same_source = tree_digest(env.v1)
            skipped = replace(Selection.proposed(env.manifest), skip=frozenset({str(LegacyId(ARCHIVE, REPLAY))}))
            env.plan(skipped).apply()
            assert dispatch_basis(env.store, chat_c).accepted == 0
            approve(SCENE)
            assert tree_digest(env.v1) == same_source
            assert dispatch_basis(env.store, V1_CHAT).accepted > 0
            assert dispatch_basis(env.store, chat_c).accepted is None
        approved_selector = env.store.read_exact(replay_path)
        run_tagged(tagged, env, """
import json, sys
from grimoire.store import replay
replay.cancel(sys.argv[2], restore=False)
print(json.dumps(True))
""")
        if episode == "unreadable":
            write(env.v1, REPLAY, b'{ "new"')
            env.rescan()
            env.plan().apply()
            assert env.store.read_exact(replay_path) == approved_selector
            assert all(dispatch_basis(env.store, chat).accepted == 0 for chat in (chat_b, chat_c))
            (env.v1 / REPLAY).unlink()
        write(env.v1, REPLAY, later_queue)
        approve(path_b)
        assert (env.v1 / path_b).read_bytes() == original_b
        assert dispatch_basis(env.store, V1_CHAT).accepted == 0
        assert dispatch_basis(env.store, chat_b).accepted == 1
        assert dispatch_basis(env.store, chat_c).accepted == (0 if episode == "unreadable" else None)
        env.v1.rename(tmp_path / "offline")
    secure(root)
    phone = phone_library(tmp_path / "phone")
    pair_devices(root, phone)
    with Device(root, runtime=False) as desktop, serving(desktop) as remote:
        with Device(phone, runtime=False, peers={DESKTOP: remote.address}) as device:
            assert device("sync", peer=DESKTOP)["status"] == "synced"
            assert WAITING not in str(device("history.page", chat=str(V1_CHAT)))
            assert "The second scene has an answer." not in str(device("history.page", chat=str(chat_b)))
            c = device("history.page", chat=str(chat_c))
            assert ("The dry dock is empty." in str(c)) == (episode != "unreadable")
            if episode != "unreadable":
                assert device("history.original", chat=str(chat_c))["data"]


def test_a_late_paired_receipt_hold_refuses_outside_replay_reapproval(tmp_path, tagged):
    from grimoire.store import StaleWrite
    from grimoire.testing.fileops import snapshot

    env = Env(tmp_path)
    with closing(env.store):
        _released_replay(tagged, env)
        env.rescan()
        choice, = env.plan().review()["replay_candidates"]
        env.plan(replace(Selection.proposed(env.manifest), replay_bindings=(choice,))).apply()
        root = env.store.root
    secure(root)
    phone = phone_library(tmp_path / "phone")
    pair_devices(root, phone)
    source = f"import:{ARCHIVE}"
    path = "/".join(manifest_parts(source))
    with Device(root, runtime=False) as desktop, serving(desktop) as peer:
        with Device(phone, runtime=False, peers={DESKTOP: peer.address}) as receiver:
            assert receiver("sync", peer=DESKTOP)["status"] == "synced"
            for device, title in ((desktop, "Archive on desktop"), (receiver, "Archive on phone")):
                store = device.api.store
                current = store.read_source(source)
                tx = store.transaction()
                tx.put(replace(current.manifest, title=title), current.etag)
                tx.commit(device.table.owner)
            store = receiver.api.store
            catalog = Catalog(store, home=env.home, environ={})
            observed = catalog.refresh(env.v1, ARCHIVE)
            ready = catalog.plan(ARCHIVE, observed["generation"], {"whole_library": True},
                                 owner=receiver.api.owner, handle=receiver.api.owner_handle)
            local = store.read_exact(path)
            assert receiver("sync", peer=DESKTOP)["status"] == "conflicts"
            assert store.read_exact(path) == local
            before = snapshot(phone)
            with pytest.raises(StaleWrite, match="Replay evidence"):
                ready.apply()
            assert snapshot(phone) == before
            assert read_receipts(store, ARCHIVE).run == 1


def test_paired_unreadable_queue_refuses_prepared_outside_request(tmp_path, tagged, monkeypatch):
    from grimoire.core.identity import ChatRef

    env = Env(tmp_path)
    outside_line = "The warehouse roof is slate."
    with closing(env.store):
        sibling = run_tagged(tagged, env, f"""
import json, sys
from grimoire.store import scenes
from grimoire.store.branch import branch_scene
cid = sys.argv[2]
sid = branch_scene(cid, {SID!r}, 1, title="The warehouse")
scenes.append_reply(cid, sid, [{{"speaker":"Mara", "content":{outside_line!r}}}])
print(json.dumps(sid))
""")
        _released_replay(tagged, env)
        env.rescan()
        choice, = [row for row in env.plan().review()["replay_candidates"] if row["scene_path"] == SCENE]
        receipt = env.plan(replace(Selection.proposed(env.manifest), replay_bindings=(choice,))).apply()
        chat, = [row["chat"] for row in receipt.review["mapping"]["scenes"] if row["legacy_id"].endswith(f"/{sibling}.md")]
        ref = ChatRef.parse(chat)
        root = env.store.root
    secure(root)
    phone = phone_library(tmp_path / "phone")
    pair_devices(root, phone)
    with Device(root, runtime=False) as desktop, serving(desktop) as peer:
        with Device(phone, [say("Mara takes a step."), say("Mara closes the door.")],
                    peers={DESKTOP: peer.address}) as receiver:
            assert receiver("sync", peer=DESKTOP)["status"] == "synced"
            assert outside_line in str(receiver("history.page", chat=chat))
            receiver("continue", chat=chat)
            scenario(receiver, chat)
            receiver("post", chat=chat, text="Is anybody here?")
            generated = receiver("generate", chat=chat, speakers=[str(MARA)])
            admitted, = prompts(receiver)
            assert outside_line in admitted
            receiver("keep", chat=chat, take=1, turn=generated["state"]["open_turn"])
            receiver("post", chat=chat, text="What is beyond that door?")
            store = receiver.api.store
            scope = ScopeRef(CAMPAIGN_ID)
            current = store.read(scope)
            tx = store.transaction()
            tx.put(replace(current.record, extra={**current.record.extra, "phone_note": "Independently edited"}),
                   current.etag)
            tx.commit(receiver.table.owner)
            native_scope = "/".join(address_parts(scope))
            approved_scope = store.read_exact(native_scope)
            assert dispatch_basis(store, ref).accepted is None

            write(env.v1, REPLAY, b'{ "unreadable"')
            catalog = Catalog(desktop.api.store, home=env.home, environ={})
            observed = catalog.refresh(env.v1, ARCHIVE)
            catalog.plan(ARCHIVE, observed["generation"], {"whole_library": True},
                         owner=desktop.api.owner, handle=desktop.api.owner_handle).apply()
            transport = receiver.table.harness.transport
            connect = transport.connect

            def hold_on_connect(*args, **kwargs):
                connection = connect(*args, **kwargs)
                assert receiver("sync", peer=DESKTOP)["status"] == "conflicts"
                assert store.read_exact(native_scope) == approved_scope
                return connection

            with monkeypatch.context() as patch:
                patch.setattr(transport, "connect", hold_on_connect)
                receiver("generate", chat=chat, speakers=[str(MARA)])
            assert prompts(receiver) == [admitted]
            call, = receiver.api.runner.scenes.turns(ref).last.record.takes[-1].calls
            assert call.attempts[-1].outcome == "not_sent"
            assert call.reason in ("replay_changed", "knowledge_changed")
            assert outside_line not in str(receiver("history.page", chat=chat))

@pytest.mark.parametrize("phase", ("initial", "retry", "fallback", "initial-proposal", "initial-roll"))
def test_paired_split_response_approval_hold_refuses_the_prepared_request(tmp_path, tagged, monkeypatch, phase):
    from grimoire.peersync import transfer
    from grimoire.sync.turns import open_conflicts
    from grimoire.testing.providers import ConnectFail

    extra = {"initial-proposal": "proposal_witness", "initial-roll": "roll_witness"}.get(phase)
    retry = phase in ("retry", "fallback")
    env = Env(tmp_path)
    with closing(env.store):
        if extra is None:
            _released_split_response(tagged, env, "accepted")
        else:
            _proposal_replay(tagged, env, "resolved")
        originals = {path: (env.v1 / path).read_bytes() for path in (REPLAY, SCENE)}
        env.rescan()
        choice, = env.plan().review()["replay_candidates"]
        env.plan(replace(Selection.proposed(env.manifest), replay_bindings=(choice,))).apply()
        env.v1.rename(tmp_path / "offline")
        root = env.store.root
    secure(root)
    phone_root = phone_library(tmp_path / "phone")
    pair_devices(root, phone_root)
    steps = [say("Mara surveys the channel."), say("The accepted V2 turn proceeds.")]
    if retry:
        steps.insert(0, ConnectFail("timeout"))
    with Device(root, runtime=False) as desktop, serving(desktop) as peer:
        with Device(phone_root, steps, peers={DESKTOP: peer.address}) as phone:
            assert phone("sync", peer=DESKTOP)["status"] == "synced"
            chat = str(V1_CHAT)
            app = AppApi(phone.api)
            initial = app.call("forks.imported_replay", DIRECTOR)
            proof = initial["binding"]["responses"]
            assert len(proof["splits"]) == 1
            history = phone("history.page", chat=chat)["posts"]
            assert [post["text"] for post in history if post["text"] in (SPLIT_BEFORE, SPLIT_AFTER)] == [SPLIT_BEFORE, SPLIT_AFTER]
            store = phone.api.store
            scope = proof if extra is None else proof["dependencies"][extra]
            pin = SourceRef.parse(scope["pin"])
            chunk, = file_descriptors(pin, store.check_definition(pin).envelope)
            parts = address_parts(SourceRef.parse(chunk["ref"]))
            path = "/".join(parts)
            original = store.read_exact(path)
            disputed = original + b" \n"
            root.joinpath(*parts).write_bytes(disputed)
            phone("continue", chat=chat)
            scenario(phone, chat)
            phone("post", chat=chat, text='"The harbor light has changed."')
            runner = phone.api.runner
            runner.policy = replace(runner.policy, max_attempts_per_call=2)
            direct, = runner.runtime._routes
            fallback = replace(direct, model="reviewed-fallback")
            if phase == "fallback":
                runner.runtime._routes = (direct, fallback)
            transport = phone.table.harness.transport
            connect = transport.connect

            def hold_during_connect(*args):
                connected = connect(*args)
                report = transfer(store, phone.api.authority, DESKTOP, peer.address)
                assert report.status == "conflicts"
                assert any(conflict.path == path and conflict.kept[PHONE] for conflict in report.conflicts)
                return connected

            with monkeypatch.context() as patch:
                patch.setattr(transport, "connect", hold_during_connect)
                phone("generate", chat=chat, speakers=[str(MARA)])
            call, = runner.scenes.turns(V1_CHAT).last.record.takes[-1].calls
            assert not transport.sends and len(transport.connects) == (2 if retry else 1)
            assert call.reason == "replay_changed" and call.attempts[-1].outcome == "not_sent"
            assert call.attempts[-1].usage.input_tokens == call.attempts[-1].usage.output_tokens == 0
            assert call.attempts[-1].route.endswith(fallback.model if phase == "fallback" else direct.model)
            assert store.read_exact(path) == original
            kept, complete = open_conflicts(store, path, (path,), require_kept=True)
            assert complete and disputed in kept[path]
            assert phone("history.page", chat=chat)["posts"] == []
            view = app.call("forks.imported_replay", DIRECTOR)
            assert view["available"] and view["binding"] is None
            source, = app.call("forks.imported_replay_original", DIRECTOR)["files"]
            assert b64decode(app.call("forks.imported_replay_original", {**DIRECTOR, **source})["data"]) == originals[REPLAY]
            assert b64decode(phone("history.original", chat=chat, audience="director")["data"]) == originals[SCENE]
            phone("generate", chat=chat, speakers=[str(MARA)])
            fresh, = prompts(phone)
            assert SPLIT_BEFORE not in fresh and SPLIT_AFTER not in fresh


def test_cold_replay_reader_withholds_legacy_approval_without_grouped_evidence(tmp_path, tagged, monkeypatch):
    from grimoire.import_v1 import _replay_publish

    env = Env(tmp_path)
    with closing(env.store):
        released = _released_replay(tagged, env)
        exact = {path: (env.v1 / path).read_bytes() for path in (REPLAY, SCENE)}
        selection = Selection.proposed(env.rescan())
        make_revision = _replay_publish.revision

        def write_previous_selector(ref, schema, owner, value):
            return make_revision(ref, schema, owner,
                                 {key: data for key, data in value.items() if key != "boundary_evidence"})

        with monkeypatch.context() as old_writer:
            old_writer.setattr(_replay_publish, "revision", write_previous_selector)
            choice, = env.plan().review()["replay_candidates"]
            env.plan(replace(selection, replay_bindings=(choice,))).apply()
        root = env.store.root
        offline = env.v1.rename(tmp_path / "offline")

    secure(root)
    phone = phone_library(tmp_path / "phone")
    pair_devices(root, phone)
    chat = str(V1_CHAT)
    with Device(root, runtime=False) as desktop, serving(desktop) as server:
        with Device(phone, [say("Mara listens."), say("The quay quietens.")],
                    peers={DESKTOP: server.address}) as receiver:
            assert receiver("sync", peer=DESKTOP)["status"] == "synced"
            app = AppApi(receiver.api)
            assert not dispatch_basis(receiver.api.store, V1_CHAT).qualified
            assert receiver("history.page", chat=chat)["posts"] == []
            replay, = app.call("forks.imported_replay_original", DIRECTOR)["files"]
            assert b64decode(app.call("forks.imported_replay_original", {**DIRECTOR, **replay})["data"]) == exact[REPLAY]
            assert b64decode(receiver("history.original", chat=chat, audience="director")["data"]) == exact[SCENE]
            receiver("continue", chat=chat)
            scenario(receiver, chat)
            receiver("post", chat=chat, text="What is happening?")
            receiver("generate", chat=chat, speakers=[str(MARA)], director=True)
            requests = prompts(receiver)
            assert len(requests) == 2
            assert all(phrase not in body for body in requests for phrase in (ACCEPTED, WAITING, STAGED, HELD))

    offline.rename(env.v1)
    with Device(root, runtime=False) as desktop:
        approved = plan_import(desktop.api.store, env.v1, env.manifest, handle=desktop.table.owner, owner=OWNER,
                               selection=replace(selection, replay_bindings=(choice,)), home=env.home, environ={})
        approved.apply()
        assert dispatch_basis(desktop.api.store, V1_CHAT).accepted == released["record"]["mark"]
        assert desktop("history.page", chat=chat)["posts"][-1]["text"] == ACCEPTED


@pytest.mark.parametrize("changed", ["mark", "created", "backlog", "extension", "cut"])
@pytest.mark.parametrize("initial_assignment", [False, True])
def test_waiting_replay_reply_cannot_be_admitted_without_advancing_done(
        tmp_path, tagged, changed, initial_assignment):
    env = Env(tmp_path)
    with closing(env.store):
        released = run_tagged(tagged, env, f"""
import json, sys
from grimoire.store import replay, scenes

cid, sid = sys.argv[2], {SID!r}
cut = len(scenes.read_scene(cid, sid)["messages"])
for index in range(4):
    scenes.append_reply(cid, sid, [{{"speaker": "Mara", "content": f"Original model reply {{index}}."}}])
replay.begin(cid, sid, cut)
replay.stage(cid)
scenes.append_reply(cid, sid, [{{"speaker": "Mara", "content": {ACCEPTED!r}}}])
replay.accept(cid)
replay.stage(cid)
scenes.append_reply(cid, sid, [{{"speaker": "Mara", "content": {WAITING!r}}}])
print(json.dumps({{"record": replay.read(cid), "landed": len(scenes.read_scene(cid, sid)["messages"])}}))
""")
        record = released["record"]
        assert record["done"] == 1 and record["staged"] == 0 and released["landed"] == record["mark"] + 1
        trusted_bytes = (env.v1 / REPLAY).read_bytes()
        scene_before = (env.v1 / SCENE).read_bytes()
        env.rescan()
        choice, = env.plan().review()["replay_candidates"]
        selection = replace(Selection.proposed(env.manifest), replay_bindings=(choice,)) if initial_assignment else None
        env.plan(selection).apply()
        assert dispatch_basis(env.store, V1_CHAT).accepted == (record["mark"] if initial_assignment else 0)

        edited = json.loads(trusted_bytes)
        edited["mark"] = released["landed"]
        if changed == "created":
            edited["created"] = "2026-01-02T03:04:05"
        elif changed == "backlog":
            edited["steps"][-1]["messages"][0]["content"] = "Revised text in an original step."
        elif changed == "extension":
            edited["steps"][-1]["messages"][0]["future_extension"] = "Portable through the exact original."
        elif changed == "cut":
            edited["cut"] += 1
        disputed_raw = json.dumps(edited).encode()
        write(env.v1, REPLAY, disputed_raw)
        env.rescan()
        unapproved = env.plan()
        report = unapproved.review()
        assert not report["replay_candidates"]
        assert any(item["reason"] == "replay_acceptance_unverified" for item in report["unresolved"])
        forced = {**choice, "replay_sha256": sha256(disputed_raw).hexdigest()}
        with pytest.raises(ImportRefused) as rejected:
            env.plan(replace(Selection.proposed(env.manifest), replay_bindings=(forced,)))
        assert rejected.value.reason == "stale_replay_binding"
        unapproved.apply()
        assert (env.v1 / SCENE).read_bytes() == scene_before
        assert not dispatch_basis(env.store, V1_CHAT).qualified
        assert not env.plan().review()["replay_candidates"]

        write(env.v1, REPLAY, trusted_bytes)
        accepted = run_tagged(tagged, env, f"""
import json, sys
from grimoire.store import replay
cid = sys.argv[2]
replay.accept(cid)
print(json.dumps(replay.read(cid)))
""")
        assert (accepted["done"], accepted["mark"]) == (record["done"] + 1, record["mark"] + 1)
        assert (env.v1 / SCENE).read_bytes() == scene_before
        env.rescan()
        review = env.plan().review()
        assert len(review["replay_candidates"]) == 1, review["unresolved"]
        legitimate, = review["replay_candidates"]
        env.plan(replace(Selection.proposed(env.manifest), replay_bindings=(legitimate,))).apply()
        assert dispatch_basis(env.store, V1_CHAT).accepted == accepted["mark"]
        root = env.store.root
        env.v1.rename(tmp_path / "offline")
    secure(root)
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        shown = device("history.page", chat=str(V1_CHAT))["posts"]
        assert shown[-1]["text"] == WAITING and "Original model reply 2." not in str(shown)
        original = app.call("forks.imported_replay_original", {**DIRECTOR, "path": REPLAY,
                                                                "sha256": sha256(disputed_raw).hexdigest()})
        assert b64decode(original["data"]) == disputed_raw


def test_tagged_replay_siblings_can_accept_the_same_original_backlog_independently(tmp_path, tagged):
    from grimoire.core.identity import ChatRef
    from grimoire.import_v1.replay_archive import queue_digest

    env = Env(tmp_path)
    with closing(env.store):
        first = run_tagged(tagged, env, f"""
import json, sys
from grimoire.store import replay, scenes
from grimoire.store.branch import branch_scene
from grimoire.store.frontmatter import dump_frontmatter, parse_frontmatter
from grimoire.store.scenes.paths import _scene_path
from grimoire.store.scenes.serialize import _serialize_messages

cid, parent = sys.argv[2], {SID!r}
cut = len(scenes.read_scene(cid, parent)["messages"])
for index in range(4):
    scenes.append_reply(cid, parent, [{{"speaker": "Mara", "content": f"Original turn {{index}}."}}])
path = _scene_path(cid, parent)
frontmatter, _ = parse_frontmatter(path.read_text(encoding="utf-8"))
messages = scenes.read_scene(cid, parent)["messages"]
for message in messages:
    message.pop("scene_state_token", None)
path.write_text(dump_frontmatter(frontmatter, _serialize_messages(messages)), encoding="utf-8")
first = branch_scene(cid, parent, len(messages) - 1, title="First sibling")
replay.begin(cid, first, cut)
for index in range(2):
    replay.stage(cid)
    scenes.append_reply(cid, first, [{{"speaker": "Mara", "content": f"First sibling accepted {{index}}."}}])
    replay.accept(cid)
replay.stage(cid)
scenes.append_reply(cid, first, [{{"speaker": "Mara", "content": "First sibling waiting."}}])
print(json.dumps({{"record": replay.read(cid), "identity": scenes.scene_identity(cid, first)}}))
""")
        first_raw = (env.v1 / REPLAY).read_bytes()
        env.rescan()
        choices = env.plan().review()["replay_candidates"]
        first_choice = next(row for row in choices if row["identity"] == first["identity"])
        env.plan(replace(Selection.proposed(env.manifest), replay_bindings=(first_choice,))).apply()

        second = run_tagged(tagged, env, f"""
import json, sys
from grimoire.store import replay, scenes
from grimoire.store.branch import branch_scene

cid, parent = sys.argv[2], {SID!r}
replay.cancel(cid, restore=False)
messages = scenes.read_scene(cid, parent)["messages"]
second = branch_scene(cid, parent, len(messages) - 1, title="Second sibling")
replay.begin(cid, second, {first["record"]["cut"]})
replay.stage(cid)
scenes.append_reply(cid, second, [{{"speaker": "Mara", "content": "Second sibling accepted."}}])
replay.accept(cid)
replay.stage(cid)
scenes.append_reply(cid, second, [{{"speaker": "Mara", "content": "Second sibling waiting."}}])
print(json.dumps({{"record": replay.read(cid), "identity": scenes.scene_identity(cid, second)}}))
""")
        second_raw = (env.v1 / REPLAY).read_bytes()
        _, first_counts, _, first_rows = read_replay(first_raw)
        _, second_counts, _, second_rows = read_replay(second_raw)
        assert first["identity"] != second["identity"]
        assert (first_counts["done"], second_counts["done"]) == (2, 1)
        assert queue_digest(first_counts, first_rows) == queue_digest(second_counts, second_rows)
        env.rescan()
        choices = env.plan().review()["replay_candidates"]
        choice, = choices
        assert choice["identity"] == second["identity"]
        applied = env.plan(replace(Selection.proposed(env.manifest), replay_bindings=(choice,)))
        scene = next(row for row in applied.review()["mapping"]["scenes"] if row["legacy_id"].endswith(choice["scene_path"]))
        applied.apply()
        chat = ChatRef.parse(scene["chat"])
        assert dispatch_basis(env.store, chat).accepted == second_counts["mark"]
        root = env.store.root
        env.v1.rename(tmp_path / "offline")
    secure(root)
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        shown = device("history.page", chat=str(chat))["posts"]
        assert shown[-1]["text"] == "Second sibling accepted."
        originals = app.call("forks.imported_replay_original", DIRECTOR)["files"]
        assert {row["sha256"] for row in originals} == {sha256(first_raw).hexdigest(), sha256(second_raw).hexdigest()}


@pytest.mark.parametrize("reviewed_prior_acceptance", [False, True])
def test_tagged_new_queue_can_advance_after_review_for_the_same_scene_lifetime(
        tmp_path, tagged, reviewed_prior_acceptance):
    from grimoire.core.identity import ChatRef

    env = Env(tmp_path)
    with closing(env.store):
        first = run_tagged(tagged, env, f"""
import json, sys
from grimoire.store import replay, scenes
cid, sid = sys.argv[2], {SID!r}
cut = len(scenes.read_scene(cid, sid)["messages"])
for index in range(4):
    scenes.append_reply(cid, sid, [{{"speaker": "Mara", "content": f"Original turn {{index}}."}}])
replay.begin(cid, sid, cut)
for index in range({2 if reviewed_prior_acceptance else 1}):
    replay.stage(cid)
    scenes.append_reply(cid, sid, [{{"speaker": "Mara", "content": f"First replay accepted {{index}}."}}])
    replay.accept(cid)
replay.stage(cid)
scenes.append_reply(cid, sid, [{{"speaker": "Mara", "content": "First replay waiting."}}])
print(json.dumps({{"record": replay.read(cid), "identity": scenes.scene_identity(cid, sid)}}))
""")
        first_checkpoint = (env.v1 / REPLAY).read_bytes()
        env.rescan()
        first_choice, = env.plan().review()["replay_candidates"]
        env.plan(replace(Selection.proposed(env.manifest), replay_bindings=(first_choice,))).apply()
        if not reviewed_prior_acceptance:
            run_tagged(tagged, env, """
import json, sys
from grimoire.store import replay
print(json.dumps(replay.accept(sys.argv[2])))
""")
        first_raw = (env.v1 / REPLAY).read_bytes()
        old_mark = json.loads(first_raw)["mark"]
        second = run_tagged(tagged, env, f"""
import json, sys
from grimoire.store import replay, scenes
from grimoire.store.scenes.paths import _scene_path
cid, sid = sys.argv[2], {SID!r}
replay.cancel(cid, restore=False)
scenes.append_reply(cid, sid, [{{"speaker": "Mara", "content": "Original turn after cancellation."}}])
renamed = "010--second-replay"
_scene_path(cid, sid).rename(_scene_path(cid, renamed))
replay.begin(cid, renamed, {old_mark - 1})
replay.stage(cid)
scenes.append_reply(cid, renamed, [{{"speaker": "Mara", "content": "Second replay replacement."}}])
print(json.dumps({{"record": replay.read(cid), "identity": scenes.scene_identity(cid, renamed)}}))
""")
        assert second["identity"] == first["identity"]
        assert (second["record"]["done"], second["record"]["mark"]) == (0, old_mark - 1)
        second_raw = (env.v1 / REPLAY).read_bytes()
        env.rescan()
        second_choice, = env.plan().review()["replay_candidates"]
        assert second_choice["identity"] == first_choice["identity"] and second_choice["scene_path"] != first_choice["scene_path"]
        env.plan(replace(Selection.proposed(env.manifest), replay_bindings=(second_choice,))).apply()
        scene_before_acceptance = (env.v1 / second_choice["scene_path"]).read_bytes()
        if not reviewed_prior_acceptance:
            write(env.v1, REPLAY, first_checkpoint)
            env.rescan()
            checkpoint = env.plan()
            assert not checkpoint.review()["replay_candidates"]
            checkpoint.apply()
        write(env.v1, REPLAY, first_raw)
        env.rescan()
        restored = env.plan()
        assert not restored.review()["replay_candidates"]
        assert any(item["reason"] == "replay_acceptance_unverified" for item in restored.review()["unresolved"])
        restored.apply()
        assert not env.plan().review()["replay_candidates"]
        write(env.v1, REPLAY, second_raw)

        accepted = run_tagged(tagged, env, """
import json, sys
from grimoire.store import replay
cid = sys.argv[2]
replay.accept(cid)
print(json.dumps(replay.read(cid)))
""")
        assert (accepted["done"], accepted["mark"]) == (1, second["record"]["mark"] + 1)
        assert (env.v1 / second_choice["scene_path"]).read_bytes() == scene_before_acceptance
        env.rescan()
        accepted_choice, = env.plan().review()["replay_candidates"]
        assert accepted_choice["scene_path"] == second_choice["scene_path"]
        current = env.plan(replace(Selection.proposed(env.manifest), replay_bindings=(accepted_choice,)))
        row = next(row for row in current.review()["mapping"]["scenes"]
                   if row["legacy_id"].endswith(accepted_choice["scene_path"]))
        current.apply()
        assert dispatch_basis(env.store, ChatRef.parse(row["chat"])).accepted == accepted["mark"]


def test_raw_source_chunk_hold_agrees_between_import_report_and_owner_download(tmp_path, tagged):
    env = Env(tmp_path)
    with closing(env.store):
        _released_replay(tagged, env)
        original = (env.v1 / REPLAY).read_bytes()
        env.rescan()
        choice, = env.plan().review()["replay_candidates"]
        env.plan(replace(Selection.proposed(env.manifest), replay_bindings=(choice,))).apply()
        root = env.store.root
    secure(root)
    phone_root = phone_library(tmp_path / "phone")
    pair_devices(root, phone_root)
    with Device(root, runtime=False) as desktop, serving(desktop) as peer:
        with Device(phone_root, peers={DESKTOP: peer.address}, runtime=False) as phone:
            assert phone("sync", peer=DESKTOP)["status"] == "synced"
            store = phone.api.store
            api = AppApi(phone.api)
            digest = sha256(original).hexdigest()
            request = {**DIRECTOR, "path": REPLAY, "sha256": digest}
            source = SourceFile(ARCHIVE, str(ScopeRef(CAMPAIGN_ID)), REPLAY, "replay_source", digest, len(original))
            first, = file_descriptors(source.pin, store.check_definition(source.pin).envelope)
            parts = definition_parts(SourceRef.parse(first["ref"]))
            path = "/".join(parts)
            unchanged = store.read_exact(path)
            assert b64decode(api.call("forks.imported_replay_original", request)["data"]) == original
            altered = json.loads(unchanged)
            altered["payload"]["data"] = b64encode(b"?" * len(original)).decode()
            root.joinpath(*parts).write_text(json.dumps(altered), encoding="utf-8")
            assert phone("sync", peer=DESKTOP)["status"] == "conflicts"
            assert store.read_exact(path) == unchanged
            with pytest.raises(ApiRefused) as blocked:
                api.call("forks.imported_replay_original", request)
            assert blocked.value.reason == "replay_original_unavailable"
            saved, = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": REPLAY})["rows"]
            status = {use["operation"]: use["status"] for use in saved["uses"]}
            assert status["read_replay_original"] == "unavailable"
            assert status["open_imported_replay"] == status["use_replay_prefix"] == "verified"


def test_protected_scene_chunk_hold_agrees_between_the_report_and_director_download(tmp_path, tagged):
    from grimoire.history_original import descriptors
    from grimoire.play.historical_pages import history_record

    env = Env(tmp_path)
    with closing(env.store):
        _released_replay(tagged, env)
        original = (env.v1 / SCENE).read_bytes()
        env.rescan()
        choice, = env.plan().review()["replay_candidates"]
        env.plan(replace(Selection.proposed(env.manifest), replay_bindings=(choice,))).apply()
        env.v1.rename(tmp_path / "offline")
        root = env.store.root
    secure(root)
    phone_root = phone_library(tmp_path / "phone")
    pair_devices(root, phone_root)
    with Device(root, runtime=False) as desktop, serving(desktop) as peer:
        with Device(phone_root, peers={DESKTOP: peer.address}, runtime=False) as phone:
            assert phone("sync", peer=DESKTOP)["status"] == "synced"
            store = phone.api.store
            api = AppApi(phone.api)
            request = {"chat": str(V1_CHAT), "audience": "director"}
            assert b64decode(phone("history.original", **request)["data"]) == original
            source = history_record(store.read(V1_CHAT).record, V1_CHAT).source
            index = source.original_ref(V1_CHAT)
            part, = descriptors(index, store.check_definition(index).envelope.payload, V1_CHAT, source)
            parts = definition_parts(SourceRef.parse(part["ref"]))
            path = "/".join(parts)
            approved = store.read_exact(path)
            altered = json.loads(approved)
            altered["payload"]["data"] = b64encode(b"?" * len(original)).decode()
            root.joinpath(*parts).write_text(json.dumps(altered), encoding="utf-8")
            assert phone("sync", peer=DESKTOP)["status"] == "conflicts"
            assert store.read_exact(path) == approved
            with pytest.raises(ApiRefused, match="original Markdown"):
                phone("history.original", **request)
            saved, = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": SCENE})["rows"]
            assert any(use["operation"] == "read_original" and use["status"] == "unavailable" for use in saved["uses"])
            assert phone("history.page", chat=str(V1_CHAT))["posts"][-1]["text"] == ACCEPTED


def test_tagged_branch_reuses_staged_post_ids_but_cannot_bind_a_reused_scene_filename(tmp_path, tagged):
    env = Env(tmp_path)
    with closing(env.store):
        released = _released_replay(tagged, env)
        collision = run_tagged(tagged, env, """
import json, sys
from grimoire.store import replay, scenes
from grimoire.store.branch import branch_scene
from grimoire.store.scenes.identity import scene_identity
from grimoire.store.scenes.paths import _scene_path

cid = sys.argv[2]
sid = replay.state(cid)["scene"]
before = scenes.read_scene(cid, sid)
other = branch_scene(cid, sid, len(before["messages"]) - 1, title="Copy of the staged walk")
copied = scenes.read_scene(cid, other)
different = scene_identity(cid, sid) != scene_identity(cid, other)
old = _scene_path(cid, sid)
renamed = old.with_name("010--prior-lifetime.md")
old.rename(renamed)
_scene_path(cid, other).rename(old)
print(json.dumps({"same_posts": [m.get("post_id") for m in before["messages"]] ==
                  [m.get("post_id") for m in copied["messages"]],
                  "different_scene": different}))
""")
        assert collision == {"same_posts": True, "different_scene": True}
        env.rescan()
        before = tree_digest(env.v1)
        plan = env.plan()
        mapped = plan.review()["mapping"]["scenes"]
        plan.apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        replay = AppApi(device.api).call("forks.imported_replay", DIRECTOR)
        assert replay["binding"] is None and replay["summary"]["scene"] == released["state"]["scene"]
        assert len(mapped) == 2
        for row in mapped:
            history = device("history.page", chat=row["chat"])
            assert all(text not in str(history) for text in (STAGED, WAITING, ACCEPTED))
    assert tree_digest(env.v1) == before


def test_damaged_counters_retain_steps_without_claiming_dependent_state():
    raw = json.dumps({"scene": SID, "done": "broken", "staged": {}, "steps": [
        {"kind": "generation", "messages": [{"content": HELD, "speaker": "Mara", "role": "assistant"}]},
    ]}).encode()
    summary, counts, problems, rows = read_replay(raw)
    assert summary["steps"] == 1 and summary["turns_left"] is None
    assert summary["next"] is None and summary["staged"] is None and counts["done"] is None
    assert {"invalid_done", "invalid_staged"} <= set(problems)
    assert rows[-1]["original"]["content"] == HELD


@pytest.mark.parametrize("failure", ["progress", "completed_step", "response_id", "response_part", "response_status"])
def test_unverified_renamed_replay_keeps_all_disputed_posts_out_of_play(tmp_path, tagged, failure):
    env = Env(tmp_path)
    with closing(env.store):
        released = _released_replay(tagged, env)
        record = released["record"]
        renamed = (env.v1 / SCENE).with_name("010--renamed-during-review.md")
        (env.v1 / SCENE).rename(renamed)
        if failure == "progress":
            record.update(done=0, staged=0, staged_steps=0)
        elif failure == "completed_step":
            first, second, *tail = record["steps"]
            record.update(steps=[second, first, *tail], mark=released["landed"], staged=0, staged_steps=0)
        else:
            record["steps"][2]["messages"][0][failure] = "different-source-response"
        raw = json.dumps(record).encode()
        write(env.v1, REPLAY, raw)
        env.rescan()
        plan = env.plan()
        preview = plan.review()
        assert not preview["replay_candidates"]
        assert any(row["reason"] == "replay_binding_required" for row in preview["unresolved"])
        chat = preview["mapping"]["scenes"][0]["chat"]
        env.v1.rename(tmp_path / "offline")
        plan.apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        assert device("history.page", chat=chat)["posts"] == []
        result = app.call("forks.imported_replay", DIRECTOR)
        assert result["available"] and result["binding"] is None and HELD in str(result["rows"])
        assert b64decode(app.call("forks.imported_replay_original", {
            **DIRECTOR, "path": REPLAY, "sha256": sha256(raw).hexdigest(),
        })["data"]) == raw


def test_missing_later_replay_page_reports_incomplete_archive_with_navigation(tmp_path):
    env = Env(tmp_path)
    with closing(env.store):
        record = {"scene": SID, "steps": [{"kind": "generation", "messages": [
            {"role": "assistant", "speaker": "Mara", "content": letter * 110_000}
            for letter in "abc"
        ]}]}
        write(env.v1, REPLAY, json.dumps(record))
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        store = device.api.store
        current = app.call("forks.imported_replay", DIRECTOR)
        edition = store.check_definition(SourceRef.parse(current["selected"])).envelope.payload
        assert current["pages"] >= 3
        absent = SourceRef.parse(edition["pages"][1]["ref"])
        root.joinpath(*definition_parts(absent)).unlink()
        page = app.call("forks.imported_replay", {**DIRECTOR, "page": 2})
        assert page["available"] and page["page_unavailable"] and page["rows"] == []
        assert (page["page"], page["pages"], page["selected"]) == (2, current["pages"], current["selected"])
        assert not app.call("forks.imported_replay", {**DIRECTOR, "page": 3})["page_unavailable"]
        saved, = app.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": REPLAY})["rows"]
        uses = {use["operation"]: use["status"] for use in saved["uses"]}
        assert uses["open_imported_replay"] == "unavailable" and uses["read_replay_original"] == "verified"


def test_held_immutable_replay_proofs_close_the_unchanged_prefix(tmp_path, tagged, monkeypatch):
    from grimoire.sync import turns

    env = Env(tmp_path)
    with closing(env.store):
        _released_replay(tagged, env)
        env.rescan()
        choice, = env.plan().review()["replay_candidates"]
        env.plan(replace(Selection.proposed(env.manifest), replay_bindings=(choice,))).apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        store = device.api.store
        app = AppApi(device.api)
        selected = app.call("forks.imported_replay", DIRECTOR)
        edition = SourceRef.parse(selected["selected"])
        ref = address(coordinates(ARCHIVE, ScopeRef(CAMPAIGN_ID), CAMPAIGN_ID))
        manifest = store.read_source(ref.source).manifest
        selector = ref.at(manifest.heads["index/current"])
        index = store.check_definition(selector).envelope.payload
        approval = SourceRef.parse(index["current"]["approval"])
        first_page = SourceRef.parse(store.check_definition(edition).envelope.payload["pages"][0]["ref"])
        guard = dispatch_guard(store, V1_CHAT, guard_basis(store, V1_CHAT), replay=dispatch_basis(store, V1_CHAT))
        assert device("history.page", chat=str(V1_CHAT))["posts"][-1]["text"] == ACCEPTED
        actual = turns.open_conflicts
        for pin in (selector, edition, approval, first_page):
            path = "/".join(address_parts(pin))
            approved_bytes = store.read_exact(path)

            def kept_deletion(library, folder, paths=(), **kwargs):
                if path in (folder, *kwargs.get("additional_paths", ())):
                    return {path: ()}, True
                return actual(library, folder, paths, **kwargs)

            with monkeypatch.context() as fake:
                fake.setattr(turns, "open_conflicts", kept_deletion)
                assert device("history.page", chat=str(V1_CHAT))["posts"] == []
                assert not dispatch_basis(store, V1_CHAT).qualified
                with pytest.raises(ApiRefused, match="replay evidence changed"):
                    with guard():
                        pytest.fail("A request using a held replay proof was allowed.")
                assert store.read_exact(path) == approved_bytes
                assert app.call("forks.imported_replay_original", DIRECTOR)["files"]


def test_malformed_slots_preserve_positions_and_duplicate_response_ids(tmp_path):
    env = Env(tmp_path)
    with closing(env.store):
        def message(text, part):
            return {"role": "assistant", "speaker": "Mara", "content": text, "response_id": "a" * 32,
                    "response_part": part}

        recorded = {"scene": SID, "done": 2, "cut": 0, "mark": 1, "staged": 0, "steps": [
            {"kind": "generation", "messages": [message("Part one.", "first"), None, message("Part two.", "second")]},
            None, {"kind": "kept", "messages": [message("x" * 200_000, "first")]},
            {"kind": "generation", "messages": [message("The remaining original.", "first")]},
        ]}
        recorded["steps"][0]["messages"][0]["post_id"] = "b" * 32
        recorded["steps"][3]["messages"][0]["post_id"] = "b" * 32
        raw = json.dumps(recorded).encode()
        write(env.v1, REPLAY, raw)
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        replay = app.call("forks.imported_replay", DIRECTOR)
        assert replay["summary"]["next"] == "verbatim" and replay["summary"]["turns_left"] == 1
        assert [r["problem"] for r in replay["rows"] if "problem" in r] == [
            "conflicting_post_id", "malformed_message", "malformed_step", "unrepresentable_message", "conflicting_post_id",
        ]
        head, _, tail, final = [r for r in replay["rows"] if "message" not in r]
        assert [r["step"] for r in (head, tail, final)] == [1, 3, 4]
        first, second, remaining = [r for r in replay["rows"] if "original" in r]
        assert (first["message"], second["message"], remaining["step"]) == (1, 3, 4)
        assert first["original"]["response_id"] == second["original"]["response_id"]
        assert second.get("problem") is None


def test_deep_replay_extensions_preserve_both_held_messages_and_original(tmp_path, tagged):
    env = Env(tmp_path)
    extension = {}
    for _ in range(96):
        extension = {"nested": extension}
    messages = [{"role": "assistant", "speaker": "Mara", "content": text} for text in ("A first reply.", "A second reply.")]
    messages[1]["extension"] = extension
    raw = json.dumps({"scene": SID, "steps": [{"kind": "kept", "messages": messages}]}).encode()
    with closing(env.store):
        write(env.v1, REPLAY, raw)
        expected = run_tagged(tagged, env, f"""
import json
from grimoire.store import replay
print(json.dumps([m["content"] for m in replay.held({CAMPAIGN_ID!r}, {SID!r})]))
""")
        assert expected == ["A first reply.", "A second reply."]
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        replay = api.call("forks.imported_replay", DIRECTOR)
        rows = [row for row in replay["rows"] if "message" in row]
        assert [row["original"]["content"] for row in rows] == expected
        assert [row["provenance"] for row in rows] == ["unplaced_original", "unplaced_original"]
        assert rows[1]["metadata_in_original"] and "extension" not in rows[1]["original"]
        result = api.call("forks.imported_replay_original", {**DIRECTOR, "path": REPLAY, "sha256": sha256(raw).hexdigest()})
        assert b64decode(result["data"]) == raw


def test_replay_original_download_requires_its_reviewed_attachment_index(tmp_path, tagged):
    from grimoire.history_original import file_records
    from grimoire.play.historical_pages import history_record
    from grimoire.store.envelope import record_document
    from grimoire.store.jsonfmt import render, thaw

    env = Env(tmp_path)
    with closing(env.store):
        _released_replay(tagged, env)
        env.rescan()
        replay = (env.v1 / REPLAY).read_bytes()
        markdown = (env.v1 / SCENE).read_bytes()
        env.plan().apply()
        env.v1.rename(tmp_path / "offline")
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        store = device.api.store
        digest = sha256(replay).hexdigest()
        replay_request = {**DIRECTOR, "path": REPLAY, "sha256": digest}
        scene_request = {"chat": str(V1_CHAT), "audience": "director"}
        assert b64decode(api.call("forks.imported_replay_original", replay_request)["data"]) == replay
        assert b64decode(device("history.original", **scene_request)["data"]) == markdown
        replay_pin = SourceFile(ARCHIVE, str(ScopeRef(CAMPAIGN_ID)), REPLAY, "replay_source", digest, len(replay)).pin
        scene_pin = history_record(store.read(V1_CHAT).record, V1_CHAT).source.original_ref(V1_CHAT)
        for pin, original in ((replay_pin, replay), (scene_pin, markdown)):
            item = store.check_definition(pin).envelope
            metadata = {name: thaw(value) for name, value in item.payload.items() if name != "chunks"}
            changed = b"?" + original[1:]
            for record in file_records(pin, metadata, item.extra["schema"], changed, OWNER):
                root.joinpath(*definition_parts(record.address)).write_bytes(render(record_document(record, None)))
        with pytest.raises(ApiRefused, match="original replay file"):
            api.call("forks.imported_replay_original", replay_request)
        with pytest.raises(ApiRefused, match="original Markdown"):
            device("history.original", **scene_request)
        assert api.call("forks.imported_replay", DIRECTOR)["available"]


@pytest.mark.parametrize("failure", ["corrupt", "selection"])
def test_malformed_or_declined_replay_protects_existing_history_without_claiming_a_binding(tmp_path, tagged, failure):
    env = Env(tmp_path)
    with closing(env.store):
        _released_replay(tagged, env)
        queue = (env.v1 / REPLAY).rename(tmp_path / "queue")
        env.rescan()
        env.plan().apply()
        queue.rename(env.v1 / REPLAY)
        if failure == "corrupt":
            write(env.v1, REPLAY, b"{truncated")
        env.rescan()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        assert WAITING in str(device("history.page", chat=str(V1_CHAT)))
        selection = Selection.proposed(env.manifest)
        if failure == "selection":
            selection = replace(selection, skip=frozenset({f"v1:{ARCHIVE}:{SCENE}"}))
        plan = plan_import(device.api.store, env.v1, env.manifest, handle=device.table.owner, owner=OWNER,
                           selection=selection, home=env.home, environ={})
        plan.apply()
        assert device("history.page", chat=str(V1_CHAT))["posts"] == []
        api = AppApi(device.api)
        assert not api.call("forks.imported_replay", DIRECTOR)["available"]
        files = api.call("forks.imported_replay_original", DIRECTOR)["files"]
        if failure == "corrupt":
            request = {**DIRECTOR, "path": REPLAY, "sha256": files[0]["sha256"]}
            assert b64decode(api.call("forks.imported_replay_original", request)["data"]) == b"{truncated"
        else:
            assert not files


def test_warm_legacy_only_chat_cannot_fall_back_to_raw_pages_after_replay_discovery(tmp_path, tagged, monkeypatch):
    from grimoire.play.historical_pages import history_record, story_pages
    from test_archaeologystore_scenarios import prior_without_pages

    env = Env(tmp_path)
    with closing(env.store):
        _released_replay(tagged, env)
        raw_queue = (env.v1 / REPLAY).rename(tmp_path / "queue")
        env.rescan()
        with monkeypatch.context() as prior:
            prior_without_pages(prior)
            env.plan().apply()
        assert history_record(env.store.read(V1_CHAT).record, V1_CHAT) is None
        assert story_pages(env.store, V1_CHAT) is None
        raw_queue.rename(env.v1 / REPLAY)
        env.rescan()
        selection = replace(Selection.proposed(env.manifest), skip=frozenset({f"v1:{ARCHIVE}:{SCENE}"}))
        env.plan(selection).apply()
        assert story_pages(env.store, V1_CHAT) == []
        assert env.store.read(V1_CHAT).record.extra["v1_replay"]["binding"] is None


def test_tagged_path_controls_mixed_case_replay_coverage_and_changed_source_refuses(tmp_path, tagged):
    env = Env(tmp_path)
    with closing(env.store):
        _released_replay(tagged, env)
        alias = f"{CAMPAIGN}/Replay.JSON"
        (env.v1 / REPLAY).rename(env.v1 / alias)
        expected = run_tagged(tagged, env, """
import json, sys
from grimoire.store import replay
print(json.dumps(replay.state(sys.argv[2]) is not None))
""")
        catalog = Catalog(env.store, home=env.home, environ={})
        selection = {"campaigns": [CAMPAIGN_ID]}
        first = catalog.refresh(env.v1, ARCHIVE)
        original = (env.v1 / alias).read_bytes()
        write(env.v1, alias, original + b"\n")
        if expected:
            with pytest.raises(ImportRefused) as stale:
                catalog.plan(ARCHIVE, first["generation"], selection, handle=handle(), owner=OWNER)
            assert stale.value.reason == "source_changed"
        first = catalog.refresh(env.v1, ARCHIVE)
        before = tree_digest(env.v1)
        catalog.plan(ARCHIVE, first["generation"], selection, handle=handle(), owner=OWNER).apply()
        assert tree_digest(env.v1) == before
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        assert app.call("forks.imported_replay", DIRECTOR)["available"] == expected
        found = app.call("forks.imported_replay_original", DIRECTOR)["files"]
        assert {item["path"] for item in found} == ({alias} if expected else set())


def test_tagged_literal_replay_wins_over_a_second_same_inode_spelling(tmp_path, tagged):
    env = Env(tmp_path)
    alias = f"{CAMPAIGN}/Replay.JSON"
    with closing(env.store):
        _released_replay(tagged, env)
        distinct_spelling = not (env.v1 / alias).exists()
        if distinct_spelling:
            (env.v1 / alias).hardlink_to(env.v1 / REPLAY)
        expected = run_tagged(tagged, env, """
import json, sys
from grimoire.store import replay
print(json.dumps(replay.state(sys.argv[2])))
""")
        assert expected["pending"] and expected["staged"]
        catalog = Catalog(env.store, home=env.home, environ={})
        inventory = catalog.refresh(env.v1, ARCHIVE)
        select = {"campaigns": [CAMPAIGN_ID]}
        preview = catalog.plan(ARCHIVE, inventory["generation"], select, handle=handle(), owner=OWNER).review()
        binding, = preview["replay_candidates"]
        if distinct_spelling:
            assert preview["file_coverage"][alias]["uses"] == [
                {"operation": "read_replay_original", "status": "excluded", "reason": "filename_not_effective"},
            ]
        plan = catalog.plan(ARCHIVE, inventory["generation"], {**select, "replay_bindings": [binding]},
                            handle=handle(), owner=OWNER)
        original = (env.v1 / REPLAY).read_bytes()
        env.v1.rename(tmp_path / "offline")
        plan.apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        assert app.call("forks.imported_replay", DIRECTOR)["summary"] == expected
        found, = app.call("forks.imported_replay_original", DIRECTOR)["files"]
        assert found["path"] == REPLAY
        assert b64decode(app.call("forks.imported_replay_original", {
            **DIRECTOR, "path": REPLAY, "sha256": sha256(original).hexdigest(),
        })["data"]) == original


def test_interrupted_replay_publication_recovers_one_approval(tmp_path, tagged, monkeypatch):
    env = Env(tmp_path)
    with closing(env.store):
        _released_replay(tagged, env)
    source = env.v1
    before = tree_digest(source)
    root = secured(tmp_path / "destination")
    scope = ScopeRef(CAMPAIGN_ID)
    slot = root.joinpath(*address_parts(scope))
    with Desk(root, home=env.home) as desk:
        inventory = desk("v1.catalog_refresh", archive_id=ARCHIVE, source=str(source))
        selection = {"whole_library": True}
        review = desk("v1.catalog_preview", archive_id=ARCHIVE, generation=inventory["generation"], selection=selection)
        candidate, = review["report"]["replay_candidates"]["rows"]
        selection["replay_bindings"] = [candidate]
        reviewed = desk("v1.catalog_preview", archive_id=ARCHIVE, generation=inventory["generation"], selection=selection)
        args = {"proposal": reviewed["proposal"], "digest": reviewed["digest"]}
        ops = desk.store._access.ops
        actual = ops.replace

        class Interrupted(BaseException):
            pass

        def interrupt(start, destination):
            actual(start, destination)
            if Path(start).name.startswith("rec") and Path(destination) == slot:
                raise Interrupted

        monkeypatch.setattr(ops, "replace", interrupt)
        with pytest.raises(Interrupted):
            desk("proposal.apply", **args)
        with LibraryStore.open(root, writable=False) as reader, pytest.raises(PendingRecovery):
            reader.read(scope)
    with Desk(root, home=env.home) as desk:
        status = desk("v1.status", operation_id=reviewed["proposal"])
        assert status["state"] == "applied" and read_receipts(desk.store, ARCHIVE).run == 1
        assert desk("proposal.apply", **args)["result"]["receipt"] == status["receipt"]
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        replay = app.call("forks.imported_replay", DIRECTOR)
        assert len(replay["editions"]) == 1 and replay["binding"]["chat"] == str(V1_CHAT)
        assert device("history.page", chat=str(V1_CHAT))["posts"][-1]["text"] == ACCEPTED
    assert tree_digest(source) == before


def test_held_or_damaged_current_replay_never_obscures_an_earlier_approval_and_kept_deletion_hides_link(
        tmp_path, tagged, monkeypatch):
    from grimoire.import_v1 import replay_archive
    from grimoire.sync import turns

    env = Env(tmp_path)
    with closing(env.store):
        _released_replay(tagged, env)
        env.rescan()
        first, = env.plan().review()["replay_candidates"]
        env.plan(replace(Selection.proposed(env.manifest), replay_bindings=(first,))).apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        store = device.api.store
        earlier = api.call("forks.imported_replay", DIRECTOR)["selected"]
        record = json.loads((env.v1 / REPLAY).read_bytes())
        record["created"] = "2026-01-02T03:04:00Z"
        write(env.v1, REPLAY, json.dumps(record))
        env.rescan()
        def plan(selection=None):
            return plan_import(store, env.v1, env.manifest, handle=device.table.owner, owner=OWNER,
                               selection=selection, home=env.home, environ={})

        newer, = plan().review()["replay_candidates"]
        plan(replace(Selection.proposed(env.manifest), replay_bindings=(newer,))).apply()
        env.v1.rename(tmp_path / "offline")
        current = api.call("forks.imported_replay", DIRECTOR)
        assert current["selected"] != earlier and current["binding"]["chat"] == str(V1_CHAT)
        ref = address(coordinates(ARCHIVE, ScopeRef(CAMPAIGN_ID), CAMPAIGN_ID))
        selector_path = replay_archive.manifest_parts(ref.source)
        previous_guard = replay_archive.held
        with monkeypatch.context() as fake:
            fake.setattr(replay_archive, "held", lambda library, path:
                         path == "/".join(selector_path) or previous_guard(library, path))
            offered = api.call("forks.imported_replay", DIRECTOR)
            assert offered["conflicted"] and [row["edition"] for row in offered["editions"]] == [earlier]
            assert not api.call("forks.imported_replay", {**DIRECTOR, "edition": current["selected"]})["available"]
            assert api.call("forks.imported_replay", {**DIRECTOR, "edition": earlier})["available"]
        path = "/".join(address_parts(V1_CHAT))
        actual = turns.open_conflicts
        with monkeypatch.context() as fake:
            def deletion(*args, **kwargs):
                if path in kwargs.get("additional_paths", ()):
                    return {path: ()}, True
                return actual(*args, **kwargs)

            fake.setattr(turns, "open_conflicts", deletion)
            still_typed = api.call("forks.imported_replay", DIRECTOR)
            assert still_typed["available"] and still_typed["binding"] is None and still_typed["summary"]["pending"] is None
            assert device("history.page", chat=str(V1_CHAT))["posts"] == []
        manifest = store.read_source(ref.source).manifest
        selector = ref.at(manifest.heads["index/current"])
        selector_file = root.joinpath(*definition_parts(selector))
        selector_bytes = selector_file.read_bytes()
        selector_file.unlink()
        try:
            offered = api.call("forks.imported_replay", DIRECTOR)
            assert not offered["available"] and offered["unavailable"]
            assert earlier in {row["edition"] for row in offered["editions"]}
            preserved = api.call("forks.imported_replay", {**DIRECTOR, "edition": earlier})
            assert preserved["available"] and preserved["binding"] is None and HELD in str(preserved["rows"])
            assert device("history.page", chat=str(V1_CHAT))["posts"] == []
        finally:
            selector_file.write_bytes(selector_bytes)
        edition = SourceRef.parse(current["selected"])
        approval = replay_archive.approval_address(edition)
        pin = approval.at(manifest.heads[f"{approval.kind}/{approval.entity_id}"])
        root.joinpath(*definition_parts(pin)).unlink()
        offered = api.call("forks.imported_replay", DIRECTOR)
        assert offered["unavailable"] and [row["edition"] for row in offered["editions"]] == [earlier]
        assert api.call("forks.imported_replay", {**DIRECTOR, "edition": earlier})["available"]


def test_invalid_replay_header_text_retains_the_readable_backlog(tmp_path):
    env = Env(tmp_path)
    with closing(env.store):
        raw = json.dumps({"scene": "\ud800", "created": "\ud800", "steps": [
            {"kind": "verbatim", "messages": [{"role": "user", "speaker": "", "content": "Readable older dialogue."}]},
        ]}).encode()
        write(env.v1, REPLAY, raw)
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        replay = api.call("forks.imported_replay", DIRECTOR)
        assert replay["problems"] == ["invalid_scene", "invalid_created"]
        assert replay["rows"][-1]["original"]["content"] == "Readable older dialogue."
        args = {**DIRECTOR, "path": REPLAY, "sha256": sha256(raw).hexdigest()}
        assert b64decode(api.call("forks.imported_replay_original", args)["data"]) == raw


def test_replay_source_coverage_reports_when_rendering_rules_still_need_a_projection(tmp_path, tagged):
    env = Env(tmp_path)
    with closing(env.store):
        _released_replay(tagged, env)
        write(env.v1, f"{CAMPAIGN}/regex.json", '{"rules":[{"name":"Quay wording","find":"bell","replace":"chime"}]}')
        env.rescan()
        first, = env.plan().review()["replay_candidates"]
        plan = env.plan(replace(Selection.proposed(env.manifest), replay_bindings=(first,)))
        assert any(row["reason"] == "replay_rendering_rules_unverified" for row in plan.review()["unresolved"])
        plan.apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        page = device("history.page", chat=str(V1_CHAT))
        assert page["posts"] == [] and page["replay_projection_reason"] == "replay_rendering_rules_unverified"
        found, = app.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": REPLAY})["rows"]
        uses = {row["operation"]: row for row in found["uses"]}
        assert uses["open_imported_replay"]["status"] == "verified"
        assert uses["use_replay_prefix"]["status"] == "pending"
