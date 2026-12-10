"""Image-bearing history is projected through the same audience as its words."""
from grimoire.core.identity import InstanceRef, TranscriptRef
from grimoire.play.historical_pages import witnessed_page
from grimoire.scene.transcript import imported_history
from grimoire.transcripts import Post, Speaker, Variant


def test_identical_lines_bind_different_occurrences_to_the_actual_witnesses():
    a, b = (InstanceRef("harbour", "character", name) for name in ("linn", "moss"))
    page = TranscriptRef("harbour", "trip", 1)
    text = "A ![seal](/api/worlds/w/images/seal) and ![remote](https://outside.invalid/?private=1)."
    posts = tuple(Post(f"p{i}", Speaker("user", None, "Reader"), (Variant(text),), 0,
                       source={"v1_index": i, "v1_post_id": "same"}) for i in range(2))
    rows = witnessed_page(page, posts, {"sha256": "a" * 64}, witnesses=(frozenset({a}), frozenset({b})))
    result = imported_history([rows], [a,b], {})
    assert result.by_actor[a][0].text == result.by_actor[b][0].text == "A seal and remote."
    assert len(result.by_actor[a][0].pictures) == 1
    ref = result.by_actor[a][0].pictures[0]
    assert (ref.page, ref.source_sha256, ref.ordinal, ref.index) == (page, "a" * 64, 0, 0)
    assert result.by_actor[b][0].pictures[0].ordinal == 1
    assert not result.heard

def test_scene_image_uses_played_actor_and_campaign_overlay_offline(tmp_path):
    from grimoire.play.post_art import CampaignArtwork
    from grimoire.play.historical_pages import history_record
    from import_fixtures import Env
    from scene_fixtures import V1_CHAT, secure
    from test_import_v1_missing_art import CAMPAIGN_AVATAR, WITH_CAMPAIGN
    from textapi_fixtures import Device
    from v1_fixture import BLUE_ID, BLUE, placement, write

    env = Env(tmp_path)
    write(env.v1, CAMPAIGN_AVATAR, placement(BLUE_ID))
    env.rescan()
    env.plan(WITH_CAMPAIGN).apply()
    env.store.close()
    env.v1.rename(tmp_path / "offline")
    secure(env.store.root)
    with Device(env.store.root, runtime=False) as device:
        api = device.api
        current = api.store.read(V1_CHAT).record
        history = history_record(current, V1_CHAT)
        art = CampaignArtwork(api.store, api.images, history, api.owner)
        route = "/api/worlds/former-world/characters/mara/versions/default/images/avatar"
        image = art.image(route)
        assert image.scope == "campaign:" + V1_CHAT.campaign_id
        assert api.images.read_image_bytes(image) == BLUE
        assert art.image(route.replace("/default/", "/foreign-version/")) is None
        assert art.image("https://outside.invalid" + route) is None

def test_library_picture_budget_is_revision_checked_and_defaults_off(tmp_path):
    import pytest
    from grimoire.mediaapi import MediaSyncApi
    from grimoire.textapi import ApiRefused
    from textapi_fixtures import Device, phone_library
    home = phone_library(tmp_path / "desk")
    with Device(home, runtime=False) as device:
        media = MediaSyncApi(device.api)
        original = media.call("media.picture_settings")
        assert original == {"send_images": "off", "send_images_limit": 3, "expected": None}
        updated = media.call("media.save_picture_settings", {"expected": None, "send_images": "on", "send_images_limit": 2})
        with pytest.raises(ApiRefused):
            media.call("media.save_picture_settings", {"expected": None, "send_images": "on", "send_images_limit": 9})
    with Device(home, runtime=False) as device:
        assert MediaSyncApi(device.api).call("media.picture_settings") == updated

