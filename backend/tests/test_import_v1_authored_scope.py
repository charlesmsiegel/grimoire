"""Selection witnesses for native authored records."""
import pytest

from grimoire.import_v1 import ImportRefused
from test_v1_catalog import fixture, preview
from import_fixtures import ARCHIVE, CAMPAIGN_ID
from v1_fixture import CAMPAIGN, write


@pytest.mark.parametrize("mode", ["inherited", "local", "deleted"])
def test_campaign_map_witness_uses_v1_precedence(fixture, mode):
    env, catalog = fixture
    write(env.v1, f"{CAMPAIGN}/greetings/wharf.md", "Welcome aboard.")
    parent = "worlds/saltmarch/plotmap.json"
    write(env.v1, parent, "{}")
    if mode == "local":
        write(env.v1, f"{CAMPAIGN}/plotmap.json", "{}")
    elif mode == "deleted":
        write(env.v1, f"{CAMPAIGN}/deleted.json", '["plotmap"]')
    gen = catalog.refresh(env.v1, ARCHIVE)["generation"]
    write(env.v1, parent, '{"before":{"leads_to":["wharf"]}}')
    if mode == "inherited":
        with pytest.raises(ImportRefused) as caught:
            preview(catalog, gen, campaigns=[CAMPAIGN_ID])
        assert caught.value.reason == "source_changed"
    else:
        preview(catalog, gen, campaigns=[CAMPAIGN_ID])


@pytest.mark.parametrize("order", ["world-first", "campaign-first"])
def test_effective_campaign_records_and_plot_gate_offline(fixture, order):
    from grimoire.core.identity import SourceRef
    from grimoire.import_v1.authored_scope import campaign_authored_records, greeting_evidence

    env, catalog = fixture
    for family, rid in [("items", "compass"), ("items", "anchor"), ("greetings", "wharf")]:
        write(env.v1, f"worlds/saltmarch/{family}/{rid}.md", f"world-{rid}")
    write(env.v1, f"{CAMPAIGN}/items/compass.md", "local-compass")
    write(env.v1, f"{CAMPAIGN}/deleted.json", '["items/anchor"]')
    write(env.v1, f"{CAMPAIGN}/plotmap.json", '{"arrival":{"leads_to":["wharf"]}}')
    gen = catalog.refresh(env.v1, ARCHIVE)["generation"]
    scopes = [{"worlds": ["saltmarch"]}, {"campaigns": [CAMPAIGN_ID]}]
    if order == "campaign-first":
        scopes.reverse()
    for selection in scopes:
        preview(catalog, gen, **selection).apply()
    env.v1.rename(env.v1.with_name("offline"))
    from grimoire.store import LibraryStore
    destination = env.store.root
    env.store.close()
    env.store = LibraryStore.open(destination)
    records = campaign_authored_records(env.store, CAMPAIGN_ID)
    assert [(r["id"], r["inherited"]) for r in records if r["id"] in {"compass", "anchor"}] == [("compass", False)]
    wharf, = [r for r in records if r["id"] == "wharf" and r["family"] == "greetings"]
    assert wharf["inherited"]
    assert greeting_evidence(env.store, SourceRef.parse(wharf["ref"]), None)
    assert not greeting_evidence(env.store, SourceRef.parse(wharf["ref"]), CAMPAIGN_ID)


@pytest.mark.parametrize("missing", [True, False])
def test_worldless_campaign_keeps_local_files(fixture, missing):
    from grimoire.core.identity import ScopeRef
    from grimoire.chats import scope_from_payload
    from grimoire.import_v1.authored_scope import campaign_authored_records
    from v1_fixture import frontmatter

    env, catalog = fixture
    fields = [("name", "Harbor"), ("world_copy", "overlay")]
    if missing:
        fields.append(("world", "lost-island"))
    write(env.v1, f"{CAMPAIGN}/campaign.md", frontmatter(fields))
    write(env.v1, f"{CAMPAIGN}/items/bell.md", "local bell")
    gen = catalog.refresh(env.v1, ARCHIVE)["generation"]
    preview(catalog, gen, campaigns=[CAMPAIGN_ID]).apply()
    ref = ScopeRef(CAMPAIGN_ID)
    record = env.store.read(ref).record
    assert scope_from_payload(ref, record.schema, record.payload).world is None
    assert any(r["id"] == "bell" for r in campaign_authored_records(env.store, CAMPAIGN_ID))


