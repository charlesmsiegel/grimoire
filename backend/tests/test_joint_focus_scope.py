"""Compare V1 gallery selection, metadata and inherited crops on an offline paired V2 library."""
import json
import re
import shutil
from dataclasses import replace

from grimoire.app.appapi import AppApi
from grimoire.art_original import read_original
from grimoire.core.identity import ImageRef, InstanceRef, PlacementRef
from grimoire.imagestore import ImageLibrary
from grimoire.import_v1 import read_receipts
from import_fixtures import ARCHIVE, CAMPAIGN_ID, MARA_DEFAULT_REF, build_two_npc_library
from review_fixtures import secured
from store_helpers import OWNER
from test_v1_catalog_browser import browser, serve, page_at
from test_v1_collection_release import CAPTION, COLLECTION, DESCRIPTION, FOREIGN, existing_art, oracle, released, sync
from textapi_fixtures import Device, pair_devices
from v1_fixture import RED, RED_ID, BLUE_ID, MARA, MISSING_ID, placement, sha, tree_digest, write


def review(browser, desktop, v1, whole):
    before = tree_digest(v1)
    with serve(desktop) as url:
        page = page_at(browser, url)
        page.get_by_label("Grimoire 0.2.1 library folder", exact=True).fill(str(v1))
        page.get_by_role("button", name="Scan library", exact=True).click()
        if whole:
            page.get_by_role("checkbox", name="Whole library", exact=True).check()
        else:
            page.get_by_role("checkbox", name=re.compile(r"\(the-drowned-ledger\)")).check()
            page.get_by_role("checkbox", name="Include the whole parent world", exact=True).check()
        page.get_by_role("button", name="Preview import").click()
        approve = page.get_by_role("button", name="Approve and write")
        approve.wait_for()
        assert tree_digest(v1) == before
        away = v1.rename(v1.with_name("away"))
        try:
            approve.click()
            page.get_by_role("dialog").get_by_role("button", name=re.compile("^Write ")).click()
            page.get_by_role("heading", name=f"Import report: {ARCHIVE}, run {2 if whole else 1}").wait_for()
        finally:
            away.rename(v1)
        page.close()


def check_projection(api, media, world, tagged):
    scope = "world:" + world
    images = api.call("media.gallery", {"scope": scope})["images"]
    row = next(r for r in images if r["sha256"] == sha(RED))
    assert row["metadata"]["description"] == tagged["projection"]["description"] == tagged["description"]
    data = api.call("sources.read", {"ref": row["metadata"]["record"]})["payload"]
    assert data["image"] == row["image"]
    for field in ("description", "associations", "reviews"):
        assert data[field] == tagged["projection"][field]
    assert [entry["id"] for entry in data["associations"]] == tagged["subjects"]
    assert "sources" not in data and "description_conflicts" not in data
    assert media.read_image_bytes(ImageRef.parse(row["image"])) == RED
    return row["image"]