def test_real_play_generation_sends_only_the_witnessed_picture_with_library_opt_in(tmp_path):
    import json
    from grimoire.mediaapi import MediaSyncApi
    from scene_fixtures import MARA, V1_CHAT, say, v1_library
    from textapi_fixtures import Device

    route = "/api/worlds/saltmarch/characters/mara/versions/default/images/avatar"
    scene = f"**You:** I saw ![a lantern]({route})."
    home = v1_library(tmp_path, append_scene=scene)
    with Device(home, [say("I remember the light.")]) as device:
        media = MediaSyncApi(device.api)
        media.call("media.save_picture_settings", {"expected": None, "send_images": "on", "send_images_limit": 1})
        device.api.runner.runtime.reads_post_images = lambda route: route.provider_id == "primary"
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        device("post", chat=chat, text="Did you see it?")
        result = device("generate", chat=chat, speakers=[str(MARA)])
        assert result["state"]["keepable"] == [1], result["state"]
        sends = device.table.harness.transport.sends
        assert len(sends) == 1
        content = json.loads(sends[0].body)["messages"][-1]["content"]
        assert isinstance(content, list) and content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
        assert "a lantern" in content[0]["text"] and "/api/worlds" not in content[0]["text"]


def test_configured_runtime_picture_capability_belongs_to_its_own_connection():
    from grimoire.app.config import build_runtime, config_json, parse_model_config
    from grimoire.providers import RouteChoice
    raw = {"provider_id": "desk", "base_url": "http://127.0.0.1:8000/v1", "model": "vision", "vision": "on"}
    config = parse_model_config(raw)
    runtime, _ = build_runtime(config, "human:owner", environ={})
    assert runtime.reads_post_images(RouteChoice("desk", "vision"))
    assert not runtime.reads_post_images(RouteChoice("another", "vision"))
    assert config_json(config)["vision"] == "on"
    for value in ("off", "auto"):
        runtime, _ = build_runtime(parse_model_config({**raw, "vision": value}), "human:owner", environ={})
        assert not runtime.reads_post_images(RouteChoice("desk", "vision"))

def test_whole_review_transfers_only_recognized_picture_controls(tmp_path):
    from grimoire.play.picture_settings import read_settings
    from import_fixtures import Env
    from store_helpers import OWNER
    from test_import_v1_missing_art import WITH_CAMPAIGN
    from v1_fixture import frontmatter, write
    env = Env(tmp_path)
    write(env.v1, "config.md", frontmatter([("send_images", "on"), ("send_images_limit", "200"),
                                            ("unused_private_setting", "private-image-setting-canary")]))
    env.rescan()
    env.plan(WITH_CAMPAIGN).apply()
    assert read_settings(env.store, OWNER)["send_images"] == "off"
    whole = env.plan()
    assert b"private-image-setting-canary" not in b"".join(whole.preview().values())
    env.v1.rename(tmp_path / "offline")
    result = whole.apply()
    settings = read_settings(env.store, OWNER)
    assert (settings["send_images"], settings["send_images_limit"]) == ("on", 20)
    assert result.review["mapping"]["post_image_settings"][0]["send_images_limit"] == 20
    env.store.close()

def test_response_picture_identity_includes_active_variant_and_part_and_rejects_unverified():
    actor = InstanceRef("harbour", "character", "linn")
    page = TranscriptRef("harbour", "trip", 1)
    proof = {"scene_sha256": "a"*64, "response_id":"a"*32, "variant":"b"*32,
             "response_part": 3, "post_id":"c"*32}
    text = "Look ![seal](/api/worlds/w/images/seal)."
    posts = tuple(Post(f"p{i}", Speaker("user", None, "Reader"), (Variant(text),), 0,
                       source={"v1_index": 2, "v1_post_id":"c"*32, **origin})
                  for i,origin in enumerate([{"v1_response":proof}, {"v1_response_unverified":True}]))
    rows = witnessed_page(page, posts, {"sha256":"a"*64}, witnesses=(frozenset({actor}),)*2)
    seen = imported_history([rows], [actor], {}).by_actor[actor]
    assert seen[0].pictures[0].response == ("a"*32,"b"*32,3,"c"*32)
    assert seen[1].pictures == () and seen[1].text == "Look seal."

def test_frozen_picture_key_binds_the_exact_link_in_the_projected_text():
    actor = InstanceRef("water", "character", "sam")
    page = TranscriptRef("water","story",1)
    keys = []
    for name in ("lantern","sextant"):
        post = Post("p1", Speaker("user", None, "Reader"),
                    (Variant(f"See ![this](/api/worlds/w/images/{name})."),), 0, source={"v1_index":0})
        seen = witnessed_page(page,(post,),{"sha256":"a"*64},witnesses=(frozenset({actor}),))
        line = imported_history([seen],[actor],{}).by_actor[actor][0]
        keys.append(line.pictures[0].key())
    assert keys[0] != keys[1]
