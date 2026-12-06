"""V1 collection membership is ordered and grants access only through a valid world collection."""

import json

import pytest

from grimoire.app.appapi import AppApi
from grimoire.core.identity import OwnerRef, PlacementRef
from grimoire.images import Focus
from grimoire.imagestore import ImageLibrary
from grimoire.import_v1 import Selection, plan_import
from grimoire.import_v1._art_collections import collection_members
from grimoire.import_v1.catalog import Catalog
from grimoire.store import LibraryStore
from grimoire.store.layout import address_parts

from image_fixtures import handle
from import_fixtures import ARCHIVE, CLOCK, reviewed_manifest
from store_helpers import OWNER
from textapi_fixtures import Device
from v1_fixture import BLUE, BLUE_ID, MISSING_ID, RED, RED_ID, frontmatter, placement, sha, sidecar, write


COLLECTION = "0123456789abcdef0123456789abcdef"
WORLD = "world:pool"


def collection_path(world):
    return f"worlds/{world}/assets/image-collections/{COLLECTION}.json"


def object_path(image_id):
    return f"assets/image-store/objects/{image_id[4:6]}/{image_id}.json"


@pytest.fixture
def library(tmp_path):
    v1 = tmp_path / "v1"
    for world in ("pool", "other"):
        write(v1, f"worlds/{world}/world.md", frontmatter([("name", world)]))
    for image_id, data in ((RED_ID, RED), (BLUE_ID, BLUE)):
        write(v1, object_path(image_id), sidecar(image_id, data))
        digest = sha(data)
        write(v1, f"assets/image-store/blobs/{digest[:2]}/{digest}.png", data)
    store = LibraryStore.create(tmp_path / "v2")
    home = tmp_path / "home"
    home.mkdir()
    yield v1, store, home
    store.close()


def import_plan(library, *, worlds=None, skip=()):
    v1, store, home = library
    manifest = reviewed_manifest(v1, store.root, home)
    selection = Selection(worlds or {"pool": WORLD}, skip=frozenset(f"v1:{ARCHIVE}:{p}" for p in skip))
    return plan_import(store, v1, manifest, handle=handle(), owner=OWNER, selection=selection,
                       clock=lambda: CLOCK, home=home, environ={})


def read_member(store, source, index):
    library = ImageLibrary(store, handle(), owner=OWNER)
    return library.read_placement(PlacementRef(OwnerRef(source), f"v1-collection.{COLLECTION}.{index:04}"))[0]


def test_format_two_members_are_scoped_object_uses_with_a_missing_middle_position(library):
    v1, store, home = library
    write(v1, collection_path("pool"), json.dumps({"format": 2, "members": [RED_ID, MISSING_ID, BLUE_ID]}))
    write(v1, collection_path("other"), json.dumps({"format": 2, "members": [BLUE_ID]}))
    catalog = Catalog(store, home=home, environ={}, clock=lambda: CLOCK)
    saved = catalog.refresh(v1, ARCHIVE)
    def preview():
        return catalog.plan(ARCHIVE, saved["generation"], {"worlds": ["pool"]}, handle=handle(), owner=OWNER)
    review = preview().apply().review
    assert len(review["mapping"]["placements"]) == 3
    first, missing, last = (read_member(store, WORLD, index) for index in range(3))
    assert (first.mode, first.image.scope, first.provenance["v1_member"]) == ("set", WORLD, RED_ID)
    assert (missing.mode, missing.role, missing.image) == ("unresolved", "gallery", None)
    assert missing.provenance["note"]
    assert (last.provenance["v1_member"], last.provenance["v1_index"]) == (BLUE_ID, 2)
    assert last.image != first.image
    assert preview().preview() == {}
    store.close()
    with Device(store.root, runtime=False) as device:
        app = AppApi(device.api)
        assert app.call("media.gallery", {"scope": WORLD})["collections"] == [{"id": COLLECTION, "count": 3}]
        page = app.call("media.gallery", {"scope": WORLD, "collection": COLLECTION})
        assert [(row["index"], row["state"], row.get("image")) for row in page["members"]] == [
            (0, "shown", str(first.image)), (1, "unavailable", None), (2, "shown", str(last.image))]


