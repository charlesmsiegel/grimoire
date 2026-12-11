"""Compare reviewed V2 collection transfers to the actual tagged collection reader and bundle exporter."""
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import zipfile
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlencode

import pytest

from grimoire.app.appapi import AppApi
from grimoire.art_original import read_original
from grimoire.core.identity import ImageRef, OwnerRef, PlacementRef, SourceRef
from grimoire.images import Focus, Placement
from grimoire.imagestore import ImageLibrary
from grimoire.import_v1 import read_receipt_payload, read_receipts
from grimoire.store import RecordEnvelope, SourceManifest
from grimoire.store.layout import address_parts
from image_fixtures import handle
from import_fixtures import ARCHIVE
from review_fixtures import secured
from store_helpers import OWNER
from test_v1_catalog_browser import browser, page_at, serve
from textapi_fixtures import DESKTOP, Device, pair_devices, serving
from v1_fixture import other_encoding, placement, tree_digest, write

RELEASE = "e4c4ec4abacd0beb87fc9f1cdd06e6787d5a88ce"
COLLECTION = "0123456789abcdef0123456789abcdef"
FOREIGN = ImageRef("world:kept", "picture")
CAPTION = SourceRef(FOREIGN.scope, "image-metadata", "meta-picture", "r1")
DESCRIPTION = "Painted for the other collection."


@pytest.fixture(scope="module")
def released(tmp_path_factory):
    python = os.environ.get("GRIMOIRE_V021_PYTHON")
    if not python:
        pytest.skip("set GRIMOIRE_V021_PYTHON to a Python with the 0.2.1 dependencies")
    repo = Path(__file__).resolve().parents[2]
    data = subprocess.check_output(["git", "archive", "--format=zip", RELEASE, "--", "backend/src/grimoire"], cwd=repo)
    release = tmp_path_factory.mktemp("tag")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        archive.extractall(release)
    return python, release / "backend" / "src"


def oracle(released, work, v1, action, world="pool", collection=COLLECTION):
    work.mkdir()
    synthetic = work / "account"
    synthetic.mkdir()
    python, sources = released
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "LANG") if k in os.environ}
    env.update(PYTHONPATH=str(sources), PYTHONNOUSERSITE="1", PYTHONUTF8="1", GRIMOIRE_HOME=str(v1),
               HOME=str(synthetic), USERPROFILE=str(synthetic), LOCALAPPDATA=str(synthetic), APPDATA=str(synthetic),
               XDG_STATE_HOME=str(synthetic), XDG_CACHE_HOME=str(synthetic), XDG_CONFIG_HOME=str(synthetic),
               TMP=str(work), TEMP=str(work), TMPDIR=str(work))
    driver = Path(__file__).parent / "oracles" / "v021_collection.py"
    ran = subprocess.run([python, "-B", str(driver), action, world, collection], env=env, cwd=work,
                         capture_output=True, encoding="utf-8", timeout=90)
    assert ran.returncode == 0, ran.stderr
    return json.loads(ran.stdout)


@pytest.fixture
def source(tmp_path, released):
    v1 = tmp_path / "v1"
    oracle(released, tmp_path / "create", v1, "build")

    def observe(label, world="pool"):
        clone = shutil.copytree(v1, tmp_path / ("clone-" + label))
        return oracle(released, tmp_path / label, clone, "observe", world)

    healthy = observe("whole")
    sibling = observe("sibling", "meadow")
    middle = v1 / healthy["served"][1]["path"]
    saved = middle.read_bytes()
    middle.unlink()
    incomplete = observe("hole")
    return v1, healthy, sibling, incomplete, middle, saved


def test_released_format_two_reader_and_world_bundle_name_the_same_bytes(source):
    v1, healthy, sibling, incomplete, _, _ = source
    assert incomplete["members"] == healthy["members"]
    assert incomplete["served"] == [healthy["served"][0], None, healthy["served"][2]]
    assert re.search(r"member 1\b", incomplete["bundle"]["error"])
    for world, state in [("pool", healthy), ("meadow", sibling)]:
        bundle = state["bundle"]
        entries = bundle["entries"]
        assert bundle["format"] == 3
        manifest_path = f"assets/image-collections/{COLLECTION}.json"
        assert entries["world/" + manifest_path] == hashlib.sha256((v1 / "worlds" / world / manifest_path).read_bytes()).hexdigest()
        expected = set()
        for member in state["served"]:
            blob = member["path"].removeprefix("assets/")
            assert entries[blob] == member["sha256"]
            expected.update((blob, f"image-store/objects/{member['id'][4:6]}/{member['id']}.json"))
        assert {name for name in entries if name.startswith("image-store/")} == expected


