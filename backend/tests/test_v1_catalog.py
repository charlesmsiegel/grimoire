"""Synthetic library catalog registration, scoped verification, and durable approval."""
import json
import shutil
from collections import Counter
from dataclasses import replace

import pytest

from grimoire.import_v1 import ImportRefused
from grimoire.import_v1.catalog import Catalog
from grimoire.migrate_v1._fs import Snapshot
from grimoire.migrate_v1 import open_verified
from grimoire.import_v1 import Selection, plan_import
from grimoire.import_v1._plan import plan_verified
from image_fixtures import handle
from import_fixtures import ARCHIVE, CAMPAIGN_ID, CLOCK, Env, reviewed_manifest
from store_helpers import OWNER
from v1_fixture import CAMPAIGN, RED_ID, card, frontmatter, placement, write


@pytest.fixture
def fixture(tmp_path):
    env = Env(tmp_path)
    catalog = Catalog(env.store, home=env.home, environ={}, clock=lambda: CLOCK)
    yield env, catalog
    env.store.close()


def preview(catalog, generation, **selection):
    return catalog.plan(ARCHIVE, generation, selection, handle=handle(), owner=OWNER)


def test_campaign_preview_rechecks_parent_header_for_an_unplayed_local_version(fixture):
    env, catalog = fixture
    metadata = frontmatter([("name", "Sailor"), ("default_version", "default")])
    write(env.v1, f"{CAMPAIGN}/characters/sailor/character.md", metadata)
    write(env.v1, f"{CAMPAIGN}/characters/sailor/default.json", card("Sailor"))
    parent = "worlds/saltmarch/characters/sailor"
    write(env.v1, f"{parent}/default.json", card("Sailor"))
    view = catalog.refresh(env.v1, ARCHIVE)

    write(env.v1, f"{parent}/character.md", metadata)
    with pytest.raises(ImportRefused) as caught:
        preview(catalog, view["generation"], campaigns=[CAMPAIGN_ID])
    assert caught.value.reason == "source_changed"


def test_catalog_refresh_and_whole_library_preview_tolerate_git_updates(fixture, monkeypatch):
    env, catalog = fixture
    admin = env.v1 / ".git"
    admin.mkdir()
    fetch_head = admin / "FETCH_HEAD"
    fetch_head.write_bytes(b"first revision")
    verify = Snapshot.verify_unchanged

    def update_git_and_verify(snapshot):
        with fetch_head.open("ab") as stream:
            stream.write(b"another revision")
        verify(snapshot)

    monkeypatch.setattr(Snapshot, "verify_unchanged", update_git_and_verify)
    view = catalog.refresh(env.v1, ARCHIVE)
    assert view["status"] == "ready_for_review"
    assert preview(catalog, view["generation"], whole_library=True).preview()


def test_catalog_reopens_offline_and_detects_forgery(fixture, monkeypatch):
    env, catalog = fixture
    view = catalog.refresh(env.v1, ARCHIVE)
    assert view["status"] == "ready_for_review"
    env.v1.rename(env.v1.with_name("disconnected"))
    monkeypatch.setattr(Snapshot, "take", lambda *a, **kw: pytest.fail("browsing read V1"))
    again = Catalog(env.store, home=env.home, environ={})
    assert again.open(ARCHIVE) == view
    files = list((env.home / ".grimoire-v2-catalog-cache").rglob("*.json"))
    assert files
    for f in files:
        f.write_text("{}", encoding="utf-8")
    with pytest.raises(ImportRefused, match="(?i)refresh"):
        again.open(ARCHIVE)


