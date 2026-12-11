"""A tracker state of a split reply takes effect after the last active visible part."""
from grimoire.scene_responses.evidence import tracker_keys


def test_pending_tracker_uses_final_part_and_qualified_active_ids_only():
    pid, rid, vid = "a"*32, "b"*32, "c"*32
    groups = {rid:{"active":vid}}
    posts = [{"role":"user","kind":"text","post_id":pid}, {"role":"assistant","kind":"text","response_id":rid},
             {"role":"system","kind":"transition"}, {"role":"assistant","kind":"text","response_id":rid},
             {"role":"user","kind":"note","post_id":"e"*32}]
    ordered, owners = tracker_keys(groups,posts)
    assert ordered == [(0,"p-"+pid),(3,"r-"+rid+"-"+vid)]
    assert owners[1] == owners[3] and [key for at,key in ordered if at < 3] == ["p-"+pid]
    assert 2 not in owners and 4 not in owners
    groups[rid]["active"] = "edit-native"
    assert tracker_keys(groups,posts)[0] == [(0,"p-"+pid)]


def test_visible_actor_post_has_an_exact_source_part_and_active_candidate(tmp_path):
    from test_variant_frozen_generation import replay_scene
    from grimoire.play.historical_pages import story_pages
    from test_recovered_scene_import import CHAT
    screen, rid = replay_scene(tmp_path, [], variant_id="c"*32)
    with screen:
        post = story_pages(screen.table.store, CHAT)[0].posts[-1]
        assert post.source["v1_response"] == {"scene_sha256":story_pages(screen.table.store,CHAT)[0].origin["sha256"],
                "response_id":rid,"variant":"c"*32,"post_id":"b"*32,"response_part":""}


def test_uncertified_response_part_is_distinguishable_from_an_ordinary_post(tmp_path):
    from test_variant_frozen_generation import replay_scene
    from grimoire.play.historical_pages import story_pages
    from test_recovered_scene_import import CHAT
    screen, _ = replay_scene(tmp_path, [])
    with screen:
        posts = story_pages(screen.table.store, CHAT)[0].posts
        assert posts[-1].source["v1_response_unverified"] is True
        assert "v1_response" not in posts[-1].source
        assert "v1_response_unverified" not in posts[0].source