def existing_art(store, data):
    txn = store.transaction()
    txn.put(SourceManifest(FOREIGN.scope, OWNER, "Kept gallery", {"image-metadata/meta-picture": "r1"}), None)
    txn.put(RecordEnvelope(CAPTION, {"image": str(FOREIGN), "description": DESCRIPTION}, name="Picture metadata",
                           extra={"schema": "grimoire.image-metadata.v1"}), None)
    txn.commit(handle())
    library = ImageLibrary(store, handle(), owner=OWNER)
    library.add_image(FOREIGN.scope, FOREIGN.image_id, data).commit()
    library.place(OwnerRef(FOREIGN.scope), "gallery_1", Placement("set", "gallery", FOREIGN)).commit()


def import_at_browser(browser, folder, source, *, whole, run):
    before = tree_digest(source)
    with serve(folder) as url:
        page = page_at(browser, url)
        page.get_by_label("Grimoire 0.2.1 library folder", exact=True).fill(str(source))
        page.get_by_role("button", name="Scan library", exact=True).click()
        page.get_by_role("checkbox", name="Whole library" if whole else re.compile(r"\(pool\)")).check()
        page.get_by_role("button", name="Preview import").click()
        approve = page.get_by_role("button", name="Approve and write")
        approve.wait_for()
        assert tree_digest(source) == before
        offline = source.rename(source.with_name("offline"))
        try:
            approve.click()
            page.get_by_role("dialog").get_by_role("button", name=re.compile("^Write ")).click()
            page.get_by_role("heading", name=f"Import report: {ARCHIVE}, run {run}").wait_for()
        finally:
            offline.rename(source)
            page.close()


def sync(sender_folder, receiver_folder):
    with Device(sender_folder) as sender, serving(sender) as server:
        with Device(receiver_folder, peers={DESKTOP: server.address}) as receiver:
            assert receiver("sync", peer=DESKTOP)["status"] == "synced"


def check_cold_gallery(folder, world, expected, original, run, collection=COLLECTION):
    scope = "world:" + world
    with Device(folder) as device:
        app = AppApi(device.api)
        store = device.table.store
        media = ImageLibrary(store, handle(), owner=OWNER)
        receipt = read_receipt_payload(store, SourceRef(f"import:{ARCHIVE}", "receipt", "runs", f"r{run}"))
        assert receipt["run"] == run
        assert world in receipt["reviewed_scope"]["worlds"]
        page = app.call("media.gallery", {"scope": scope, "collection": collection})
        assert len(page["members"]) == len(expected["members"])
        for i, row in enumerate(page["members"]):
            assert row["index"] == i
            source = expected["served"][i]
            ref = PlacementRef(OwnerRef(scope), f"v1-collection.{collection}.{i:04}")
            placed, tag = media.read_placement(ref)
            assert receipt["written"]["/".join(address_parts(ref))] == tag
            assert placed.provenance["v1_member"] == expected["members"][i]
            if source is None:
                assert row["state"] == "unavailable" and placed.image is None
            else:
                assert row["state"] == "shown" and row["image"] == str(placed.image)
                image, tag = media.read_image(placed.image)
                assert receipt["written"]["/".join(address_parts(placed.image))] == tag
                assert image.blob.sha256 == hashlib.sha256(media.read_image_bytes(placed.image)).hexdigest() == source["sha256"]
        assert media.read_image_bytes(FOREIGN) == original
        assert device.table.store.read(CAPTION).envelope.payload["description"] == DESCRIPTION


