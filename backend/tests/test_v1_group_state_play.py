"""Released group activation and the explicitly requested V2 Director brief."""
import io
import json
import os
import subprocess
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from threading import Event, Thread
from urllib.parse import quote

import pytest
from grimoire.app.appapi import AppApi
from grimoire.core.identity import SourceRef
from grimoire.import_v1.group_state import LABELS, directory, view
from grimoire.play.stages import StageBook
from grimoire.staging import Area, Placement, Stage
from grimoire.textapi import ApiRefused
from import_fixtures import ARCHIVE, CAMPAIGN_ID, Env
from scene_fixtures import MARA, SERAPHINE, SERAPHINE_CARD, SERAPHINE_DIR, V1_CHAT, say, secure
from store_helpers import OWNER
from test_v1_catalog_browser import browser, serve  # noqa: F401
from test_v1_group_state_release import INHERITED, add_groups
from test_v1_play_state_wire import prompts, scenario
from test_v1_portrayal_previous_client import REPO, run_previous
from test_v1_portrayal_release import run_tagged, tagged  # noqa: F401
from textapi_fixtures import Device
from v1_fixture import CAMPAIGN, SID, frontmatter, sha, write

CHAT = {"chat": str(V1_CHAT)}
GOAL = "Keep the southern gate closed until dusk."
SECRET = "The tide captain forged the beacon charter."
SIBLING = "The inkkeepers move their books upstairs."
RESTRICTED = {
    "night-couriers": ("Night Couriers", "beacon", "secret", "Their passage runs under the quay."),
    "sealed-watch": ("Sealed Watch", "beacon", "gm-only", "A hidden watch meets at sunset."),
    "old-marsh": ("Old Marsh", "fen", "public", "The marsh speakers stay behind."),
}
PRE_GROUP_PLAY = "84719f55dd21c8ee2f1ed891df0b34a2e9354297"


def _groups(root):
    add_groups(root)
    write(root, "worlds/saltmarch/groups/tide-wardens.md",
          frontmatter([("name", "Tide Wardens"), ("keys", "beacon")]))
    write(root, INHERITED, f"## Goals\n{GOAL}\n\n## Secrets\n{SECRET}\n")


def _sibling(root):
    write(root, f"{CAMPAIGN}/groups/inkkeepers.md", frontmatter([("name", "Local Inkkeepers"), ("keys", "beacon")]))
    write(root, f"{CAMPAIGN}/groups/inkkeepers/state.md", f"## Goals\n{SIBLING}\n")


def library(tmp_path, compare=None):
    env = Env(tmp_path)
    with closing(env.store):
        _groups(env.v1)
        if compare is not None:
            compare(env)
        env.rescan()
        plan = env.plan()
        env.v1.rename(tmp_path / "offline")
        plan.apply()
        root = env.store.root
    secure(root)
    return root


def _post(device):
    device("continue", **CHAT)
    app = scenario(device, CHAT["chat"])
    device("post", **CHAT, text="I look at the BEACON.")
    return app


def _edit(device, *, goals):
    store, handle = device.api.store, device.api.owner_handle
    group, = [row for row in directory(store, OWNER, CAMPAIGN_ID) if row["id"] == "tide-wardens"]
    ref = SourceRef.parse(group["ref"])
    state = view(store, handle, OWNER, CAMPAIGN_ID, ref)
    submitted = {**{field: state[field] for field in LABELS}, "goals": goals}
    return view(store, handle, OWNER, CAMPAIGN_ID, ref, edit=(state["etag"], submitted))


def test_independent_local_group_activates_when_world_source_is_unavailable(tmp_path):
    from grimoire.import_v1.authored_scope import _scope
    from grimoire.store.layout import manifest_parts

    def local_cast(env):
        _sibling(env.v1)
        detached = ["characters/mara", "characters/seraphine", "pcs/winifred", "groups/inkkeepers"]
        write(env.v1, f"{CAMPAIGN}/detached.json", json.dumps(detached))

    root = library(tmp_path, local_cast)
    with Device(root, [say("The quay is quiet.")]) as device:
        app = _post(device)
        before = app.call("play.director_group_preview", CHAT)
        assert {row["fields"]["goals"] for row in before["groups"]} == {GOAL, SIBLING}
        store = device.api.store
        world = _scope(store, CAMPAIGN_ID).world
        root.joinpath(*manifest_parts(world.source)).rename(tmp_path / "unavailable-world-manifest.json")
        local, = [row for row in directory(store, OWNER, CAMPAIGN_ID) if row["id"] == "inkkeepers"]
        assert local["status"] == "ok"
        after = app.call("play.director_group_preview", CHAT)
        assert {row["fields"]["goals"] for row in after["groups"]} == {SIBLING}
        app.call("play.ask_director_with_group_state", CHAT)
        wire, = prompts(device)
        assert SIBLING in wire and GOAL not in wire and SECRET not in wire


