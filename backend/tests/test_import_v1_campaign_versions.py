"""Campaign-only and detached V1 versions through reviewed imports and native V2 reads."""

import json
from dataclasses import replace

import pytest

from grimoire.history_original import read_original
from grimoire.play.historical_pages import history_record
from grimoire.recovered_history import history_page_from_payload
from grimoire.chats import NOT_WITNESSED
from grimoire.core.entity_codec import instance_from_payload
from grimoire.core.identity import ChatRef, InstanceRef, LegacyId, PlacementRef, ScopeRef, SourceRef
from grimoire.effective import chat_snapshot, entity_decoder
from grimoire.import_v1 import ImportRefused, Selection, chat_id_of, read_receipts
from grimoire.import_v1.catalog import Catalog
from grimoire.sourceapi import SourceApi
from grimoire.store import RecordEnvelope, SourceManifest
from grimoire.store.layout import address_parts

from image_fixtures import handle
from import_fixtures import ARCHIVE, CAMPAIGN_ID, CLOCK, SALTMARCH, SERAPHINE_REF, Env
from store_helpers import OWNER, authorizer
from v1_fixture import CAMPAIGN, RED_ID, SID, STAMP, card, frontmatter, placement, sha, tree_digest, write


MARA = f"{CAMPAIGN}/characters/mara"
WINIFRED = f"{CAMPAIGN}/pcs/winifred"
WATCH = f"{CAMPAIGN}/characters/watch"
HERON = f"{CAMPAIGN}/characters/heron"
BLOCKED = "002--missing-seat"
IDENTITY = "00000000000000000000000000000001"
NIGHT = card("Mara", {"grimoire_label": "Night watch"}).replace("\n", "\r\n")
CAPTAIN = frontmatter([("name", "Winifred")], "She sailed through the ice.\r\n")
OVERRIDE = card("Seraphine", {"grimoire_label": "Campaign portrait"})
LOCAL_VERSIONS = {f"{MARA}/default.json", f"{MARA}/night.json", f"{WINIFRED}/default.md",
                  f"{WINIFRED}/captain.md", f"{WATCH}/default.json", f"{HERON}/default.json",
                  f"{CAMPAIGN}/characters/departed/default.json", f"{CAMPAIGN}/characters/porter/default.json",
                  f"{CAMPAIGN}/characters/seraphine/default.json"}


def _legacy(path):
    return str(LegacyId(ARCHIVE, path))


def _actor(slug, campaign=CAMPAIGN_ID):
    return InstanceRef(campaign, "character", slug)


def _definitions(review):
    return {LegacyId.parse(row["legacy_id"]).path: SourceRef.parse(row["ref"])
            for row in review["mapping"]["definitions"]}


def _scene_blockers(review):
    return {(LegacyId.parse(row["legacy_id"]).path, row["detail"]) for row in review["unresolved"]
            if row["reason"] == "cast_not_imported"}


def _metadata(name):
    return frontmatter([("name", name), ("default_version", "default")])


def _character(root, directory, name):
    write(root, f"{directory}/character.md", _metadata(name))
    write(root, f"{directory}/default.json", card(name))


def _mixed_cast(env):
    root = env.v1
    write(root, f"{CAMPAIGN}/detached.json", json.dumps(["characters/mara"]))
    write(root, f"{MARA}/night.json", NIGHT)
    write(root, f"{WINIFRED}/captain.md", CAPTAIN)
    (root / "worlds/saltmarch/pcs/winifred/pc.md").unlink()
    write(root, f"{CAMPAIGN}/characters/seraphine/default.json", OVERRIDE)
    write(root, "worlds/saltmarch/characters/seraphine/assets/default/image-refs/avatar.json", placement(RED_ID))
    _character(root, WATCH, "Watch")
    # A partial parent directory is insufficient even when the local actor has no appearance.
    write(root, "worlds/saltmarch/characters/watch/default.json", card("The world's watch"))
    _character(root, f"{CAMPAIGN}/characters/porter", "An inactive campaign copy")
    _character(root, "worlds/saltmarch/characters/porter", "The world's porter")
    _character(root, f"{CAMPAIGN}/characters/departed", "Departed")
    deleted = f"{CAMPAIGN}/deleted.json"
    write(root, deleted, json.dumps([*json.loads((root / deleted).read_bytes()), "characters/departed"]))
    write(root, f"{CAMPAIGN}/characters/unlisted/default.json", card("A leftover version"))
    _character(root, HERON, "Heron")
    write(root, f"{CAMPAIGN}/scenes/{BLOCKED}.md", frontmatter(
        [("identity", "00000000000000000000000000000002"), ("title", "A missing seat")],
        "**Grimoire:** The ice holds.\n"))
    appearances_path = f"{CAMPAIGN}/appearances.json"
    appearances = json.loads((root / appearances_path).read_bytes())
    appearances["characters/mara"].update(version="night", base=sha(NIGHT.replace("\r\n", "\n")))
    appearances["pcs/winifred"].update(version="captain", base=sha(CAPTAIN.replace("\r\n", "\n")))
    appearances["characters/heron"] = {
        "version": "missing", "base": sha("absent version"), "role": "npc",
        "scenes": [BLOCKED], "presence": {BLOCKED: [{"start": 0, "end": None}]},
    }
    write(root, appearances_path, json.dumps(appearances))


