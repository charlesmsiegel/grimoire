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


@pytest.mark.parametrize("parent, local, deleted, eligible", [
    ("missing-world", False, False, False),
    ("missing-world", True, False, True),
    ("missing-world", False, True, True),
    (None, False, False, True),
])
def test_unavailable_named_parent_greeting_map(fixture, parent, local, deleted, eligible):
    from grimoire.core.identity import SourceRef
    from grimoire.import_v1 import read_receipts
    from grimoire.import_v1.authored_scope import greeting_evidence
    from v1_fixture import frontmatter

    env, catalog = fixture
    fields = [("world_copy", "overlay")]
    if parent:
        fields.append(("world", parent))
    write(env.v1, f"{CAMPAIGN}/campaign.md", frontmatter(fields))
    write(env.v1, f"{CAMPAIGN}/greetings/wharf.md", "Welcome.")
    if local:
        write(env.v1, f"{CAMPAIGN}/plotmap.json", "{}")
    if deleted:
        write(env.v1, f"{CAMPAIGN}/deleted.json", '["plotmap"]')
    gen = catalog.refresh(env.v1, ARCHIVE)["generation"]
    plan = preview(catalog, gen, campaigns=[CAMPAIGN_ID])
    review = plan.review()
    record = next(r for r in review["mapping"]["records"] if r["legacy_id"].endswith("/wharf.md"))
    plan.apply()
    env.v1.rename(env.v1.with_name("offline"))
    assert greeting_evidence(env.store, SourceRef.parse(record["ref"]), CAMPAIGN_ID) is eligible
    for report in (review, read_receipts(env.store, ARCHIVE).report):
        blocked = any(r["legacy_id"] == record["legacy_id"] and r.get("reason") == "authored_runtime_pending"
                      and "missing parent plot map" in r.get("gates", ()) for r in report["not_imported"])
        assert blocked is (not eligible)



def test_invalid_gated_greeting_coordinate_leaves_siblings_importable(fixture):
    import json

    env, catalog = fixture
    invalid = "hidden\u200bname"
    write(env.v1, f"worlds/saltmarch/greetings/{invalid}.md", "Invalid destination coordinate.")
    write(env.v1, "worlds/saltmarch/greetings/valid.md", "Valid opening.")
    write(env.v1, "worlds/saltmarch/plotmap.json", json.dumps({"before": {"leads_to": [invalid]}}))
    gen = catalog.refresh(env.v1, ARCHIVE)["generation"]
    plan = preview(catalog, gen, whole_library=True)
    assert any(r.get("reason") == "legacy_id_refused" and invalid in r.get("path", "")
               for r in plan.review()["unresolved"])
    assert any(r["legacy_id"].endswith("/valid.md") for r in plan.review()["mapping"]["records"])
    plan.apply()


def test_new_world_map_review_invalidates_inherited_but_not_owned_campaign_map(fixture):
    from grimoire.core.identity import SourceRef
    from grimoire.import_v1.authored_scope import greeting_evidence
    from v1_fixture import frontmatter

    env, catalog = fixture
    world = "island"
    write(env.v1, f"worlds/{world}/world.md", frontmatter([("name", "Island")]))
    campaigns = ["inherit", "own", "deleted"]
    for cid in campaigns:
        root = f"campaigns/{cid}"
        write(env.v1, root + "/campaign.md", frontmatter([("world", world), ("world_copy", "overlay")]))
        write(env.v1, root + "/greetings/tide.md", "Tide.")
    write(env.v1, "campaigns/own/plotmap.json", "{}")
    write(env.v1, "campaigns/deleted/deleted.json", '["plotmap"]')
    gen = catalog.refresh(env.v1, ARCHIVE)["generation"]
    plan = preview(catalog, gen, campaigns=campaigns)
    refs = {cid: SourceRef.parse(next(r["ref"] for r in plan.review()["mapping"]["records"]
                                     if r["legacy_id"].endswith(f"/{cid}/greetings/tide.md"))) for cid in campaigns}
    plan.apply()
    assert all(greeting_evidence(env.store, ref, cid) for cid, ref in refs.items())
    write(env.v1, f"worlds/{world}/plotmap.json", '{"before":{"leads_to":["tide"]}}')
    gen = catalog.refresh(env.v1, ARCHIVE, expected_generation=gen)["generation"]
    preview(catalog, gen, worlds=[world]).apply()
    assert not greeting_evidence(env.store, refs["inherit"], "inherit")
    assert all(greeting_evidence(env.store, refs[cid], cid) for cid in ("own", "deleted"))
    preview(catalog, gen, campaigns=["inherit"]).apply()
    assert not greeting_evidence(env.store, refs["inherit"], "inherit")
    (env.v1 / f"worlds/{world}/plotmap.json").unlink()
    gen = catalog.refresh(env.v1, ARCHIVE, expected_generation=gen)["generation"]
    preview(catalog, gen, worlds=[world]).apply()
    assert not greeting_evidence(env.store, refs["inherit"], "inherit")
    preview(catalog, gen, campaigns=["inherit"]).apply()
    assert greeting_evidence(env.store, refs["inherit"], "inherit")