def test_director_preview_and_explicit_request_share_released_public_group_state(tmp_path, tagged):  # noqa: F811
    def released(env):
        _sibling(env.v1)
        for folder in (SERAPHINE_DIR, f"{CAMPAIGN}/characters/seraphine"):
            write(env.v1, f"{folder}/default.json", SERAPHINE_CARD)
        cast_path = f"{CAMPAIGN}/appearances.json"
        appearances = json.loads((env.v1 / cast_path).read_text(encoding="utf-8"))
        appearances["characters/seraphine"]["base"] = sha(SERAPHINE_CARD)
        write(env.v1, cast_path, json.dumps(appearances))
        for group, (name, key, policy, goal) in RESTRICTED.items():
            write(env.v1, f"worlds/saltmarch/groups/{group}.md",
                  frontmatter([("name", name), ("keys", key), ("secrecy", policy)]))
            write(env.v1, f"{CAMPAIGN}/groups/{group}/state.md", f"## Goals\n{goal}\n")
        comparison = run_tagged(tagged, env, """
import json, sys
from grimoire.store.context import assemble, world_state
cid, sid = sys.argv[2], "001--the-tide-comes-in"
world_state.semantic.recall_scored = lambda rows, *args, **kwargs: [
    (row, 0.99) for row in rows if row["id"] == "old-marsh"
]
director = assemble._assemble(cid, sid, wi_seed="I look at the BEACON.")
actors = [assemble._assemble(cid, sid, actor_ref=actor, wi_seed="I look at the BEACON.")["data"]
          for actor in ("characters:mara", "characters:seraphine")]
data = director["data"]
print(json.dumps({
    "public": {row["name"]: row["goals"] for row in data["group_states"]},
    "public_secrets": {row["name"]: row["secrets"] for row in data["group_states"]},
    "secret": {row["name"]: row["goals"] for row in data["secret_group_states"]},
    "recall": [hit.ref for hit in director["wi_result"].recalled],
    "actor_group_states": [row["group_states"] + row["secret_group_states"] for row in actors],
}))
""")
        assert comparison["public"] == {"Tide Wardens": GOAL, "Local Inkkeepers": SIBLING}
        assert comparison["public_secrets"]["Tide Wardens"] == SECRET
        assert comparison["secret"] == {"Night Couriers": RESTRICTED["night-couriers"][3]}
        assert comparison["recall"] == ["groups:old-marsh"]
        assert comparison["actor_group_states"] == [[], []]
    root = library(tmp_path, released)
    with Device(root, [say("The lamp bends."), say("The lantern flickers."), say("The wind rises.")]) as device:
        app = _post(device)
        device("generate", **CHAT, speakers=[str(MARA), str(SERAPHINE)])
        preview = app.call("play.director_group_preview", CHAT)
        assert {row["name"]: row["fields"]["goals"] for row in preview["groups"]} == {
            "Tide Wardens": GOAL, "Local Inkkeepers": SIBLING,
        }
        assert SECRET not in str(preview)
        assert [row["reason"] for row in preview["pending"]].count("protected_group") == 2
        assert len(prompts(device)) == 2
        app.call("play.ask_director_with_group_state", {**CHAT, "response": {"response_continuation_words": "27"}})
        first, second, body = prompts(device)
        assert all(GOAL not in prompt and SIBLING not in prompt for prompt in (first, second))
        assert GOAL in body and SIBLING in body
        assert "At most 27 words" in body
        assert all(text not in prompt for prompt in (first, second, body)
                   for text in (SECRET, *(values[3] for values in RESTRICTED.values())))
        with pytest.raises(ApiRefused) as refused:
            app.call("chronicle.group_states", {"campaign": CAMPAIGN_ID, "audience": "table"})
        assert refused.value.reason == "director_only"


@pytest.mark.parametrize("only_secrets", (False, True))
def test_already_reviewed_group_state_coverage_can_be_checked_live(tmp_path, only_secrets):
    from grimoire.import_v1 import read_receipts
    from grimoire.import_v1.file_coverage import receipt_page

    def configure(env):
        if only_secrets:
            write(env.v1, INHERITED, f"## Secrets\n{SECRET}\n")

    root = library(tmp_path, configure)
    with Device(root, runtime=False) as device:
        store = device.api.store
        original = read_receipts(store, ARCHIVE).report["file_coverage"]
        report = receipt_page(store, original, ARCHIVE, OWNER, path=INHERITED)
        use, = [row for row in report["rows"][0]["uses"] if row["operation"] == "use_group_state_in_play"]
        assert (use["status"], use["reason"]) == (
            ("pending", "group_secrets_withheld") if only_secrets else ("supported", "explicit_director_keyword_activation")
        )
        assert use["withheld_fields"] == ["secrets"]
        assert read_receipts(store, ARCHIVE).report["file_coverage"] == original
        shown = _post(device).call("play.director_group_preview", CHAT)
        assert bool(shown["groups"]) is not only_secrets
        assert "group_secrets_withheld" in [row["reason"] for row in shown["pending"]]
        assert SECRET not in str(shown)