def test_joint_focus_and_scoped_subjects_widen_on_cold_phone(tmp_path, released, browser):
    v1 = build_two_npc_library(tmp_path / "v1")
    seed = oracle(released, tmp_path / "seed", v1, "joint-seed", world=RED_ID + "," + BLUE_ID)
    missing = v1 / seed["middle"]
    saved = missing.read_bytes()
    missing.unlink()

    def inspect(label, world, action="joint-observe", collection=RED_ID, missing_avatar=False):
        clone = shutil.copytree(v1, tmp_path / ("clone-" + label))
        if missing_avatar:
            write(clone, f"{MARA}/assets/default/image-refs/avatar.json", placement(MISSING_ID))
        return oracle(released, tmp_path / label, clone, action, world, collection)

    source = inspect("scope", "saltmarch")
    hole = inspect("hole", "saltmarch", "observe", COLLECTION)
    assert "member 1" in source["packed"]["error"] and [r and r["index"] for r in hole["served"]] == [0, None, 2]
    assert source["focus"] == 70 and source["image_id"] == RED_ID and source["sha"] == sha(RED)
    no_avatar = inspect("missing-avatar", "saltmarch", missing_avatar=True)
    assert no_avatar["image_id"] is None and no_avatar["sha"] is None
    rawpath = f"assets/image-store/objects/{RED_ID[4:6]}/{RED_ID}.json"
    rawbytes = (v1 / rawpath).read_bytes()
    desk = secured(tmp_path / "desk")
    phone = secured(tmp_path / "phone", lambda store: existing_art(store, RED))
    pair_devices(desk, phone)
    review(browser, desk, v1, False)
    sync(desk, phone)
    actor = str(InstanceRef(CAMPAIGN_ID, "character", "mara"))
    for whole in (False, True):
        if whole:
            missing.write_bytes(saved)
            sources = {w: inspect("whole-" + w, w) for w in ("saltmarch", "realm")}
            for entry in sources.values():
                for key in ("description", "associations", "reviews"):
                    assert entry["packed"][key] == entry["projection"][key]
            review(browser, desk, v1, True)
            sync(desk, phone)
        with Device(phone) as dev:
            store = dev.table.store
            api = AppApi(dev.api)
            media = ImageLibrary(store, dev.table.owner, owner=OWNER)
            world_image = check_projection(api, media, "saltmarch", source)
            art = api.call("media.art", {"subject": actor})
            active = next(s for s in art["slots"] if s["slot"] == "avatar")
            own = next(s for s in art["own"] if s["slot"] == "avatar")
            assert active["state"] == "shown" and own["mode"] == "adjust"
            assert active["image"] == own["image"] == world_image
            assert active["focus"]["y"] == 100 * source["focus"]
            assert sha(media.read_image_bytes(ImageRef.parse(active["image"]))) == source["sha"]
            page = api.call("media.gallery", {"scope": "world:saltmarch", "collection": COLLECTION})
            assert [(r["index"], r["state"]) for r in page["members"]] == [
                (0, "shown"), (1, "shown" if whole else "unavailable"), (2, "shown")]
            receipts = read_receipts(store, ARCHIVE)
            raw = [r for r in receipts.mapping.get("art_originals", []) if r["path"] == rawpath]
            assert media.read_image_bytes(FOREIGN) == RED
            assert api.call("sources.read", {"ref": str(CAPTION)})["payload"]["description"] == DESCRIPTION
            if not whole:
                assert store.check_source("world:realm") == "missing_source" and not raw
                for text in ("realm-subject", "synthetic.invalid/claim", "Archive-only disputed caption"):
                    assert text not in json.dumps(receipts.mapping.get("picture_metadata", []))
            else:
                realm_image = check_projection(api, media, "realm", sources["realm"])
                assert realm_image != world_image and sources["realm"]["subjects"] != source["subjects"]
                assert len(raw) == 1 and raw[0]["scope"] == "import:" + ARCHIVE
                assert read_original(store, raw[0]["pin"], raw[0]["scope"], OWNER) == rawbytes
                # A genuine native owner change to the inherited world avatar withdraws the old adjustment.
                slot = PlacementRef(MARA_DEFAULT_REF.unpinned(), "avatar")
                existing, tag = media.read_placement(slot)
                other = ImageRef.parse(page["members"][2]["image"])
                media.place(slot.subject, slot.slot, replace(existing, image=other), tag).commit()
                changed = api.call("media.art", {"subject": actor})
                refused = next(s for s in changed["slots"] if s["slot"] == "avatar")
                assert refused["state"] == "unavailable" and refused["reason"] == "stale_adjust"