def test_occupied_overlay_identity_keeps_sibling_applicable(fixture):
    from grimoire.core.identity import SourceRef
    from grimoire.store import RecordEnvelope
    from image_fixtures import handle
    from v1_fixture import frontmatter

    env, catalog = fixture
    write(env.v1, "worlds/island/world.md", frontmatter([("name", "Island")]))
    gen = catalog.refresh(env.v1, ARCHIVE)["generation"]
    preview(catalog, gen, worlds=["island"]).apply()
    occupied = SourceRef("world:island", "item", "v1-authored-scope", "r1")
    tx = env.store.transaction()
    tx.put(RecordEnvelope(occupied, {"label": "existing owner record"}), None)
    tx.commit(handle())
    write(env.v1, "worlds/island/greetings/arrive.md", "Welcome.")
    write(env.v1, "worlds/island/items/bell.md", "Bell.")
    gen = catalog.refresh(env.v1, ARCHIVE, expected_generation=gen)["generation"]
    plan = preview(catalog, gen, worlds=["island"])
    issues = plan.review()["unresolved"]
    assert any(r["reason"] == "entity_id_occupied" and "v1-authored-scope" in r["detail"] for r in issues)
    assert any(r["reason"] == "greeting_overlay_unavailable" and r["legacy_id"].endswith("/arrive.md") for r in issues)
    plan.apply()
    assert env.store.read(occupied).envelope.payload["label"] == "existing owner record"
    assert any(r["legacy_id"].endswith("/bell.md") for r in plan.review()["mapping"]["records"])


def test_overlay_path_limit_leaves_other_world_and_owner_opening_readable(fixture):
    from grimoire.core.identity import SourceRef
    from grimoire.import_v1.authored_scope import greeting_evidence
    from grimoire.store.layout import address_parts
    from v1_fixture import frontmatter

    env, catalog = fixture
    write(env.v1, "worlds/island/world.md", frontmatter([("name", "Island")]))
    write(env.v1, "worlds/island/greetings/wharf.md", "Welcome.")
    gen = catalog.refresh(env.v1, ARCHIVE)["generation"]
    first = preview(catalog, gen, worlds=["island", "saltmarch"])
    ref = next(ref for ref in first.desired.definitions if ref.source == "world:island" and ref.kind == "v1-overlay")
    folder = env.store.root.joinpath(*address_parts(ref)[:-1])
    folder.mkdir(parents=True)
    guard = env.store._access.guard
    ordinary = guard.limits
    guard.limits = lambda directory: (len(str(folder)), 255) if directory == folder else ordinary(directory)
    plan = preview(catalog, gen, worlds=["island", "saltmarch"])
    issues = plan.review()["unresolved"]
    assert any(r["reason"] == "destination_path_limit" and "v1-overlay" in r["detail"] for r in issues)
    assert any(r["reason"] == "greeting_overlay_unavailable" and r["legacy_id"].endswith("/wharf.md") for r in issues)
    result = plan.apply().review
    rows = result["mapping"]["records"]
    assert any(r["legacy_id"].endswith("/the-salt-pact.md") for r in rows)
    wharf = SourceRef.parse(next(r["ref"] for r in rows if r["legacy_id"].endswith("/wharf.md")))
    assert not greeting_evidence(env.store, wharf, None)


