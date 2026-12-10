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
from v1_fixture import BLUE, BLUE_ID, MISSING_ID, RED, RED_ID, frontmatter, other_encoding, placement, sha, sidecar, write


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


def replace_encoding(v1, image_id, data):
    digest = sha(data)
    write(v1, f"assets/image-store/blobs/{digest[:2]}/{digest}.png", data)
    write(v1, object_path(image_id), sidecar(image_id, data))


@pytest.mark.parametrize("state", ["untouched", "edited", "deleted", "different_member", "late_edit", "missing_object",
                                  "other_encoding"])
def test_review_repairs_only_the_same_unchanged_format_two_member(library, state):
    from grimoire.images import Placement
    from grimoire.store import StaleWrite

    v1, store, _ = library
    digest = sha(BLUE)
    blob = v1 / f"assets/image-store/blobs/{digest[:2]}/{digest}.png"
    obj = v1 / object_path(BLUE_ID)
    lost = obj if state == "missing_object" else blob
    original = lost.read_bytes()
    lost.unlink()
    manifest = collection_path("pool")
    write(v1, manifest, json.dumps({"format": 2, "members": [RED_ID, BLUE_ID]}))
    import_plan(library).apply()
    media = ImageLibrary(store, handle(), owner=OWNER)
    slot = PlacementRef(OwnerRef(WORLD), f"v1-collection.{COLLECTION}.0001")
    missing, version = media.read_placement(slot)
    assert missing.mode == "unresolved"
    if state == "edited":
        media.place(slot.subject, slot.slot, Placement("hide"), version).commit()
    if state == "deleted":
        store.root.joinpath(*address_parts(slot)).unlink()
    if state == "different_member":
        write(v1, manifest, json.dumps({"format": 2, "members": [BLUE_ID, RED_ID]}))
    lost.write_bytes(original)
    if state == "other_encoding":
        alternative = other_encoding(BLUE)
        replace_encoding(v1, BLUE_ID, alternative)
    plan = import_plan(library)
    if state == "late_edit":
        media.place(slot.subject, slot.slot, Placement("hide"), version).commit()
        with pytest.raises(StaleWrite):
            plan.apply()
        assert media.read_placement(slot)[0].mode == "hide"
        return
    plan.apply()
    if state == "deleted":
        assert not store.root.joinpath(*address_parts(slot)).exists()
    elif state == "edited":
        assert media.read_placement(slot)[0].mode == "hide"
    elif state in ("different_member", "other_encoding"):
        assert media.read_placement(slot)[0] == missing
        if state == "other_encoding":
            assert all(row["legacy_id"] != f"v1:{ARCHIVE}:{object_path(BLUE_ID)}"
                       for row in plan.review()["mapping"]["images"])
            replace_encoding(v1, BLUE_ID, BLUE)
            import_plan(library).apply()
            returned = media.read_placement(slot)[0]
            assert media.read_image_bytes(returned.image) == BLUE
            assert import_plan(library).preview() == {}
    else:
        repaired = media.read_placement(slot)[0]
        assert repaired.mode == "set"
        assert repaired.provenance["v1_member"] == BLUE_ID
        assert media.read_image_bytes(repaired.image) == BLUE
        assert import_plan(library).preview() == {}