def test_unknown_group_control_stays_in_owner_view_and_out_of_director_play(tmp_path):
    from grimoire.import_v1 import read_receipts
    from grimoire.import_v1.file_coverage import receipt_page

    def configure(env):
        _sibling(env.v1)
        write(env.v1, "worlds/saltmarch/groups/tide-wardens.md",
              frontmatter([("name", "Tide Wardens"), ("keys", "beacon"), ("case_sensitive", "true")]))
        write(env.v1, f"{CAMPAIGN}/groups/inkkeepers.md", frontmatter([
            ("name", "Local Inkkeepers"), ("keys", "beacon"), ("group_type", "Guild"),
            ("leader", "characters:mara"), ("headquarters", "locations:quay"), ("sd_prompt", "Ink sketch"),
        ]))

    root = library(tmp_path, configure)
    with Device(root, [say("The quay is quiet.")]) as device:
        store, handle = device.api.store, device.api.owner_handle
        group, = [row for row in directory(store, OWNER, CAMPAIGN_ID) if row["id"] == "tide-wardens"]
        ref = SourceRef.parse(group["ref"])
        assert view(store, handle, OWNER, CAMPAIGN_ID, ref)["goals"] == GOAL
        assert store.check_definition(ref).envelope.payload["v1_record"]["frontmatter"]["case_sensitive"] == "true"
        coverage = read_receipts(store, ARCHIVE).report["file_coverage"]
        report = receipt_page(store, coverage, ARCHIVE, OWNER, path=INHERITED)
        use, = [row for row in report["rows"][0]["uses"] if row["operation"] == "use_group_state_in_play"]
        assert (use["status"], use["reason"]) == ("pending", "activation_pending")
        app = _post(device)
        shown = app.call("play.director_group_preview", CHAT)
        assert {row["fields"]["goals"] for row in shown["groups"]} == {SIBLING}
        assert {"ref": str(ref), "reason": "activation_pending"} in shown["pending"]
        app.call("play.ask_director_with_group_state", CHAT)
        wire, = prompts(device)
        assert SIBLING in wire and GOAL not in wire and SECRET not in wire


def test_browser_shows_preview_then_asks_the_director_in_the_existing_chat(tmp_path, browser):  # noqa: F811
    from playwright.sync_api import expect

    root = library(tmp_path)
    with Device(root, runtime=False) as device:
        _post(device)
    with serve(root, steps=[say("The quay is quiet.")]) as url:
        page = browser.new_page()
        try:
            page.goto(url)
            page.get_by_role("heading", name="Your characters").wait_for()
            page.evaluate("route => location.hash = route", "#/chat/" + quote(str(V1_CHAT), safe=""))
            page.get_by_role("button", name="Preview Director group context").click()
            expect(page.get_by_text(GOAL, exact=True)).to_be_visible()
            expect(page.get_by_text("Some groups use V1 keywords or activation rules that still need migration.",
                                    exact=True)).to_be_visible()
            expect(page.get_by_text("Group Secrets are available in the Director's library view.", exact=True)).to_be_visible()
            expect(page.get_by_text(SECRET, exact=True)).to_have_count(0)
            page.get_by_text("Response length for this turn", exact=True).click()
            words = page.get_by_label("Word limit", exact=True)
            words.fill("27")
            with page.expect_response(lambda result: result.url.endswith("/api/play.ask_director_with_group_state")) as reply:
                page.get_by_role("button", name="Ask the director", exact=True).click()
            assert reply.value.ok
            assert reply.value.request.post_data_json["response"] == {"response_continuation_words": "27"}
            expect(page.get_by_text("The quay is quiet.", exact=True)).to_be_visible()
            expect(words).to_have_value("")
        finally:
            page.close()


def test_no_echo_from_the_protected_fields_and_ordinary_director_fallback_stays_separate(tmp_path):
    root = library(tmp_path)
    with Device(root, [say("The lamp bends in the wind."), say("The quay is quiet.")]) as device:
        app = _post(device)
        device("generate", **CHAT, director=True, speakers=[])
        current, = prompts(device)
        assert GOAL not in current and SECRET not in current
        _edit(device, goals="The captain insists. " + SECRET)
        shown = app.call("play.director_group_preview", CHAT)
        assert shown["groups"] == []
        assert any(row["reason"] == "protected_group_state" for row in shown["pending"])
        app.call("play.ask_director_with_group_state", CHAT)
        assert len(prompts(device)) == 2
        assert all(SECRET not in body for body in prompts(device))


