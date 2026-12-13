"""Campaign group-state coverage from the released reader to the native editor."""
import base64
import io
import json
import shutil
import subprocess
import zipfile
from dataclasses import replace
from pathlib import Path

import pytest
from grimoire.app.appapi import AppApi
from grimoire.core.identity import SourceRef
from grimoire.import_v1.catalog import Catalog
from grimoire.textapi import ApiRefused
from image_fixtures import handle
from import_fixtures import ARCHIVE, CAMPAIGN_ID, MARA_DEFAULT_REF, Env
from scene_fixtures import secure
from store_helpers import OWNER
from test_v1_portrayal_previous_client import run_previous
from test_v1_portrayal_release import run_tagged, tagged  # noqa: F401
from textapi_fixtures import Device
from v1_fixture import CAMPAIGN, frontmatter, write

ARGS = {"campaign": CAMPAIGN_ID, "audience": "director"}
INHERITED = f"{CAMPAIGN}/groups/tide-wardens/state.md"
LOCAL = f"{CAMPAIGN}/groups/inkkeepers/state.md"
ORPHAN = f"{CAMPAIGN}/groups/missing/state.md"
RAW = (b"---\r\nupdated: 2026-02-01T10:20:30Z\r\n---\r\n## Goals\r\nAn obsolete goal.\r\n"
       b"## goals\r\nKeep the sea gate closed.\r\n## Resources\r\nOne ship.\r\n"
       b"## Whatever\r\nRemains under resources.\r\n## Public perception\r\nHelpful.\r\n"
       b"## Secrets\r\nSynthetic secret canary.\r\n")


def add_groups(source):
    write(source, INHERITED, RAW)
    write(source, LOCAL, b"Legacy prose.\n## Secrets\nStill Goals.\n")
    write(source, ORPHAN, b"A non-resolving group's data.")
    write(source, "worlds/saltmarch/groups/inkkeepers.md", frontmatter([("name", "World inkkeepers")]))
    write(source, f"{CAMPAIGN}/groups/inkkeepers.md", frontmatter([("name", "Campaign inkkeepers")]))
    write(source, f"{CAMPAIGN}/groups/blank.md", frontmatter([("name", "Empty group state")]))
    write(source, f"{CAMPAIGN}/groups/blank/state.md", b"")
    write(source, "worlds/saltmarch/groups/missing.md", frontmatter([("name", "Hidden group")]))
    write(source, f"{CAMPAIGN}/deleted.json", json.dumps(["groups/missing"]))
    write(source, f"{CAMPAIGN}/detached.json", json.dumps(["groups/inkkeepers"]))
    write(source, "worlds/saltmarch/groups/tide-wardens/state.md", b"No world state inheritance.")


def group_fixture(tmp_path, expected_reader=None):
    env = Env(tmp_path)
    try:
        add_groups(env.v1)
        expected = expected_reader(env) if expected_reader else None
        catalog = Catalog(env.store, home=env.home, environ={})
        generation = catalog.refresh(env.v1, ARCHIVE)["generation"]
        proposal = catalog.plan(ARCHIVE, generation, {"whole_library": True}, handle=handle(), owner=OWNER)
        env.v1.rename(tmp_path / "offline")
        result = proposal.apply()
        root = env.store.root
    finally:
        env.store.close()
    secure(root)
    return root, result.review, expected