def test_catalog_selected_verification_and_offline_apply(fixture, monkeypatch):
    env, catalog = fixture
    view = catalog.refresh(env.v1, ARCHIVE)
    opened = []
    original = Snapshot._open_file
    def watch(self, parts, *args):
        opened.append("/".join(parts))
        return original(self, parts, *args)
    monkeypatch.setattr(Snapshot, "_open_file", watch)
    plan = preview(catalog, view["generation"], campaigns=[CAMPAIGN_ID])
    assert not any(p.startswith("worlds/realm/") for p in opened)
    assert all("mara.alt" not in p for p in plan.preview())
    assert plan.review()["reviewed_scope"]["campaigns"] == [CAMPAIGN_ID]
    assert plan.review()["reviewed_scope"]["dependencies"]
    env.v1.rename(env.v1.with_name("offline"))
    plan.apply()
    assert catalog.open(ARCHIVE)["campaigns"][0]["last_import"]


def test_identical_refresh_invalidates_preview_and_foreign_source_is_refused(fixture, tmp_path):
    env, catalog = fixture
    gen = catalog.refresh(env.v1, ARCHIVE)["generation"]
    plan = preview(catalog, gen, worlds=["saltmarch"])
    fresh = catalog.refresh(env.v1, ARCHIVE, expected_generation=gen)
    assert fresh["generation"] != gen
    with pytest.raises(ImportRefused, match="(?i)preview"):
        plan.apply()
    foreign = tmp_path / "another"
    shutil.copytree(env.v1, foreign)
    with pytest.raises(ImportRefused, match="archive"):
        catalog.refresh(foreign, ARCHIVE)
    assert not plan._committed


def test_scope_detects_new_cross_kind_competitor_before_writes(fixture):
    env, catalog = fixture
    gen = catalog.refresh(env.v1, ARCHIVE)["generation"]
    competitor = env.v1 / "worlds/saltmarch/lore/mara.default.md"
    competitor.parent.mkdir(exist_ok=True)
    competitor.write_text("A new claimant", encoding="utf-8")
    with pytest.raises(ImportRefused, match="(?i)refresh"):
        preview(catalog, gen, campaigns=[CAMPAIGN_ID])


def test_campaign_then_whole_parent_adds_link_and_repeat_is_empty(fixture):
    env, catalog = fixture
    gen = catalog.refresh(env.v1, ARCHIVE)["generation"]
    preview(catalog, gen, campaigns=[CAMPAIGN_ID]).apply()
    first = catalog.open(ARCHIVE)
    assert next(w for w in first["worlds"] if w["id"] == "saltmarch")["last_import"]["status"] == "dependencies_only"
    completion = preview(catalog, gen, worlds=["saltmarch"])
    assert all(not p.startswith("campaigns/") for p in completion.preview())
    completion.apply()
    source = env.store.check_source("world:saltmarch").manifest
    assert source.links and source.heads
    repeated = preview(catalog, gen, worlds=["saltmarch"])
    assert repeated.preview() == {}


def test_full_world_review_records_empty_shortcut_layer_without_rewriting_campaign_dependencies(fixture):
    from grimoire.import_v1.quick_reply_records import address
    from grimoire.import_v1.quick_reply_view import open_layer
    from grimoire.store.layout import manifest_parts
    from store_helpers import OWNER

    env, catalog = fixture
    world = env.v1 / "worlds/saltmarch/characters/mara"
    for family in ("locations", "groups", "lore", "greetings"):
        for authored in (env.v1 / "worlds/saltmarch" / family).glob("*.md"):
            authored.unlink()
    names = {p.name for p in world.glob("*.json")} - {"default.json"}
    for name in names:
        (world / name).unlink()
    gen = catalog.refresh(env.v1, ARCHIVE)["generation"]
    preview(catalog, gen, campaigns=[CAMPAIGN_ID]).apply()
    world_scope = "world:saltmarch"
    assert open_layer(env.store, OWNER, ARCHIVE, world_scope)[0] is None
    whole = preview(catalog, gen, worlds=["saltmarch"])
    written = set(whole.preview())
    native = {path for path in written if not path.startswith(f"sources/import/{ARCHIVE}/")}
    source = "/".join(manifest_parts(address(ARCHIVE, world_scope).source))
    assert len(native) == 2 and source in native
    assert all(path.startswith(source.rpartition("/")[0] + "/") for path in native)
    whole.apply()
    assert open_layer(env.store, OWNER, ARCHIVE, world_scope)[0]["state"] == "empty"
    assert preview(catalog, gen, worlds=["saltmarch"]).preview() == {}