def test_placement_captions_and_greeting_subjects_round_trip(tmp_path, released, browser):
    from grimoire.core.identity import SourceRef
    from grimoire.import_v1._authored_records import record_id
    from grimoire.import_v1.catalog import Catalog
    from import_fixtures import Env
    from scene_fixtures import secure
    from test_import_v1_scope_art import preview
    from v1_fixture import sidecar

    env = Env(tmp_path)
    directory = f"{MARA}/assets/default"
    greeting = "worlds/saltmarch/greetings/harbour-dawn"
    url = "/api/worlds/saltmarch/characters/mara/versions/default/images/avatar"
    path = f"{directory}/descriptions.json"
    local = b'{"avatar":"", "gallery_3":"Only at the quay."}\r\n'
    tags = {"gallery_1": [], url: ["seraphine", "unlisted"]}
    foreign_url = "/api/worlds/realm/characters/other/versions/default/images/avatar"
    absent_url = foreign_url.replace("/avatar", "/gallery_99")
    orphan_url = foreign_url.replace("/default/", "/lost/")
    tags.update({foreign_url: ["mara"], absent_url: ["seraphine"], orphan_url: ["mara"]})
    foreign_actor = "worlds/realm/characters/other"
    for name in ("character.md", "default.json"):
        write(env.v1, f"{foreign_actor}/{name}", (env.v1 / MARA / name).read_bytes())
    write(env.v1, f"{foreign_actor}/assets/default/image-refs/avatar.json", placement(BLUE_ID))
    write(env.v1, f"{foreign_actor}/assets/lost/image-refs/avatar.json", placement(BLUE_ID))
    body = (env.v1 / (greeting + ".md")).read_text()
    write(env.v1, greeting + ".md", body + f"\n![Abroad]({foreign_url}) ![Absent]({absent_url}) ![Stranded]({orphan_url})\n")
    collection = f"/api/worlds/realm/image-collections/{COLLECTION}"
    members = [collection + f"/members/{i}" for i in range(3)]
    write(env.v1, f"worlds/realm/assets/image-collections/{COLLECTION}.json",
          json.dumps({"format": 2, "members": [RED_ID, BLUE_ID, MISSING_ID]}))
    body = (env.v1 / (greeting + ".md")).read_text()
    write(env.v1, greeting + ".md", body + f"![Many]({collection}/image) ![One]({members[0]}) ![Hole]({members[2]})")
    tags.update(zip(members, [["mara"], ["seraphine"], ["mara"]]))
    # Format 1 expands a cover to named library URLs. The explicit member URL is a separate answer.
    from png_fixtures import png
    from v1_fixture import BLUE
    foreign_png = png(shade=117)
    collection_id = "f" * 32
    prefix = f"/api/worlds/realm/image-collections/{collection_id}"
    names = ["collection-image-" + digest for digest in (sha(foreign_png), sha(BLUE), "1" * 64, sha(RED))]
    write(env.v1, f"worlds/realm/assets/images/{names[0]}.png", foreign_png)
    write(env.v1, f"worlds/realm/assets/images/image-refs/{names[1]}.json", placement(BLUE_ID))
    write(env.v1, f"worlds/realm/assets/images/{names[3]}.png", RED)
    write(env.v1, f"worlds/realm/assets/image-collections/{collection_id}.json", json.dumps({"format": 1, "members": names}))
    library_urls = [f"/api/worlds/realm/images/{name}" for name in names]
    direct = [f"{prefix}/members/{i}" for i in range(4)]
    tags.update({library_urls[0]: ["seraphine"], library_urls[1]: [], library_urls[2]: ["mara"],
                 direct[0]: [], direct[1]: ["mara"], direct[2]: ["mara"]})
    body = (env.v1 / (greeting + ".md")).read_text()
    write(env.v1, greeting + ".md", body + "\n" + " ".join(f"![Album]({link})" for link in [prefix + "/image", *direct]))
    raw_tags = (json.dumps(tags) + "\r\n").encode()
    subjects_path = f"{greeting}/assets/default/subjects.json"
    write(env.v1, path, local)
    write(env.v1, f"{directory}/image-refs/gallery_3.json", placement(RED_ID))
    write(env.v1, subjects_path, raw_tags)
    write(env.v1, f"{greeting}/assets/default/image-refs/gallery_1.json", placement(RED_ID))
    obj = json.loads(sidecar(RED_ID, RED))
    obj.update(description="Object caption.", reviews={"subjects": ["world:saltmarch"]},
               associations=[{"scope": "world:saltmarch", "relation": "subject", "kind": "character", "id": "mara"}])
    write(env.v1, f"assets/image-store/objects/{RED_ID[4:6]}/{RED_ID}.json", json.dumps(obj))
    foreign = "worlds/realm/assets/descriptions.json"
    write(env.v1, foreign, '{"cover":"Foreign cover"}')
    tagged = oracle(released, tmp_path / "oracle", env.v1, "slot-metadata", "saltmarch", RED_ID)
    assert tagged["captions"]["avatar"] == "" and tagged["captions"]["gallery_3"] == "Only at the quay."
    assert tagged["subjects"] == {"gallery_1": [], url: ["seraphine"], foreign_url: ["mara"],
                                  members[0]: ["mara"], members[1]: ["seraphine"], library_urls[0]: ["seraphine"],
                                  library_urls[1]: [], direct[0]: [], direct[1]: ["mara"]}
    catalog = Catalog(env.store, home=env.home, environ={})
    generation = catalog.refresh(env.v1, ARCHIVE)["generation"]
    plan = preview(catalog, generation, worlds=["saltmarch"])
    env.v1.rename(tmp_path / "offline")
    plan.apply()
    desk = env.store.root
    env.store.close()
    secure(desk)
    phone = secured(tmp_path / "phone")
    pair_devices(desk, phone)
    sync(desk, phone)
    with Device(phone) as dev:
        api = AppApi(dev.api)
        def art(subject):
            return {r["slot"]: r for r in api.call("media.art", {"subject": str(subject)})["slots"]}
        slots = art(MARA_DEFAULT_REF.unpinned())
        for key in ("avatar", "gallery_3"):
            assert slots[key]["description"] == tagged["captions"][key]
            assert slots[key]["shared_metadata"]["description"] == tagged["shared"]
        assert slots["avatar"]["image"] == slots["gallery_3"]["image"]
        subject = SourceRef("world:saltmarch", "scenario", record_id(greeting + ".md"))
        assert art(subject)["gallery_1"]["subjects"] == tagged["subjects"]["gallery_1"]
        pin = dev.table.store.check_definition(subject).ref
        inline = api.call("media.embeds", {"ref": str(pin)})["occurrences"]
        assert inline[0]["subjects"] == tagged["subjects"][url]
        assert inline[1]["status"] == "outside_owner" and inline[1]["subjects"] == tagged["subjects"][foreign_url]
        assert "image" not in inline[1] and "subjects" not in inline[2] and "image" not in inline[2]
        assert "subjects" not in inline[3] and "image" not in inline[3]
        cover, single, hole = inline[4:7]
        assert cover["member_subjects"] == [{"index": i, "subjects": tagged["subjects"][members[i]]} for i in (0, 1)]
        assert single["subjects"] == tagged["subjects"][members[0]] and "subjects" not in hole
        assert all(row["status"] == "outside_owner" and "image" not in row and "shared_metadata" not in row
                   for row in (cover, single, hole))
        cover1, *singles = inline[7:]
        assert cover1["member_subjects"] == [{"index": i, "subjects": tagged["subjects"][library_urls[i]]}
                                             for i in (0, 1)]
        assert [r.get("subjects") for r in singles] == [[], ["mara"], None, None]
        assert all(r["status"] == "outside_owner" and "image" not in r and "shared_metadata" not in r
                   for r in [cover1, *singles])
        from grimoire.store.layout import blob_parts
        assert not phone.joinpath(*blob_parts(sha(foreign_png), "png")).exists()
        gallery = api.call("media.gallery", {"scope": "world:saltmarch"})
        assert sha(foreign_png) not in {r["sha256"] for r in gallery["images"]}
        originals = api.call("media.originals", {"scope": "world:saltmarch"})["originals"]
        for file, expected in ((path, local), (subjects_path, raw_tags)):
            saved = next(r for r in originals if r["path"] == file)
            assert read_original(dev.table.store, saved["pin"], "world:saltmarch", OWNER) == expected
        assert dev.table.store.check_source("world:realm") == "missing_source"
        assert foreign not in json.dumps(read_receipts(dev.table.store, ARCHIVE).mapping)
    with serve(phone) as url:
        page = browser.new_page()
        page.goto(url)
        page.get_by_role("heading", name="Your characters").wait_for()
        page.evaluate("subject => { location.hash = '#/art?scope=world:saltmarch&subject=' + encodeURIComponent(subject) }",
                      str(MARA_DEFAULT_REF.unpinned()))
        page.get_by_text("Only at the quay.", exact=True).wait_for()
        page.get_by_text("No description", exact=True).first.wait_for()
        page.get_by_role("link", name="Edit placement captions and subjects").first.click()
        field = page.get_by_label("Payload (JSON)", exact=True)
        payload = json.loads(field.input_value())
        payload["descriptions"]["gallery_3"] = "Painted on the phone."
        field.fill(json.dumps(payload))
        page.get_by_role("button", name="Save raw as version").click()
        page.get_by_text(re.compile(r"^Saved as ")).wait_for()
        page.close()
    sync(desk, phone)
    with Device(desk) as dev:
        slots = AppApi(dev.api).call("media.art", {"subject": str(MARA_DEFAULT_REF.unpinned())})["slots"]
        current = {r["slot"]: r for r in slots}
        assert current["avatar"]["description"] == ""
        assert current["gallery_3"]["description"] == "Painted on the phone."
        assert current["gallery_3"]["shared_metadata"]["description"] == tagged["shared"]