def test_older_missing_blob_receipt_keeps_its_hole_and_explains_why(library, monkeypatch):
    from dataclasses import replace
    from grimoire.import_v1 import _art_collections

    v1, store, _ = library
    write(v1, collection_path("pool"), json.dumps({"format": 2, "members": [RED_ID, BLUE_ID]}))
    digest = sha(BLUE)
    blob = v1 / f"assets/image-store/blobs/{digest[:2]}/{digest}.png"
    blob.unlink()
    current = _art_collections.map_collections
    def before_blob_proofs(mapper, *args):
        current(mapper, *args)
        for placing in mapper.out.placings:
            provenance = dict(placing.placement.provenance or {})
            if provenance.pop("v1_expected_blob", None):
                placing.placement = replace(placing.placement, provenance=provenance)
    with monkeypatch.context() as earlier:
        earlier.setattr(_art_collections, "map_collections", before_blob_proofs)
        import_plan(library).apply()
    sidecar_review = import_plan(library).apply().review
    assert any(row["reason"] == "collection_original_digest_unknown" for row in sidecar_review["unresolved"])
    assert "v1_expected_blob" not in read_member(store, WORLD, 1).provenance
    blob.write_bytes(BLUE)
    report = import_plan(library).apply().review
    assert read_member(store, WORLD, 1).mode == "unresolved"
    reasons = [r for r in report["unresolved"] if r["reason"] == "collection_original_digest_unknown"]
    assert len(reasons) == 1 and "original blob digest" in reasons[0]["detail"]
    assert reasons[0]["legacy_id"].endswith(collection_path("pool"))


@pytest.mark.parametrize("next_source", ["exact", "other", "edited"])
def test_receipt_advances_from_absent_object_to_known_missing_blob(library, next_source):
    from grimoire.images import Placement

    v1, store, _ = library
    manifest = collection_path("pool")
    write(v1, manifest, json.dumps({"format": 2, "members": [RED_ID, BLUE_ID]}))
    digest = sha(BLUE)
    (v1 / f"assets/image-store/blobs/{digest[:2]}/{digest}.png").unlink()
    (v1 / object_path(BLUE_ID)).unlink()
    import_plan(library).apply()
    assert read_member(store, WORLD, 1).mode == "unresolved"
    media = ImageLibrary(store, handle(), owner=OWNER)
    slot = PlacementRef(OwnerRef(WORLD), f"v1-collection.{COLLECTION}.0001")
    if next_source == "edited":
        _, tag = media.read_placement(slot)
        media.place(slot.subject, slot.slot, Placement("hide"), tag).commit()
    write(v1, object_path(BLUE_ID), sidecar(BLUE_ID, BLUE))
    import_plan(library).apply()
    if next_source != "edited":
        waiting = read_member(store, WORLD, 1)
        assert waiting.mode == "unresolved" and waiting.provenance.get("v1_expected_blob") == digest
    data = other_encoding(BLUE) if next_source == "other" else BLUE
    replace_encoding(v1, BLUE_ID, data)
    import_plan(library).apply()
    last = read_member(store, WORLD, 1)
    if next_source == "edited":
        assert last.mode == "hide"
    elif next_source == "other":
        assert last == waiting
    else:
        assert media.read_image_bytes(last.image) == BLUE


def test_returned_original_preserves_deletion_of_the_other_encoding(library):
    v1, store, _ = library
    write(v1, collection_path("pool"), json.dumps({"format": 2, "members": [BLUE_ID]}))
    digest = sha(BLUE)
    (v1 / f"assets/image-store/blobs/{digest[:2]}/{digest}.png").unlink()
    import_plan(library).apply()
    replace_encoding(v1, BLUE_ID, other_encoding(BLUE))
    write(v1, "worlds/pool/assets/image-refs/cover.json", placement(BLUE_ID))
    import_plan(library).apply()
    media = ImageLibrary(store, handle(), owner=OWNER)
    cover, _ = media.read_placement(PlacementRef(OwnerRef(WORLD), "cover"))
    deleted = store.root.joinpath(*address_parts(cover.image))
    deleted.unlink()
    replace_encoding(v1, BLUE_ID, BLUE)
    import_plan(library).apply()
    repaired = read_member(store, WORLD, 0)
    assert repaired.mode == "set" and repaired.image != cover.image
    assert media.read_image_bytes(repaired.image) == BLUE
    assert not deleted.exists()
    # A later owner edit keeps this slot's already-recorded image identity in its next review.
    from grimoire.images import Placement
    member = PlacementRef(OwnerRef(WORLD), f"v1-collection.{COLLECTION}.0000")
    _, tag = media.read_placement(member)
    media.place(member.subject, member.slot, Placement("hide"), tag).commit()
    review = import_plan(library).review()
    path = "/".join(address_parts(member))
    assert review["outcomes"][path] == "kept"
    assert not any(r.get("reason") == "v1_changed" and r.get("detail") == path for r in review["unresolved"])