def test_refresh_keeps_previous_generation_on_failure_and_blocks_on_completed_blocked_scan(fixture, monkeypatch):
    env, catalog = fixture
    original = catalog.refresh(env.v1, ARCHIVE)
    publish = catalog.files.publish
    def fail(path, data, *, trusted, source):
        if trusted:
            raise OSError("simulated interruption")
        return publish(path, data, trusted=trusted, source=source)
    monkeypatch.setattr(catalog.files, "publish", fail)
    with pytest.raises(OSError):
        catalog.refresh(env.v1, ARCHIVE)
    assert catalog.open(ARCHIVE) == original
    monkeypatch.setattr(catalog.files, "publish", publish)
    (env.v1 / f"campaigns/{CAMPAIGN_ID}/deleted.json").write_text("bad")
    blocked = catalog.refresh(env.v1, ARCHIVE)
    assert blocked["status"] == "blocked"
    with pytest.raises(ImportRefused, match="blocked"):
        preview(catalog, blocked["generation"], worlds=["realm"])


def test_sibling_uses_shared_parent_and_unrelated_volume_does_not_increase_reads(fixture, monkeypatch):
    env, catalog = fixture
    sibling = env.v1 / "campaigns/second"
    shutil.copytree(env.v1 / "campaigns" / CAMPAIGN_ID, sibling)
    opened = Counter()
    original = Snapshot._open_file
    def watch(self, parts, *args):
        opened["/".join(parts)] += 1
        return original(self, parts, *args)
    monkeypatch.setattr(Snapshot, "_open_file", watch)
    baseline = catalog.refresh(env.v1, ARCHIVE)
    cold = sum(opened.values())
    opened.clear()
    catalog.open(ARCHIVE)
    assert not opened
    first = preview(catalog, baseline["generation"], campaigns=[CAMPAIGN_ID])
    readings = opened.copy()
    assert sum(readings.values()) < cold
    assert not any(p.startswith("campaigns/second/") or p.startswith("worlds/realm/") for p in readings)
    first.apply()
    for i in range(20):
        (sibling / "scenes" / f"unrelated-{i}.md").write_text("u" * 2048)
    second = catalog.refresh(env.v1, ARCHIVE)
    opened.clear()
    assert preview(catalog, second["generation"], campaigns=[CAMPAIGN_ID]).preview() == {}
    assert opened == readings
    opened.clear()
    selected = preview(catalog, second["generation"], campaigns=["second"])
    assert not any(p.startswith(f"campaigns/{CAMPAIGN_ID}/") for p in opened)
    assert all(not p.startswith(f"campaigns/{CAMPAIGN_ID}/") for p in selected.preview())
    assert not any(p.startswith("sources/world/saltmarch/") for p in selected.preview())
    selected.apply()
    print(f"Synthetic V1 source file opens: cold {cold}, browse 0, campaign {sum(readings.values())}, "
          f"sibling {sum(opened.values())}")


@pytest.mark.parametrize("interruption", ["after_replace", "concurrent_refresh", "unreadable_binding"])
def test_refresh_cleanup_keeps_a_newly_published_generation(fixture, monkeypatch, interruption):
    env, catalog = fixture
    first = catalog.refresh(env.v1, ARCHIVE)
    files = catalog.files.folder(trusted=False)
    other = Catalog(env.store, home=env.home, environ={})
    publish = catalog.files.publish

    def interrupt(path, payload, *, trusted, source):
        publish(path, payload, trusted=trusted, source=source)
        if trusted and interruption in ("after_replace", "unreadable_binding"):
            if interruption == "unreadable_binding":
                def unavailable(archive):
                    raise ImportRefused("The binding cannot be read.", "catalog_invalid")
                monkeypatch.setattr(catalog, "_binding", unavailable)
            raise OSError("Synthetic error after binding replacement")
        if not trusted and interruption == "concurrent_refresh" and path.name.endswith("-evidence.json"):
            other.refresh(env.v1, ARCHIVE, expected_generation=first["generation"])

    monkeypatch.setattr(catalog.files, "publish", interrupt)
    if interruption == "concurrent_refresh":
        with pytest.raises(ImportRefused, match="changed during registration"):
            catalog.refresh(env.v1, ARCHIVE)
    else:
        with pytest.raises(OSError, match="after binding replacement"):
            catalog.refresh(env.v1, ARCHIVE)
    current = other.open(ARCHIVE)["generation"]
    assert current != first["generation"]
    assert preview(other, current, worlds=["realm"]).preview()
    retained = {current, first["generation"]} if interruption == "unreadable_binding" else {current}
    assert {p.name for p in files.iterdir()} == {
        f"{generation}-{part}.json" for generation in retained for part in ("summary", "evidence")}


