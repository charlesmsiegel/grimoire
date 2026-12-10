"""Owner edits an imported steering log with V1 offline and uses it in the actual retrospective."""
import json
import pytest

from import_fixtures import Env
from scene_fixtures import secure
from test_recovered_scene_import import CHAT
from textapi_fixtures import Device
from v1_fixture import CAMPAIGN, SID, write
from grimoire.textapi import ApiRefused


def test_edited_imported_steering_invalidates_the_review_and_cannot_be_cited(tmp_path):
    env = Env(tmp_path)
    path = f"{CAMPAIGN}/scenes/{SID}.steering.json"
    original = {"v": 1, "entries": [{"text": "first clue", "extra": 7},
        {"text": "inspect shutters", "created": "yesterday"}, {"text": "last clue"}]}
    write(env.v1, path, json.dumps(original))
    env.rescan()
    plan = env.plan()
    env.v1.rename(tmp_path / "offline")
    plan.apply()
    dest = env.store.root
    env.store.close()
    secure(dest)
    args = {"chat": str(CHAT)}
    with Device(dest) as screen:
        prior = screen("steering.read", **args)
        assert prior["entries"] == original["entries"]
        review = screen("scene.end_review", **args)
        assert review["steering"] == [e["text"] for e in original["entries"]]
        assert "inspect shutters" not in str(screen("open", **args)["history"])
        rows = [dict(e) for e in prior["entries"]]
        rows[1]["text"] = "inspect latch"
        edited = screen("steering.save", **args, entries=rows, expected=prior["expected"])
        assert edited["entries"][0]["extra"] == 7
        assert edited["expected"] != prior["expected"]
        with pytest.raises(ApiRefused):
            screen("scene.end_save", **args, expected=review["basis"], summary="The party listened.", cites=[])
        assert screen("scene.end_review", **args)["steering"] == ["first clue", "inspect latch", "last clue"]
        final = screen("scene.end_review", **args)
        assert any(p["text"] == "I knock on the door." for p in final["story"])
        with pytest.raises(ApiRefused):
            screen("scene.end_save", **args, expected=final["basis"], summary="An event.", cites=["inspect latch"])
        saved = screen("scene.end_save", **args, expected=final["basis"], summary="The party listened.", cites=[])
        assert saved["saved"] and screen("scene.end_review", **args)["summary"] == "The party listened."
        assert screen.prompts() == []


def test_new_attempt_hint_bounds_and_consecutive_only():
    from grimoire.scene_instructions.steering import appended
    rows = [{"text": "one"}, {"text": "two"}]
    assert appended(rows, " two ", "now") is rows
    assert appended(rows, " one ", "now")[-1] == {"text": "one", "created": "now"}
    assert appended(rows, "  ", "now") is rows
    assert len(appended([{"text": str(i)} for i in range(101)], "x" * 600, "now")) == 100
    assert appended([], "x" * 600, "now")[0]["text"] == "x" * 500


def test_steering_and_private_directions_cannot_establish_a_scene_ending(tmp_path):
    from test_recovered_scene_import import SCENE, IDENTITY
    from v1_fixture import frontmatter
    env = Env(tmp_path)
    write(env.v1, SCENE, frontmatter([("identity", IDENTITY)], "**\u2063Note:** Watch the gate.\n"))
    write(env.v1, f"{CAMPAIGN}/scenes/{SID}.steering.json", json.dumps({"entries":[{"text":"Follow the clue."}]}))
    env.rescan()
    env.plan().apply()
    dest = env.store.root
    env.store.close()
    secure(dest)
    with Device(dest) as screen:
        args = {"chat":str(CHAT)}
        view = screen("scene.end_review", **args)
        assert view["story"] == [] and view["steering"] == ["Follow the clue."]
        with pytest.raises(ApiRefused, match="no transcript"):
            screen("scene.end_save", **args, expected=view["basis"], summary="The gate opened.", cites=[])