@pytest.fixture
def env(tmp_path):
    env = Env(tmp_path)
    yield env
    env.store.close()
    assert tree_digest(env.v1) == env.v1_before


def _catalog(env):
    env.rescan()
    catalog = Catalog(env.store, home=env.home, environ={}, clock=lambda: CLOCK)
    generation = catalog.refresh(env.v1, ARCHIVE)["generation"]
    return lambda **selection: catalog.plan(ARCHIVE, generation, selection, handle=handle(), owner=OWNER)


def _verify_native_scene(env, defs):
    view = env.store.load()
    chat_ref = ChatRef(CAMPAIGN_ID, chat_id_of(_legacy(f"{CAMPAIGN}/campaign.md"), IDENTITY))
    captured = chat_snapshot(view, chat_ref)
    assert captured.problems == ()
    cast = {("character", _actor("mara"), defs[f"{MARA}/night.json"]),
            ("persona", _actor("winifred"), defs[f"{WINIFRED}/captain.md"]),
            ("character", _actor("seraphine"), SERAPHINE_REF)}
    assert {(b.role, b.actor, b.ref) for b in captured.chat.active_bindings()} == cast
    assert all(b.ref.pinned and b.resolved_revision == b.ref.revision for b in captured.chat.active_bindings())
    assert all(entry.prior_history == NOT_WITNESSED for entry in captured.chat.roster)
    for _, actor, expected in cast:
        envelope = view.instances[actor].envelope
        instance = instance_from_payload(actor, "grimoire.entity/0", envelope.payload)
        assert instance.source == expected
        assert envelope.base == envelope.derived_from == str(expected)
        assert envelope.base_etag == view.index.resolve(expected).etag
    assert set(view.instances) == {actor for _, actor, _ in cast}
    seraphine = view.instances[_actor("seraphine")].envelope
    evidence = instance_from_payload(_actor("seraphine"), "grimoire.entity/0", seraphine.payload).extras["v1"]
    assert evidence["provenance"] == "override" and evidence["campaign_copy"]["text"] == OVERRIDE
    history = history_record(view.chats[chat_ref].record, chat_ref)
    raw = (env.v1 / CAMPAIGN / "scenes" / (SID + ".md")).read_bytes()
    assert read_original(env.store, chat_ref, history.source, OWNER) == raw
    pages = env.store.chat_transcript(chat_ref)
    assert not pages.problems
    posts = []
    for ref, record in pages.records.items():
        page = history_page_from_payload(ref, record.record.schema, record.record.payload)
        assert page.source_sha256 == sha(raw) and record.record.payload["audience"] == "unknown"
        posts.extend(page.posts)
    assert [(p.original_id, p.role, p.label, p.text) for p in posts] == [
        ("0" * 30 + "11", "user", "Winifred", "I knock on the door."),
        ("0" * 30 + "12", "assistant", "Mara", "The door opens."),
        ("0" * 30 + "13", "assistant", "Seraphine", "Someone waits inside."),
    ]
    assert [(p.ordinal, p.excluded) for p in posts] == [(0, False), (1, False), (2, False)]