def test_group_editor_matches_released_readers_and_honors_overlay_precedence(tagged, tmp_path):  # noqa: F811
    def released(env):
        return run_tagged(tagged, env, """
import json, sys
from grimoire.store import entities, groupstate, overlay
from pathlib import Path
cid = sys.argv[2]
root = Path(sys.argv[1]) / 'campaigns' / cid
results = {}
for gid in ('tide-wardens', 'inkkeepers', 'blank', 'missing'):
    try:
        group = overlay.read_entity(cid, 'groups', gid)
    except entities.EntityNotFound:
        continue
    results[gid] = groupstate.read_state(root, gid)
print(json.dumps(results))
""")

    root, review, expected = group_fixture(tmp_path, released)
    assert set(expected) == {"tide-wardens", "inkkeepers", "blank"}
    with Device(root) as device:
        app = AppApi(device.api)
        listed = {row["id"]: row for row in app.call("chronicle.group_states", ARGS)["groups"]}
        assert set(listed) == set(expected)
        assert listed["inkkeepers"]["name"] == "Campaign inkkeepers"
        for group, fields in expected.items():
            opened = app.call("chronicle.group_state", {**ARGS, "group": listed[group]["ref"]})
            assert {name: opened[name] for name in fields} == fields
        operations = review["file_coverage"][INHERITED]["uses"]
        assert any(row["operation"] == "read_group_state" and row["status"] == "planned" for row in operations)
        assert any(row["operation"] == "use_group_state_in_play" and row["status"] == "pending" for row in operations)
        outstanding = next(row for row in review["not_imported"] if row["legacy_id"].endswith(INHERITED))
        assert outstanding["reason"] == "group_state_consumers_pending" and "undo_group_state" in outstanding["gates"]
        assert review["scope_history"]["campaigns"][CAMPAIGN_ID]["status"] == "reviewed_with_omissions"
        original = next(r for r in review["mapping"]["portrayal_sidecars"] if r["legacy_id"].endswith(ORPHAN))
        assert original["status"] == "unattached"
        retained = app.call("sources.guidance_original", {"legacy_id": original["legacy_id"], "ref": original["ref"]})
        assert base64.b64decode(retained["bytes"]) == b"A non-resolving group's data."


def test_edit_keeps_exact_original_and_uses_owner_director_api(tmp_path):
    root, _, _ = group_fixture(tmp_path)
    with Device(root) as device:
        app = AppApi(device.api)
        option = next(r for r in app.call("chronicle.group_states", ARGS)["groups"] if r["id"] == "tide-wardens")
        args = {**ARGS, "group": option["ref"]}
        before = app.call("chronicle.group_state", args)
        assert base64.b64decode(before["original"]) == RAW
        fields = {key: before[key] for key in ("goals", "resources", "focus", "public_perception", "secrets")}
        requested = {**args, **fields, "goals": "## Secrets\nStill in the goals field.", "expected": before["etag"]}
        edited = app.call("chronicle.save_group_state", requested)
        assert edited["goals"] == requested["goals"] and edited["secrets"] == before["secrets"]
        assert base64.b64decode(edited["original"]) == RAW and edited["etag"] != before["etag"]
        with pytest.raises(ApiRefused, match="changed"):
            app.call("chronicle.save_group_state", requested)
        for audience in ("table", "actor"):
            with pytest.raises(ApiRefused):
                app.call("chronicle.group_state", {**args, "audience": audience})
        with pytest.raises(ApiRefused):
            app.call("sources.guidance", {"ref": str(MARA_DEFAULT_REF), "campaign": CAMPAIGN_ID, "field": "group_state"})
        with pytest.raises(ApiRefused, match="supported portrayal field"):
            app.call("sources.save_guidance", {"ref": str(MARA_DEFAULT_REF), "campaign": CAMPAIGN_ID,
                                               "field": "group_state", "expected": None, "text": "Wrong surface"})


