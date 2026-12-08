"""A campaign's authored versions of records which also exist in its V1 parent world."""

import json

import pytest

from grimoire.core.entity_codec import instance_from_payload
from grimoire.core.identity import ChatRef, InstanceRef, LegacyId, SourceRef
from grimoire.effective import chat_snapshot, entity_decoder
from grimoire.imagestore import ImageLibrary
from grimoire.import_v1 import ImportRefused
from grimoire.import_v1.catalog import Catalog

from image_fixtures import handle
from import_fixtures import ARCHIVE, CAMPAIGN_ID, CLOCK, MARA_DEFAULT_REF, SALTMARCH, Env
from store_helpers import OWNER
from v1_fixture import CAMPAIGN, MARA, RED, RED_ID, SID, card, frontmatter, placement, sha, tree_digest, write


WORLD = "worlds/saltmarch"
DIRECTORY = f"{CAMPAIGN}/characters/mara"
MARA_ACTOR = InstanceRef(CAMPAIGN_ID, "character", "mara")
CAMPAIGN_SELECTION = {"campaigns": [CAMPAIGN_ID]}


@pytest.fixture
def env(tmp_path):
    environment = Env(tmp_path)
    yield environment
    environment.store.close()
    assert tree_digest(environment.v1) == environment.v1_before


def _catalog(env):
    env.v1_before = tree_digest(env.v1)
    catalog = Catalog(env.store, home=env.home, environ={}, clock=lambda: CLOCK)
    generation = catalog.refresh(env.v1, ARCHIVE)["generation"]
    return lambda selection: catalog.plan(ARCHIVE, generation, selection, handle=handle(), owner=OWNER)


def _defs(plan):
    return {LegacyId.parse(r["legacy_id"]).path: SourceRef.parse(r["ref"])
            for r in plan.review()["mapping"]["definitions"]}


def _idle_actor(env):
    """The campaign has made a byte-identical copy of a character absent from all appearances."""
    header = frontmatter([("name", "Beacon"), ("default_version", "default")])
    for scope in (CAMPAIGN, WORLD):
        write(env.v1, f"{scope}/characters/beacon/character.md", header)
        write(env.v1, f"{scope}/characters/beacon/default.json", card("Beacon"))


def test_scoped_idle_world_version_includes_its_own_art_and_media_dependencies(env):
    _idle_actor(env)
    root = f"{WORLD}/characters/beacon"
    avatar = f"{root}/assets/default/image-refs/avatar.json"
    unrelated = f"{root}/assets/winter/image-refs/avatar.json"
    write(env.v1, avatar, placement(RED_ID))
    write(env.v1, f"{root}/winter.json", card("Winter"))
    write(env.v1, unrelated, placement(RED_ID))
    preview = _catalog(env)
    plan = preview(CAMPAIGN_SELECTION)
    paths = set(plan.review()["reviewed_scope"]["dependencies"][CAMPAIGN_ID])
    assert {avatar, f"assets/image-store/objects/{RED_ID[4:6]}/{RED_ID}.json",
            f"assets/image-store/blobs/{sha(RED)[:2]}/{sha(RED)}.png"} <= paths
    assert unrelated not in paths
    owner = _defs(plan)[f"{root}/default.json"].unpinned()
    plan.apply()
    media = ImageLibrary(env.store, handle(), owner=OWNER)
    assert media.effective_placements(owner).slot("avatar").blob.sha256 == sha(RED)
    assert env.store.read_blob(sha(RED), "png") == RED
    assert preview(CAMPAIGN_SELECTION).preview() == {}