def test_mixed_cast_recovers_each_authored_version_and_gates_only_the_incomplete_scene(env):
    _mixed_cast(env)
    env.rescan()
    result = env.plan().apply()
    defs = _definitions(result.review)
    assert {path for path in defs if path.startswith(CAMPAIGN + "/")} == LOCAL_VERSIONS
    source, = {defs[path].source for path in LOCAL_VERSIONS}
    assert source != SALTMARCH
    assert len({defs[path].unpinned() for path in LOCAL_VERSIONS}) == len(LOCAL_VERSIONS)
    catalog = SourceApi(env.store, authorizer(), owner=OWNER)
    listed = catalog.call("sources.catalog", {"kind": "character", "source": source})["entries"]
    assert {row["ref"] for row in listed} == {str(defs[path].unpinned()) for path in LOCAL_VERSIONS}
    view = env.store.load()
    for path in LOCAL_VERSIONS:
        ref = defs[path]
        assert ref.pinned and view.index.resolve(ref.unpinned()).ref == ref
        v1 = entity_decoder(view.index.resolve(ref)).extras["v1"]
        data = (env.v1 / path).read_bytes()
        assert v1["text"].encode("utf-8") == data
        assert v1["sha256"] == sha(data)
        assert v1["v1_hash"] == sha(data.replace(b"\r\n", b"\n"))
        assert (v1["legacy_id"], v1["default_version"], v1["campaign"]) == (_legacy(path), "default", CAMPAIGN_ID)
        if path.startswith(MARA + "/"):
            assert v1["provenance"] == "detached"
        elif path in {f"{CAMPAIGN}/characters/{name}/default.json" for name in ("porter", "seraphine")}:
            assert v1["provenance"] == "campaign_override"
        else:
            assert v1["provenance"] == "campaign_origin"
    mara = entity_decoder(view.index.resolve(defs[f"{MARA}/night.json"]))
    captain = entity_decoder(view.index.resolve(defs[f"{WINIFRED}/captain.md"]))
    assert mara.extras["v1"]["label"] == "Night watch"
    assert captain.description == "She sailed through the ice."
    links = view.sources[source].manifest.links
    assert all(link.relation == "alternate_portrayal" for link in links)
    assert {frozenset((link.subject, link.object)) for link in links} == {
        frozenset(str(defs[f"{MARA}/{v}.json"]) for v in ("default", "night")),
        frozenset(str(defs[f"{WINIFRED}/{v}.md"]) for v in ("default", "captain")),
    }
    assert _scene_blockers(result.review) == {(f"{CAMPAIGN}/scenes/{BLOCKED}.md", "characters/heron")}
    assert {s["legacy_id"]: s["history_status"] for s in result.review["mapping"]["scenes"]} == {
        _legacy(f"{CAMPAIGN}/scenes/{SID}.md"): "complete",
        _legacy(f"{CAMPAIGN}/scenes/{BLOCKED}.md"): "cast_review_required",
    }
    assert result.review["provider_calls"] == 0
    _verify_native_scene(env, defs)
    assert env.plan().preview() == {}


def _apply_previous_mapper(plan, monkeypatch):
    # Earlier releases imported only world portrayals. Exercise the real verification,
    # transaction and receipt with that one mapper limitation and the original selection.
    from grimoire.import_v1._map import _Mapper
    from grimoire.import_v1 import _history_publish
    publish = _history_publish.publish

    def only_complete(plan, scene, ordinary, desired, incomplete):
        if not incomplete:
            return publish(plan, scene, ordinary, desired, False)

    with monkeypatch.context() as patch:
        patch.setattr(_history_publish, "publish", only_complete)
        patch.setattr(_Mapper, "campaign_versions", lambda self, campaign, row: None)
        return plan().apply().review


@pytest.mark.parametrize("selection", [{"campaigns": [CAMPAIGN_ID]}, {"whole_library": True}],
                         ids=["campaign", "whole-library"])
def test_identical_catalog_selection_recovers_previous_receipt_preserving_edits_and_deletions(env, monkeypatch,
                                                                                             selection):
    _mixed_cast(env)
    preview = _catalog(env)
    old = _apply_previous_mapper(lambda: preview(**selection), monkeypatch)
    assert not any(p.startswith(CAMPAIGN + "/") for p in _definitions(old))
    assert old["mapping"]["scenes"] == [] and not old["selection"]["skip"]
    assert (f"{CAMPAIGN}/scenes/{SID}.md", "characters/mara") in _scene_blockers(old)
    assert read_receipts(env.store, ARCHIVE).run == 1

    stored = env.store.read(_actor("seraphine"))
    txn = env.store.transaction()
    txn.put(replace(stored.envelope, payload={**stored.envelope.payload, "local_name": "Sera"}), stored.etag)
    txn.commit(handle())
    avatar = PlacementRef(SERAPHINE_REF.unpinned(), "avatar")
    deleted = env.store.root.joinpath(*address_parts(avatar))
    deleted.unlink()

    repair = preview(**selection)
    review = repair.review()
    assert review["outcomes"]["/".join(address_parts(avatar))] == "removed"
    assert review["outcomes"]["/".join(address_parts(_actor("seraphine")))] == "kept"
    assert _scene_blockers(review) == {(f"{CAMPAIGN}/scenes/{BLOCKED}.md", "characters/heron")}
    repair.apply()
    assert read_receipts(env.store, ARCHIVE).run == 2
    assert not deleted.exists()
    assert env.store.read(_actor("seraphine")).envelope.payload["local_name"] == "Sera"
    _verify_native_scene(env, _definitions(review))
    assert preview(**selection).preview() == {}