def test_case_variant_and_malformed_originals_stay_available_without_native_binding(tmp_path, tagged):  # noqa: F811
    from grimoire.import_v1.portrayal_sidecars import reviewed_original

    env = Env(tmp_path)
    alias = INHERITED.replace("tide-wardens/state.md", "TIDE-WARDENS/STATE.md")
    try:
        write(env.v1, alias, RAW)
        write(env.v1, LOCAL, b"\xff")
        seen = run_tagged(tagged, env, """
import json, sys
from pathlib import Path
from grimoire.store import groupstate
root = Path(sys.argv[1]) / 'campaigns' / sys.argv[2]
path = root / 'groups' / 'TIDE-WARDENS' / 'STATE.md'
nominal = groupstate.state_path(root, 'tide-wardens')
print(json.dumps({'same_file': nominal.exists() and nominal.samefile(path),
                  'value': groupstate.read_state(root, 'tide-wardens')}))
""")
        assert seen["same_file"] == bool(seen["value"])
        if seen["same_file"]:
            assert seen["value"]["goals"] == "Keep the sea gate closed."
        catalog = Catalog(env.store, home=env.home, environ={})
        generation = catalog.refresh(env.v1, ARCHIVE)["generation"]
        result = catalog.plan(ARCHIVE, generation, {"whole_library": True}, handle=handle(), owner=OWNER).apply()
        rows = {row["legacy_id"].rsplit(":", 1)[-1]: row for row in result.review["mapping"]["portrayal_sidecars"]}
        assert rows[alias]["reason"] == "group_state_case_unverified"
        assert rows[LOCAL]["status"] == "malformed"
        for path, raw in ((alias, RAW), (LOCAL, b"\xff")):
            recorded = rows[path]
            original = reviewed_original(env.store, OWNER, recorded["legacy_id"], SourceRef.parse(recorded["ref"]))
            assert original["path"] == path and base64.b64decode(original["bytes"]) == raw
            assert "group" not in recorded
    finally:
        env.store.close()


def test_case_distinct_group_paths_have_separate_inventory_evidence(tmp_path):
    env = Env(tmp_path)
    try:
        write(env.v1, INHERITED, RAW)
        variants = (INHERITED.replace("tide-wardens/", "TIDE-WARDENS/"), INHERITED.replace("state.md", "STATE.md"))
        distinct = [path for path in variants if not (env.v1 / path).exists()]
        for index, path in enumerate(distinct):
            write(env.v1, path, f"Case-distinct original {index}")
        manifest = env.rescan()
        found = {row["path"]: row["sha256"] for row in manifest["entries"] if row["family"] == "campaign_group_state"}
        assert set(found) == {INHERITED, *distinct}
        assert len(set(found.values())) == len(found)
        if distinct:
            assert any(row["code"] == "case_collision" for row in manifest["findings"])
    finally:
        env.store.close()


def test_previous_integrated_reader_hides_group_fields_from_generic_sources(tmp_path):
    from grimoire.import_v1._map import ImportRefused
    from grimoire.store import LibraryStore

    env = Env(tmp_path)
    try:
        add_groups(env.v1)
        store = env.store.root
    finally:
        env.store.close()
    old = tmp_path / "previous"
    old.mkdir()
    tree = Path(__file__).resolve().parents[2]
    if subprocess.run(["git", "cat-file", "-e", "afca66608^{commit}"], cwd=tree, capture_output=True, check=False).returncode:
        pytest.skip("Previous integrated V2 commit is unavailable in this checkout.")
    archive = subprocess.check_output(["git", "archive", "--format=zip", "afca66608", "--", "backend/src/grimoire"], cwd=tree)
    with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
        bundle.extractall(old)
    prior = run_previous(old, env, """
import json, sys
from pathlib import Path
from grimoire.import_v1.catalog import Catalog
from grimoire.store import LibraryStore
from image_fixtures import handle
from store_helpers import OWNER
root, home, source, archive = sys.argv[1:]
with LibraryStore.open(Path(root)) as store:
    catalog = Catalog(store, home=Path(home), environ={})
    generation = catalog.refresh(Path(source), archive)['generation']
    result = catalog.plan(archive, generation, {'whole_library': True}, handle=handle(), owner=OWNER).apply().review
    print(json.dumps({'generation': generation, 'group_loss': any(
        row['what'] == 'record_state' and row['path'].endswith('tide-wardens/state.md') for row in result['losses'])}))
""", store, env.home, env.v1, ARCHIVE)
    assert prior["group_loss"]
    with LibraryStore.open(store) as library:
        catalog = Catalog(library, home=env.home, environ={})
        selection = {"whole_library": True}
        with pytest.raises(ImportRefused) as stale:
            catalog.plan(ARCHIVE, prior["generation"], selection, handle=handle(), owner=OWNER)
        assert stale.value.reason == "source_changed"
        generation = catalog.refresh(env.v1, ARCHIVE, expected_generation=prior["generation"])["generation"]
        report = catalog.plan(ARCHIVE, generation, selection, handle=handle(), owner=OWNER).apply().review
        item = next(row for row in report["mapping"]["portrayal_sidecars"] if row["legacy_id"].endswith(INHERITED))
        assert item["group"] and item["status"] == "available"
    secure(store)
    shown = run_previous(old, env, """
import json, sys
from pathlib import Path
from grimoire.app.appapi import AppApi
from grimoire.core.identity import SourceRef
from grimoire.import_v1 import read_receipts
from grimoire.textapi.errors import ApiRefused
from textapi_fixtures import Device
root, archive, legacy, ref = sys.argv[1:]
with Device(Path(root)) as device:
    app = AppApi(device.api)
    receipt = read_receipts(device.table.store, archive)
    reasons = []
    for operation, args in [('sources.read', {'ref': ref}),
                            ('sources.guidance_original', {'legacy_id': legacy, 'ref': ref}),
                            ('chronicle.group_states', {})]:
        try:
            app.call(operation, args)
        except ApiRefused as error:
            reasons.append(error.reason)
    listed = app.call('sources.catalog', {})
    source = SourceRef.parse(ref).source
    print(json.dumps({'runs': receipt.run, 'refused': reasons,
                      'listed': any(row['source'] == source for row in listed['sources'])}))
""", store, ARCHIVE, item["legacy_id"], item["ref"])
    assert shown == {"runs": 2, "refused": ["guidance_only", "guidance_unavailable", "unknown_op"], "listed": False}


