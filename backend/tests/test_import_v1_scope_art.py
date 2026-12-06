"""V1 scope art through the desktop catalog, the native media reader and old receipts."""
import pytest

from grimoire.core.identity import InstanceRef, OwnerRef, PlacementRef
from grimoire.images import Focus, Hidden, Placement, Shown, Unavailable
from grimoire.imagestore import ImageLibrary
from grimoire.import_v1 import Selection, read_receipts
from grimoire.import_v1.catalog import Catalog
from grimoire.store.layout import address_parts
from image_fixtures import handle
from import_fixtures import ARCHIVE, CAMPAIGN_ID, CLOCK, MARA_DEFAULT_REF, SALTMARCH, Env
from store_helpers import OWNER
from v1_fixture import BLUE, BLUE_ID, CAMPAIGN, MARA, RED, RED_ID, placement, sha, sidecar, write


@pytest.fixture
def library(tmp_path):
    env = Env(tmp_path)
    try:
        yield env, Catalog(env.store, home=env.home, environ={}, clock=lambda: CLOCK)
    finally:
        env.store.close()


def preview(catalog, generation, **selection):
    return catalog.plan(ARCHIVE, generation, selection, handle=handle(), owner=OWNER)


CAMPAIGN_ASSETS = f"{CAMPAIGN}/characters/mara/assets/default"
ACTOR = InstanceRef(CAMPAIGN_ID, "character", "mara")


def apply_actor_art(env, *skipped):
    env.rescan()
    selection = Selection({"saltmarch": SALTMARCH}, {CAMPAIGN_ID: CAMPAIGN_ID},
                          frozenset(f"v1:{ARCHIVE}:{path}" for path in skipped))
    return env.plan(selection).apply().review


@pytest.mark.parametrize("reference,expected", [
    (None, 2100), ("{}", 2100), (placement("px1-" + "a" * 64), None),
    (placement("px1-" + "a" * 64, 67), 6700), (placement(RED_ID), None),
], ids=["loose", "malformed-reference", "dangling-reference-centers", "dangling-reference-focus", "resolved-ref"])
def test_avatar_focus_uses_the_valid_reference_or_legacy_sidecar(library, reference, expected):
    env, _ = library
    assets = f"{MARA}/assets/default"
    ref_path = f"{assets}/image-refs/avatar.json"
    if reference is None:
        (env.v1 / ref_path).unlink()
    else:
        write(env.v1, ref_path, reference)
    write(env.v1, f"{assets}/avatar.png", BLUE)
    write(env.v1, f"{assets}/focus.json", '{"avatar":21.8}')
    apply_actor_art(env)
    media = ImageLibrary(env.store, handle(), owner=OWNER)
    avatar = media.effective_placements(MARA_DEFAULT_REF.unpinned()).slot("avatar")
    assert isinstance(avatar, Shown)
    assert avatar.focus == (None if expected is None else Focus(5000, expected))


@pytest.mark.parametrize("raw,skipped,expected", [('{"avatar":105}', False, 10000), ('{"avatar":true}', False, 5000),
                                                 ('{"avatar":21}', True, 4000)])
def test_campaign_focus_sidecar_can_crop_an_inherited_avatar(library, raw, skipped, expected):
    env, catalog = library
    (env.v1 / CAMPAIGN_ASSETS / "image-refs/avatar.json").unlink()
    focus_path = f"{CAMPAIGN_ASSETS}/focus.json"
    write(env.v1, focus_path, raw)
    if skipped:
        review = apply_actor_art(env, focus_path)
        assert f"v1:{ARCHIVE}:{focus_path}" in review["skipped"]
    else:
        generation = catalog.refresh(env.v1, ARCHIVE)["generation"]
        plan = preview(catalog, generation, campaigns=[CAMPAIGN_ID])
        assert focus_path in plan.scope_evidence["campaigns", CAMPAIGN_ID][0]
        plan.apply()
        assert preview(catalog, generation, campaigns=[CAMPAIGN_ID]).preview() == {}
    media = ImageLibrary(env.store, handle(), owner=OWNER)
    avatar = media.effective_placements(ACTOR).slot("avatar")
    assert avatar.image.scope == SALTMARCH and avatar.focus == Focus(5000, expected)
    if not skipped:
        adjustment = media.read_placement(PlacementRef(ACTOR, "avatar"))[0]
        assert adjustment.provenance["legacy_id"] == f"v1:{ARCHIVE}:{focus_path}"