def test_sibling_campaigns_and_pc_directories_keep_their_own_originals_in_catalog(env):
    _mixed_cast(env)
    sibling = "campaigns/sister"
    write(env.v1, f"{sibling}/campaign.md", frontmatter(
        [("name", "Sister"), ("world", "saltmarch"), ("created", STAMP), ("world_copy", "overlay")]))
    _character(env.v1, f"{sibling}/characters/watch", "Watch")
    write(env.v1, f"{sibling}/pcs/watch/pc.md", _metadata("Watch"))
    write(env.v1, f"{sibling}/pcs/watch/default.md", frontmatter([("name", "Watch")], "A different watch."))
    appearances = {key: {"version": "default", "base": sha("base"), "role": role, "scenes": [], "presence": {}}
                   for key, role in (("pcs/watch", "player"), ("characters/watch", "npc"))}
    write(env.v1, f"{sibling}/appearances.json", json.dumps(appearances))
    preview = _catalog(env)
    full = _definitions(preview(whole_library=True).review())
    scoped = preview(campaigns=[CAMPAIGN_ID])
    chosen = _definitions(scoped.review())
    assert {p: ref for p, ref in chosen.items() if p.startswith(CAMPAIGN + "/")} == {
        p: full[p] for p in LOCAL_VERSIONS}
    assert not any(p.startswith(sibling + "/") for p in chosen)
    assert not any("sources/world/realm/" in p for p in scoped.preview())
    scoped.apply()
    assert preview(campaigns=[CAMPAIGN_ID]).preview() == {}
    second = preview(campaigns=["sister"])
    defs = _definitions(second.review())
    npc, pc = (defs[f"{sibling}/{p}"] for p in ("characters/watch/default.json", "pcs/watch/default.md"))
    assert npc.source == pc.source != chosen[f"{WATCH}/default.json"].source
    assert npc.unpinned() != pc.unpinned()
    assert second.review()["mapping"]["actors"] == []
    assert {(r["reason"], r.get("detail")) for r in second.review()["unresolved"]} >= {
        ("appearance_unmapped", "pcs/watch"), ("appearance_unmapped", "characters/watch")}
    second.apply()
    assert _actor("watch", "sister") not in env.store.load().instances
    assert preview(campaigns=["sister"]).preview() == {}


@pytest.mark.parametrize("parent", ["watch", "porter"])
def test_scoped_review_rechecks_parent_metadata_for_an_inactive_record(env, parent):
    _mixed_cast(env)
    preview = _catalog(env)
    path = f"worlds/saltmarch/characters/{parent}/character.md"
    if parent == "watch":
        write(env.v1, path, _metadata("Returned watch"))
    else:
        (env.v1 / path).unlink()
    env.v1_before = tree_digest(env.v1)
    with pytest.raises(ImportRefused, match="(?i)refresh"):
        preview(campaigns=[CAMPAIGN_ID])
    assert read_receipts(env.store, ARCHIVE).run == 0


def test_declining_local_locked_version_excludes_only_that_seat(env):
    _mixed_cast(env)
    env.rescan()
    skipped = f"{MARA}/night.json"
    selection = Selection({"saltmarch": SALTMARCH}, {CAMPAIGN_ID: CAMPAIGN_ID}, frozenset({_legacy(skipped)}))
    review = env.plan(selection).apply().review
    defs = _definitions(review)
    assert skipped not in defs and f"{MARA}/default.json" in defs
    assert _scene_blockers(review) == {(f"{CAMPAIGN}/scenes/{BLOCKED}.md", "characters/heron")}
    scenes = {s["legacy_id"]: s for s in review["mapping"]["scenes"]}
    assert set(scenes) == {_legacy(f"{CAMPAIGN}/scenes/{key}.md") for key in (SID, BLOCKED)}
    row = scenes[_legacy(f"{CAMPAIGN}/scenes/{SID}.md")]
    ref = ChatRef.parse(row["chat"])
    history = history_record(env.store.read(ref).record, ref)
    assert row["history_status"] == "cast_review_required" and not row["cast"]
    assert {a.ref: a.availability for a in history.appearances} == {
        "characters/mara": "deselected", "pcs/winifred": "available", "characters/seraphine": "available",
    }