@pytest.mark.parametrize("selection", [CAMPAIGN_SELECTION, {"whole_library": True}], ids=["campaign", "whole-library"])
def test_review_materializes_only_distinct_copies_and_reuses_identical_idle_world_versions(env, selection):
    _idle_actor(env)
    for scope in (CAMPAIGN, WORLD):
        write(env.v1, f"{scope}/characters/beacon/winter.json", card("Beacon", {"grimoire_label": "Winter"}))
    unrelated = f"{WORLD}/characters/beacon/outsider.json"
    write(env.v1, unrelated, card("Outside the campaign"))
    # The played version is a campaign override. The idle card differs only in newline bytes.
    changed = card("Mara", {"grimoire_label": "After the voyage"})
    write(env.v1, f"{DIRECTORY}/default.json", changed)
    idle = card("Mara", {"grimoire_label": "Lookout"})
    write(env.v1, f"{MARA}/lookout.json", idle)
    write(env.v1, f"{DIRECTORY}/lookout.json", idle.replace("\n", "\r\n"))
    pc_extra = f"{CAMPAIGN}/pcs/winifred/sailor.md"
    write(env.v1, pc_extra, frontmatter([("name", "Winifred")], "She is a sailor."))

    preview = _catalog(env)
    plan = preview(selection)
    refs = _defs(plan)
    local = {p: ref for p, ref in refs.items() if p.startswith(CAMPAIGN + "/")}
    assert set(local) == {f"{DIRECTORY}/default.json", f"{DIRECTORY}/lookout.json", pc_extra}
    other_scope = {"whole_library": True} if selection == CAMPAIGN_SELECTION else CAMPAIGN_SELECTION
    alternative = _defs(preview(other_scope))
    assert local == {p: ref for p, ref in alternative.items() if p.startswith(CAMPAIGN + "/")}
    source, = {r.source for r in local.values()}
    assert source != SALTMARCH
    assert len({r.unpinned() for r in local.values()}) == len(local)
    parent_versions = {f"{WORLD}/characters/beacon/{version}.json" for version in ("default", "winter")}
    assert parent_versions <= refs.keys()
    if selection == CAMPAIGN_SELECTION:
        required = plan.review()["reviewed_scope"]["dependencies"][CAMPAIGN_ID]
        assert parent_versions | {f"{WORLD}/characters/beacon/character.md"} <= set(required)
        assert unrelated not in required and unrelated not in refs
        assert f"{MARA}/lookout.json" not in refs  # only needed to distinguish the two byte sequences
    else:
        assert unrelated in refs and f"{MARA}/lookout.json" in refs
    plan.apply()
    view = env.store.load()
    links = view.sources[source].manifest.links
    assert {(link.subject, link.relation, link.object) for link in links} == {
        (str(local[f"{DIRECTORY}/default.json"]), "alternate_portrayal", str(local[f"{DIRECTORY}/lookout.json"])),
        (str(local[pc_extra]), "alternate_portrayal", str(refs[f"{WORLD}/pcs/winifred/default.md"])),
    }
    for path in parent_versions | local.keys():
        ref = refs[path]
        definition = entity_decoder(view.index.resolve(ref))
        assert view.index.resolve(ref.unpinned()).ref == ref
        v1 = definition.extras["v1"]
        data = (env.v1 / path).read_bytes()
        assert (v1["text"].encode(), v1["sha256"]) == (data, sha(data))
        assert LegacyId.parse(v1["legacy_id"]).path == path
        if path in local:
            assert v1["family"] == ("pcs" if path == pc_extra else "characters")
            assert v1["provenance"] == ("campaign_extra" if path == pc_extra else "campaign_override")
    assert InstanceRef(CAMPAIGN_ID, "character", "beacon") not in view.instances
    envelope = view.instances[MARA_ACTOR].envelope
    actor = instance_from_payload(MARA_ACTOR, "grimoire.entity/0", envelope.payload)
    assert actor.source == MARA_DEFAULT_REF
    assert actor.extras["v1"]["campaign_copy"]["text"] == changed
    scene, = plan.review()["mapping"]["scenes"]
    chat = chat_snapshot(view, ChatRef.parse(scene["chat"]))
    assert chat.problems == ()
    assert [b.ref for b in chat.chat.active_bindings() if b.actor == MARA_ACTOR] == [MARA_DEFAULT_REF]
    assert preview(selection).preview() == {}