def test_group_state_reimport_detects_change_and_preserves_prior_bytes(tmp_path):
    from grimoire.import_v1._map import ImportRefused
    from grimoire.import_v1.group_state import LABELS, directory, view

    env = Env(tmp_path)
    try:
        add_groups(env.v1)
        catalog = Catalog(env.store, home=env.home, environ={})
        whole = {"whole_library": True}
        generation = catalog.refresh(env.v1, ARCHIVE)["generation"]
        catalog.plan(ARCHIVE, generation, whole, handle=handle(), owner=OWNER).apply()
        unchanged = catalog.plan(ARCHIVE, generation, whole, handle=handle(), owner=OWNER).apply()
        assert unchanged.review["writes"] == []
        group = next(r for r in directory(env.store, OWNER, CAMPAIGN_ID) if r["id"] == "tide-wardens")
        pin = SourceRef.parse(group["ref"])
        before = view(env.store, None, OWNER, CAMPAIGN_ID, pin)
        edited = {key: before[key] for key in LABELS}
        view(env.store, handle(), OWNER, CAMPAIGN_ID, pin, edit=(before["etag"], {**edited, "goals": "Edited in V2."}))
        write(env.v1, INHERITED, b"A changed V1 goal.")
        with pytest.raises(ImportRefused) as refused:
            catalog.plan(ARCHIVE, generation, whole, handle=handle(), owner=OWNER)
        assert refused.value.reason == "source_changed"
        generation = catalog.refresh(env.v1, ARCHIVE, expected_generation=generation)["generation"]
        changed = catalog.plan(ARCHIVE, generation, whole, handle=handle(), owner=OWNER).apply()
        assert any(row["legacy_id"].endswith(INHERITED) for row in changed.review["unresolved"])
        state = view(env.store, None, OWNER, CAMPAIGN_ID, pin)
        assert state["goals"] == "Edited in V2." and base64.b64decode(state["original"]) == RAW
    finally:
        env.store.close()