@pytest.mark.parametrize("skip,expected", [(True, None), (False, Focus(5000, 1300))])
def test_loose_local_avatar_uses_only_its_own_legacy_focus_and_skipping_crop_keeps_its_bytes(library, skip, expected):
    env, _ = library
    (env.v1 / CAMPAIGN_ASSETS / "image-refs/avatar.json").unlink()
    write(env.v1, f"{CAMPAIGN_ASSETS}/avatar.png", BLUE)
    focus_path = f"{CAMPAIGN_ASSETS}/focus.json"
    write(env.v1, focus_path, '{"avatar":13}')
    review = apply_actor_art(env, *([focus_path] if skip else []))
    if skip:
        assert f"v1:{ARCHIVE}:{focus_path}" in review["skipped"]
    media = ImageLibrary(env.store, handle(), owner=OWNER)
    avatar = media.effective_placements(ACTOR).slot("avatar")
    assert avatar.focus == expected and avatar.image.scope == f"campaign:{CAMPAIGN_ID}"


def test_legacy_focus_files_apply_to_pc_avatars_and_leave_cover_and_gallery_crops_alone(library):
    env, catalog = library
    for directory, pictures in (("worlds/saltmarch/pcs/winifred/assets/default", ("avatar", "riverside")),
                                ("worlds/saltmarch/assets", ("cover",)),
                                ("worlds/saltmarch/assets/images", ("avatar",))):
        for name in pictures:
            write(env.v1, f"{directory}/{name}.png", BLUE)
        write(env.v1, f"{directory}/focus.json", '{"avatar":-7,"cover":15,"riverside":20}')
    generation = catalog.refresh(env.v1, ARCHIVE)["generation"]
    preview(catalog, generation, worlds=["saltmarch"], campaigns=[CAMPAIGN_ID]).apply()
    media = ImageLibrary(env.store, handle(), owner=OWNER)
    pc = media.effective_placements(InstanceRef(CAMPAIGN_ID, "character", "winifred"))
    assert pc.slot("avatar").focus == Focus(5000, 0) and pc.slot("riverside").focus is None
    art = media.effective_placements(OwnerRef(SALTMARCH))
    assert art.slot("cover").focus is None
    assert next(p for p in art.slots if p.provenance.get("v1_name") == "avatar").focus is None


@pytest.mark.parametrize("skip,absent", [("object", False), ("object", True), ("blob", False), ("blob", True),
                                        ("loose", False), ("reference", False), (None, False)])
def test_campaign_override_fallback_honors_each_input_skip(library, skip, absent):
    env, _ = library
    # Its blob has not arrived, except in the blob-skip case, where the loose file is shadowed.
    object_id = "px1-" + "a" * 64
    declared = RED + b"synthetic trailer"
    digest = sha(declared)
    paths = {"object": f"assets/image-store/objects/aa/{object_id}.json",
             "blob": f"assets/image-store/blobs/{digest[:2]}/{digest}.png",
             "reference": f"{CAMPAIGN_ASSETS}/image-refs/avatar.json", "loose": f"{CAMPAIGN_ASSETS}/avatar.png"}
    if skip == "blob" and not absent:
        write(env.v1, paths["blob"], declared)
    if skip != "object" or not absent:
        write(env.v1, paths["object"], sidecar(object_id, declared))
    write(env.v1, paths["reference"], placement(object_id, focus=63))
    write(env.v1, paths["loose"], BLUE)
    review = apply_actor_art(env, *([paths[skip]] if skip else []))
    media = ImageLibrary(env.store, handle(), owner=OWNER)
    avatar = media.effective_placements(ACTOR).slot("avatar")
    if skip:
        assert review["skipped"] == [f"v1:{ARCHIVE}:{paths[skip]}"]
        assert avatar.image.scope == SALTMARCH
        assert not any(p["ref"] == str(PlacementRef(ACTOR, "avatar")) for p in review["mapping"]["placements"])
    else:
        assert avatar.image.scope == f"campaign:{CAMPAIGN_ID}" and avatar.focus == Focus(5000, 6300)
        assert media.read_image(avatar.image)[0].blob.sha256 == sha(BLUE)


@pytest.mark.parametrize("skip_extra", [False, True])
def test_ambiguous_campaign_art_suppresses_inheritance_until_declined(library, skip_extra):
    env, _ = library
    write(env.v1, f"{CAMPAIGN_ASSETS}/image-refs/avatar.json", placement("px1-" + "1" * 64))
    extra = f"{CAMPAIGN_ASSETS}/avatar.png"
    write(env.v1, extra, RED)
    write(env.v1, f"{CAMPAIGN_ASSETS}/avatar.jpg", BLUE)
    report = apply_actor_art(env, *([extra] if skip_extra else []))
    media = ImageLibrary(env.store, handle(), owner=OWNER)
    avatar = media.effective_placements(ACTOR).slot("avatar")
    if skip_extra:
        assert avatar.image.scope == SALTMARCH
        assert f"v1:{ARCHIVE}:{extra}" in report["skipped"]
    else:
        assert isinstance(avatar, Unavailable) and "several loose files" in avatar.text