@pytest.mark.parametrize("mode", ["world", "campaign", "inherited"])
def test_refused_next_overlay_cannot_authorize_old_opening(fixture, mode):
    from grimoire.core.identity import SourceRef
    from grimoire.import_v1 import Selection, read_receipts
    from grimoire.import_v1.authored_scope import greeting_evidence
    from grimoire.sourceapi import SourceApi
    from grimoire.store import RecordEnvelope
    from image_fixtures import handle
    from store_helpers import OWNER, authorizer

    env, _ = fixture
    world = "worlds/saltmarch"
    source = f"overlay:{ARCHIVE}:{CAMPAIGN_ID}" if mode == "campaign" else "world:saltmarch"
    record_root = world if mode == "world" else CAMPAIGN
    map_root = CAMPAIGN if mode == "campaign" else world
    write(env.v1, f"{record_root}/greetings/wharf.md", "Welcome.")
    write(env.v1, f"{map_root}/plotmap.json", "{}")
    env.rescan()
    selection = Selection({"saltmarch": "world:saltmarch"}, {CAMPAIGN_ID: CAMPAIGN_ID})
    plan = env.plan(selection)
    wharf = SourceRef.parse(next(r["ref"] for r in plan.review()["mapping"]["records"]
                                 if r["legacy_id"].endswith("/wharf.md")))
    plan.apply()
    cid = None if mode == "world" else CAMPAIGN_ID
    assert greeting_evidence(env.store, wharf, cid)
    write(env.v1, f"{map_root}/plotmap.json", '{"before":{"leads_to":["wharf"]}}')
    env.rescan()
    review = selection if mode == "campaign" else Selection(selection.worlds)
    candidate = next(ref for ref in env.plan(review).desired.definitions if ref.source == source and ref.kind == "v1-overlay")
    foreign = RecordEnvelope(candidate, {"purpose": "unrelated native document"})
    tx = env.store.transaction()
    tx.put(foreign, None)
    tx.commit(handle())
    refused = env.plan(review)
    assert any(r["reason"] == "definition_exists" for r in refused.review()["unresolved"])
    assert not refused.review()["writes"]  # only the receipt changes
    assert refused.apply().receipt is not None
    assert not greeting_evidence(env.store, wharf, cid)
    stored = read_receipts(env.store, ARCHIVE).report["source_components"][source]["overlay_review"]
    assert stored == {"ref": str(candidate), "admitted": False}
    assert not env.plan(review).preview()
    api = SourceApi(env.store, authorizer("sources", "campaigns"), owner=OWNER)
    from test_sourceapi import edit
    assert api.call("sources.read", {"ref": str(wharf)})["payload"]["openings"][0]["text"].strip() == "Welcome."
    saved = edit(api, str(wharf), "sources.save", fields={"openings": [{"id": "wharf", "text": "Edited at the quay."}]})
    assert api.call("sources.read", {"ref": saved["ref"]})["payload"]["openings"][0]["text"] == "Edited at the quay."
    assert not greeting_evidence(env.store, SourceRef.parse(saved["ref"]), cid)


def test_manually_kept_overlay_head_does_not_reactivate_prior_clear_revision(fixture):
    from dataclasses import replace
    from grimoire.core.identity import SourceRef
    from grimoire.import_v1 import Selection, read_receipts
    from grimoire.import_v1.authored_scope import greeting_evidence
    from image_fixtures import handle

    env, _ = fixture
    write(env.v1, "worlds/saltmarch/greetings/wharf.md", "Welcome.")
    env.rescan()
    selection = Selection({"saltmarch": "world:saltmarch"})
    first = env.plan(selection)
    key = "v1-overlay/v1-authored-scope"
    clear = next(ref for ref in first.desired.definitions if ref.kind == "v1-overlay")
    wharf = SourceRef.parse(next(r["ref"] for r in first.review()["mapping"]["records"]
                                 if r["legacy_id"].endswith("/wharf.md")))
    first.apply()
    write(env.v1, "worlds/saltmarch/plotmap.json", '{"before":{"leads_to":["wharf"]}}')
    env.rescan()
    gated = env.plan(selection)
    next_ref = next(ref for ref in gated.desired.definitions if ref.kind == "v1-overlay")
    gated.apply()
    current = env.store.read_source(clear.source)
    tx = env.store.transaction()
    tx.put(replace(current.manifest, heads={**current.manifest.heads, key: clear.revision}), current.etag)
    tx.commit(handle())
    assert not greeting_evidence(env.store, wharf, None)
    refused = env.plan(selection)
    assert any(r["reason"] == "head_kept" for r in refused.review()["unresolved"])
    refused.apply()
    assert env.store.read_source(clear.source).manifest.heads[key] == clear.revision
    assert read_receipts(env.store, ARCHIVE).report["source_components"][clear.source]["overlay_review"] == {
        "ref": str(next_ref), "admitted": False}
    assert not greeting_evidence(env.store, wharf, None)