def test_npc_line_cannot_activate_a_group_for_a_later_unrecorded_table_member(tmp_path):
    root = library(tmp_path)
    with Device(root, [say("The beacon glows."), say("The quay is quiet.")]) as device:
        device("continue", **CHAT)
        runner = device.api.runner
        cast = runner.open(V1_CHAT).cast
        runner.stages = StageBook()
        runner.stages.put(V1_CHAT, Stage(V1_CHAT.campaign_id, V1_CHAT.chat_id, 0, (Area("room"),), (), cast,
                                        tuple(Placement(actor, area="room") for actor in cast)))
        app = scenario(device, CHAT["chat"])
        device("post", **CHAT, text="I set down my coat.")
        scene = device("generate", **CHAT, speakers=[str(MARA)])
        device("keep", **CHAT, take=1, turn=scene["turns"][-1]["turn"])
        before = app.call("play.director_group_preview", CHAT)
        assert before["groups"][0]["fields"]["goals"] == GOAL
        runner.seat_player(V1_CHAT, device.api.owner_handle, MARA, "human:visitor")
        assert not app.call("play.director_group_preview", CHAT)["groups"]
        app.call("play.ask_director_with_group_state", CHAT)
        _, director = prompts(device)
        assert GOAL not in director


@pytest.mark.parametrize("staged", [False, True])
def test_kept_native_director_line_requires_the_current_table_audience(tmp_path, staged):
    from grimoire.play.group_state import _visible_posts

    root = library(tmp_path)
    with Device(root, [say("The BEACON is lit."), say("The quay is quiet.")]) as device:
        device("continue", **CHAT)
        runner = device.api.runner
        if staged:
            cast = runner.open(V1_CHAT).cast
            runner.stages = StageBook()
            runner.stages.put(V1_CHAT, Stage(V1_CHAT.campaign_id, V1_CHAT.chat_id, 0, (Area("room"),), (), cast,
                                            tuple(Placement(actor, area="room") for actor in cast)))
        app = scenario(device, CHAT["chat"])
        device("post", **CHAT, text="I check the door.")
        generated = device("generate", **CHAT, speakers=[], director=True)
        device("keep", **CHAT, take=1, turn=generated["turns"][-1]["turn"])
        group, = app.call("play.director_group_preview", CHAT)["groups"]
        assert group["fields"]["goals"] == GOAL
        scene = runner.open(V1_CHAT)
        record = scene.records[-1]
        unproved = record.with_take(replace(record.kept, calls=()))
        opening = replace(record, origin="opening", post=None, also=())
        assert _visible_posts(scene, (unproved,)) == ("I check the door.",)
        assert _visible_posts(scene, (opening,)) == ()
        runner.seat_player(V1_CHAT, device.api.owner_handle, MARA, "human:visitor")
        assert not app.call("play.director_group_preview", CHAT)["groups"]


@pytest.mark.parametrize("narrator", [False, True])
def test_recent_group_window_counts_eight_visible_posts_and_kept_lines(tmp_path, narrator):
    root = library(tmp_path)
    with Device(root, [say("The tide rises.")] * 4) as device:
        app = _post(device)
        for turn in range(4):
            if turn:
                device("post", **CHAT, text="I look down the quay.")
            generated = device("generate", **CHAT, speakers=[] if narrator else [str(MARA)], director=narrator)
            device("keep", **CHAT, take=1, turn=generated["turns"][-1]["turn"])
        assert app.call("play.director_group_preview", CHAT)["groups"][0]["fields"]["goals"] == GOAL
        device("post", **CHAT, text="I head for the gate.")
        assert not app.call("play.director_group_preview", CHAT)["groups"]


def test_compare_keeps_native_director_narration_in_the_group_window(tmp_path):
    root = library(tmp_path)
    with Device(root, [say("The BEACON is lit."), say("Mara listens."), say("The watch changes.")]) as device:
        device("continue", **CHAT)
        app = scenario(device, CHAT["chat"])
        device("post", **CHAT, text="I check the door.")
        device("generate", **CHAT, speakers=[], director=True)
        device("generate", **CHAT, speakers=[str(MARA)])
        runner = device.api.runner
        record = runner.open(V1_CHAT).records[-1]
        assert not app.call("play.director_group_preview", CHAT)["groups"]
        chosen = [line.line_id for take in record.takes for line in take.shown()]
        app.call("play.keep_lines", {**CHAT, "turn": record.turn_id, "lines": chosen})
        kept = runner.open(V1_CHAT).records[-1].kept
        assert not kept.calls and len(kept.shown()) == 2
        assert app.call("play.director_group_preview", CHAT)["groups"][0]["fields"]["goals"] == GOAL
        device("post", **CHAT, text="I look at the water.")
        app.call("play.ask_director_with_group_state", CHAT)
        assert GOAL in prompts(device)[-1] and SECRET not in prompts(device)[-1]