def test_offline_source_and_independent_world_overlap_refusals(fixture, tmp_path):
    env, catalog = fixture
    gen = catalog.refresh(env.v1, ARCHIVE)["generation"]
    with pytest.raises(ImportRefused, match="Select"):
        preview(catalog, gen)
    changed = next((env.v1 / "assets/image-store/blobs").rglob("*.png"))
    before = changed.read_bytes()
    changed.write_bytes(bytes([before[0] ^ 1]) + before[1:])
    with pytest.raises(ImportRefused, match="(?i)refresh"):
        preview(catalog, gen, worlds=["saltmarch"])
    changed.write_bytes(before)
    foreign = tmp_path / "source-b"
    shutil.copytree(env.v1, foreign)
    with pytest.raises(ImportRefused, match="another archive ID"):
        plan_import(env.store, foreign, reviewed_manifest(foreign, env.store.root, env.home), handle=handle(),
                    owner=OWNER, home=env.home, environ={})
    with pytest.raises((ImportRefused, ValueError)):
        Catalog(env.store, home=env.v1, environ={}).refresh(env.v1, ARCHIVE)
    assert not (env.v1 / ".grimoire-v2-catalog-cache").exists()


def test_legacy_receipt_needs_matching_snapshot_or_explicit_reconciliation(fixture):
    env, catalog = fixture
    with open_verified(env.v1, env.manifest, destination=env.store.root, home=env.home, environ={}) as verified:
        old = plan_verified(env.store, env.manifest, verified.read, Selection({"realm": "world:realm"}),
                            handle=handle(), owner=OWNER)
    old.apply()
    (env.v1 / "worlds/saltmarch/extra.md").write_text("new source evidence")
    with pytest.raises(ImportRefused) as refusal:
        catalog.refresh(env.v1, ARCHIVE)
    assert refusal.value.reason == "reconciliation_required"
    with pytest.raises(ImportRefused) as wrong:
        catalog.refresh(env.v1, ARCHIVE, reconciliation="another review")
    assert wrong.value.reason == "reconciliation_required"
    view = catalog.refresh(env.v1, ARCHIVE, reconciliation=refusal.value.details["confirmation"])
    realm = next(w for w in view["worlds"] if w["id"] == "realm")
    assert realm["previous_mapping"] == "world:realm" and realm["last_import"] is None


def test_whole_world_keeps_edited_manifest_and_deleted_head(fixture):
    env, catalog = fixture
    gen = catalog.refresh(env.v1, ARCHIVE)["generation"]
    preview(catalog, gen, campaigns=[CAMPAIGN_ID]).apply()
    stored = env.store.check_source("world:saltmarch")
    heads = dict(stored.manifest.heads)
    removed = next(iter(heads))
    del heads[removed]
    tx = env.store.transaction()
    tx.put(replace(stored.manifest, heads=heads, title="Edited in V2"), stored.etag)
    tx.commit(handle())
    plan = preview(catalog, gen, worlds=["saltmarch"])
    assert any(r["reason"] == "head_kept" for r in plan.review()["unresolved"])
    plan.apply()
    final = env.store.check_source("world:saltmarch").manifest
    assert final.title == "Edited in V2" and removed not in final.heads