@pytest.mark.parametrize("prior_hole", [True, False], ids=["repaired-earlier", "fresh-member"])
def test_new_collection_shares_the_correct_encoding_on_a_portable_path(library, tmp_path, prior_hole):
    v1, _, home = library
    # The released ordinary image ID and collection slots fit. Appending the whole digest to
    # that image ID would cross Windows' 259-character limit on this same working library.
    root = tmp_path / ("d" * max(1, 134 - len(str(tmp_path))))
    second = "22222222222222222222222222222222"
    with LibraryStore.create(root) as store:
        selected = v1, store, home
        digest = sha(BLUE)
        (v1 / f"assets/image-store/blobs/{digest[:2]}/{digest}.png").unlink()
        write(v1, collection_path("pool"), json.dumps({"format": 2, "members": [BLUE_ID if prior_hole else RED_ID]}))
        import_plan(selected).apply()
        alternate = other_encoding(BLUE)
        replace_encoding(v1, BLUE_ID, alternate)
        write(v1, "worlds/pool/assets/image-refs/cover.json", placement(BLUE_ID))
        import_plan(selected).apply()
        media = ImageLibrary(store, handle(), owner=OWNER)
        cover, _ = media.read_placement(PlacementRef(OwnerRef(WORLD), "cover"))
        assert media.read_image_bytes(cover.image) == alternate
        base_path = root.joinpath(*address_parts(cover.image))
        assert len(str(base_path)) <= 259 < len(str(base_path)) + 1 + len(digest)
        replace_encoding(v1, BLUE_ID, BLUE)
        import_plan(selected).apply()
        manifest = f"worlds/pool/assets/image-collections/{second}.json"
        write(v1, manifest, json.dumps({"format": 2, "members": [BLUE_ID, RED_ID]}))
        import_plan(selected).apply()
        refs = [PlacementRef(OwnerRef(WORLD), f"v1-collection.{second}.{i:04}") for i in range(2)]
        first, last = (media.read_placement(ref)[0] for ref in refs)
        assert first.provenance["v1_index"] == 0 and last.provenance["v1_index"] == 1
        assert first.image != cover.image and len(first.image.image_id) <= len(cover.image.image_id)
        assert media.read_image_bytes(first.image) == BLUE and media.read_image_bytes(last.image) == RED
        if prior_hole:
            assert read_member(store, WORLD, 0).image == first.image
        assert import_plan(selected).preview() == {}


def test_an_occupied_compact_image_name_requires_the_original_full_digest(library):
    from grimoire.core.identity import ImageRef

    v1, store, _ = library
    replace_encoding(v1, BLUE_ID, other_encoding(BLUE))
    write(v1, "worlds/pool/assets/image-refs/cover.json", placement(BLUE_ID))
    import_plan(library).apply()
    replace_encoding(v1, BLUE_ID, BLUE)
    current = json.loads((v1 / object_path(BLUE_ID)).read_bytes())
    current["description"] = "Caption for the selected blue picture"
    write(v1, object_path(BLUE_ID), json.dumps(current))
    write(v1, collection_path("pool"), json.dumps({"format": 2, "members": [BLUE_ID, RED_ID]}))
    media = ImageLibrary(store, handle(), owner=OWNER)
    cover, _ = media.read_placement(PlacementRef(OwnerRef(WORLD), "cover"))
    review = import_plan(library).review()
    [candidate] = [ImageRef.parse(row["ref"]) for row in review["mapping"]["images"]
                   if row["legacy_id"].endswith(object_path(BLUE_ID)) and row["ref"] != str(cover.image)]
    media.add_image(candidate.scope, candidate.image_id, RED).commit()
    refused = import_plan(library).apply().review
    assert any(row["reason"] == "placement_needs_not_imported" and row["detail"].endswith(".0000")
               for row in refused["unresolved"])
    assert media.read_image_bytes(candidate) == RED
    assert f"image-metadata/meta-{candidate.image_id}" not in store.check_source(WORLD).manifest.heads
    assert not any(r["image"] == str(candidate) for r in refused["mapping"].get("art_originals", []))
    assert media.read_image_bytes(cover.image) == other_encoding(BLUE)
    assert read_member(store, WORLD, 1).provenance["v1_index"] == 1