@pytest.mark.parametrize("staged", [False, True])
def test_owner_only_table_matches_kept_lines_only_with_proven_visibility(tmp_path, staged):
    def owner_only(env):
        source = env.v1 / CAMPAIGN / "scenes" / f"{SID}.md"
        original = source.read_text(encoding="utf-8")
        source.write_text(original.replace("\n---\n", "\npcless: true\n---\n", 1), encoding="utf-8")
        cast = env.v1 / CAMPAIGN / "appearances.json"
        appearances = json.loads(cast.read_text(encoding="utf-8"))
        appearances["pcs/winifred"].update(scenes=[], presence={})
        cast.write_text(json.dumps(appearances), encoding="utf-8")

    root = library(tmp_path, owner_only)
    with Device(root, [say("The beacon is waiting."), say("A lamp lights the quay.")]) as device:
        device("continue", **CHAT)
        runner = device.api.runner
        assert runner.open(V1_CHAT).players == ()
        if staged:
            cast = runner.open(V1_CHAT).cast
            runner.stages = StageBook()
            runner.stages.put(V1_CHAT, Stage(V1_CHAT.campaign_id, V1_CHAT.chat_id, 0, (Area("room"),), (), cast,
                                            tuple(Placement(actor, area="room") for actor in cast)))
        app = scenario(device, CHAT["chat"])
        result = device("generate", **CHAT, speakers=[str(MARA)])
        device("keep", **CHAT, take=1, turn=result["turns"][-1]["turn"])
        preview = app.call("play.director_group_preview", CHAT)
        if staged:
            assert not preview["groups"]
        else:
            group, = preview["groups"]
            assert group["fields"]["goals"] == GOAL
            app.call("play.ask_director_with_group_state", CHAT)
            assert GOAL in prompts(device)[-1] and SECRET not in prompts(device)[-1]


def test_new_review_upgrades_actual_previous_group_import_with_legacy_edits_and_control(tmp_path):
    from grimoire.import_v1 import read_receipts
    from review_fixtures import Desk

    available = subprocess.run(["git", "cat-file", "-e", PRE_GROUP_PLAY + "^{commit}"], cwd=REPO, capture_output=True)
    if available.returncode:
        if os.environ.get("GRIMOIRE_REQUIRE_RELEASED_READER") == "1":
            pytest.fail("The pre-play Group State client is unavailable in the compatibility run.")
        pytest.skip("The pinned pre-play Group State client is unavailable in this checkout.")
    env = Env(tmp_path)
    _groups(env.v1)
    root = env.store.root
    env.store.close()
    old = tmp_path / "previous"
    old.mkdir()
    archive = subprocess.check_output(
        ["git", "archive", "--format=zip", PRE_GROUP_PLAY, "--", "backend/src/grimoire"], cwd=REPO)
    with zipfile.ZipFile(io.BytesIO(archive)) as files:
        files.extractall(old)
    assert run_previous(old, env, """
import json, sys
from pathlib import Path
from grimoire.import_v1 import plan_import, read_receipts
from grimoire.store import LibraryStore
from image_fixtures import handle
from import_fixtures import ARCHIVE, CLOCK, reviewed_manifest
from store_helpers import OWNER
source, root, home = map(Path, sys.argv[1:4])
with LibraryStore.open(root) as store:
    plan_import(store, source, reviewed_manifest(source, root, home), handle=handle(), owner=OWNER,
                home=home, environ={}, clock=lambda: CLOCK).apply()
    print(json.dumps("group_activation" not in read_receipts(store, ARCHIVE).report))
""", env.v1, root, env.home)
    secure(root)
    revised = "Move the beacons to the harbor mouth."
    with Device(root, runtime=False) as device:
        app = _post(device)
        _edit(device, goals=revised)
        preview = app.call("play.director_group_preview", CHAT)
        assert not preview["groups"] and any(row["reason"] == "group_policy_unverified" for row in preview["pending"])
        ledger = f"campaigns/{CAMPAIGN_ID}"
        before = device.api.store.read_ledger(ledger).head
        assert before is not None
    with Desk(root, home=env.home) as desk:
        inventory = desk("v1.catalog_refresh", archive_id=ARCHIVE, source=str(env.v1))
        preview = desk("v1.catalog_preview", archive_id=ARCHIVE, generation=inventory["generation"],
                       selection={"whole_library": True})
        desk("proposal.apply", proposal=preview["proposal"], digest=preview["digest"])
        assert read_receipts(desk.store, ARCHIVE).report["group_activation"][CAMPAIGN_ID]["policy"] == "direct_keywords"
        assert desk.store.read_ledger(ledger).head == before
    with Device(root, [say("The quay is quiet.")]) as device:
        app = AppApi(device.api)
        preview = app.call("play.director_group_preview", CHAT)
        assert preview["groups"][0]["fields"]["goals"] == revised
        app.call("play.ask_director_with_group_state", CHAT)
        body, = prompts(device)
        assert revised in body and GOAL not in body and SECRET not in body