def test_required_typed_parent_matches_approved_source_only(fixture):
    from v1_fixture import frontmatter

    env, catalog = fixture
    write(env.v1, f"{CAMPAIGN}/greetings/arrival.md", frontmatter([("location", "wharf")], "Welcome."))
    write(env.v1, "worlds/saltmarch/locations/wharf.md", "The quay.")
    write(env.v1, "worlds/saltmarch/locations/unrelated.md", "Offshore.")
    gen = catalog.refresh(env.v1, ARCHIVE)["generation"]
    plan = preview(catalog, gen, campaigns=[CAMPAIGN_ID], overrides={"worlds": {"saltmarch": "world:remapped"}})
    paths = {r["legacy_id"] for r in plan.review()["mapping"]["records"]}
    assert f"v1:{ARCHIVE}:worlds/saltmarch/locations/wharf.md" in paths
    assert f"v1:{ARCHIVE}:worlds/saltmarch/locations/unrelated.md" not in paths
    plan.apply()
    write(env.v1, "worlds/saltmarch/locations/wharf.md", "Changed after review.")
    with pytest.raises(ImportRefused) as caught:
        preview(catalog, gen, campaigns=[CAMPAIGN_ID])
    assert caught.value.reason == "source_changed"


def test_ambiguous_local_files_remain_owner_visible_without_play(fixture):
    from grimoire.core.identity import SourceRef
    from grimoire.import_v1.authored_scope import campaign_authored_records, greeting_evidence
    from v1_fixture import frontmatter

    env, catalog = fixture
    write(env.v1, f"{CAMPAIGN}/campaign.md", frontmatter([("name", "Old Harbor"), ("world", "saltmarch")]))
    write(env.v1, f"{CAMPAIGN}/greetings/wharf.md", "Welcome aboard.")
    gen = catalog.refresh(env.v1, ARCHIVE)["generation"]
    plan = preview(catalog, gen, campaigns=[CAMPAIGN_ID])
    assert any(r["reason"] == "overlay_pending" and r["legacy_id"].endswith("/wharf.md")
               for r in plan.review()["unresolved"])
    plan.apply()
    rows = campaign_authored_records(env.store, CAMPAIGN_ID)
    wharf, = [r for r in rows if r["id"] == "wharf"]
    assert not greeting_evidence(env.store, SourceRef.parse(wharf["ref"]), CAMPAIGN_ID)
    assert not any(r["inherited"] for r in rows)


def test_sidecar_revision_changes_gate_independently(fixture):
    from grimoire.core.identity import SourceRef
    from grimoire.import_v1.authored_scope import greeting_evidence

    env, catalog = fixture
    write(env.v1, "worlds/saltmarch/greetings/wharf.md", "Welcome aboard.")
    first = catalog.refresh(env.v1, ARCHIVE)["generation"]
    plan = preview(catalog, first, worlds=["saltmarch"])
    rid = next(r["ref"] for r in plan.review()["mapping"]["records"] if r["legacy_id"].endswith("/wharf.md"))
    ref = SourceRef.parse(rid)
    plan.apply()
    assert greeting_evidence(env.store, ref, None)
    write(env.v1, "worlds/saltmarch/plotmap.json", '{"wharf":{"excludes":["whale"]}}')
    second = catalog.refresh(env.v1, ARCHIVE, expected_generation=first)["generation"]
    updated = preview(catalog, second, worlds=["saltmarch"])
    assert any(row.get("gates") == ["plot exclusion"] and row["legacy_id"].endswith("/wharf.md")
               for row in updated.review()["not_imported"])
    assert all("/records/scenario/" not in path for path in updated.preview())
    updated.apply()
    assert not greeting_evidence(env.store, ref, None)