def test_inherited_group_selects_leader_before_alias_severance(fixture, monkeypatch):
    from grimoire.core.identity import SourceRef
    from grimoire.import_v1.authored_scope import campaign_authored_records
    from v1_fixture import frontmatter

    env, catalog = fixture
    leader = "items:rope, characters:MARA, pcs:winifred"
    group = frontmatter([("leader", leader), ("members", "characters:MARA, pcs:winifred, pcs:winifred, items:rope")],
                        "Harbor watch.")
    write(env.v1, "worlds/saltmarch/groups/watch.md", group)
    write(env.v1, f"{CAMPAIGN}/groups/local-watch.md", group)
    write(env.v1, f"{CAMPAIGN}/detached.json", '["characters/mara"]')
    write(env.v1, "campaigns/other-watch/campaign.md",
          frontmatter([("world", "saltmarch"), ("world_copy", "overlay")]))
    actor_dir = env.v1 / "worlds/saltmarch/characters"
    if (actor_dir / "MARA").exists():
        assert (actor_dir / "MARA").samefile(actor_dir / "mara")
    else:
        # Exercise an insensitive source namespace on hosts with sensitive test folders.
        from grimoire.migrate_v1._fs import Snapshot
        stat = Snapshot._lstat
        def native_alias(snapshot, parts, fd):
            if parts[-2:] == ("characters", "MARA"):
                parts = (*parts[:-1], "mara")
            return stat(snapshot, parts, fd)
        monkeypatch.setattr(Snapshot, "_lstat", native_alias)
    gen = catalog.refresh(env.v1, ARCHIVE)["generation"]
    preview(catalog, gen, campaigns=[CAMPAIGN_ID, "other-watch"], parent_policy="whole").apply()
    env.v1.rename(env.v1.with_name("offline"))

    def actor_slots(cid, rid):
        row = next(r for r in campaign_authored_records(env.store, cid) if r["family"] == "groups" and r["id"] == rid)
        return row, [(r["field"], r["target"]) for r in row["refs"] if r["field"] in ("leader", "members")]

    inherited, detached = actor_slots(CAMPAIGN_ID, "watch")
    assert inherited["inherited"] and detached == [("members", "pcs:winifred")]
    _, ordinary = actor_slots("other-watch", "watch")
    assert ordinary == [("leader", "characters:MARA"), ("members", "characters:MARA"), ("members", "pcs:winifred")]
    local, local_refs = actor_slots(CAMPAIGN_ID, "local-watch")
    assert not local["inherited"] and ("members", "characters:MARA") in local_refs
    for row in [inherited, local]:
        stored = env.store.read(SourceRef.parse(row["ref"])).envelope.payload["v1_record"]
        assert stored["frontmatter"]["leader"] == leader
        assert stored["text"] == group


def test_distinct_native_actor_names_survive_group_detachment_offline(fixture):
    from grimoire.import_v1.authored_scope import campaign_authored_records
    from v1_fixture import frontmatter

    env, catalog = fixture
    other = "\uff4dara"
    actors = env.v1 / "worlds/saltmarch/characters"
    write(env.v1, f"worlds/saltmarch/characters/{other}/character.md", frontmatter([("name", "Another actor")]))
    assert not (actors / other).samefile(actors / "mara")
    write(env.v1, "worlds/saltmarch/groups/native.md", frontmatter([("leader", "characters:mara"),
          ("members", f"characters:mara, characters:{other}")]))
    write(env.v1, f"{CAMPAIGN}/detached.json", f'["characters/{other}"]')
    gen = catalog.refresh(env.v1, ARCHIVE)["generation"]
    preview(catalog, gen, campaigns=[CAMPAIGN_ID]).apply()
    preview(catalog, gen, worlds=["saltmarch"]).apply()
    env.v1.rename(env.v1.with_name("offline"))
    group = next(r for r in campaign_authored_records(env.store, CAMPAIGN_ID) if r["id"] == "native")
    assert [(r["field"], r["target"]) for r in group["refs"]] == [
        ("leader", "characters:mara"), ("members", "characters:mara")]