def test_pending_v1_pins_hold_the_group_even_when_its_basic_key_matches(tmp_path):
    from v1_fixture import CAMPAIGN

    def pins(env):
        write(env.v1, f"{CAMPAIGN}/pins.json",
              '{"*:groups:tide-wardens":{"ref":"groups:tide-wardens","mode":"exclude","scope":"campaign"}}')

    root = library(tmp_path, pins)
    with Device(root, [say("The quay is quiet.")]) as device:
        app = _post(device)
        preview = app.call("play.director_group_preview", CHAT)
        assert not preview["groups"]
        assert any(row["reason"] == "group_pins_pending" for row in preview["pending"])
        app.call("play.ask_director_with_group_state", CHAT)
        body, = prompts(device)
        assert GOAL not in body


def test_oversized_local_group_does_not_displace_a_fitting_inherited_sibling(tmp_path):
    from grimoire.context import Budget
    from v1_fixture import CAMPAIGN

    def configure_local(env):
        write(env.v1, f"{CAMPAIGN}/groups/inkkeepers.md",
              frontmatter([("name", "Local Inkkeepers"), ("keys", "beacon")]))
        write(env.v1, f"{CAMPAIGN}/groups/inkkeepers/state.md", "## Goals\n" + ("One large record. " * 850))

    root = library(tmp_path, configure_local)
    with Device(root, [say("The quay is quiet.")]) as device:
        app = _post(device)
        device.api.runner.budget = Budget(1200)
        preview = app.call("play.director_group_preview", CHAT)
        assert [row["name"] for row in preview["groups"]] == ["Tide Wardens"]
        assert any(row["reason"] == "group_state_over_budget" for row in preview["pending"])
        app.call("play.ask_director_with_group_state", CHAT)
        body, = prompts(device)
        assert GOAL in body and "One large record." not in body


@pytest.mark.parametrize("budget", (225, 228))
def test_director_reserves_the_one_shot_response_limit_before_fitting_groups(tmp_path, budget):
    from grimoire.context import Budget
    from grimoire.context.model import estimate_tokens

    root = library(tmp_path, lambda env: _sibling(env.v1))
    with Device(root, [say("The quay is quiet.")]) as device:
        app = _post(device)
        device.api.runner.budget = Budget(budget)
        preview = app.call("play.director_group_preview", CHAT)
        assert len(preview["groups"]) == 1
        assert any(row["reason"] == "group_state_over_budget" for row in preview["pending"])
        app.call("play.ask_director_with_group_state", {**CHAT, "response": {"response_continuation_words": "27"}})
        sent, = device.table.harness.transport.sends
        messages = json.loads(sent.body)["messages"]
        assert sum(estimate_tokens(message["content"]) + 4 for message in messages) <= budget
        prompt, = prompts(device)
        assert "At most 27 words" in prompt
        assert sum(goal in prompt for goal in (GOAL, SIBLING)) == 1
        assert SECRET not in prompt