def check_browser_gallery(browser, folder, expected):
    with serve(folder) as url:
        page = browser.new_page()
        page.goto(url)
        page.get_by_role("heading", name="Your characters").wait_for()
        page.evaluate("hash => location.hash = hash", "#/art?" + urlencode({"scope": "world:pool", "collection": COLLECTION}))
        region = page.get_by_role("region", name="Collection members")
        for i, expected_member in enumerate(expected["served"]):
            card = region.get_by_role("listitem").nth(i)
            assert card.get_attribute("value") == str(i + 1)
            if expected_member is None:
                card.get_by_text("Unavailable", exact=True).wait_for()
            else:
                image = card.get_by_role("img", name=f"Picture {i+1}")
                card.locator("img").wait_for()
                assert image.evaluate("img => img.complete && img.naturalWidth === 4")
        page.close()


def test_scoped_collection_and_reviewed_repair_match_the_release_on_cold_phone(tmp_path, source, released, browser):
    v1, healthy, sibling, incomplete, middle, saved = source
    original = saved  # the cold phone already owns the absent middle picture under its own caption
    desktop = secured(tmp_path / "desk")
    phone = secured(tmp_path / "phone", lambda store: existing_art(store, original))
    pair_devices(desktop, phone)
    import_at_browser(browser, desktop, v1, whole=False, run=1)
    sync(desktop, phone)
    check_cold_gallery(phone, "pool", incomplete, original, 1)
    check_browser_gallery(browser, phone, incomplete)
    with Device(phone) as device:
        store = device.table.store
        receipt = read_receipt_payload(store, SourceRef(f"import:{ARCHIVE}", "receipt", "runs", "r1"))
        assert "meadow" not in receipt["reviewed_scope"]["worlds"]
        assert [row["mode"] for row in receipt["run_mapping"]["placements"] if COLLECTION in row["ref"]] == [
            "set", "unresolved", "set"]
        assert store.check_source("world:meadow") == "missing_source"
    mid = healthy["members"][1]
    sidecar = v1 / f"assets/image-store/objects/{mid[4:6]}/{mid}.json"
    recorded = sidecar.read_bytes()
    alternate = other_encoding(saved)
    alternate_sha = hashlib.sha256(alternate).hexdigest()
    changed = json.loads(recorded)
    changed["blob"].update(sha256=alternate_sha, size=len(alternate))
    changed["description"] = "Cover painted for the second encoding"
    changed["associations"][0]["id"] = "separate-cover-subject"
    sidecar.write_text(json.dumps(changed), encoding="utf-8")
    write(v1, f"assets/image-store/blobs/{alternate_sha[:2]}/{alternate_sha}.png", alternate)
    write(v1, "worlds/pool/assets/image-refs/cover.json", placement(mid))
    clone = shutil.copytree(v1, tmp_path / "clone-alternate")
    v1_alternate = oracle(released, tmp_path / "alternate", clone, "observe")
    assert v1_alternate["members"] == healthy["members"]
    assert v1_alternate["served"][1]["sha256"] == alternate_sha
    bundled = v1_alternate["served"][1]["path"].removeprefix("assets/")
    assert v1_alternate["bundle"]["entries"][bundled] == alternate_sha
    import_at_browser(browser, desktop, v1, whole=False, run=2)
    sync(desktop, phone)
    check_cold_gallery(phone, "pool", incomplete, original, 2)
    cover_ref = PlacementRef(OwnerRef("world:pool"), "cover")
    with Device(phone) as device:
        media = ImageLibrary(device.table.store, device.table.owner, owner=OWNER)
        cover, tag = media.read_placement(cover_ref)
        app = AppApi(device.api)
        gallery = app.call("media.gallery", {"scope": "world:pool"})
        row = next(i for i in gallery["images"] if i["image"] == str(cover.image))
        cover_metadata = app.call("sources.read", {"ref": row["metadata"]["record"]})["payload"]
        assert cover_metadata["description"] == changed["description"]
        assert cover_metadata["associations"] == changed["associations"]
        from grimoire.sourceapi.authoring import SourceAuthoring
        cover_record = SourceRef.parse(row["metadata"]["record"])
        prior_caption = device.table.store.check_definition(cover_record)
        cover_metadata = {**cover_metadata, "description": "Owner's caption for the cover"}
        SourceAuthoring(device.table.store, device.table.owner, owner=OWNER).save_raw(
            cover_record, cover_metadata, expected=device.table.store.check_source(cover_record.source).etag,
            head=prior_caption.ref.revision, etag=prior_caption.etag)
        cover_original = next(r for r in read_receipts(device.table.store, ARCHIVE).mapping["art_originals"]
                              if r["sha256"] == alternate_sha and r["scope"] == "world:pool")
        assert read_original(device.table.store, cover_original["pin"], "world:pool", OWNER) == alternate
        assert media.read_image_bytes(cover.image) == alternate
        owner_cover = replace(cover, focus=Focus(5000, 2500))
        media.place(cover_ref.subject, cover_ref.slot, owner_cover, tag).commit()
    sync(desktop, phone)
    sidecar.write_bytes(recorded)
    middle.write_bytes(saved)
    added = "fedcba9876543210fedcba9876543210"
    write(v1, f"worlds/pool/assets/image-collections/{added}.json",
          json.dumps({"format": 2, "members": [mid, healthy["members"][0]]}))
    clone = shutil.copytree(v1, tmp_path / "clone-expanded")
    expanded = oracle(released, tmp_path / "expanded", clone, "observe", collection=added)
    import_at_browser(browser, desktop, v1, whole=True, run=3)
    sync(desktop, phone)
    check_cold_gallery(phone, "pool", healthy, original, 3)
    check_cold_gallery(phone, "meadow", sibling, original, 3)
    check_cold_gallery(phone, "pool", expanded, original, 3, collection=added)
    with Device(phone) as device:
        media = ImageLibrary(device.table.store, device.table.owner, owner=OWNER)
        assert media.read_placement(cover_ref)[0] == owner_cover
        assert media.read_image_bytes(owner_cover.image) == alternate
    check_browser_gallery(browser, phone, healthy)
    # Compare the two repaired slots and original download with the shipped bundle projection.
    copied = shutil.copytree(v1, tmp_path / "clone-projection")
    projection = oracle(released, tmp_path / "projection", copied, "projected-file", "pool", mid)
    assert projection["description"] == "Source picture green" and projection["associations"][0]["id"] == "blue-reef"
    with Device(phone) as device:
        app = AppApi(device.api)
        store = device.table.store
        media = ImageLibrary(store, device.table.owner, owner=OWNER)
        gallery = app.call("media.gallery", {"scope": "world:pool"})
        wanted = media.read_placement(PlacementRef(OwnerRef("world:pool"), f"v1-collection.{COLLECTION}.0001"))[0].image
        image = next(i for i in gallery["images"] if i["image"] == str(wanted))
        assert image["sha256"] == healthy["served"][1]["sha256"]
        source_path = healthy["served"][1]["path"]
        originals = [r for r in read_receipts(store, ARCHIVE).mapping["art_originals"]
                     if r["path"] == source_path and r["scope"] == "world:pool"]
        assert len(originals) == 1 and originals[0]["image"] == str(wanted)
        assert read_original(store, originals[0]["pin"], "world:pool", OWNER) == saved
        assert image["metadata"]["description"] == projection["description"]
        native = app.call("sources.read", {"ref": image["metadata"]["record"]})["payload"]
        assert native["image"] == str(wanted)
        assert native["associations"] == projection["associations"]
        assert native["reviews"] == projection["reviews"]
        listed = app.call("media.originals", {"scope": "world:pool", "limit": 100})["originals"]
        assert {originals[0]["pin"], cover_original["pin"]} <= {original["pin"] for original in listed}
        assert wanted != cover.image
        row = next(i for i in gallery["images"] if i["image"] == str(cover.image))
        assert app.call("sources.read", {"ref": row["metadata"]["record"]})["payload"] == cover_metadata
        assert read_original(store, cover_original["pin"], "world:pool", OWNER) == alternate


