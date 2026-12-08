"""Campaign-origin definitions are published only under the reviewed, still-owned scope."""

import json
from dataclasses import replace

import pytest

from grimoire.core.identity import InstanceRef, ScopeRef, SourceRef
from grimoire.import_v1 import Selection, read_receipts
from grimoire.store import RecordEnvelope, StaleWrite
from grimoire.store import jsonfmt
from grimoire.store.layout import address_parts, manifest_parts

from image_fixtures import handle
from import_fixtures import ARCHIVE, CAMPAIGN_ID, MARA_DEFAULT_REF, SALTMARCH, Env
from v1_fixture import CAMPAIGN, SID, card, frontmatter, write


CAST = f"cast:{ARCHIVE}:{CAMPAIGN_ID}"
SELECTION = Selection({"saltmarch": SALTMARCH}, {CAMPAIGN_ID: CAMPAIGN_ID})
ACTOR = f"{CAMPAIGN}/characters/pilot"


@pytest.fixture
def env(tmp_path):
    fixture = Env(tmp_path)
    fixture.plan(SELECTION).apply()
    write(fixture.v1, f"{ACTOR}/character.md", frontmatter([("name", "Pilot"), ("default_version", "default")]))
    write(fixture.v1, f"{ACTOR}/default.json", card("Pilot"))
    fixture.rescan()
    yield fixture
    fixture.store.close()


def test_adding_an_unused_version_requires_its_owning_scope_at_apply(env):
    plan = env.plan(SELECTION)
    assert any(p.startswith("sources/cast/") for p in plan.preview())
    assert not any(p.startswith("campaigns/") for p in plan.preview())
    env.store.root.joinpath(*address_parts(ScopeRef(CAMPAIGN_ID))).unlink()
    before = env.v2()
    with pytest.raises(StaleWrite):
        plan.apply()
    assert env.v2() == before
    assert env.plan(SELECTION).preview() == {}


def test_an_unreadable_owning_scope_cannot_publish_cast(env):
    scope = env.store.read(ScopeRef(CAMPAIGN_ID))
    # The store preserves opaque payloads for new schemas. A marker alone cannot establish a play scope.
    changed = replace(scope.record, payload={"v1_import": scope.record.payload["v1_import"]})
    tx = env.store.transaction()
    tx.put(changed, scope.etag)
    tx.commit(handle())
    review = env.plan(SELECTION).review()
    assert not any(p.startswith("sources/cast/") for p in review["writes"])
    assert any(row["reason"] == "campaign_exists" for row in review["unresolved"])


@pytest.mark.parametrize("when", ["before_preview", "after_preview"])
def test_a_manifestless_source_directory_is_already_occupied(env, when):
    if when == "after_preview":
        plan = env.plan(SELECTION)
        assert any(p.startswith("sources/cast/") for p in plan.preview())
    occupied = env.store.root.joinpath(*manifest_parts(CAST)[:-1], "images", "unclaimed.json")
    occupied.parent.mkdir(parents=True)
    occupied.write_text("{}")
    before = env.v2()
    if when == "before_preview":
        plan = env.plan(SELECTION)
        assert any(r["reason"] == "source_exists" and r["detail"] == CAST for r in plan.review()["unresolved"])
        assert not plan.apply().etags
    else:
        with pytest.raises(StaleWrite):
            plan.apply()
    assert env.v2() == before


def test_all_versions_too_large_leave_no_cast_manifest(env, monkeypatch):
    write(env.v1, f"{ACTOR}/default.json", card("Pilot", {"note": "x" * 100_000}))
    env.rescan()
    monkeypatch.setattr(jsonfmt, "MAX_FILE_BYTES", 80_000)
    plan = env.plan(SELECTION)
    assert any(r["reason"] == "too_large" and r["legacy_id"].endswith("/pilot/default.json")
               for r in plan.review()["unresolved"])
    assert not plan.apply().etags
    assert env.store.check_source(CAST) == "missing_source"


def test_headless_cast_extension_preserves_deleted_links_and_component_history(env):
    write(env.v1, f"{ACTOR}/b.json", card("Pilot B"))
    env.rescan()
    env.plan(SELECTION).apply()
    stored = env.store.read_source(CAST)
    removed, = stored.manifest.links
    tx = env.store.transaction()
    tx.put(replace(stored.manifest, links=(), title="Local cast"), stored.etag)
    tx.commit(handle())
    write(env.v1, f"{ACTOR}/c.json", card("Pilot C"))
    env.rescan()
    env.plan(SELECTION).apply()
    manifest = env.store.read_source(CAST).manifest
    assert manifest.title == "Local cast"
    assert len(manifest.links) == 2 and removed not in manifest.links
    assert len(manifest.heads) == 3
    assert len(read_receipts(env.store, ARCHIVE).report["source_components"][CAST]["links"]) == 3
    assert env.plan(SELECTION).preview() == {}