@pytest.mark.parametrize("first_scope", ["after_removal", "before_removal", "other_campaign"])
def test_legacy_removed_link_stays_removed_across_selective_imports(fixture, first_scope):
    env, catalog = fixture
    source = "world:saltmarch"
    env.plan(Selection({"saltmarch": source})).apply()
    write(env.v1, "campaigns/other/campaign.md", frontmatter([("world", "saltmarch"), ("world_copy", "overlay")]))
    gen = catalog.refresh(env.v1, ARCHIVE)["generation"]
    if first_scope == "before_removal":
        preview(catalog, gen, worlds=["saltmarch"]).apply()
    stored = env.store.check_source(source)
    removed, = stored.manifest.links
    tx = env.store.transaction()
    tx.put(replace(stored.manifest, links=()), stored.etag)
    tx.commit(handle())
    if first_scope == "other_campaign":
        preview(catalog, gen, campaigns=["other"]).apply()

    for attempt in range(2):
        plan = preview(catalog, gen, worlds=["saltmarch"])
        assert any(r["reason"] == "link_not_added" for r in plan.review()["unresolved"])
        if attempt:
            assert plan.preview() == {}
        plan.apply()
        assert env.store.check_source(source).manifest.links == ()

    write(env.v1, "worlds/saltmarch/characters/mara/third.json", card("Third"))
    gen = catalog.refresh(env.v1, ARCHIVE)["generation"]
    preview(catalog, gen, worlds=["saltmarch"]).apply()
    links = env.store.check_source(source).manifest.links
    assert removed not in links
    assert len(links) == 2 and all("mara.third@" in link.object or "mara.third@" in link.subject for link in links)
    assert preview(catalog, gen, worlds=["saltmarch"]).preview() == {}


def test_restored_legacy_portrayal_links_to_a_later_catalog_portrayal(fixture):
    env, catalog = fixture
    source = "world:crossing"
    actor = "worlds/crossing/characters/pilot"
    write(env.v1, "worlds/crossing/world.md", frontmatter([("name", "Crossing")]))
    write(env.v1, f"{actor}/character.md", frontmatter([("name", "Pilot")]))
    first_card = card("First")
    write(env.v1, f"{actor}/a.json", first_card)
    env.rescan()
    env.plan(Selection({"crossing": source})).apply()

    (env.v1 / actor / "a.json").unlink()
    write(env.v1, f"{actor}/b.json", card("Second"))
    gen = catalog.refresh(env.v1, ARCHIVE)["generation"]
    preview(catalog, gen, worlds=["crossing"]).apply()
    assert env.store.check_source(source).manifest.links == ()

    write(env.v1, f"{actor}/a.json", first_card)
    gen = catalog.refresh(env.v1, ARCHIVE)["generation"]
    first_pair = preview(catalog, gen, worlds=["crossing"])
    assert not any(r["reason"] == "link_not_added" for r in first_pair.review()["unresolved"])
    first_pair.apply()
    stored = env.store.check_source(source)
    link, = stored.manifest.links
    assert link.relation == "alternate_portrayal"
    assert {end.split("@")[0] for end in (link.subject, link.object)} == {
        f"{source}/character/pilot.a", f"{source}/character/pilot.b"}
    assert preview(catalog, gen, worlds=["crossing"]).preview() == {}

    tx = env.store.transaction()
    tx.put(replace(stored.manifest, links=()), stored.etag)
    tx.commit(handle())
    after_removal = preview(catalog, gen, worlds=["crossing"])
    assert any(r["reason"] == "link_not_added" for r in after_removal.review()["unresolved"])
    after_removal.apply()
    assert env.store.check_source(source).manifest.links == ()
    assert preview(catalog, gen, worlds=["crossing"]).preview() == {}