@pytest.mark.parametrize("competing", (None, "manifest", "definition", "guidance"))
def test_cold_peer_uses_edited_group_state_without_another_v1_import(tmp_path, monkeypatch, competing):
    from grimoire.import_v1.catalog import Catalog
    from grimoire.import_v1.group_state import _bindings
    from grimoire.import_v1.portrayal_sidecars import FieldEvidence
    from grimoire.peersync import resolve_conflict, transfer
    from grimoire.store import etag
    from grimoire.store.layout import definition_parts
    from grimoire.sync.turns import open_conflicts
    from import_fixtures import build_two_npc_library
    from peersync_helpers import DESKTOP, PHONE, Device as PeerDevice, paired, serving
    from test_peersync_v1_authored import exchange

    desktop, phone, _ = paired(tmp_path)
    contested = None
    with closing(desktop), closing(phone):
        v1 = build_two_npc_library(tmp_path / "v1")
        _groups(v1)
        _sibling(v1)
        home = tmp_path / "review"
        home.mkdir()
        catalog = Catalog(desktop.store, home=home, environ={})
        reviewed = catalog.refresh(v1, ARCHIVE)
        plan = catalog.plan(ARCHIVE, reviewed["generation"], {"whole_library": True}, handle=desktop.handle, owner=OWNER)
        v1.rename(tmp_path / "unplugged")
        plan.apply()
        assert exchange(desktop, phone).status == "synced"
        if competing in ("definition", "guidance"):
            pin, coordinate, _ = next(row for row in _bindings(phone.store, OWNER, CAMPAIGN_ID, FieldEvidence(phone.store))
                                      if row[2]["id"] == "tide-wardens")
            if competing == "guidance":
                head = phone.store.read_source(coordinate.source).manifest.heads["guidance/current"]
                pin = coordinate.ref.at(head)
            parts = definition_parts(pin)
            contested = "/".join(parts)
            basis = phone.store.read_exact(contested)
            # Byte-distinct replicas can describe the same logical revision.
            phone.store.root.joinpath(*parts).write_bytes(basis + b" \n")
            desktop.store.root.joinpath(*parts).write_bytes(basis + b"  \n")
    changed = GOAL if contested is not None else "The wardens close the northern gate."
    if competing == "manifest":
        with Device(tmp_path / PHONE, runtime=False) as receiver:
            _edit(receiver, goals=changed)
        with Device(tmp_path / DESKTOP, runtime=False) as sender:
            _edit(sender, goals="The wardens open both gates.")
    with Device(tmp_path / PHONE, [say("The quay is quiet.")] * 3) as receiver:
        app = _post(receiver)
        store, authority = receiver.api.store, receiver.api.authority
        goals = lambda: {row["fields"]["goals"] for row in app.call("play.director_group_preview", CHAT)["groups"]}
        if competing:
            assert goals() == {changed, SIBLING}
            with closing(PeerDevice.reopen(tmp_path, DESKTOP)) as sender, serving(sender) as server:
                transport = receiver.table.harness.transport
                connect = transport.connect
                conflicts = []

                def connect_and_sync(*args):
                    connected = connect(*args)
                    report = transfer(store, authority, DESKTOP, server.address)
                    assert report.status == "conflicts"
                    conflicts.extend(report.conflicts)
                    return connected

                with monkeypatch.context() as patch:
                    patch.setattr(transport, "connect", connect_and_sync)
                    app.call("play.ask_director_with_group_state", CHAT)
                assert not transport.sends
                (conflict,) = conflicts
                if contested is not None:
                    assert conflict.path == contested
                    assert store.read_exact(contested) == basis + b" \n"
                remote = sender.store.read_exact(conflict.path)
                competing_bytes, complete = open_conflicts(store, conflict.path, (conflict.path,), require_kept=True)
                assert complete and remote in competing_bytes[conflict.path]
                assert conflict.kept[PHONE]
                assert goals() == {SIBLING}
                app.call("play.ask_director_with_group_state", CHAT)
                held_reply, = prompts(receiver)
                assert SIBLING in held_reply and changed not in held_reply and SECRET not in held_reply
                if contested is not None:
                    return
                local = etag(store.read_exact(conflict.path))
                result = resolve_conflict(store, authority, DESKTOP, server.address, conflict.path, local,
                                          {DESKTOP: etag(remote), PHONE: local})
                assert result.status == "resolved"
            assert goals() == {changed, SIBLING}
        else:
            assert goals() == {GOAL, SIBLING}
            _edit(receiver, goals=changed)
        if competing:
            preview = app.call("play.director_group_preview", CHAT)
            assert set(row["fields"]["goals"] for row in preview["groups"]) == {changed, SIBLING}
        app.call("play.ask_director_with_group_state", CHAT)
        body = prompts(receiver)[-1]
        assert changed in body and SIBLING in body
        assert SECRET not in body
        if changed != GOAL:
            assert GOAL not in body
    if not competing:
        with closing(PeerDevice.reopen(tmp_path, DESKTOP)) as sender, closing(PeerDevice.reopen(tmp_path, PHONE)) as receiver:
            assert exchange(receiver, sender).status == "synced"
        with Device(tmp_path / DESKTOP, runtime=False) as sender:
            groups = directory(sender.api.store, OWNER, CAMPAIGN_ID)
            group = next(row for row in groups if row["id"] == "tide-wardens")
            assert view(sender.api.store, sender.api.owner_handle, OWNER, CAMPAIGN_ID, SourceRef.parse(group["ref"]))["goals"] == changed


def test_changed_running_take_cannot_dispatch_the_old_group_state(tmp_path, monkeypatch):
    root = library(tmp_path)
    with Device(root, [say("The quay is quiet.")]) as device:
        app = _post(device)
        runner = device.api.runner
        transport = device.table.harness.transport
        connect = transport.connect

        def supersede_in_connect(*args):
            connected = connect(*args)
            stored = runner.scenes.turns(V1_CHAT).last
            running = stored.record.running
            stale = stored.record.with_take(replace(running, state="superseded"))
            runner.scenes.write(stale, stored)
            return connected

        monkeypatch.setattr(transport, "connect", supersede_in_connect)
        app.call("play.ask_director_with_group_state", CHAT)
        assert not transport.sends