def test_new_detachment_cannot_bind_an_existing_world_actor_as_the_new_local_definition(env):
    write(env.v1, f"{CAMPAIGN}/detached.json", '["characters/mara"]')
    second = "002--second"
    (env.v1 / CAMPAIGN / "scenes" / f"{second}.md").write_bytes(
        (env.v1 / CAMPAIGN / "scenes" / f"{SID}.md").read_bytes().replace(b"00000001\n", b"00000002\n"))
    appearances = json.loads((env.v1 / CAMPAIGN / "appearances.json").read_bytes())
    for appearance in appearances.values():
        appearance["scenes"].append(second)
        appearance["presence"][second] = appearance["presence"][SID]
    write(env.v1, f"{CAMPAIGN}/appearances.json", json.dumps(appearances))
    env.rescan()
    plan = env.plan(SELECTION)
    actor = InstanceRef(CAMPAIGN_ID, "character", "mara")
    assert not any(row["ref"] == str(actor) for row in plan.review()["mapping"]["actors"])
    assert any(r["reason"] == "cast_not_imported" and r["legacy_id"].endswith(f"/{second}.md")
               for r in plan.review()["unresolved"])
    new = next(s for s in plan.review()["mapping"]["scenes"] if s["legacy_id"].endswith(f"/{second}.md"))
    assert new["history_status"] == "cast_review_required" and new["cast"] == []
    plan.apply()
    assert env.store.read(actor).envelope.derived_from == str(MARA_DEFAULT_REF)


def _mixed_mara(env):
    assert env.store.check_source(CAST) == "missing_source"  # all the original campaign copies matched their worlds
    extra = f"{CAMPAIGN}/characters/mara/off-duty.json"
    write(env.v1, extra, card("Mara off duty"))
    env.rescan()
    return f"v1:{ARCHIVE}:{extra}"


@pytest.mark.parametrize("parent", ["present", "edited_name", "skipped", "removed", "replaced", "unresolvable"])
def test_mixed_versions_link_to_the_selected_native_world_portrayal(env, parent):
    local_legacy = _mixed_mara(env)
    selection = SELECTION
    world = MARA_DEFAULT_REF
    record_path = env.store.root.joinpath(*address_parts(world))
    if parent == "skipped":
        selection = replace(selection, skip=frozenset({f"v1:{ARCHIVE}:worlds/saltmarch/characters/mara/default.json"}))
    elif parent == "removed":
        record_path.unlink()
    elif parent == "unresolvable":
        record_path.with_name("other.json").write_text("{}")  # two revisions without a declared head
    elif parent in ("replaced", "edited_name"):
        # Native source revisions are immutable through the store, but users can edit their canonical files.
        record = json.loads(record_path.read_bytes())
        if parent == "replaced":
            record["payload"]["v1"]["legacy_id"] = f"v1:{ARCHIVE}:worlds/other/characters/mara/default.json"
        else:
            record["name"] = "Locally renamed"
        record_path.write_text(json.dumps(record), encoding="utf-8")
    result = env.plan(selection).apply()
    local = next(SourceRef.parse(row["ref"]) for row in result.review["mapping"]["definitions"]
                 if row["legacy_id"] == local_legacy)
    view = env.store.load()
    assert view.index.resolve(local).ref == local
    links = [(link.subject, link.relation, link.object) for link in view.index.links_for(local)]
    assert links == ([(local, "alternate_portrayal", world)] if parent in ("present", "edited_name") else [])
    assert env.plan(selection).preview() == {}


def test_mixed_link_cannot_publish_if_the_existing_world_revision_stops_resolving(env):
    _mixed_mara(env)
    plan = env.plan(SELECTION)
    manifest = json.loads(plan.preview()["/".join(manifest_parts(CAST))])
    assert any(link["object"] == str(MARA_DEFAULT_REF) for link in manifest["links"])
    record = env.store.root.joinpath(*address_parts(MARA_DEFAULT_REF))
    record.with_name("other.json").write_text("{}")
    before = env.v2()
    with pytest.raises(StaleWrite):
        plan.apply()
    assert env.v2() == before


def test_an_occupied_world_version_and_a_removed_mixed_link_are_preserved(env):
    local_legacy = _mixed_mara(env)
    first = env.plan(SELECTION).apply()
    local = next(row["ref"] for row in first.review["mapping"]["definitions"] if row["legacy_id"] == local_legacy)
    cast = env.store.read_source(CAST)
    link, = cast.manifest.links
    assert (link.subject, link.object) == (local, str(MARA_DEFAULT_REF))
    tx = env.store.transaction()
    tx.put(replace(cast.manifest, links=()), cast.etag)
    occupied = SourceRef(SALTMARCH, "character", "mara.shore").at("custom")
    tx.put(RecordEnvelope(occupied, {"mine": True}, name="Shore"), None)
    tx.commit(handle())
    for root in (CAMPAIGN, "worlds/saltmarch"):
        write(env.v1, f"{root}/characters/mara/shore.json", card("Shore"))
    env.rescan()
    plan = env.plan(SELECTION)
    assert {r["reason"] for r in plan.review()["unresolved"]} >= {"entity_has_revision", "link_not_added"}
    plan.apply()
    assert not env.store.read_source(CAST).manifest.links
    assert env.store.read(occupied).envelope.payload == {"mine": True}