@pytest.mark.parametrize(("campaign_path", "content", "parent_path"), [
    ("lore/clue.md", "A clue.", "lore/clue.md"),
    ("groups/crew.md", frontmatter([("leader", "'characters:pilot'")]), "characters/pilot/character.md"),
    ("characters/pilot/default.json", card("Pilot"), "characters/pilot/other.json"),
    ("characters/pilot/assets/default/image-refs/avatar.json", placement(RED_ID),
     "characters/pilot/assets/default/image-refs/avatar.json"),
    ("greetings/start.md", frontmatter([], "![Map](/api/worlds/realm/images/map)"),
     "assets/images/map.png"),
])
def test_campaign_verifies_parent_counterparts_and_visible_targets(fixture, campaign_path, content, parent_path):
    env, catalog = fixture
    write(env.v1, f"{CAMPAIGN}/{campaign_path}", content)
    if campaign_path.startswith("characters/"):
        write(env.v1, f"{CAMPAIGN}/characters/pilot/character.md", frontmatter([("name", "Pilot")]))
    gen = catalog.refresh(env.v1, ARCHIVE)["generation"]
    preview(catalog, gen, campaigns=[CAMPAIGN_ID])
    parent_content = placement(RED_ID) if "image-refs/" in parent_path else card("Parent")
    write(env.v1, f"worlds/saltmarch/{parent_path}", parent_content)
    with pytest.raises(ImportRefused, match="(?i)refresh"):
        preview(catalog, gen, campaigns=[CAMPAIGN_ID])
    gen = catalog.refresh(env.v1, ARCHIVE)["generation"]
    fresh = preview(catalog, gen, campaigns=[CAMPAIGN_ID]).review()
    if "image-refs/" in parent_path:
        assert any(r["reason"] == "layering_base_not_imported" and r["legacy_id"].endswith(campaign_path)
                   for r in fresh["unresolved"])
    full = catalog.plan(ARCHIVE, gen, {"campaigns": [CAMPAIGN_ID]}, handle=handle(), owner=OWNER,
                        verification="full").review()
    for field in ("unresolved", "not_imported", "scope_history"):
        assert fresh[field] == full[field]
    (env.v1 / f"worlds/saltmarch/{parent_path}").unlink()
    with pytest.raises(ImportRefused, match="(?i)refresh"):
        preview(catalog, gen, campaigns=[CAMPAIGN_ID])


def test_coverage_uses_selected_scope_and_retains_title_change(fixture):
    env, catalog = fixture
    write(env.v1, "worlds/one/world.md", frontmatter([("name", "One")]))
    gen = catalog.refresh(env.v1, ARCHIVE)["generation"]
    preview(catalog, gen, worlds=["one", "realm"]).apply()
    write(env.v1, "worlds/realm/lore/elsewhere.md", "A separate world.")
    gen = catalog.refresh(env.v1, ARCHIVE)["generation"]
    assert preview(catalog, gen, worlds=["one"]).preview() == {}
    assert catalog.plan(ARCHIVE, gen, {"worlds": ["one"]}, handle=handle(), owner=OWNER,
                        verification="full").preview() == {}
    write(env.v1, "worlds/one/world.md", frontmatter([("name", "Two")]))
    gen = catalog.refresh(env.v1, ARCHIVE)["generation"]
    plan = preview(catalog, gen, worlds=["one"])
    assert any(row["reason"] == "v1_changed" for row in plan.review()["unresolved"])
    plan.apply()
    assert env.store.check_source("world:one").manifest.title == "One"
    row = next(w for w in catalog.open(ARCHIVE)["worlds"] if w["id"] == "one")
    assert row["last_import"]["status"] == "reviewed_with_omissions"
    assert preview(catalog, gen, worlds=["one"]).preview() == {}


