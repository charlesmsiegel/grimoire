import json
from grimoire.mediaapi import MediaSyncApi
from grimoire.art_original import read_original
from import_fixtures import ARCHIVE, MARA_DEFAULT_REF, SALTMARCH, Env
from store_helpers import OWNER
from textapi_fixtures import Device
from v1_fixture import MARA, RED, RED_ID, placement, sha, sidecar, write


def test_two_placements_keep_distinct_local_captions_and_original(tmp_path):
    env = Env(tmp_path)
    directory = f"{MARA}/assets/default"
    path = directory + "/descriptions.json"
    raw = b'{"avatar":"", "gallery_3":"Only at the quay."}\r\n'
    write(env.v1, path, raw)
    write(env.v1, directory + "/image-refs/gallery_3.json", placement(RED_ID))
    obj = json.loads(sidecar(RED_ID, RED))
    obj["description"] = "Object caption."
    write(env.v1, f"assets/image-store/objects/{RED_ID[4:6]}/{RED_ID}.json", json.dumps(obj))
    env.rescan()
    env.plan().apply()
    env.store.close()
    env.v1.rename(tmp_path / "offline")
    with Device(env.store.root, runtime=False) as device:
        api = MediaSyncApi(device.api)
        art = api.call("media.art", {"subject":str(MARA_DEFAULT_REF.unpinned())})
        slots = {s["slot"]:s for s in art["slots"]}
        assert slots["avatar"]["image"] == slots["gallery_3"]["image"]
        assert slots["avatar"]["description"] == ""
        assert slots["gallery_3"]["description"] == "Only at the quay."
        gallery = api.call("media.gallery", {"scope":SALTMARCH})
        pic = next(r for r in gallery["images"] if r["sha256"] == sha(RED))
        assert pic["metadata"]["description"] == "Object caption."
        originals = api.call("media.originals", {"scope":SALTMARCH})["originals"]
        original = next(r for r in originals if r["path"] == path)
        assert read_original(device.api.store, original["pin"], SALTMARCH, OWNER) == raw


def test_changed_placement_sidecar_advances_only_an_untouched_head(tmp_path):
    from grimoire.import_v1.catalog import Catalog
    from grimoire.placement_metadata import metadata_ref
    from grimoire.sourceapi.authoring import SourceAuthoring
    from image_fixtures import handle
    from test_import_v1_scope_art import preview

    env = Env(tmp_path)
    catalog = Catalog(env.store, home=env.home, environ={})
    path = f"{MARA}/assets/default/descriptions.json"
    ref = metadata_ref(SALTMARCH, MARA_DEFAULT_REF.unpinned())

    def review(caption):
        write(env.v1, path, json.dumps({"avatar": caption}))
        generation = catalog.refresh(env.v1, ARCHIVE)["generation"]
        plan = preview(catalog, generation, worlds=["saltmarch"])
        plan.apply()
        return env.store.check_definition(ref)

    try:
        first = review("Fog.")
        second = review("Fog lifting.")
        assert first.ref != second.ref and second.envelope.payload["descriptions"]["avatar"] == "Fog lifting."
        SourceAuthoring(env.store, handle(), owner=OWNER).save_raw(
            ref, {**second.envelope.payload, "descriptions": {"avatar": "Owner edit."}},
            expected=env.store.check_source(SALTMARCH).etag, head=second.ref.revision, etag=second.etag)
        assert review("Sun.").envelope.payload["descriptions"]["avatar"] == "Owner edit."
        assert env.store.check_definition(first.ref).envelope.payload["descriptions"]["avatar"] == "Fog."
    finally:
        env.store.close()


def test_campaign_slot_caption_uses_its_visible_image_binding(tmp_path):
    from grimoire.core.identity import InstanceRef
    from import_fixtures import CAMPAIGN_ID
    from v1_fixture import BLUE, BLUE_ID, CAMPAIGN

    env = Env(tmp_path)
    world = f"{MARA}/assets/default"
    campaign = f"{CAMPAIGN}/characters/mara/assets/default"
    write(env.v1, world + "/descriptions.json", json.dumps({"avatar": "World override", "gallery_3": "World art"}))
    write(env.v1, world + "/image-refs/gallery_3.json", placement(RED_ID))
    write(env.v1, campaign + "/image-refs/gallery_3.json", placement(BLUE_ID))
    write(env.v1, campaign + "/descriptions.json", json.dumps({"avatar": ""}))
    obj = json.loads(sidecar(BLUE_ID, BLUE))
    obj["description"] = "The replacement."
    write(env.v1, f"assets/image-store/objects/{BLUE_ID[4:6]}/{BLUE_ID}.json", json.dumps(obj))
    env.rescan()
    env.plan().apply()
    env.store.close()
    with Device(env.store.root, runtime=False) as device:
        api = MediaSyncApi(device.api)
        actor = InstanceRef(CAMPAIGN_ID, "character", "mara")
        rows = {s["slot"]: s for s in api.call("media.art", {"subject": str(actor)})["slots"]}
        assert rows["avatar"]["description"] == ""
        assert rows["gallery_3"]["description"] == "The replacement."