def test_preview_does_not_claim_a_deleted_group_is_editable(tmp_path):
    from grimoire.import_v1.group_state import directory
    from grimoire.import_v1.portrayal_sidecars import reviewed_original

    env = Env(tmp_path)
    try:
        add_groups(env.v1)
        catalog = Catalog(env.store, home=env.home, environ={})
        generation = catalog.refresh(env.v1, ARCHIVE)["generation"]
        selection = {"whole_library": True}
        reviewed = catalog.plan(ARCHIVE, generation, selection, handle=handle(), owner=OWNER).apply().review
        group = next(row for row in reviewed["mapping"]["portrayal_sidecars"] if row["legacy_id"].endswith(INHERITED))
        ref = SourceRef.parse(group["group"])
        source = env.store.read_source(ref.source)
        heads = dict(source.manifest.heads)
        del heads[f"{ref.kind}/{ref.entity_id}"]
        tx = env.store.transaction()
        tx.put(replace(source.manifest, heads=heads), source.etag)
        tx.commit(handle())

        preview = catalog.plan(ARCHIVE, generation, selection, handle=handle(), owner=OWNER).apply().review
        uses = {row["operation"]: row for row in preview["file_coverage"][INHERITED]["uses"]}
        assert uses["read_group_state"]["status"] == uses["edit_group_state"]["status"] == "pending"
        assert all(row["id"] != "tide-wardens" for row in directory(env.store, OWNER, CAMPAIGN_ID))
        original = reviewed_original(env.store, OWNER, group["legacy_id"], SourceRef.parse(group["ref"]))
        assert base64.b64decode(original["bytes"]) == RAW
    finally:
        env.store.close()


def test_direct_importer_supports_its_implicit_world_group_head(tmp_path):
    from grimoire.import_v1.group_state import directory, view

    env = Env(tmp_path)
    try:
        add_groups(env.v1)
        env.rescan()
        env.plan().apply()
        group = next(row for row in directory(env.store, OWNER, CAMPAIGN_ID) if row["id"] == "tide-wardens")
        state = view(env.store, None, OWNER, CAMPAIGN_ID, SourceRef.parse(group["ref"]))
        assert base64.b64decode(state["original"]) == RAW
    finally:
        env.store.close()


@pytest.mark.parametrize("removed", ("manifest head", "edited revision"))
def test_reimport_preserves_the_owners_removal_of_the_group_state_head(tmp_path, removed):
    from grimoire.import_v1.group_state import LABELS, directory, view
    from grimoire.store.layout import definition_parts

    env = Env(tmp_path)
    try:
        add_groups(env.v1)
        catalog = Catalog(env.store, home=env.home, environ={})
        generation = catalog.refresh(env.v1, ARCHIVE)["generation"]
        selection = {"whole_library": True}
        first = catalog.plan(ARCHIVE, generation, selection, handle=handle(), owner=OWNER).apply().review
        captured = next(row for row in first["mapping"]["portrayal_sidecars"] if row["legacy_id"].endswith(INHERITED))
        ref = SourceRef.parse(captured["ref"])
        source = env.store.read_source(ref.source)
        if removed == "manifest head":
            tx = env.store.transaction()
            tx.put(replace(source.manifest, heads={}), source.etag)
            tx.commit(handle())
        else:
            row = next(r for r in directory(env.store, OWNER, CAMPAIGN_ID) if r["id"] == "tide-wardens")
            group = SourceRef.parse(row["ref"])
            initial = view(env.store, None, OWNER, CAMPAIGN_ID, group)
            fields = {key: initial[key] for key in LABELS}
            view(env.store, handle(), OWNER, CAMPAIGN_ID, group,
                 edit=(initial["etag"], {**fields, "goals": "Edited before loss of the revision."}))
            edited = env.store.read_source(ref.source).manifest.heads["guidance/current"]
            revision_file = env.store.root.joinpath(*definition_parts(ref.at(edited)))
            revision_file.unlink()
        report = catalog.plan(ARCHIVE, generation, selection, handle=handle(), owner=OWNER).apply().review
        heads = env.store.read_source(ref.source).manifest.heads
        if removed == "manifest head":
            assert "guidance/current" not in heads
        else:
            assert heads["guidance/current"] == edited and not revision_file.exists()
        uses = {row["operation"]: row for row in report["file_coverage"][INHERITED]["uses"]}
        assert uses["read_group_state"]["status"] == uses["edit_group_state"]["status"] == "pending"
    finally:
        env.store.close()


