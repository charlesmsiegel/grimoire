import json
import os
from pathlib import Path
import subprocess

import pytest

from grimoire.images.expressions import stage_choices
from test_v1_collection_release import released


@pytest.fixture
def stage_root(tmp_path_factory):
    return tmp_path_factory.mktemp("stage")


def test_recorded_sprite_is_one_exact_choice_and_manual_override_wins():
    outfits = {"coat": {"clothing_aliases": ["slicker"], "fallback_expression": "joy"},
               "gala": {"fallback_expression": "surprise"}}
    slots = {"expr.coat.joy", "expr.coat.anger", "expr.gala.surprise", "expr.gala.fear", "avatar"}
    args = (outfits, "coat", slots, "yellow SLICKER", "anger", "gala")
    assert [r["slot"] for r in stage_choices(*args, "fear", {})][:2] == ["expr.gala.fear", "expr.coat.anger"]
    assert stage_choices(*args, "absent", {})[0]["slot"] == "expr.coat.anger"
    rows = stage_choices(*args, "fear", {"outfit": "gala", "expression": "surprise"})
    assert rows[0]["slot"] == "expr.gala.surprise"
    assert len({r["slot"] for r in rows}) == len(rows)
    assert stage_choices(*args, "fear", {"hidden": True}) == []


def test_selected_world_cannot_claim_the_historical_stage_source(tmp_path):
    from grimoire.historical_stage import stage_archive_source
    from grimoire.import_v1 import ImportRefused, Selection
    from import_fixtures import ARCHIVE, CAMPAIGN_ID, Env

    env = Env(tmp_path)
    source = stage_archive_source(ARCHIVE, CAMPAIGN_ID)
    with pytest.raises(ImportRefused, match="historical stage source"):
        env.plan(Selection({"saltmarch": source}, {CAMPAIGN_ID: CAMPAIGN_ID}))
    assert env.store.check_source(source) == "missing_source"
    env.store.close()