def test_overlay_tombstone_keeps_its_original_provenance_when_a_local_file_is_present(library):
    env, _ = library
    # The fixture tombstones gallery_1, which previously imported its hide against the world placement.
    local = f"{CAMPAIGN_ASSETS}/image-refs/gallery_1.json"
    write(env.v1, local, placement(RED_ID))
    apply_actor_art(env, local)
    media = ImageLibrary(env.store, handle(), owner=OWNER)
    assert media.effective_placements(ACTOR).slot("gallery_1") == Hidden("gallery_1")
    hidden, _ = media.read_placement(PlacementRef(ACTOR, "gallery_1"))
    assert hidden.provenance["legacy_id"] == f"v1:{ARCHIVE}:{MARA}/assets/default/image-refs/gallery_1.json"


def test_invalid_local_reference_does_not_override_a_loose_world_picture(library):
    env, _ = library
    write(env.v1, f"{MARA}/assets/default/gallery_2.png", BLUE)
    write(env.v1, f"{CAMPAIGN_ASSETS}/image-refs/gallery_2.json", "{}")
    apply_actor_art(env)
    media = ImageLibrary(env.store, handle(), owner=OWNER)
    shown = media.effective_placements(ACTOR).slot("gallery_2")
    assert isinstance(shown, Shown) and shown.image.scope == SALTMARCH


def test_loose_actor_embed_is_reported_and_never_appears_in_a_gallery(library):
    env, _ = library
    world_embed = f"{MARA}/assets/default/embed-message.png"
    write(env.v1, world_embed, RED)
    write(env.v1, f"{CAMPAIGN_ASSETS}/embed-message.png", BLUE)
    report = apply_actor_art(env)
    assert not any("embed-message" in p["ref"] for p in report["mapping"]["placements"])
    assert any(r.get("legacy_id") == f"v1:{ARCHIVE}:{world_embed}" and r.get("detail") == "embed"
               for r in report["unresolved"])


def test_scope_art_survives_catalog_apply_and_repeat(library):
    env, catalog = library
    other_cover = "worlds/realm/assets/image-refs/cover.json"
    for path, data in (
        ("worlds/saltmarch/assets/image-refs/cover.json", placement(RED_ID, focus=30)),
        ("worlds/saltmarch/assets/images/image-refs/cover.json", placement(BLUE_ID)),
        ("worlds/saltmarch/assets/images/Harbor-map.png", BLUE),
        (f"{CAMPAIGN}/assets/cover.png", BLUE),
        (f"{CAMPAIGN}/assets/images/image-refs/Harbor-map.json", placement(RED_ID)),
        (f"{CAMPAIGN}/characters/mara/assets/default/image-refs/gallery_2.json", placement(RED_ID)),
        (other_cover, placement(BLUE_ID)),
    ):
        write(env.v1, path, data)
    generation = catalog.refresh(env.v1, ARCHIVE)["generation"]
    campaign_plan = preview(catalog, generation, campaigns=[CAMPAIGN_ID])
    campaign_plan.apply()
    media = ImageLibrary(env.store, handle(), owner=OWNER)
    campaign = OwnerRef(f"campaign:{CAMPAIGN_ID}")
    campaign_placements = media.effective_placements(campaign)
    assert isinstance(campaign_placements.slot("cover"), Shown)
    assert campaign_placements.slot("cover").image.scope == campaign.scope
    assert isinstance(media.effective_placements(InstanceRef(CAMPAIGN_ID, "character", "mara")).slot("gallery_2"), Shown)
    assert media.effective_placements(OwnerRef(SALTMARCH)).slot("cover") is None
    preview(catalog, generation, worlds=["saltmarch", "realm"]).apply()
    placements = media.effective_placements(OwnerRef(SALTMARCH))
    assert placements.slot("cover").focus == Focus(5000, 3000)
    assert media.read_image(placements.slot("cover").image)[0].blob.sha256 != media.read_image(
        campaign_placements.slot("cover").image)[0].blob.sha256
    others = {p.provenance["v1_name"]: p for p in placements.slots if p.slot.startswith("v1-gallery.")}
    assert set(others) == {"cover", "Harbor-map"}
    assert others["cover"].image != placements.slot("cover").image
    assert media.effective_placements(OwnerRef("world:realm")).slot("cover").image.scope == "world:realm"
    assert preview(catalog, generation, worlds=["saltmarch", "realm"]).preview() == {}