def test_repeat_review_relocates_an_earlier_original_pin_without_rewriting_images(library, monkeypatch):
    from grimoire.art_original import OriginalUnavailable, read_original
    from grimoire.import_v1 import ImportPlan, read_receipts

    v1, store, _ = library
    alternate = other_encoding(BLUE)
    replace_encoding(v1, BLUE_ID, alternate)
    write(v1, "worlds/pool/assets/image-refs/cover.json", placement(BLUE_ID))
    import_plan(library).apply()
    media = ImageLibrary(store, handle(), owner=OWNER)
    cover, _ = media.read_placement(PlacementRef(OwnerRef(WORLD), "cover"))

    replace_encoding(v1, BLUE_ID, BLUE)
    write(v1, collection_path("pool"), json.dumps({"format": 2, "members": [BLUE_ID]}))
    current = ImportPlan.plan_art_originals

    def before_qualified_originals(plan):
        current(plan)
        for row in plan.art_originals:
            if row["scope"] == WORLD and row["sha256"] == sha(BLUE):
                row["image"] = str(cover.image)

    with monkeypatch.context() as earlier:
        earlier.setattr(ImportPlan, "plan_art_originals", before_qualified_originals)
        import_plan(library).apply()
    receipt = read_receipts(store, ARCHIVE)
    pin = next(row["pin"] for row in receipt.mapping["art_originals"] if row["sha256"] == sha(BLUE))
    with pytest.raises(OriginalUnavailable):
        read_original(store, pin, WORLD, OWNER)
    plan = import_plan(library)
    assert plan.review()["writes"] == []
    plan.apply()
    after = read_receipts(store, ARCHIVE)
    assert after.run == receipt.run + 1
    candidates = [r for r in after.mapping["art_originals"] if r["pin"] == pin]
    assert len(candidates) == 1 and candidates[0]["image"] == str(read_member(store, WORLD, 0).image)
    assert read_original(store, pin, WORLD, OWNER) == BLUE
    assert media.read_image_bytes(cover.image) == alternate
    assert import_plan(library).preview() == {}


@pytest.mark.parametrize("failure", ["before_staging", "durable_missing", "after_review"])
def test_artwork_requires_the_exact_blob_before_publishing_metadata(library, failure):
    from grimoire.store import StaleWrite
    from grimoire.store.layout import blob_parts

    v1, store, _ = library
    write(v1, collection_path("pool"), json.dumps({"format": 2, "members": [BLUE_ID]}))
    blob = store.root.joinpath(*blob_parts(sha(BLUE), "png"))
    data = json.loads((v1 / object_path(BLUE_ID)).read_bytes())
    if failure == "before_staging":
        blob.parent.mkdir(parents=True, exist_ok=True)
        blob.write_bytes(BLUE[:-1] + bytes([BLUE[-1] ^ 1]))
    else:
        import_plan(library).apply()
        if failure == "durable_missing":
            blob.unlink()
    data["description"] = "Visible only for verified blue"
    write(v1, object_path(BLUE_ID), json.dumps(data))
    plan = import_plan(library)
    if failure == "after_review":
        plan.prepare_review(lambda _: None)
        blob.unlink()
        with pytest.raises(StaleWrite):
            plan.apply()
    else:
        review = plan.apply().review
        assert not review["mapping"].get("picture_metadata")
        assert not any(r["sha256"] == sha(BLUE) for r in review["mapping"].get("art_originals", ()))
    assert not any(k.startswith("image-metadata/") for k in store.check_source(WORLD).manifest.heads)