def test_verified_stage_uses_only_its_checkpoint_and_tokenless_prefix(stage_root):
    import hashlib
    import json
    from import_fixtures import CAMPAIGN_ID, Env, SCENE_WITH_SERAPHINE
    from test_import_v1_missing_art import WITH_CAMPAIGN
    from v1_fixture import CAMPAIGN, SID, write
    from scene_fixtures import secure
    from textapi_fixtures import Device

    env = Env(stage_root)
    identity = "0" * 31 + "1"
    state = {"actors": [{"ref": "characters:mara", "version_id": "default"}], "location_id": "quay"}
    token = hashlib.sha256(json.dumps([identity, state], sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    scene = SCENE_WITH_SERAPHINE.replace('12"}', f'12","scene_state_token":"{token}"}}')
    scene = scene.replace("\n---\n", "\nlocation_history: cellar,quay\n---\n", 1)
    write(env.v1, f"{CAMPAIGN}/scenes/{SID}.md", scene)
    write(env.v1, f"{CAMPAIGN}/scene-history/{identity}/{token}.json", json.dumps({"format": 1, "state": state}))
    post_id = "0" * 30 + "12"
    presentation = {"format": 1, "posts": {post_id: {"revision": "f" * 32, "actors": {
        "characters:mara": {"hidden": True}}, "background": "none"}}}
    write(env.v1, f"{CAMPAIGN}/scene-history/{identity}/presentation.json", json.dumps(presentation))
    from v1_fixture import BLUE_ID, placement
    write(env.v1, "worlds/saltmarch/locations/quay.md", "---\nname: Quay\n---\nA quiet quay.")
    write(env.v1, "worlds/saltmarch/locations/quay/assets/default/image-refs/gallery_1.json", placement(BLUE_ID))
    env.rescan()
    result = env.plan(WITH_CAMPAIGN).apply()
    assert sum("/historical-stage/" in path for path in result.etags) == 1
    assert sum("/historical-stage-base/" in path for path in result.etags) == 1
    chat = next(ref for ref in env.store.load().chats if ref.campaign_id == CAMPAIGN_ID)
    env.store.close()
    env.v1.rename(stage_root / "offline")
    secure(env.store.root)
    with Device(env.store.root, runtime=False) as device:
        posts = device("history.page", chat=str(chat), page=1)["posts"]
        assert [post["stage"]["status"] for post in posts] == ["legacy_cast", "recorded", "checkpoint_unavailable"]
        approximate = posts[0]["stage"]
        assert approximate["location_id"] == "quay"
        from v1_fixture import BLUE
        assert device.api.image(approximate["background_image"])[1] == BLUE
        assert posts[1]["stage"]["actors"][0]["ref"] == "characters:mara"
        assert posts[1]["stage"]["location_id"] == "quay"
        assert posts[2]["stage"]["actors"] == []
        assert posts[2]["stage"]["location_id"] is None

        from grimoire.play.historical_pages import history_record
        from grimoire.historical_stage import checkpoint_stage
        history = history_record(device.api.store.read(chat).record, chat)
        exact = checkpoint_stage(device.api.store, history, token, device.api.owner)
        assert exact["actors"][0]["ref"] == "characters:mara"
        assert exact["override"] == {"actors": {}, "background": None}
        assert checkpoint_stage(device.api.store, history, "f"*64, device.api.owner) is None

        stage = posts[1]["stage"]
        assert stage["override"] == {"actors": {"characters:mara": {"hidden": True}}, "background": "none"}
        args = {"chat": str(chat), "page": 1, "ordinal": 1, "post_id": post_id, "source": stage["source"],
                "expected": stage["revision"], "actors": {}, "background": None}
        device("history.edit_stage", **args)
        import pytest
        from grimoire.textapi import ApiRefused
        with pytest.raises(ApiRefused, match="changed"):
            device("history.edit_stage", **args)
    with Device(env.store.root, runtime=False) as device:
        posts = device("history.page", chat=str(chat), page=1)["posts"]
        assert posts[1]["stage"]["override"] == {"actors": {}, "background": None}
        assert posts[0]["stage"]["revision"] != posts[1]["stage"]["revision"]
        assert [r["name"] for r in posts[1]["stage"]["backgrounds"]] == ["gallery_1"]
        assert posts[1]["stage"]["background_image"] == posts[1]["stage"]["backgrounds"][0]["image"]
        actor = posts[1]["stage"]["actors"][0]
        from v1_fixture import RED
        assert device.api.image(actor["candidates"][0]["image"])[1] == RED


@pytest.mark.parametrize("legacy_namespace", [False, True])
def test_reimport_upgrades_receipted_stage_and_preserves_local_presentation(stage_root, monkeypatch, legacy_namespace):
    from dataclasses import replace

    from grimoire import historical_stage
    from grimoire.historical_stage import legacy_stage_source, stage_archive_source, stage_ref
    from grimoire.import_v1 import _stage_art
    from grimoire.play.historical_pages import history_record
    from grimoire.store import SourceManifest, StaleWrite
    from grimoire.store.layout import address_parts
    from image_fixtures import handle
    from import_fixtures import ARCHIVE, CAMPAIGN_ID, OWNER, Env, SCENE_WITH_SERAPHINE
    from scene_fixtures import secure
    from test_import_v1_missing_art import WITH_CAMPAIGN
    from textapi_fixtures import Device
    from v1_fixture import CAMPAIGN, SID, write

    env = Env(stage_root)
    scene = SCENE_WITH_SERAPHINE.replace("\n---\n", "\nlocation_history: tidewatch-keep\n---\n", 1)
    write(env.v1, f"{CAMPAIGN}/scenes/{SID}.md", scene)
    env.rescan()
    capture = _stage_art.capture_stage
    with monkeypatch.context() as early_media:
        if legacy_namespace:
            early_media.setattr(historical_stage, "stage_archive_source", legacy_stage_source)
        # Reproduce the earlier capture: the identical transcript got its own
        # receipt-owned stage heads, with a null location on each legacy post.
        def earlier_capture(mapper, campaign, scene, definitions, _heads, *, source):
            ordinals = {stage_ref(scene.history, post.ordinal).entity_id for post in scene.historical_posts}
            capture(mapper, campaign, replace(scene, stage_location=None), definitions, ordinals, source=source)
            for ref in tuple(definitions):
                if ref.kind == "historical-stage-base":
                    del definitions[ref]

        early_media.setattr(_stage_art, "capture_stage", earlier_capture)
        env.plan(WITH_CAMPAIGN).apply()
    chat = next(ref for ref in env.store.load().chats if ref.campaign_id == CAMPAIGN_ID)
    history = history_record(env.store.read(chat).record, chat)
    native_source = stage_archive_source(ARCHIVE, CAMPAIGN_ID)
    source = legacy_stage_source(ARCHIVE, CAMPAIGN_ID) if legacy_namespace else native_source
    stage = stage_ref(history, 1, source=source)
    old = env.store.check_definition(stage)
    assert old.envelope.payload["stage"]["location_id"] is None
    if legacy_namespace:
        tx = env.store.transaction()
        tx.put(SourceManifest(native_source, OWNER, "Unrelated view"), None)
        tx.commit(handle())
    destination = env.store.root
    third = env.store.check_definition(stage_ref(history, 2, source=source))
    env.store.close()
    third_path = destination.joinpath(*address_parts(third.ref))
    changed = json.loads(third_path.read_bytes())
    third_path.write_text(json.dumps({**changed, "name": "Locally edited stage"}), encoding="utf-8")
    secure(destination)
    with Device(destination, runtime=False) as device:
        env.store = device.api.store
        stale = env.plan(WITH_CAMPAIGN, grant=device.api.owner_handle)
        first = device("history.page", chat=str(chat), page=1)["posts"][0]
        device("history.edit_stage", chat=str(chat), page=1, ordinal=0, post_id=first["original_id"],
               source=first["stage"]["source"], expected=first["stage"]["revision"],
               actors={"characters:mara": {"hidden": True}}, background="none")
        with pytest.raises(StaleWrite):
            stale.apply()
        env.plan(WITH_CAMPAIGN, grant=device.api.owner_handle).apply()
        assert env.store.check_definition(stage).ref != old.ref
        assert env.store.check_definition(old.ref).etag == old.etag
        if legacy_namespace:
            assert not env.store.read_source(native_source).manifest.heads
        assert not env.plan(WITH_CAMPAIGN, grant=device.api.owner_handle).preview()
    with Device(destination, runtime=False) as device:
        posts = device("history.page", chat=str(chat), page=1)["posts"]
        assert posts[0]["stage"]["override"]["actors"] == {"characters:mara": {"hidden": True}}
        assert posts[0]["stage"]["location_id"] is None
        assert posts[1]["stage"]["location_id"] == "tidewatch-keep"
        assert posts[2]["stage"]["location_id"] is None
        assert posts[2]["stage"]["revision"] == third.ref.revision


def test_reimport_keeps_baseline_presentation(stage_root):
    from grimoire.store import StaleWrite
    from import_fixtures import CAMPAIGN_ID, Env
    from scene_fixtures import secure
    from test_import_v1_missing_art import WITH_CAMPAIGN
    from textapi_fixtures import Device
    from v1_fixture import CAMPAIGN, write

    env = Env(stage_root)
    env.plan(WITH_CAMPAIGN).apply()
    chat = next(ref for ref in env.store.load().chats if ref.campaign_id == CAMPAIGN_ID)
    destination = env.store.root
    env.store.close()
    secure(destination)
    with Device(destination, runtime=False) as device:
        env.store = device.api.store
        args = {"chat": str(chat), "page": 1}
        posts = device("history.page", **args)["posts"]
        choice = {"actors": {"characters:mara": {"hidden": True}}, "background": None}

        def edit_local(post):
            stage = post["stage"]
            device("history.edit_stage", ordinal=post["ordinal"], post_id=post["original_id"],
                   source=stage["source"], expected=stage["revision"], **choice, **args)

        edit_local(posts[0])
        manual = {"format": 1, "posts": {post["original_id"]: {
            "revision": "f" * 32, "actors": {}, "background": "none",
        } for post in posts}}
        identity = "0" * 31 + "1"
        write(env.v1, f"{CAMPAIGN}/scene-history/{identity}/presentation.json", json.dumps(manual))
        env.rescan()
        plan = env.plan(WITH_CAMPAIGN, grant=device.api.owner_handle)
        assert sum("/historical-stage/" in path for path in plan.preview()) == 2
        assert any(row["reason"] == "historical_presentation_kept" for row in plan.review()["unresolved"])

        edit_local(posts[1])
        with pytest.raises(StaleWrite, match="historical presentation changed"):
            plan.apply()
        result = env.plan(WITH_CAMPAIGN, grant=device.api.owner_handle).apply()
        assert sum("/historical-stage/" in path for path in result.etags) == 1
        updated = device("history.page", **args)["posts"]
        assert [post["stage"]["override"] for post in updated] == [
            choice, choice, {"actors": {}, "background": "none"},
        ]


@pytest.mark.parametrize("legacy_namespace", [False, True])
def test_malformed_view_manifest_falls_back_only_to_receipted_legacy_stage(stage_root, monkeypatch, legacy_namespace):
    from dataclasses import replace

    from grimoire import historical_stage
    from grimoire.play.historical_pages import history_record
    from grimoire.store import SourceManifest
    from grimoire.store.layout import manifest_parts
    from image_fixtures import handle
    from import_fixtures import ARCHIVE, CAMPAIGN_ID, OWNER, Env
    from scene_fixtures import V1_CHAT, secure
    from textapi_fixtures import Device

    env = Env(stage_root)
    with monkeypatch.context() as compatibility:
        if legacy_namespace:
            compatibility.setattr(historical_stage, "stage_archive_source", historical_stage.legacy_stage_source)
        env.plan().apply()
    if not legacy_namespace:
        # A duplicate with the same scene bytes cannot establish a second namespace.
        history = history_record(env.store.read(V1_CHAT).record, V1_CHAT)
        current = env.store.check_definition(historical_stage.stage_base_ref(history))
        source = historical_stage.legacy_stage_source(ARCHIVE, CAMPAIGN_ID)
        old = replace(current.ref, source=source)
        tx = env.store.transaction()
        tx.put(replace(current.envelope, address=old), None)
        tx.put(SourceManifest(source, OWNER, heads={f"{old.kind}/{old.entity_id}": old.revision}), None)
        tx.commit(handle())
    destination = env.store.root
    env.store.close()
    secure(destination)
    source = historical_stage.stage_archive_source(ARCHIVE, CAMPAIGN_ID)
    manifest = destination.joinpath(*manifest_parts(source))
    choice = {"actors": {"characters:mara": {"hidden": True}}, "background": "none"}
    args = {"chat": str(V1_CHAT), "page": 1}
    with Device(destination, runtime=False) as device:
        first = device("history.page", **args)["posts"][0]
        stage = first["stage"]
        changed = device("history.edit_stage", ordinal=first["ordinal"], post_id=first["original_id"],
                         source=stage["source"], expected=stage["revision"], **choice, **args)
        assert changed["posts"][0]["stage"]["override"] == choice

    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text("{", encoding="utf-8")
    with Device(destination, runtime=False) as device:
        assert device.api.store.check_source(source) == "excluded_source"
        result = device("history.page", **args)["posts"][0]
        if legacy_namespace:
            assert result["stage"]["override"] == choice
        else:
            assert "stage" not in result


@pytest.mark.parametrize("mode", ["multipart", "disabled", "absent", "private", "wrong-version", "ambiguous",
                                  "index-malformed", "index-pending", "index-skipped"])
def test_imported_stage_matches_tagged_reader(tmp_path, released, mode):
    from import_fixtures import ARCHIVE, CAMPAIGN_ID, CLOCK, Env
    from scene_fixtures import secure
    from test_import_v1_missing_art import WITH_CAMPAIGN
    from textapi_fixtures import DESKTOP, Device, pair_devices, phone_library, serving
    from v1_fixture import BLUE, CAMPAIGN, RED, SID, write

    env = Env(tmp_path)
    if mode == "private":
        write(env.v1, "worlds/saltmarch/tracker.json", '{"change":{"true_mood":{"aware":"self"}}}')
    write(tmp_path, "casual.png", BLUE)
    write(tmp_path, "armor.png", RED)
    python, sources = released
    driver = Path(__file__).parent / "oracles" / "v021_stage.py"
    account = str(env.home)
    environ = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "LANG") if k in os.environ}
    environ.update(PYTHONPATH=str(sources), PYTHONNOUSERSITE="1", PYTHONUTF8="1", GRIMOIRE_HOME=str(env.v1),
                   HOME=account, USERPROFILE=account, LOCALAPPDATA=account, APPDATA=account,
                   XDG_STATE_HOME=account, XDG_CACHE_HOME=account, XDG_CONFIG_HOME=account,
                   TMP=account, TEMP=account, TMPDIR=account)
    run = subprocess.run([python, "-B", str(driver), CAMPAIGN_ID, SID, mode,
                          str(tmp_path / "casual.png"), str(tmp_path / "armor.png")],
                         env=environ, cwd=env.home, capture_output=True, encoding="utf-8", timeout=90)
    assert run.returncode == 0, run.stderr
    expected = json.loads(run.stdout)
    fallback = {"outfit": "armor", "sprites": [["armor", "joy", 1.0]]}
    exact = {"outfit": "casual", "sprites": [["casual", "determined", 1.25], *fallback["sprites"]]}
    if mode == "multipart":
        assert list(expected.values()) == [exact, exact, fallback]
    elif mode in ("index-malformed", "index-skipped"):
        assert list(expected.values()) == [exact, fallback]
        if mode == "index-skipped":
            expected = dict.fromkeys(expected, fallback)
    elif mode == "ambiguous":
        tracked, later = expected
        assert expected[tracked] == exact
        # The release app repairs duplicate IDs on open. Import must take the
        # reviewed bytes as they stand and withhold the ambiguous certificate.
        path = f"{CAMPAIGN}/scenes/{SID}.md"
        transcript = (env.v1 / path).read_text(encoding="utf-8")
        write(env.v1, path, transcript.replace(later, tracked))
        expected = {tracked: fallback}
    else:
        assert all(row == fallback for row in expected.values())

    if mode == "disabled":
        from grimoire.import_v1.catalog import Catalog
        from test_v1_catalog import preview

        catalog = Catalog(env.store, home=env.home, environ={}, clock=lambda: CLOCK)
        review = catalog.refresh(env.v1, ARCHIVE)
        preview(catalog, review["generation"], campaigns=[CAMPAIGN_ID]).apply()
    else:
        env.rescan()
        selection = WITH_CAMPAIGN
        if mode == "index-skipped":
            from dataclasses import replace
            from grimoire.core.identity import LegacyId

            identity = "0" * 31 + "1"
            selection = replace(selection, skip=frozenset({str(LegacyId(ARCHIVE, f"{CAMPAIGN}/tracker/{identity}/index.json"))}))
        env.plan(selection).apply()
    chat = next(ref for ref in env.store.load().chats if ref.campaign_id == CAMPAIGN_ID)
    env.store.close()
    env.v1.rename(tmp_path / "source-offline")
    secure(env.store.root)

    def check(folder):
        seen = set()
        with Device(folder, runtime=False) as device:
            for post in device("history.page", chat=str(chat), page=1)["posts"]:
                post_id = post["original_id"]
                if post_id not in expected:
                    continue
                actor = next(a for a in post["stage"]["actors"] if a["ref"] == "characters:mara")
                sprites = [row for row in actor["candidates"] if row["slot"].startswith("expr.")]
                assert actor["automatic_outfit"] == expected[post_id]["outfit"]
                assert [[row["outfit"], row["expression"], row["presentation"]["scale"]]
                        for row in sprites] == expected[post_id]["sprites"]
                for row in sprites:
                    assert device.api.image(row["image"])[1] == (BLUE if row["outfit"] == "casual" else RED)
                assert "private-synthetic" not in json.dumps(post)
                seen.add(post_id)
        assert seen == expected.keys()

    check(env.store.root)
    if mode == "private":
        from grimoire.app.appapi import AppApi

        with Device(env.store.root, runtime=False) as device:
            before = device("history.page", chat=str(chat), page=1)
            app = AppApi(device.api)
            args = {"archive_id": ARCHIVE, "level": "world", "target": "world:saltmarch"}
            fields = app.call("tracker.fields", args)
            proposal = app.call("tracker.layer_plan", {**args, "expected": fields["expected"], "layer": {
                "change": {"true_mood": {"aware": "present"}, "visible_mood": {"type": "text"}}}})["proposal"]
            app.call("imports.proposal_apply", {"proposal": proposal["proposal"], "digest": proposal["digest"]})
            assert device("history.page", chat=str(chat), page=1) == before
            assert "private-synthetic" not in json.dumps(before)
    if mode == "multipart":
        phone = phone_library(tmp_path / "phone")
        pair_devices(env.store.root, phone)
        with Device(env.store.root, runtime=False) as sender, serving(sender) as server:
            with Device(phone, peers={DESKTOP: server.address}, runtime=False) as receiver:
                assert receiver("sync", peer=DESKTOP)["status"] == "synced"
        check(phone)
