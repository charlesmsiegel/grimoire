from grimoire.scene_responses.selection import project_variant, invalidation


def test_multipart_hidden_stamps_remap_around_transition():
    posts = [{"ordinal": i, "post_id": str(i), "kind": "transition" if i == 2 else "text",
              "role": "system" if i == 2 else "assistant", "content": str(i), "label": "Mara",
              **({"response_id":"rid", "excluded": "t1" if i == 1 else "t3"} if i in (1, 3) else {})}
             for i in range(5)]
    posts[-1]["response_id"] = "later"
    group = {"id": "rid", "kind": "response", "ordinals": [1, 3], "record": {"speaker": "Mara"}}
    variant = {"id": "two", "status": "complete", "content": "First.\n\nLast.", "posts": [
        {"content": "First.", "post_id": "a", "audience": {"characters/mara": True}},
        {"content": "Last.", "post_id": "b", "response_part": "resume",
         "after_post_id": "2", "audience": {"characters/mara": False}}]}
    result = project_variant(posts, group, variant)
    assert [p["post_id"] for p in result] == ["0", "a", "2", "b", "4"]
    assert [result[i]["excluded"] for i in (1, 3)] == ["t3", "t3"]
    assert result[1]["audience"] != result[3]["audience"]
    assert [p["post_id"] for p in result if p.get("context_changed")] == ["b", "4"]
    assert not invalidation(posts, group, covered=4)["summary_invalidated"]
    for i in (1, 3):
        posts[i].pop("excluded")
    assert invalidation(posts, group, covered=2)["summary_invalidated"]
    assert not invalidation(posts, group, covered=1)["summary_invalidated"]
    assert invalidation(posts, group, covered=0)["scene_break_reset"]



def test_compare_never_displays_commented_speaker_or_private_prose():
    from grimoire.scene_responses.projections import visible_candidate
    v = {"id":"v", "status":"complete", "segments":[
         {"speaker":"Mara","content":"A bell. <!-- private"},
         {"speaker":"Hidden speaker","content":"private --> After."}]}
    shown = visible_candidate(v)
    assert shown["segments"] == [{"speaker":"Mara","content":"A bell."}, {"speaker":None,"content":"After."}]
    assert "private" not in str(shown)