def test_same_world_group_has_independent_state_in_each_selected_campaign(tmp_path):
    from grimoire.import_v1.group_state import directory, view
    from grimoire.import_v1.portrayal_sidecars import reviewed_original

    env = Env(tmp_path)
    try:
        add_groups(env.v1)
        shutil.copytree(env.v1 / CAMPAIGN, env.v1 / "campaigns/sibling")
        write(env.v1, INHERITED.replace(CAMPAIGN, "campaigns/sibling"), b"A different campaign's goal.")
        catalog = Catalog(env.store, home=env.home, environ={})
        generation = catalog.refresh(env.v1, ARCHIVE)["generation"]
        chosen = {"campaigns": [CAMPAIGN_ID], "worlds": ["saltmarch"]}
        first = catalog.plan(ARCHIVE, generation, chosen, handle=handle(), owner=OWNER).apply().review
        assert all("campaigns/sibling/" not in row["legacy_id"] for row in first["mapping"]["portrayal_sidecars"])
        catalog.plan(ARCHIVE, generation, {"campaigns": ["sibling"]}, handle=handle(), owner=OWNER).apply()
        original = next(r for r in directory(env.store, OWNER, CAMPAIGN_ID) if r["id"] == "tide-wardens")
        sibling = next(r for r in directory(env.store, OWNER, "sibling") if r["id"] == "tide-wardens")
        ref = SourceRef.parse(original["ref"])
        assert original["ref"] == sibling["ref"]
        assert view(env.store, None, OWNER, CAMPAIGN_ID, ref)["goals"] == "Keep the sea gate closed."
        assert view(env.store, None, OWNER, "sibling", ref)["goals"] == "A different campaign's goal."
        pin = next(row for row in first["mapping"]["portrayal_sidecars"] if row["legacy_id"].endswith(INHERITED))
        with pytest.raises(ApiRefused):
            reviewed_original(env.store, "unrelated-owner", pin["legacy_id"], SourceRef.parse(pin["ref"]))
    finally:
        env.store.close()


def test_local_rules_sample_keeps_inherited_group_state_pending(tmp_path):
    from grimoire.cards import ENTITY_SCHEMA
    from grimoire.core.entity import EntityDefinition
    from grimoire.core.entity_codec import definition_to_payload
    from grimoire.core.facets import FacetSet
    from grimoire.core.identity import ScopeRef
    from grimoire.import_v1.group_state import directory
    from grimoire.store import RecordEnvelope, SourceManifest

    env = Env(tmp_path)
    try:
        add_groups(env.v1)
        catalog = Catalog(env.store, home=env.home, environ={})
        generation = catalog.refresh(env.v1, ARCHIVE)["generation"]
        selection = {"whole_library": True}
        catalog.plan(ARCHIVE, generation, selection, handle=handle(), owner=OWNER).apply()
        sample = f"samples:{ARCHIVE}:{CAMPAIGN_ID}"
        scope, holder = str(ScopeRef(CAMPAIGN_ID)), "tide-wardens"
        ref = SourceRef(sample, "organization", holder, "r1")
        payload = definition_to_payload(EntityDefinition(ref, "Native group", "individual", FacetSet(()), ""))
        payload["rules_sample"] = {"family": "groups", "scope": scope, "id": holder}
        manifest = SourceManifest(sample, OWNER, "Campaign samples", heads={f"organization/{holder}": "r1"},
                                  extra={"sample_scope": scope, "rules_samples": {f"organization/{holder}": scope}})
        tx = env.store.transaction()
        tx.put(manifest, None)
        tx.put(RecordEnvelope(ref, payload, name="Native group", owner=OWNER, extra={"schema": ENTITY_SCHEMA}), None)
        tx.commit(handle())
        assert all(row["id"] != holder for row in directory(env.store, OWNER, CAMPAIGN_ID))
        report = catalog.plan(ARCHIVE, generation, selection, handle=handle(), owner=OWNER).apply().review
        uses = {row["operation"]: row for row in report["file_coverage"][INHERITED]["uses"]}
        assert uses["read_group_state"]["status"] == "pending" and uses["read_original"]["status"] == "planned"
    finally:
        env.store.close()