@pytest.mark.parametrize("retry", (False, True))
def test_group_revision_changes_in_connect_refuse_before_writing_request(tmp_path, monkeypatch, retry):
    from grimoire.testing.providers import ConnectFail

    root = library(tmp_path)
    provider_steps = [say("The lamp bends in the wind.")]
    if retry:
        provider_steps.insert(0, ConnectFail("timeout"))
    with Device(root, provider_steps) as device:
        app = _post(device)
        transport = device.table.harness.transport
        connect = transport.connect
        if retry:
            runner = device.api.runner
            runner.policy = replace(runner.policy, max_attempts_per_call=2)
            route, = runner.runtime._routes
            runner.runtime._routes = (route, replace(route, model="fallback"))

        def change_in_connect(*args):
            connected = connect(*args)
            _edit(device, goals="The wardens drop the old rule.")
            return connected

        monkeypatch.setattr(transport, "connect", change_in_connect)
        app.call("play.ask_director_with_group_state", CHAT)
        assert not transport.sends
        assert len(transport.connects) == (2 if retry else 1)
        take, = device.api.runner.scenes.turns(V1_CHAT).last.record.takes
        call, = take.calls
        assert call.reason == "group_state_changed"
        assert call.attempts[-1].outcome == "not_sent"
        assert call.attempts[-1].usage.input_tokens == call.attempts[-1].usage.output_tokens == 0


@pytest.mark.parametrize("basis", ("world", "overlay", "archive"))
def test_revision_change_with_identical_group_content_refuses_request(tmp_path, monkeypatch, basis):
    from grimoire.import_v1.authored_scope import _scope

    root = library(tmp_path)
    with Device(root, [say("The quay is quiet.")]) as device:
        app = _post(device)
        store = device.api.store
        assert app.call("play.director_group_preview", CHAT)["groups"][0]["fields"]["goals"] == GOAL
        name = {"world": _scope(store, CAMPAIGN_ID).world.source,
                "overlay": f"overlay:{ARCHIVE}:{CAMPAIGN_ID}", "archive": f"import:{ARCHIVE}"}[basis]
        transport = device.table.harness.transport
        connect = transport.connect

        def change_revision(*args):
            connected = connect(*args)
            stored = store.read_source(name)
            tx = store.transaction()
            tx.put(replace(stored.manifest, title="Reviewed revision with the same group fields"), stored.etag)
            tx.commit(device.api.owner_handle)
            return connected

        monkeypatch.setattr(transport, "connect", change_revision)
        app.call("play.ask_director_with_group_state", CHAT)
        assert not transport.sends
        take, = device.api.runner.scenes.turns(V1_CHAT).last.record.takes
        call, = take.calls
        assert call.reason == "group_state_changed"
        assert call.attempts[-1].outcome == "not_sent"
        assert app.call("play.director_group_preview", CHAT)["groups"][0]["fields"]["goals"] == GOAL


def test_http_group_guard_releases_the_generating_store_before_response_status(tmp_path):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from grimoire.providers import ProviderEndpoint, ProviderRegistry
    from grimoire.providers.transport import HttpTransport
    from test_v1_history_knowledge_release import KNOWLEDGE_FILE, document

    written, release = Event(), Event()
    bodies = []

    class Provider(BaseHTTPRequestHandler):
        def do_POST(self):
            bodies.append(self.rfile.read(int(self.headers["Content-Length"])))
            written.set()
            if release.wait(20):
                content = b"".join(say("The quay is quiet.").lines())
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)

        def log_message(self, *_args):
            pass

    root = library(tmp_path, lambda env: write(env.v1, KNOWLEDGE_FILE, document()))
    with ThreadingHTTPServer(("127.0.0.1", 0), Provider) as server, Device(root) as device:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        _post(device)
        adapter = device.table.harness.adapter
        adapter._registry = ProviderRegistry([ProviderEndpoint("primary", f"http://127.0.0.1:{server.server_port}/v1",
                                                               needs_key=False)])
        adapter._transport = HttpTransport()
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                running = pool.submit(device.api.runner.generate, V1_CHAT, device.api.owner_handle,
                                      director=True, speakers=(), _director_groups=True)
                try:
                    assert written.wait(12)
                    edit = pool.submit(_edit, device, goals="Close the northern gate instead.")
                    assert edit.result(timeout=8)["goals"] == "Close the northern gate instead."
                    assert not running.done()
                finally:
                    release.set()
                assert running.result(timeout=12).outcome == "complete"
        finally:
            server.shutdown()
            thread.join(5)
    assert len(bodies) == 1 and GOAL.encode() in bodies[0] and SECRET.encode() not in bodies[0]