def test_broken_reference_falls_back_only_to_one_verified_file(library):
    env, catalog = library
    root = "worlds/saltmarch/assets"
    missing = "px1-" + "f" * 64
    for path, data in (("image-refs/cover.json", placement(missing, focus=20)), ("cover.png", RED),
                       ("images/image-refs/gap.json", placement(missing)), ("images/gap.png", RED),
                       ("images/gap.jpg", b"\xff\xd8\xffsynthetic"), ("images/bad.png", b"invalid"),
                       ("images/image-refs/shadow.json", placement(RED_ID)), ("images/shadow.png", BLUE)):
        write(env.v1, f"{root}/{path}", data)
    generation = catalog.refresh(env.v1, ARCHIVE)["generation"]
    plan = preview(catalog, generation, worlds=["saltmarch"])
    result = plan.apply()
    media = ImageLibrary(env.store, handle(), owner=OWNER)
    art = media.effective_placements(OwnerRef(SALTMARCH))
    assert isinstance(art.slot("cover"), Shown)
    assert art.slot("cover").focus == Focus(5000, 2000)
    assert any(isinstance(p, Unavailable) for p in art.slots)
    assert any("gap" in str(row) for row in result.review["unresolved"])
    assert any("bad.png" in str(row) for row in result.review["unresolved"])
    pins = [p for p in art.slots if isinstance(p, Shown) and p.provenance.get("v1_name") == "shadow"]
    assert len(pins) == 1 and media.read_image(pins[0].image)[0].provenance["v1_object"] == RED_ID


def test_old_catalog_receipt_repairs_scope_art_while_preserving_v2_changes(library, monkeypatch):
    from grimoire.import_v1 import _map

    env, catalog = library
    cover_path = "worlds/saltmarch/assets/image-refs/cover.json"
    loose_path = "worlds/saltmarch/assets/images/coast.png"
    write(env.v1, cover_path, placement(RED_ID))
    write(env.v1, loose_path, BLUE)
    generation = catalog.refresh(env.v1, ARCHIVE)["generation"]

    # Reproduce 737e4d39e's mapper for this fixture. The verified source, catalog selection,
    # digest, apply, receipt, and stored scope history are the same as for a normal old import.
    current_pictures = _map._Mapper.pictures
    def previous_pictures(mapper):
        images = mapper.m["images"]
        supported = [p for p in images["placements"] if p["path"] != cover_path]
        mapper.m = {**mapper.m, "images": {**images, "placements": supported, "legacy_images": []}}
        current_pictures(mapper)
        mapper.unresolved(mapper.legacy(cover_path), "placement_subject_not_imported")
        mapper.out.not_imported.append({"legacy_id": mapper.legacy(loose_path), "family": "legacy_image"})

    with monkeypatch.context() as m:
        m.setattr(_map._Mapper, "pictures", previous_pictures)
        old = preview(catalog, generation, worlds=["saltmarch"])
        old.apply()
    assert old.review()["selection"]["skip"] == []
    assert read_receipts(env.store, ARCHIVE).report["scope_history"]["worlds"]["saltmarch"]["status"] == "reviewed_with_omissions"
    media = ImageLibrary(env.store, handle(), owner=OWNER)
    subject = MARA_DEFAULT_REF.unpinned()
    avatar = PlacementRef(subject, "avatar")
    _old, tag = media.read_placement(avatar)
    media.place(subject, "avatar", Placement("hide"), tag).commit()
    deleted = env.store.root.joinpath(*address_parts(PlacementRef(subject, "gallery_1")))
    deleted.unlink()
    updated_catalog = Catalog(env.store, home=env.home, environ={}, clock=lambda: CLOCK)
    saved = updated_catalog.open(ARCHIVE)
    repair = preview(updated_catalog, saved["generation"], worlds=["saltmarch"])
    assert repair.review()["outcomes"]["/".join(address_parts(avatar))] == "kept"
    assert repair.review()["outcomes"][deleted.relative_to(env.store.root).as_posix()] == "removed"
    repair.apply()
    assert not deleted.exists()
    assert media.read_placement(avatar)[0].mode == "hide"
    assert isinstance(media.effective_placements(OwnerRef(SALTMARCH)).slot("cover"), Shown)
    assert preview(updated_catalog, generation, worlds=["saltmarch"]).preview() == {}