def test_format_one_uses_its_world_library_slot_and_focus(library):
    v1, store, _ = library
    name = "collection-image-" + sha(RED)
    absent = "collection-image-" + "0" * 64
    for world, image, focus in (("pool", RED_ID, 24), ("other", BLUE_ID, 68)):
        write(v1, f"worlds/{world}/assets/images/image-refs/{name}.json", placement(image, focus))
        write(v1, collection_path(world), json.dumps({"format": 1, "members": [absent, name]}))
    worlds = {"pool": WORLD, "other": "world:elsewhere"}
    review = import_plan(library, worlds=worlds).apply().review
    assert sum("v1-collection." in p["ref"] for p in review["mapping"]["placements"]) == 4
    for source, data, focus in ((WORLD, RED, 2400), ("world:elsewhere", BLUE, 6800)):
        missing, shown = (read_member(store, source, index) for index in range(2))
        assert missing.mode == "unresolved" and missing.provenance["note"]
        assert (shown.image.scope, shown.focus) == (source, Focus(5000, focus))
        assert ImageLibrary(store, handle(), owner=OWNER).read_image(shown.image)[0].blob.sha256 == sha(data)


def test_declined_member_dependencies_never_become_missing_or_get_renumbered(library):
    v1, store, _ = library
    write(v1, collection_path("pool"), json.dumps({"format": 2, "members": [BLUE_ID, RED_ID]}))
    blob = sha(BLUE)
    review = import_plan(library, skip=[f"assets/image-store/blobs/{blob[:2]}/{blob}.png"]).apply().review
    assert [p["ref"] for p in review["mapping"]["placements"]] == [
        str(PlacementRef(OwnerRef(WORLD), f"v1-collection.{COLLECTION}.0001"))]
    assert read_member(store, WORLD, 1).provenance["v1_member"] == RED_ID


def test_declined_format_one_library_slot_omits_the_member(library):
    v1, _, _ = library
    name = "collection-image-" + sha(RED)
    placement_path = f"worlds/pool/assets/images/image-refs/{name}.json"
    write(v1, placement_path, placement(RED_ID))
    write(v1, collection_path("pool"), json.dumps({"format": 1, "members": [name]}))
    review = import_plan(library, skip=[placement_path]).review()
    assert review["skipped"] == [f"v1:{ARCHIVE}:{placement_path}"]
    assert review["mapping"]["placements"] == []


@pytest.mark.parametrize("change", ["v1_replaced", "v2_removed", "v2_edited"])
def test_new_format_one_member_depends_on_the_original_native_gallery_placement(library, change):
    v1, store, _ = library
    name = "collection-image-" + sha(RED)
    ref = f"worlds/pool/assets/images/image-refs/{name}.json"
    write(v1, ref, placement(RED_ID, 26))
    initial = import_plan(library).apply().review
    [gallery] = initial["mapping"]["placements"]
    gallery_path = store.root.joinpath(*address_parts(PlacementRef.parse(gallery["ref"])))
    if change == "v1_replaced":
        write(v1, ref, placement(BLUE_ID, 76))
    elif change == "v2_removed":
        gallery_path.unlink()
    else:
        gallery_path.write_bytes(gallery_path.read_bytes() + b"\n")
    write(v1, collection_path("pool"), json.dumps({"format": 1, "members": [name]}))
    review = import_plan(library).review()
    assert not any("v1-collection." in p for p in review["writes"])
    assert any(r["reason"] == "placement_needs_not_imported" for r in review["unresolved"])


def test_v1_maximum_member_count_is_inclusive():
    names = [f"px1-{i:064x}" for i in range(10_000)]
    row = {"format": 2, "valid": True, "id": COLLECTION,
           "members": [{"member": name, "status": "dangling_object"} for name in names]}
    assert collection_members(row) == names
    row["members"].append({"member": BLUE_ID, "status": "resolved"})
    assert collection_members(row) is None


@pytest.mark.parametrize("raw", [
    {"format": 2, "members": [RED_ID, RED_ID]},
    {"format": 2, "members": [RED_ID, "px1-invalid"]},
    {"format": 1, "members": ["beach"]},
    {"format": 2, "members": []},
    {"format": True, "members": [RED_ID]},
    {"format": 2, "members": [RED_ID], "title": "extra field"},
    {"format": 2, "members": [RED_ID, None]},
], ids=["duplicate", "invalid-object", "invalid-name", "empty", "boolean", "extra-field", "nonstring"])
def test_malformed_collections_authorize_no_member_files_in_scoped_catalog_previews(library, raw):
    v1, store, home = library
    path = collection_path("pool")
    write(v1, path, json.dumps(raw))
    catalog = Catalog(store, home=home, environ={}, clock=lambda: CLOCK)
    inventory = catalog.refresh(v1, ARCHIVE)
    # This file is reachable only from the invalid manifest. Its deletion cannot invalidate the selected preview.
    (v1 / object_path(RED_ID)).unlink()
    plan = catalog.plan(ARCHIVE, inventory["generation"], {"worlds": ["pool"]}, handle=handle(), owner=OWNER)
    review = plan.review()
    assert {"legacy_id": f"v1:{ARCHIVE}:{path}", "reason": "invalid_collection"} in review["unresolved"]
    assert review["mapping"]["images"] == review["mapping"]["placements"] == []