def test_effective_group_severance_and_current_heads(fixture, monkeypatch):
    from grimoire.import_v1.authored_scope import campaign_authored_records
    from grimoire.import_v1 import authored_scope
    from dataclasses import replace
    from v1_fixture import frontmatter

    env, catalog = fixture
    group = frontmatter([("members", "characters:mara"), ("leader", "characters:mara")], "A group.")
    write(env.v1, "worlds/saltmarch/groups/harbor-team.md", group)
    write(env.v1, f"{CAMPAIGN}/groups/local-crew.md", group)
    write(env.v1, f"{CAMPAIGN}/detached.json", '["characters/mara"]')
    gen = catalog.refresh(env.v1, ARCHIVE)["generation"]
    preview(catalog, gen, campaigns=[CAMPAIGN_ID], parent_policy="whole").apply()
    original = authored_scope.read_receipts
    def repeated(store, archive):
        receipts = original(store, archive)
        mapping = dict(receipts.mapping)
        mapping["records"] = list(mapping["records"]) * 3
        return replace(receipts, mapping=mapping)
    monkeypatch.setattr(authored_scope, "read_receipts", repeated)
    batches = []
    read = env.store.current_definitions
    def batch(source, refs):
        batches.append(source)
        return read(source, refs)
    monkeypatch.setattr(env.store, "current_definitions", batch)
    rows = campaign_authored_records(env.store, CAMPAIGN_ID)
    assert len(batches) == len(set(batches)) == 2
    inherited, = [r for r in rows if r["id"] == "harbor-team"]
    local, = [r for r in rows if r["id"] == "local-crew"]
    assert not inherited["refs"]
    assert {r["field"] for r in local["refs"]} == {"leader", "members"}
    with pytest.raises(ImportRefused) as refused:
        campaign_authored_records(env.store, "unknown-campaign")
    assert refused.value.reason == "campaign_unavailable"


def test_sibling_campaign_retains_world_greeting_and_local_map_keeps_detached_edges(fixture):
    from grimoire.core.identity import SourceRef
    from grimoire.import_v1.authored_scope import campaign_authored_records, greeting_evidence
    from v1_fixture import frontmatter

    env, catalog = fixture
    sibling = "another-voyage"
    write(env.v1, f"campaigns/{sibling}/campaign.md", frontmatter([("world", "saltmarch"), ("world_copy", "overlay")]))
    write(env.v1, "worlds/saltmarch/greetings/wharf.md", "world greeting")
    write(env.v1, f"{CAMPAIGN}/greetings/wharf.md", "campaign greeting")
    write(env.v1, f"{CAMPAIGN}/detached.json", '["greetings/wharf"]')
    write(env.v1, "worlds/saltmarch/plotmap.json", '{"tide":{"leads_to":["wharf"]}}')
    gen = catalog.refresh(env.v1, ARCHIVE)["generation"]
    preview(catalog, gen, campaigns=[CAMPAIGN_ID, sibling], parent_policy="whole").apply()
    local = next(r for r in campaign_authored_records(env.store, CAMPAIGN_ID) if r["id"] == "wharf")
    inherited = next(r for r in campaign_authored_records(env.store, sibling) if r["id"] == "wharf")
    assert not local["inherited"] and inherited["inherited"]
    assert greeting_evidence(env.store, SourceRef.parse(local["ref"]), CAMPAIGN_ID)
    assert not greeting_evidence(env.store, SourceRef.parse(inherited["ref"]), sibling)
    assert not greeting_evidence(env.store, SourceRef.parse(local["ref"]), sibling)
    write(env.v1, f"{CAMPAIGN}/plotmap.json", '{"tide":{"leads_to":["wharf"]}}')
    gen = catalog.refresh(env.v1, ARCHIVE, expected_generation=gen)["generation"]
    preview(catalog, gen, campaigns=[CAMPAIGN_ID]).apply()
    assert not greeting_evidence(env.store, SourceRef.parse(local["ref"]), CAMPAIGN_ID)


def test_effective_list_respects_a_removed_native_head(fixture):
    from dataclasses import replace
    from grimoire.core.identity import SourceRef
    from grimoire.import_v1.authored_scope import campaign_authored_records
    from image_fixtures import handle

    env, catalog = fixture
    write(env.v1, "worlds/saltmarch/items/buoy.md", "world buoy")
    gen = catalog.refresh(env.v1, ARCHIVE)["generation"]
    plan = preview(catalog, gen, campaigns=[CAMPAIGN_ID], parent_policy="whole")
    plan.apply()
    row = next(r for r in campaign_authored_records(env.store, CAMPAIGN_ID) if r["id"] == "buoy")
    ref = SourceRef.parse(row["ref"])
    previous = env.store.read_source(ref.source)
    heads = dict(previous.manifest.heads)
    del heads[f"{ref.kind}/{ref.entity_id}"]
    tx = env.store.transaction()
    tx.put(replace(previous.manifest, heads=heads), previous.etag)
    tx.commit(handle())
    assert all(r["id"] != "buoy" for r in campaign_authored_records(env.store, CAMPAIGN_ID))