def test_existing_member_keeps_its_encoding_and_whole_retains_other_original(tmp_path, source, released, browser):
    from grimoire.sourceapi.authoring import SourceAuthoring

    v1, healthy, _, _, middle, kept_bytes = source
    middle.write_bytes(kept_bytes)
    member = healthy["members"][1]
    object_file = v1 / f"assets/image-store/objects/{member[4:6]}/{member}.json"
    write(v1, "worlds/pool/assets/image-refs/cover.json", placement(member))
    desktop = secured(tmp_path / "desk")
    phone = secured(tmp_path / "phone")
    pair_devices(desktop, phone)
    import_at_browser(browser, desktop, v1, whole=False, run=1)
    sync(desktop, phone)
    scope = "world:pool"
    with Device(phone) as device:
        app = AppApi(device.api)
        page = app.call("media.gallery", {"scope": scope, "collection": COLLECTION})
        image = page["members"][1]["image"]
        gallery = app.call("media.gallery", {"scope": scope})
        entry = next(i for i in gallery["images"] if i["image"] == image)
        caption = SourceRef.parse(entry["metadata"]["record"])
        kept_metadata = app.call("sources.read", {"ref": str(caption)})["payload"]
        assert kept_metadata["description"] == "Source picture green"
        assert kept_metadata["associations"][0]["id"] == "blue-reef"

    alternate = other_encoding(kept_bytes)
    digest = hashlib.sha256(alternate).hexdigest()
    path = f"assets/image-store/blobs/{digest[:2]}/{digest}.png"
    raw = json.loads(object_file.read_bytes())
    raw["blob"].update(sha256=digest, size=len(alternate))
    raw["description"] = "A new caption for a different encoding"
    raw["associations"][0]["id"] = "new-subject"
    object_file.write_text(json.dumps(raw), encoding="utf-8")
    write(v1, path, alternate)
    clone = shutil.copytree(v1, tmp_path / "alternate-v1")
    observation = oracle(released, tmp_path / "alternate-observed", clone, "observe")
    assert observation["served"][1]["sha256"] == digest
    projection = oracle(released, tmp_path / "alternate-sidecar", clone, "projected-file", "pool", member)
    assert projection["description"] == raw["description"]
    assert projection["associations"] == raw["associations"]
    for whole in (False, True):
        import_at_browser(browser, desktop, v1, whole=whole, run=3 if whole else 2)
        sync(desktop, phone)
        with Device(phone) as device:
            app = AppApi(device.api)
            store = device.table.store
            library = ImageLibrary(store, device.table.owner, owner=OWNER)
            keep = ImageRef.parse(image)
            cover = library.read_placement(PlacementRef(OwnerRef(scope), "cover"))[0]
            assert library.read_image_bytes(keep) == kept_bytes and cover.image == keep
            page = app.call("media.gallery", {"scope": scope, "collection": COLLECTION})
            assert page["members"][1]["image"] == image
            assert app.call("sources.read", {"ref": str(caption)})["payload"] == kept_metadata
            receipt = read_receipts(store, ARCHIVE)
            assert any(issue["reason"] == "v1_changed" for issue in receipt.report["unresolved"])
            report = read_receipt_payload(store, SourceRef("import:" + ARCHIVE, "receipt", "runs", f"r{receipt.run}"))
            assert not any(r["metadata"].get("description") == raw["description"]
                           for r in report["run_mapping"].get("picture_metadata", ()))
            rows = [r for r in receipt.mapping["art_originals"] if r["path"] == path]
            if whole:
                assert len(rows) == 1 and rows[0]["scope"] == "import:" + ARCHIVE
                original = rows[0]
                listing = app.call("media.originals", {"scope": original["scope"], "limit": 100})
                assert original["pin"] in {r["pin"] for r in listing["originals"]}
                from test_app import Running
                server = Running(device)
                try:
                    query = urlencode({"ref": original["pin"], "scope": original["scope"]})
                    response, body = server.request("GET", "/api/art-original?" + query)
                    assert response.status == 200 and body == alternate
                finally:
                    server.close()
            else:
                assert rows == []
                durable = store.check_definition(caption)
                kept_metadata = {**kept_metadata, "description": "Owner caption on the paired phone"}
                SourceAuthoring(store, device.table.owner, owner=OWNER).save_raw(
                    caption, kept_metadata, expected=store.check_source(caption.source).etag,
                    head=durable.ref.revision, etag=durable.etag)
        if not whole:
            sync(desktop, phone)