def test_shared_object_omission_belongs_to_each_using_world(fixture):
    env, catalog = fixture
    for wid in ("red", "shared", "empty"):
        write(env.v1, f"worlds/{wid}/world.md", frontmatter([("name", wid)]))
        if wid != "empty":
            root = f"worlds/{wid}/characters/model"
            write(env.v1, f"{root}/character.md", frontmatter([("name", "Model"), ("default_version", "default")]))
            write(env.v1, f"{root}/default.json", card("Model"))
            write(env.v1, f"{root}/assets/default/image-refs/avatar.json", placement(RED_ID))
    obj = next((env.v1 / "assets/image-store/objects").rglob(f"{RED_ID}.json"))
    obj.write_text(json.dumps({**json.loads(obj.read_bytes()), "sources": ["Private source attribution."]}))
    gen = catalog.refresh(env.v1, ARCHIVE)["generation"]
    plan = preview(catalog, gen, worlds=["red", "shared", "empty"])
    assert any(r["reason"] == "image_metadata_not_carried" for r in plan.review()["unresolved"])
    plan.apply()
    states = {w["id"]: w["last_import"]["status"] for w in catalog.open(ARCHIVE)["worlds"] if w["last_import"]}
    assert states == {"red": "reviewed_with_omissions", "shared": "reviewed_with_omissions",
                      "empty": "reviewed_complete"}
    assert preview(catalog, gen, worlds=["red"]).preview() == {}


def test_catalog_rejects_receipt_advance_while_constructing_scope(fixture, monkeypatch):
    import grimoire.import_v1.catalog as service
    env, catalog = fixture
    gen = catalog.refresh(env.v1, ARCHIVE)["generation"]
    prepared = preview(catalog, gen, worlds=["realm"])
    original = service.plan_verified
    def race(*args, **kwargs):
        prepared.apply()
        return original(*args, **kwargs)
    monkeypatch.setattr(service, "plan_verified", race)
    with pytest.raises(ImportRefused, match="(?i)preview"):
        preview(catalog, gen, campaigns=[CAMPAIGN_ID])
    assert env.store.campaign_presence(CAMPAIGN_ID) == "absent"


def test_campaign_coverage_includes_unsupported_parent_art(fixture):
    env, catalog = fixture
    gen = catalog.refresh(env.v1, ARCHIVE)["generation"]
    before = preview(catalog, gen, campaigns=[CAMPAIGN_ID])
    previous = before.review()["scope_history"]["campaigns"][CAMPAIGN_ID]
    before.apply()
    path = "worlds/saltmarch/characters/mara/assets/default/legacy.png"
    write(env.v1, path, b"synthetic legacy image")
    gen = catalog.refresh(env.v1, ARCHIVE)["generation"]
    after = preview(catalog, gen, campaigns=[CAMPAIGN_ID])
    report = after.review()
    assert any(r.get("legacy_id", "").endswith(path) and r["reason"] == "unsupported_media"
               for r in report["unresolved"])
    assert path in report["reviewed_scope"]["dependencies"][CAMPAIGN_ID]
    latest = report["scope_history"]["campaigns"][CAMPAIGN_ID]
    assert latest["issues"] != previous["issues"] and latest["scope_digest"] != previous["scope_digest"]
    after.apply()
    assert preview(catalog, gen, campaigns=[CAMPAIGN_ID]).preview() == {}


def test_whole_library_attests_unmapped_world_and_campaign_on_reopen(fixture):
    env, catalog = fixture
    write(env.v1, "worlds/Old_Coast/world.md", frontmatter([("name", "Old Coast")]))
    write(env.v1, "campaigns/Old_Voyage/campaign.md",
          frontmatter([("name", "Old Voyage"), ("world", "Old_Coast"), ("world_copy", "overlay")]))
    gen = catalog.refresh(env.v1, ARCHIVE)["generation"]
    plan = preview(catalog, gen, whole_library=True)
    assert {r["detail"] for r in plan.review()["unresolved"] if r["reason"] == "no_id_candidate"} == {
        "Old_Coast", "Old_Voyage"}
    plan.apply()
    opened = Catalog(env.store, home=env.home, environ={}).open(ARCHIVE)
    for family, key in (("worlds", "Old_Coast"), ("campaigns", "Old_Voyage")):
        row = next(r for r in opened[family] if r["id"] == key)
        assert row["last_import"]["status"] == "reviewed_with_omissions"
        assert row["last_import"]["run"] == 1 and row["previous_mapping"] is None
    assert preview(catalog, gen, whole_library=True).preview() == {}