@pytest.mark.parametrize("change", ["appeared", "changed_newlines", "removed"])
def test_registration_rechecks_exact_parent_bytes_for_an_idle_campaign_version(env, change):
    _idle_actor(env)
    path = "characters/beacon/winter.json"
    version = card("Beacon", {"grimoire_label": "Winter"})
    write(env.v1, f"{CAMPAIGN}/{path}", version)
    if change != "appeared":
        write(env.v1, f"{WORLD}/{path}", version)
    preview = _catalog(env)
    original = preview(CAMPAIGN_SELECTION)
    if change == "appeared":
        write(env.v1, f"{WORLD}/{path}", version)
    elif change == "changed_newlines":
        write(env.v1, f"{WORLD}/{path}", version.replace("\n", "\r\n"))
    else:
        (env.v1 / WORLD / path).unlink()
    env.v1_before = tree_digest(env.v1)
    with pytest.raises(ImportRefused) as caught:
        preview(CAMPAIGN_SELECTION)
    assert caught.value.reason == "source_changed"
    # The earlier prepared preview can still commit offline. Its reviewed version is immutable.
    original.apply()
    original_path = f"{CAMPAIGN}/{path}" if change == "appeared" else f"{WORLD}/{path}"
    ref = _defs(original)[original_path]
    assert entity_decoder(env.store.load().index.resolve(ref)).extras["v1"]["text"] == version


@pytest.mark.parametrize("parent", ["absent", "other_family_only", "malformed", "usable"])
def test_the_version_which_a_world_backed_appearance_actually_played(env, parent):
    version = "fog"
    local = f"{DIRECTORY}/{version}.json"
    world = f"{MARA}/{version}.json"
    text = card("Mara", {"grimoire_label": "In the fog"})
    if parent == "usable":
        write(env.v1, world, text)  # the locked campaign file itself is missing
    else:
        write(env.v1, local, text)
        if parent == "malformed":
            write(env.v1, world, b"not JSON")
        if parent == "other_family_only":
            # The scanner's unqualified mara.fog entity candidate belongs to the world's PC.
            write(env.v1, f"{WORLD}/pcs/mara/pc.md", frontmatter([("name", "Mara"), ("default_version", version)]))
            write(env.v1, f"{WORLD}/pcs/mara/{version}.md", "An unrelated player's persona.")
    path = f"{CAMPAIGN}/appearances.json"
    appearances = json.loads((env.v1 / path).read_bytes())
    appearances["characters/mara"].update(version=version, base=sha(text))
    write(env.v1, path, json.dumps(appearances))
    plan = _catalog(env)(CAMPAIGN_SELECTION)
    refs = _defs(plan)
    plan.apply()
    view = env.store.load()
    blockers = {(LegacyId.parse(r["legacy_id"]).path, r["detail"]) for r in plan.review()["unresolved"]
                if r["reason"] == "cast_not_imported"}
    if parent in ("absent", "other_family_only"):
        assert not blockers and world not in refs
        ref = refs[local]
        assert ref.pinned and ref.source != SALTMARCH
        assert view.instances[MARA_ACTOR].envelope.derived_from == str(ref)
        scene, = plan.review()["mapping"]["scenes"]
        captured = chat_snapshot(view, ChatRef.parse(scene["chat"]))
        assert captured.problems == ()
        assert [b.ref for b in captured.chat.active_bindings() if b.actor == MARA_ACTOR] == [ref]
    else:
        assert blockers == {(f"{CAMPAIGN}/scenes/{SID}.md", "characters/mara")}
        assert MARA_ACTOR not in view.instances
        recovered, = plan.review()["mapping"]["scenes"]
        assert recovered["history_status"] == "cast_review_required" and not recovered["cast"]
        assert view.chats[ChatRef.parse(recovered["chat"])].record.schema == "grimoire.v1-recovered-chat/1"
        if parent == "malformed":
            assert local in refs  # usable authored text survives its failed binding