def test_rescanned_local_versions_preserve_imported_pins_and_a_deleted_portrayal(env):
    _mixed_cast(env)
    env.rescan()
    defs = _definitions(env.plan().apply().review)
    deleted = env.store.root.joinpath(*address_parts(defs[f"{WATCH}/default.json"]))
    deleted.unlink()
    write(env.v1, f"{MARA}/night.json", card("Mara", {"grimoire_label": "Changed night watch"}))
    write(env.v1, f"{WATCH}/default.json", card("A changed watch"))
    env.rescan()
    repeat = env.plan()
    reasons = {(r["legacy_id"], r["reason"]) for r in repeat.review()["unresolved"]}
    assert {(_legacy(f"{MARA}/night.json"), "entity_has_revision"),
            (_legacy(f"{WATCH}/default.json"), "entity_removed")} <= reasons
    assert repeat.preview() == {}
    assert not deleted.exists()
    _verify_native_scene(env, defs)


def test_sole_new_actor_with_occupied_id_still_imports_its_authored_version(env, monkeypatch):
    directory = f"{CAMPAIGN}/characters/guard"
    _character(env.v1, directory, "Guard")
    appearances = json.loads((env.v1 / CAMPAIGN / "appearances.json").read_bytes())
    appearances["characters/guard"] = {**appearances["characters/mara"], "base": sha(card("Guard"))}
    write(env.v1, f"{CAMPAIGN}/appearances.json", json.dumps(appearances))
    preview = _catalog(env)
    def plan():
        return preview(campaigns=[CAMPAIGN_ID])

    _apply_previous_mapper(plan, monkeypatch)
    txn = env.store.transaction()
    occupied = _actor("guard")
    txn.put(RecordEnvelope(occupied, {"custom": "an unrelated actor"}, owner=OWNER), None)
    txn.commit(handle())
    result = plan().apply()
    assert f"{directory}/default.json" in _definitions(result.review)
    recovered, = result.review["mapping"]["scenes"]
    assert recovered["history_status"] == "cast_review_required" and not recovered["cast"]
    assert SourceRef.parse(recovered["original"]).pinned
    assert ("actor_exists", "/".join(address_parts(occupied))) in {
        (row["reason"], row.get("detail")) for row in result.review["unresolved"]}
    assert _scene_blockers(result.review) == {(f"{CAMPAIGN}/scenes/{SID}.md", str(occupied))}
    assert env.store.read(occupied).envelope.payload == {"custom": "an unrelated actor"}
    assert plan().preview() == {}


@pytest.mark.parametrize("conflict", ["scope_removed", "foreign_source"])
def test_receipt_recovery_with_unavailable_campaign_or_cast_source_publishes_no_local_versions(env, monkeypatch,
                                                                                              conflict):
    _mixed_cast(env)
    env.rescan()
    _apply_previous_mapper(env.plan, monkeypatch)
    local_source = _definitions(env.plan().review())[f"{MARA}/night.json"].source
    if conflict == "scope_removed":
        env.store.root.joinpath(*address_parts(ScopeRef(CAMPAIGN_ID))).unlink()
    else:
        txn = env.store.transaction()
        txn.put(SourceManifest(local_source, OWNER, "Foreign source"), None)
        txn.commit(handle())
    plan = env.plan()
    assert not LOCAL_VERSIONS.intersection(_definitions(plan.review()))
    scenes = plan.review()["mapping"]["scenes"]
    if conflict == "scope_removed":
        assert not scenes
    else:
        assert {s["legacy_id"] for s in scenes} == {_legacy(f"{CAMPAIGN}/scenes/{sid}.md") for sid in (SID, BLOCKED)}
        assert all(s["history_status"] == "cast_review_required" and not s["cast"] for s in scenes)
    reason = "campaign_scope_removed" if conflict == "scope_removed" else "source_exists"
    assert reason in {r["reason"] for r in plan.review()["unresolved"]}
    plan.apply()
    stored = env.store.load().sources.get(local_source)
    if conflict == "scope_removed":
        assert stored is None
    else:
        assert stored.manifest.title == "Foreign source" and not stored.manifest.heads