def test_group_actor_probe_failure_is_pending_in_receipt_and_offline_view(fixture, monkeypatch):
    from grimoire.core.identity import SourceRef
    from grimoire.import_v1 import read_receipts
    from grimoire.import_v1.authored_scope import campaign_authored_records, greeting_evidence
    from grimoire.migrate_v1._fs import Snapshot
    from v1_fixture import frontmatter

    env, catalog = fixture
    raw = Snapshot._lstat
    def denied(snapshot, parts, fd):
        if parts[-2:] == ("characters", "Uncertain"):
            raise PermissionError("synthetic denied identity lookup")
        return raw(snapshot, parts, fd)
    monkeypatch.setattr(Snapshot, "_lstat", denied)
    write(env.v1, "worlds/saltmarch/greetings/wharf.md", "The boat arrives.")
    write(env.v1, f"{CAMPAIGN}/plotmap.json", '{"crossing":{"leads_to":["wharf"]}}')
    write(env.v1, "worlds/saltmarch/groups/review.md",
          frontmatter([("leader", "characters:Uncertain, pcs:winifred"), ("members", "pcs:winifred")]))
    write(env.v1, f"{CAMPAIGN}/detached.json", '["characters/mara"]')
    gen = catalog.refresh(env.v1, ARCHIVE)["generation"]
    plan = preview(catalog, gen, campaigns=[CAMPAIGN_ID], parent_policy="whole")
    plan.apply()
    env.v1.rename(env.v1.with_name("offline"))
    assert not any(r["reason"] == "plotmap_unverified" for r in plan.review()["unresolved"])
    records = campaign_authored_records(env.store, CAMPAIGN_ID)
    greeting = next(r for r in records if r["family"] == "greetings" and r["id"] == "wharf")
    assert not greeting_evidence(env.store, SourceRef.parse(greeting["ref"]), CAMPAIGN_ID)
    row = next(r for r in records if r["id"] == "review")
    assert row["pending_refs"] == [{"field": "leader", "target": "characters:Uncertain", "status": "pending actor identity"}]
    assert [r["field"] for r in row["refs"]] == ["members"]
    for report in (plan.review(), read_receipts(env.store, ARCHIVE).report):
        assert any(r["reason"] == "group_actor_identity_pending" and "groups/review.md leader: characters:Uncertain"
                   in r.get("detail", "") for r in report["unresolved"])


@pytest.mark.parametrize("verification", ["scoped", "full"])
def test_native_alias_only_change_invalidates_saved_group_review(fixture, monkeypatch, verification):
    from grimoire.migrate_v1._fs import Snapshot
    from image_fixtures import handle
    from store_helpers import OWNER
    from v1_fixture import frontmatter

    env, catalog = fixture
    resolved_name = "mara"
    raw = Snapshot._lstat
    def native_alias(snapshot, parts, fd):
        if parts[-2:] == ("characters", "Alias"):
            parts = (*parts[:-1], resolved_name)
        return raw(snapshot, parts, fd)
    monkeypatch.setattr(Snapshot, "_lstat", native_alias)
    write(env.v1, "worlds/saltmarch/groups/probe.md", frontmatter([("members", "characters:Alias")]))
    write(env.v1, f"{CAMPAIGN}/detached.json", '["characters/mara"]')
    gen = catalog.refresh(env.v1, ARCHIVE)["generation"]
    resolved_name = "seraphine"
    with pytest.raises(ImportRefused) as refused:
        catalog.plan(ARCHIVE, gen, {"campaigns": [CAMPAIGN_ID]}, verification=verification, handle=handle(), owner=OWNER)
    assert refused.value.reason == "source_changed"


@pytest.mark.parametrize("owns_header", [False, True])
def test_group_actor_alias_uses_campaign_namespace_when_actor_header_exists(fixture, monkeypatch, owns_header):
    from grimoire.import_v1.authored_scope import campaign_authored_records
    from grimoire.migrate_v1._fs import Snapshot
    from v1_fixture import frontmatter

    env, catalog = fixture
    raw = Snapshot._lstat
    def native_alias(snapshot, parts, fd):
        if parts[-2:] == ("characters", "GroupAlias"):
            parts = (*parts[:-1], "alternate" if parts[0] == "campaigns" else "mara")
        return raw(snapshot, parts, fd)
    monkeypatch.setattr(Snapshot, "_lstat", native_alias)
    write(env.v1, f"{CAMPAIGN}/characters/alternate/" + ("character.md" if owns_header else "notes.md"), "Alternate")
    write(env.v1, f"{CAMPAIGN}/detached.json", '["characters/mara"]')
    write(env.v1, "worlds/saltmarch/groups/namespace.md", frontmatter([("leader", "characters:GroupAlias")]))
    gen = catalog.refresh(env.v1, ARCHIVE)["generation"]
    preview(catalog, gen, campaigns=[CAMPAIGN_ID], parent_policy="whole").apply()
    env.v1.rename(env.v1.with_name("offline"))
    row = next(r for r in campaign_authored_records(env.store, CAMPAIGN_ID) if r["id"] == "namespace")
    assert [r["target"] for r in row["refs"]] == (["characters:GroupAlias"] if owns_header else [])
    assert not row.get("pending_refs")
