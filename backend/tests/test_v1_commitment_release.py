"""Compare the released physical ledger to native V2 Director history."""
from contextlib import closing, contextmanager
from base64 import b64decode
from dataclasses import replace
from hashlib import sha256
import json
import re
from pathlib import Path

import pytest

from grimoire.app.appapi import AppApi
from grimoire.calendars import CALENDAR_KEY
from grimoire.commitments import Commitment
from grimoire.commitmentstore import CommitmentLibrary
from grimoire.core import Event, Moment
from grimoire.core.identity import ScopeRef, SourceRef
from grimoire.evidencestore import EvidenceLibrary
from grimoire.import_v1 import ImportRefused, Selection, plan_import, read_receipts
from grimoire.import_v1.catalog import Catalog
from grimoire.import_v1.commitment_archive import address, coordinates, lineage_address, manifest_path
from grimoire.scene_material import SourceFile, file_descriptors
from grimoire.store import LibraryStore, PendingRecovery, StaleWrite
from grimoire.store.layout import definition_parts
from grimoire.textapi import ApiRefused
from image_fixtures import handle
from import_fixtures import ARCHIVE, CAMPAIGN_ID, Env
from scene_fixtures import MARA, V1_CHAT, WINIFRED, say, secure
from review_fixtures import Desk, secured
from store_helpers import OWNER
from test_v1_catalog_browser import browser, page_at, serve  # noqa: F401
from test_v1_play_state_wire import prompts, scenario
from test_v1_portrayal_release import run_tagged, tagged  # noqa: F401
from textapi_fixtures import DESKTOP, Device, pair_devices, phone_library, serving
from v1_fixture import CAMPAIGN, SID, tree_digest, write


DIRECTOR = {"campaign": CAMPAIGN_ID, "audience": "director"}
COMMITMENTS = f"{CAMPAIGN}/commitments.json"


def _released_ledger(tagged, env):
    return run_tagged(tagged, env, """
import json, sys
from grimoire.store import commitments
from grimoire.store.continuity import doc, effective

cid = sys.argv[2]
sid = "001--the-tide-comes-in"
commitments.set_movement(cid, "oath", "A lantern for the quay", "promise", "open",
                         "by nightfall", "The bell keeper agreed.", sid)
commitments.set_movement(cid, "oath", "", "promise", "open", None, "", "003--no-beat")
keep = commitments.get(cid, "oath")
assert keep["title"] == "A lantern for the quay" and keep["due"] == "by nightfall" and len(keep["beats"]) == 1
commitments.set_movement(cid, "oath", "", "promise", "open", "", "", "003--no-beat")
commitments.set_movement(cid, "Oath", "The other bell", "promise", "open", None, "A witness arrived.", "003--no-beat")
commitments.set_movement(cid, "warning", "A threat in the fog", "threat", "broken",
                         "by the third tide", "The guard hesitated.", sid)
commitments.set_movement(cid, "omen", "Clouds over the pier", "foreshadowing", "fulfilled",
                         None, "The first rain.", sid)
commitments.restore(cid, "omen", {**commitments.get(cid, "omen"), "status": " Fulfilled ", "beats": [
    {"scene": sid, "text": "The first rain."}, None]})
commitments.restore(cid, "blank", {"title": " ", "kind": {}, "status": [], "due": 23, "last_scene": " 002--after "})
doc.put_alias(cid, "commitment:oath", {"to": "commitment:Oath", "created": "", "source": "manual", "note": ""})
print(json.dumps({"all": commitments.open_commitments(cid, include_resolved=True),
                  "open": commitments.open_commitments(cid), "effective": effective.commitments(cid),
                  "oath": commitments.get(cid, "oath")}))
""")


def test_native_time_panel_uses_the_released_physical_ledger_after_v1_goes_offline(tmp_path, tagged):
    env = Env(tmp_path)
    with closing(env.store):
        expected = _released_ledger(tagged, env)
        assert [row["id"] for row in expected["open"]] == ["blank", "Oath", "oath"]
        assert "oath" not in [row["id"] for row in expected["effective"]]
        assert expected["oath"]["due"] == "" and expected["oath"]["last_scene"] == "003--no-beat"
        env.rescan()
        before = tree_digest(env.v1)
        plan = env.plan()
        offline = env.v1.rename(tmp_path / "offline")
        plan.apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        for include, key in ((False, "open"), (True, "all")):
            found = app.call("time.imported_commitments", {**DIRECTOR, "include_resolved": include})
            assert [row["original"] for row in found["rows"]] == expected[key]
        with pytest.raises(ApiRefused, match="director"):
            app.call("time.imported_commitments", {**DIRECTOR, "audience": "table"})
    assert tree_digest(offline) == before


def _rows(api, edition=None):
    result = api.call("time.imported_commitments", {**DIRECTOR, "include_resolved": True, "edition": edition})
    return {row["id"]: row for row in result["rows"]}, result["editions"]


def _review(api, identity="oath"):
    return api.call("time.imported_commitment_review", {**DIRECTOR, "id": identity})


def _commit(api, operation, identity="oath", **fields):
    review = _review(api, identity)
    args = {**DIRECTOR, "id": identity, "operation": operation, "expected": review["expected"], "fields": fields}
    plan = api.call("time.imported_commitment_plan", args)
    assert plan["files"]
    return api.call("time.imported_commitment_apply", {**DIRECTOR, "id": identity,
                                                       "proposal": plan["proposal"], "digest": plan["digest"]})



def test_imported_commitment_scope_and_private_rows_share_one_read_during_sync(tmp_path, tagged, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from grimoire.app.adapters.time import imported_commitments
    from textapi_fixtures import PHONE

    env = Env(tmp_path)
    with closing(env.store):
        previous = _released_ledger(tagged, env)["oath"]["title"]
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    phone = phone_library(tmp_path / "phone")
    pair_devices(root, phone)
    scope = ScopeRef(CAMPAIGN_ID)
    incoming_title = "The private title arriving with the detached origin."
    with Device(root, runtime=False) as desktop, serving(desktop) as desktop_peer:
        with Device(phone, peers={DESKTOP: desktop_peer.address}, runtime=False) as receiver, serving(receiver) as phone_peer:
            assert receiver("sync", peer=DESKTOP)["status"] == "synced"
            receiver_api = AppApi(receiver.api)
            assert _rows(receiver_api)[0]["oath"]["current"]["title"] == previous
            _commit(AppApi(desktop.api), "correct", title=incoming_title)
            store = desktop.api.store
            record = store.read(scope)
            payload = dict(record.record.payload)
            del payload["v1_import"]
            tx = store.transaction()
            tx.put(replace(record.record, payload=payload), record.etag)
            tx.commit(desktop.table.owner)
            desktop.api.peers[PHONE] = phone_peer.address

            local = receiver.api.store
            coordinates_for = imported_commitments._coordinates
            observed = []

            def can_accept_write():
                available = local.lock.acquire(blocking=False)
                if available:
                    local.lock.release()
                return available

            with ThreadPoolExecutor(max_workers=1) as writer:
                def check_coordinates(ctx, args):
                    result = coordinates_for(ctx, args)
                    if ctx.store is local:
                        unlocked = writer.submit(can_accept_write).result(timeout=10)
                        observed.append(unlocked)
                        if unlocked:
                            assert desktop("sync", peer=PHONE)["status"] == "synced"
                    return result

                with monkeypatch.context() as patch:
                    patch.setattr(imported_commitments, "_coordinates", check_coordinates)
                    before = _rows(receiver_api)[0]
            assert before["oath"]["current"]["title"] == previous
            assert observed == [False]
            assert desktop("sync", peer=PHONE)["status"] == "synced"
            assert "v1_import" not in local.read(scope).record.payload
            assert _rows(receiver_api)[0] == {}



@pytest.mark.parametrize("archive", (ARCHIVE, "cmt"))
def test_general_sources_cannot_bypass_commitment_history_scope(tmp_path, tagged, archive):
    env = Env(tmp_path)
    with closing(env.store):
        _released_ledger(tagged, env)
        exact = (env.v1 / COMMITMENTS).read_bytes()
        write(env.v1, "modules/signal/module.md", "---\nname: Signal rules\n---\n")
        write(env.v1, "modules/signal/sheets.json", "{}")
        catalog = Catalog(env.store, home=env.home, environ={})
        reviewed = catalog.refresh(env.v1, archive)
        catalog.plan(archive, reviewed["generation"], {"whole_library": True}, handle=handle(), owner=OWNER).apply()
        root = env.store.root
        env.v1.rename(tmp_path / "offline")
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        scope = ScopeRef(CAMPAIGN_ID)
        corrected = "Private title visible only in the verified Time panel."
        _commit(api, "correct", title=corrected)
        assert _rows(api)[0]["oath"]["current"]["title"] == corrected
        idx = address(coordinates(archive, str(scope), CAMPAIGN_ID))
        store = device.api.store
        manifest = store.read_source(idx.source).manifest
        key, = [key for key in manifest.heads if key.startswith("correction/")]
        kind, identity = key.split("/")
        ref = SourceRef(idx.source, kind, identity, manifest.heads[key])
        original, = api.call("time.imported_commitment_original", DIRECTOR)["files"]
        assert b64decode(api.call("time.imported_commitment_original", {**DIRECTOR, **original})["data"]) == exact
        record = store.read(scope)
        fields = dict(record.record.payload)
        del fields["v1_import"]
        tx = store.transaction()
        tx.put(replace(record.record, payload=fields), record.etag)
        tx.commit(device.table.owner)
        assert _rows(api)[0] == {}
        with pytest.raises(ApiRefused) as rejected:
            api.call("sources.read", {"ref": str(ref)})
        assert rejected.value.reason == "history_attachment"
        assert api.call("sources.catalog", {"source": idx.source})["entries"] == []
        pack, = api.call("sources.catalog", {"source": f"import:{archive}:mechanics", "kind": "rules-pack"})["entries"]
        details = api.call("sources.read", {"ref": pack["ref"]})
        assert details["kind"] == "rules-pack"
        assert SourceRef.parse(details["ref"]).unpinned() == SourceRef.parse(pack["ref"]).unpinned()



def test_commitment_edits_and_reimport_keep_the_native_source_title(tmp_path, tagged):
    env = Env(tmp_path)
    with closing(env.store):
        _released_ledger(tagged, env)
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        store = device.api.store
        origin = address(coordinates(ARCHIVE, str(ScopeRef(CAMPAIGN_ID)), CAMPAIGN_ID)).source
        first = "Owner's label for commitments"
        app.call("sources.rename_source", {"source": origin, "title": first, "expected": store.read_source(origin).etag})
        _commit(app, "correct", title="A corrected promise")
        assert store.read_source(origin).manifest.title == first
        second = "Tabletop commitment history"
        app.call("sources.rename_source", {"source": origin, "title": second, "expected": store.read_source(origin).etag})
        _transfer(device, env).apply()
        assert store.read_source(origin).manifest.title == second
        assert _rows(app)[0]["oath"]["current"]["title"] == "A corrected promise"


def _transfer(device, env):
    env.rescan()
    return plan_import(device.api.store, env.v1, env.manifest, handle=device.table.owner, owner=OWNER,
                       selection=Selection.proposed(env.manifest), home=env.home, environ={})


def test_reviewed_source_revisions_preserve_field_overlays_and_do_not_reuse_lifetimes(tmp_path, tagged, monkeypatch):
    env = Env(tmp_path)

    @contextmanager
    def source_unchanged():
        before = tree_digest(env.v1)
        yield
        assert tree_digest(env.v1) == before

    with closing(env.store):
        _released_ledger(tagged, env)
        raw = (env.v1 / COMMITMENTS).read_bytes()
        source = json.loads(raw)
        env.rescan()
        with source_unchanged():
            env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        initial, versions = _rows(api)
        old_id = initial["oath"]["lifetime"]
        first = versions[0]["edition"]
        chosen = _review(api)["expected"]
        staged = api.call("time.imported_commitment_plan", {
            **DIRECTOR, "id": "oath", "operation": "correct", "expected": chosen, "fields": {"due": "an old decision"},
        })
        stale = {**DIRECTOR, "id": "oath", "proposal": staged["proposal"], "digest": staged["digest"]}
        with source_unchanged(), pytest.raises(ApiRefused, match="exact reviewed"):
            api.call("time.imported_commitment_apply", {**stale, "fields": {"due": "an unreviewed decision"}})
        with source_unchanged():
            _commit(api, "correct", title="The keeper's agreement")
        with source_unchanged(), pytest.raises(ApiRefused, match="changed"):
            api.call("time.imported_commitment_apply", stale)
        assert _rows(api)[0]["Oath"]["current"]["title"] == "The other bell"
        source["oath"].update(due="the next flood", status="expired",
                              beats=[{"scene": "003--no-beat", "text": "The last call passed."}])
        write(env.v1, COMMITMENTS, json.dumps(source))
        with source_unchanged():
            _transfer(device, env).apply()
        pending = _review(api)
        assert pending["allowed"] == ["continue_lifetime"] and pending["current"]["current"]["due"] == ""
        assert pending["pending"]["original"]["due"] == "the next flood"
        with source_unchanged():
            _commit(api, "continue_lifetime")
        current = _rows(api)[0]["oath"]["current"]
        assert (current["title"], current["due"], current["status"], current["latest_beat"]) == (
            "The keeper's agreement", "the next flood", "expired", "The last call passed.",
        )
        with source_unchanged():
            _commit(api, "correct", due="")
        source["oath"]["due"] = "the ninth tide"
        write(env.v1, COMMITMENTS, json.dumps(source))
        with source_unchanged():
            _transfer(device, env).apply()
        with source_unchanged():
            _commit(api, "continue_lifetime")
        assert _rows(api)[0]["oath"]["current"]["due"] == ""
        del source["oath"]
        write(env.v1, COMMITMENTS, json.dumps(source))
        with source_unchanged():
            _transfer(device, env).apply()
        assert "oath" not in _rows(api)[0]
        source["oath"] = json.loads(raw)["oath"]
        source["blank"]["title"] = "The newer source has another label."
        source["newcomer"] = {**source["oath"], "title": "A new promise in the later edition"}
        write(env.v1, COMMITMENTS, json.dumps(source))
        with source_unchanged():
            _transfer(device, env).apply()
        assert _review(api)["allowed"] == ["start_new_lifetime"]
        recycled = _rows(api)[1][-1]["edition"]
        archived_new = _rows(api, recycled)[0]["oath"]
        assert archived_new["original"] == initial["oath"]["original"] and "corrections" not in archived_new
        with source_unchanged():
            _commit(api, "start_new_lifetime")
        current = _rows(api)[0]["oath"]
        newcomer = _rows(api)[0]["newcomer"]
        assert current["lifetime"] != old_id and current["current"]["title"] == "A lantern for the quay"
        write(env.v1, COMMITMENTS, raw)
        from grimoire.import_v1 import _commitment_publish

        def changed_packer(*args):
            pytest.fail("Previously approved source bytes should keep their existing typed edition.")

        with monkeypatch.context() as replay_scope:
            replay_scope.setattr(_commitment_publish, "pack_document", changed_packer)
            replay = _transfer(device, env)
        assert any(row["reason"] == "commitment_earlier_edition_observed" for row in replay.review()["unresolved"])
        with source_unchanged():
            replay.apply()
        assert _rows(api)[0]["oath"] == current
        assert _rows(api)[0]["newcomer"] == newcomer
        archived = _rows(api, first)[0]["oath"]
        assert archived["lifetime"] == old_id and archived["current"]["title"] == "The keeper's agreement"
        assert archived["original"] == initial["oath"]["original"]


def test_replacement_scene_does_not_claim_the_recorded_commitment_filename(tmp_path, tagged):
    env = Env(tmp_path)
    scene = f"{CAMPAIGN}/scenes/{SID}.md"
    old_identity = "00000000000000000000000000000001"
    new_identity = "d" * 32
    with closing(env.store):
        _released_ledger(tagged, env)
        original = (env.v1 / scene).read_text(encoding="utf-8")
        assert original.count(old_identity) == 1
        write(env.v1, scene, original.replace(old_identity, new_identity))
        observed = run_tagged(tagged, env, f"""
import json, sys
from grimoire.store import commitments, scenes
cid = sys.argv[2]
record = commitments.get(cid, "warning")
print(json.dumps({{"lifetime": scenes.scene_identity(cid, {SID!r}), "last_scene": record["last_scene"],
                   "beat_scene": record["beats"][0]["scene"]}}))
""")
        assert observed == {"lifetime": new_identity, "last_scene": SID, "beat_scene": SID}
        env.rescan()
        before = tree_digest(env.v1)
        env.plan().apply()
        assert tree_digest(env.v1) == before
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        receipts = read_receipts(device.api.store, ARCHIVE)
        replaced = [row for row in receipts.mapping["scenes"] if row["legacy_id"].endswith(scene)]
        assert any(row["chat"] != str(V1_CHAT) for row in replaced)

        warning = _rows(api)[0]["warning"]
        beat, = api.call("time.imported_commitment_beats", {**DIRECTOR, "id": "warning", "page": 1})["rows"]
        assert warning["current"]["last_scene"] == observed["last_scene"]
        assert beat["scene"] == observed["beat_scene"]
        assert not {"chat", "scene_identity", "scene_link"} & (warning.keys() | beat.keys())
        coverage, = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": COMMITMENTS})["rows"]
        uses = {use["operation"]: use["status"] for use in coverage["uses"]}
        assert uses["link_commitment_scene"] == uses["date_commitment_beats"] == "pending"


@pytest.mark.parametrize("damaged_clock", [False, True])
def test_time_panel_reads_and_corrects_commitments_without_native_time_or_selected_chat(tmp_path, tagged, browser, damaged_clock):  # noqa: F811
    env = Env(tmp_path)
    with closing(env.store):
        _released_ledger(tagged, env)
        raw = (env.v1 / COMMITMENTS).read_bytes()
        browse_only = env.v1 / CAMPAIGN / "scenes"
        browse_only.rename(tmp_path / "detached-scenes")
        env.rescan()
        plan = env.plan()
        env.v1.rename(tmp_path / "offline")
        plan.apply()
        root = env.store.root
    secure(root)
    if damaged_clock:
        scope = ScopeRef(CAMPAIGN_ID)
        with Device(root, runtime=False) as device:
            stored = device.api.store.read(scope)
            tx = device.api.store.transaction()
            tx.put(replace(stored.record, payload={**stored.record.payload, CALENDAR_KEY: {"invalid": 7}}), stored.etag)
            tx.commit(device.table.owner)
    with serve(root) as url:
        page = page_at(browser, url)
        try:
            page.evaluate("""() => {
                const read = window.fetch.bind(window);
                let listReads = 0;
                window.fetch = async (...args) => {
                    const response = await read(...args);
                    if (response.url.endsWith("/api/time.imported_commitments") && ++listReads === 2) {
                        await new Promise(resolve => {
                            window.releaseCommitmentRefresh = resolve;
                            document.documentElement.setAttribute("data-commitment-refresh-held", "");
                        });
                    }
                    return response;
                };
            }""")
            page.evaluate(f"location.hash = '#/time/{CAMPAIGN_ID}?audience=director'")
            panel = page.get_by_text("Imported V1 commitments", exact=True)
            panel.click()
            page.get_by_text("Shows each entry saved in V1. Continuity aliases are kept separately.", exact=True).wait_for()
            page.get_by_text("A lantern for the quay", exact=True).wait_for()
            panel.click()
            panel.click()
            page.locator("html[data-commitment-refresh-held]").wait_for(state="attached")
            stale = page.locator("button").filter(has_text=re.compile(r"^Review commitment oath$"))
            assert stale.evaluate("(node) => Boolean(node.closest('[inert]'))")
            with page.expect_download() as during_refresh:
                page.get_by_role("button", name="Download original commitments.json", exact=True).click()
            assert during_refresh.value.path().read_bytes() == raw
            page.evaluate("window.releaseCommitmentRefresh()")
            page.get_by_role("button", name="All commitments", exact=True).click()
            page.get_by_text("Clouds over the pier", exact=True).wait_for()
            page.get_by_role("button", name="Show beats for omen", exact=True).click()
            page.get_by_text("Beat 2 is available in the original file.", exact=True).wait_for()
            page.get_by_role("button", name="Review commitment oath", exact=True).click()
            page.get_by_label("Commitment title", exact=True).fill("The corrected lantern")
            page.get_by_role("button", name="Review correction", exact=True).click()
            page.get_by_role("button", name="Make this change", exact=True).click()
            page.get_by_text("The corrected lantern", exact=True).wait_for()
            page.get_by_role("button", name="Open source edition 1", exact=True).click()
            page.get_by_text("Original V1 title A lantern for the quay", exact=True).wait_for()
            with page.expect_download() as downloaded:
                page.get_by_role("button", name="Download original commitments.json", exact=True).click()
            assert downloaded.value.path().read_bytes() == raw
        finally:
            page.evaluate("window.releaseCommitmentRefresh?.()")
            page.close()
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        assert _rows(api)[0]["oath"]["current"]["title"] == "The corrected lantern"
        for op in ("time.imported_commitment_review", "time.imported_commitment_plan", "time.imported_commitment_original"):
            with pytest.raises(ApiRefused, match="director"):
                api.call(op, {**DIRECTOR, "audience": "table", "id": "oath"})
            with pytest.raises(ApiRefused):
                api.call(op, {**DIRECTOR, "campaign": "other-scope", "id": "oath"})


def test_paired_commitments_and_old_originals_remain_independent_during_a_warm_conflict(tmp_path, tagged):
    env = Env(tmp_path)
    with closing(env.store):
        _released_ledger(tagged, env)
        raw = (env.v1 / COMMITMENTS).read_bytes()
        env.rescan()
        env.plan().apply()
        env.v1.rename(tmp_path / "offline")
        folder = env.store.root
    secure(folder)
    phone = phone_library(tmp_path / "phone")
    pair_devices(folder, phone)
    with Device(folder, runtime=False) as desktop, serving(desktop) as peer:
        local = AppApi(desktop.api)
        with Device(phone, peers={DESKTOP: peer.address}, runtime=False) as receiver:
            app = AppApi(receiver.api)
            assert receiver("sync", peer=DESKTOP)["status"] == "synced"
            digest = sha256(raw).hexdigest()
            request = {**DIRECTOR, "path": COMMITMENTS, "sha256": digest}
            assert b64decode(app.call("time.imported_commitment_original", request)["data"]) == raw
            ordinary, versions = _rows(app)
            assert ordinary["oath"]["current"]["title"] == "A lantern for the quay"
            _commit(app, "correct", due="the next night")
            assert receiver("sync", peer=DESKTOP)["status"] == "synced"
            assert _rows(local)[0]["oath"]["current"]["due"] == "the next night"
            _commit(local, "correct", title="The desktop's title")
            _commit(app, "correct", title="The phone's title")
            (tmp_path / "offline").rename(env.v1)
            changed = json.loads(raw)
            changed["oath"]["due"] = "the next turn"
            write(env.v1, COMMITMENTS, json.dumps(changed))
            reviewed = _transfer(desktop, env)
            assert reviewed.preview()
            before = tree_digest(env.v1)
            env.v1.rename(tmp_path / "offline")
            scope = ScopeRef(CAMPAIGN_ID)
            location = manifest_path(address(coordinates(ARCHIVE, scope, CAMPAIGN_ID)))
            unchanged = desktop.api.store.read_exact(location)
            assert receiver("sync", peer=DESKTOP)["status"] == "conflicts"
            assert desktop.api.store.read_exact(location) == unchanged
            with pytest.raises(StaleWrite, match="held"):
                reviewed.apply()
            with pytest.raises(ApiRefused):
                _review(local)
            archived = _rows(app, versions[0]["edition"])[0]
            assert archived["oath"]["original"]["title"] == "A lantern for the quay"
            assert b64decode(app.call("time.imported_commitment_original", request)["data"]) == raw
            pin = SourceFile(ARCHIVE, str(scope), COMMITMENTS, "commitments_source", digest, len(raw)).pin
            chunk, = file_descriptors(pin, receiver.api.store.check_definition(pin).envelope)
            raw_path = phone.joinpath(*definition_parts(SourceRef.parse(chunk["ref"])))
            bytes_before = raw_path.read_bytes()
            raw_path.unlink()
            assert _rows(app, versions[0]["edition"])[0]["oath"]["original"] == archived["oath"]["original"]
            with pytest.raises(ApiRefused):
                app.call("time.imported_commitment_original", request)
            raw_path.write_bytes(bytes_before)
            proof = SourceRef.parse(versions[0]["approval"])
            phone.joinpath(*definition_parts(proof)).unlink()
            with pytest.raises(ApiRefused):
                _rows(app, versions[0]["edition"])
            assert b64decode(app.call("time.imported_commitment_original", request)["data"]) == raw
    assert tree_digest(tmp_path / "offline") == before


def test_partial_or_malformed_member_cannot_prove_removal_of_a_commitment(tmp_path, tagged):
    env = Env(tmp_path)
    with closing(env.store):
        _released_ledger(tagged, env)
        raw = (env.v1 / COMMITMENTS).read_bytes()
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        original_id = _rows(api)[0]["oath"]["lifetime"]
        changed = json.loads(raw)
        changed.pop("oath")
        write(env.v1, COMMITMENTS, json.dumps(changed))
        env.rescan()
        selection = replace(Selection.proposed(env.manifest),
                            skip=frozenset({f"v1:{ARCHIVE}:worlds/saltmarch/characters/seraphine/default.json"}))
        plan = plan_import(device.api.store, env.v1, env.manifest, handle=device.table.owner, owner=OWNER,
                           selection=selection, home=env.home, environ={})
        assert any(row["reason"] == "commitments_excluded_by_selection" for row in plan.review()["unresolved"])
        plan.apply()
        assert _rows(api)[0]["oath"]["lifetime"] == original_id
        document = json.dumps({**changed, "oath": None}).rstrip("}") + ',"oath":{"title":"A lying duplicate"}}'
        write(env.v1, COMMITMENTS, document)
        proposal = _transfer(device, env)
        assert any(row["reason"] == "commitment_id_repeated" for row in proposal.review()["unresolved"])
        proposal.apply()
        assert _rows(api)[0]["oath"]["lifetime"] == original_id
        with pytest.raises(ApiRefused):
            _review(api)
        write(env.v1, COMMITMENTS, b"{broken")
        _transfer(device, env).apply()
        assert _rows(api)[0]["oath"]["lifetime"] == original_id


def test_skipped_commitment_input_keeps_prior_custody_and_holds_current_edits(tmp_path):
    env = Env(tmp_path)
    raw = b'{"oath":{"title":"The keeper agrees","due":"Dawn"}}'
    replacement = b'{"oath":{"title":"The keeper agrees","due":"Tomorrow"}}'
    with closing(env.store):
        write(env.v1, COMMITMENTS, raw)
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        _commit(api, "correct", title="Reviewed owner wording")
        current, editions = _rows(api)
        lifetime = current["oath"]["lifetime"]
        edit = {**DIRECTOR, "id": "oath", "operation": "correct", "expected": _review(api)["expected"],
                "fields": {"due": "An unapproved correction"}}
        generic, dedicated = [api.call("time.imported_commitment_plan", edit) for _ in range(2)]
        write(env.v1, COMMITMENTS, replacement)
        env.rescan()
        selection = replace(Selection.proposed(env.manifest), skip=frozenset({f"v1:{ARCHIVE}:{COMMITMENTS}"}))
        skipped = plan_import(device.api.store, env.v1, env.manifest, handle=device.table.owner, owner=OWNER,
                              selection=selection, home=env.home, environ={})
        assert any(row["reason"] == "commitments_excluded_by_selection" for row in skipped.review()["unresolved"])
        before = tree_digest(env.v1)
        skipped.apply()
        current = api.call("time.imported_commitments", {**DIRECTOR, "include_resolved": True})
        assert current["status"] == "commitments_excluded_by_selection"
        row, = current["rows"]
        assert (row["lifetime"], row["status"]) == (lifetime, "source_unverified")
        assert (row["current"]["title"], row["current"]["due"]) == ("Reviewed owner wording", "Dawn")
        assert current["editions"] == editions
        with pytest.raises(ApiRefused):
            _review(api)
        generic_args = {key: generic[key] for key in ("proposal", "digest")}
        with pytest.raises(ApiRefused) as refused:
            api.call("imports.proposal_apply", generic_args)
        assert refused.value.reason == "stale"
        dedicated_args = {**DIRECTOR, "id": "oath", **{key: dedicated[key] for key in ("proposal", "digest")}}
        with pytest.raises(ApiRefused) as refused:
            api.call("time.imported_commitment_apply", dedicated_args)
        assert refused.value.reason == "stale"
        args = {**DIRECTOR, "path": COMMITMENTS}
        assert b64decode(api.call("time.imported_commitment_original", {**args, "sha256": sha256(raw).hexdigest()})["data"]) == raw
        with pytest.raises(ApiRefused):
            api.call("time.imported_commitment_original", {**args, "sha256": sha256(replacement).hexdigest()})
        assert tree_digest(env.v1) == before
        _transfer(device, env).apply()
        with pytest.raises(ApiRefused) as refused:
            api.call("imports.proposal_apply", generic_args)
        assert refused.value.reason == "no_proposal"
        assert _review(api)["pending"]["original"]["due"] == "Tomorrow"
        _commit(api, "continue_lifetime")
        row = _rows(api)[0]["oath"]
        assert (row["lifetime"], row["current"]["title"], row["current"]["due"]) == (
            lifetime, "Reviewed owner wording", "Tomorrow",
        )


def test_mixed_case_commitment_lookup_and_source_change_are_checked_at_preview(tmp_path, tagged):
    env = Env(tmp_path)
    with closing(env.store):
        _released_ledger(tagged, env)
        canonical = env.v1 / COMMITMENTS
        alias = canonical.with_name("Commitments.JSON")
        canonical.rename(alias)
        expected = run_tagged(tagged, env, """
import json, sys
from grimoire.store import commitments
print(json.dumps(bool(commitments.open_commitments(sys.argv[2]))))
""")
        catalog = Catalog(env.store, home=env.home, environ={})
        inventory = catalog.refresh(env.v1, ARCHIVE)
        changed = alias.read_bytes() + b"\n"
        alias.write_bytes(changed)
        selection = {"campaigns": [CAMPAIGN_ID]}
        if expected:
            with pytest.raises(ImportRefused) as stale:
                catalog.plan(ARCHIVE, inventory["generation"], selection, handle=handle(), owner=OWNER)
            assert stale.value.reason == "source_changed"
        latest = catalog.refresh(env.v1, ARCHIVE)
        plan = catalog.plan(ARCHIVE, latest["generation"], selection, handle=handle(), owner=OWNER)
        catalog.refresh(env.v1, ARCHIVE, expected_generation=latest["generation"])
        with pytest.raises(ImportRefused):
            plan.apply()


def test_partial_commitment_review_holds_a_pending_reused_identity(tmp_path):
    env = Env(tmp_path)
    with closing(env.store):
        write(env.v1, COMMITMENTS, b'{"oath":{"title":"An old promise"}}')
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        former = _rows(api)[0]["oath"]["lifetime"]
        write(env.v1, COMMITMENTS, b'{}')
        _transfer(device, env).apply()
        write(env.v1, COMMITMENTS, b'{"oath":{"title":"A new promise"}}')
        _transfer(device, env).apply()
        assert _rows(api)[0]["oath"]["status"] == "identity_review_required"
        assert _review(api)["allowed"] == ["start_new_lifetime"]
        env.rescan()
        scene = f"v1:{ARCHIVE}:{CAMPAIGN}/scenes/{SID}.md"
        selection = replace(Selection.proposed(env.manifest), skip=frozenset({scene}))
        plan_import(device.api.store, env.v1, env.manifest, handle=device.table.owner, owner=OWNER,
                    selection=selection, home=env.home, environ={}).apply()
        row = _rows(api)[0]["oath"]
        assert (row["status"], row["original"]["title"]) == ("source_unverified", "A new promise")
        with pytest.raises(ApiRefused):
            _review(api)
        _transfer(device, env).apply()
        assert _review(api)["allowed"] == ["start_new_lifetime"]
        _commit(api, "start_new_lifetime")
        assert _rows(api)[0]["oath"]["lifetime"] != former


def test_commitment_candidates_prefer_literal_inventory_path_even_if_refused():
    from grimoire.import_v1._instruction_sources import commitment_candidates

    alias = COMMITMENTS.removesuffix("commitments.json") + "Commitments.json"
    row = {"disposition": "portable", "flat_lower_alias": True}
    assert commitment_candidates({alias: row}, CAMPAIGN_ID) == [alias]
    assert commitment_candidates({alias: row, COMMITMENTS: {"disposition": "refused"}}, CAMPAIGN_ID) == [COMMITMENTS]


def test_literal_commitment_path_wins_over_a_same_inode_case_variant(tmp_path, tagged, monkeypatch):
    from grimoire.import_v1 import read_receipts
    from grimoire.migrate_v1._fs import Snapshot

    alias = COMMITMENTS.removesuffix("commitments.json") + "Commitments.json"
    env = Env(tmp_path)
    with closing(env.store):
        _released_ledger(tagged, env)
        physical, sibling = env.v1 / COMMITMENTS, env.v1 / alias
        if sibling.exists():
            # Emulate the second physical directory entry on volumes that fold case.
            list_directory = Snapshot._list

            def list_with_alias(snapshot, parts):
                children = list_directory(snapshot, parts)
                candidate = (*parts, sibling.name)
                includes = snapshot.options.includes
                if "/".join(parts) == CAMPAIGN and (includes is None or includes(candidate)):
                    snapshot._visit(candidate, None)
                return children

            monkeypatch.setattr(Snapshot, "_list", list_with_alias)
        else:
            sibling.hardlink_to(physical)
        assert physical.samefile(sibling)
        raw = physical.read_bytes()
        expected = run_tagged(tagged, env, """
import json, sys
from grimoire.store import commitments
print(json.dumps(sorted(row['id'] for row in commitments.open_commitments(sys.argv[2], include_resolved=True))))
""")
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        assert sorted(_rows(api)[0]) == expected
        coverage = read_receipts(device.api.store, ARCHIVE).report["file_coverage"]
        assert coverage[alias]["uses"] == [{"operation": "v1_file_lookup", "status": "excluded", "reason": "filename_not_effective"}]
        args = {**DIRECTOR, "path": COMMITMENTS, "sha256": sha256(raw).hexdigest()}
        assert b64decode(api.call("time.imported_commitment_original", args)["data"]) == raw
        with pytest.raises(ApiRefused):
            api.call("time.imported_commitment_original", {**args, "path": alias})


def test_interrupted_commitment_import_recovers_exactly_one_receipt(tmp_path, tagged, monkeypatch):
    env = Env(tmp_path)
    with closing(env.store):
        _released_ledger(tagged, env)
    raw = (env.v1 / COMMITMENTS).read_bytes()
    before = tree_digest(env.v1)
    root = secured(tmp_path / "destination")
    scope = ScopeRef(CAMPAIGN_ID)
    location = manifest_path(address(coordinates(ARCHIVE, scope, CAMPAIGN_ID)))
    slot = root.joinpath(*location.split("/"))
    with Desk(root, home=env.home) as desk:
        inventory = desk("v1.catalog_refresh", archive_id=ARCHIVE, source=str(env.v1))
        proof = desk("v1.catalog_preview", archive_id=ARCHIVE, generation=inventory["generation"],
                     selection={"whole_library": True})
        args = {"proposal": proof["proposal"], "digest": proof["digest"]}
        ops = desk.store._access.ops
        actual = ops.replace

        class Interrupted(BaseException):
            pass

        def interrupt(start, destination):
            actual(start, destination)
            if Path(start).name.startswith("rec") and Path(destination) == slot:
                raise Interrupted

        monkeypatch.setattr(ops, "replace", interrupt)
        with pytest.raises(Interrupted):
            desk("proposal.apply", **args)
        with LibraryStore.open(root, writable=False) as reader, pytest.raises(PendingRecovery):
            reader.read_exact(location)
    with Desk(root, home=env.home) as desk:
        status = desk("v1.status", operation_id=proof["proposal"])
        assert status["state"] == "applied" and read_receipts(desk.store, ARCHIVE).run == 1
        assert desk("proposal.apply", **args)["result"]["receipt"] == status["receipt"]
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        assert len(_rows(app)[1]) == 1
        request = {**DIRECTOR, "path": COMMITMENTS, "sha256": sha256(raw).hexdigest()}
        assert b64decode(app.call("time.imported_commitment_original", request)["data"]) == raw
    assert tree_digest(env.v1) == before


def test_losing_prior_lineage_refuses_preview_but_missing_index_keeps_archived_beats(tmp_path, tagged, browser):  # noqa: F811
    env = Env(tmp_path)
    with closing(env.store):
        _released_ledger(tagged, env)
        raw = (env.v1 / COMMITMENTS).read_bytes()
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        store = device.api.store
        initial, editions = _rows(api)
        old = editions[0]["edition"]
        changed = json.loads(raw)
        changed["oath"]["due"] = "the last tide"
        write(env.v1, COMMITMENTS, json.dumps(changed))
        planned = _transfer(device, env)
        assert planned.preview()
        ref = address(coordinates(ARCHIVE, ScopeRef(CAMPAIGN_ID), CAMPAIGN_ID))
        manifest = store.read_source(ref.source).manifest
        lineage = lineage_address(ref, "oath")
        pin = lineage.at(manifest.heads[f"{lineage.kind}/{lineage.entity_id}"])
        path = root.joinpath(*definition_parts(pin))
        exact_lineage = path.read_bytes()
        path.unlink()
        with pytest.raises(StaleWrite, match="changed"):
            planned.apply()
        assert read_receipts(store, ARCHIVE).run == 1
        path.write_bytes(exact_lineage)
        index = ref.at(manifest.heads["index/current"])
        index_path = root.joinpath(*definition_parts(index))
        exact_index = index_path.read_bytes()
        index_path.unlink()
        missing_current = api.call("time.imported_commitments", DIRECTOR)
        assert not missing_current["available"]
        with pytest.raises(ApiRefused) as unverified:
            api.call("time.imported_commitment_beats", {**DIRECTOR, "id": "oath", "page": 1})
        assert unverified.value.reason == "commitments_unavailable"
        assert old in {edition["edition"] for edition in missing_current["editions"]}
        assert _rows(api, old)[0]["oath"]["original"] == initial["oath"]["original"]
        beats = api.call("time.imported_commitment_beats", {**DIRECTOR, "id": "oath", "edition": old, "page": 1})
        assert beats["rows"][0]["text"] == "The bell keeper agreed."
        path.unlink()
        archived = _rows(api, old)[0]["oath"]
        assert archived["correction_unavailable"] and archived["original"] == initial["oath"]["original"]
        report = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": COMMITMENTS})
        uses = {use["operation"]: use["status"] for use in report["rows"][0]["uses"]}
        assert uses["open_imported_commitments"] == "verified" and uses["correct_imported_commitments"] == "unavailable"
        index_path.write_bytes(exact_index)
    with serve(root) as url:
        page = page_at(browser, url)
        try:
            page.evaluate(f"location.hash = '#/time/{CAMPAIGN_ID}?audience=director'")
            page.get_by_text("Imported V1 commitments", exact=True).click()
            page.get_by_text("Some current commitments could not be verified.", exact=False).wait_for()
            page.get_by_role("button", name="Open source edition 1", exact=True).click()
            page.get_by_text("A lantern for the quay", exact=True).wait_for()
            page.get_by_text("The original is available. Its lifetime or corrections could not be verified.").wait_for()
            page.get_by_role("button", name="Show beats for oath", exact=True).click()
            page.get_by_text("The bell keeper agreed.", exact=False).wait_for()
        finally:
            page.close()


@pytest.mark.parametrize("observe_loss", [True, False])
def test_campaign_origin_is_rechecked_by_both_commitment_approval_entry_points(tmp_path, tagged, observe_loss):
    env = Env(tmp_path)
    with closing(env.store):
        _released_ledger(tagged, env)
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        store = device.api.store
        request = {**DIRECTOR, "id": "oath", "operation": "correct", "expected": _review(api)["expected"]}
        prepared = api.call("time.imported_commitment_plan", {**request, "fields": {"title": "Reviewed correction"}})
        time_only = api.call("time.imported_commitment_plan", {**request, "fields": {"title": "Time correction"}})
        time_apply = {**DIRECTOR, "id": "oath", "proposal": time_only["proposal"], "digest": time_only["digest"]}
        saved = api.call("imports.proposal_get", {"proposal": prepared["proposal"]})
        assert saved["report"]["fields"] == {"title": "Reviewed correction"}
        scope = ScopeRef(CAMPAIGN_ID)
        location = manifest_path(address(coordinates(ARCHIVE, scope, CAMPAIGN_ID)))
        approved = store.read_exact(location)
        current = store.read(scope)
        fields = {key: value for key, value in current.record.payload.items() if key != "v1_import"}
        tx = store.transaction()
        tx.put(replace(current.record, payload=fields), current.etag)
        tx.commit(device.table.owner)
        proposal = {"proposal": prepared["proposal"], "digest": prepared["digest"]}
        if observe_loss:
            with pytest.raises(ApiRefused, match="changed"):
                api.call("imports.proposal_get", {"proposal": prepared["proposal"]})
            with pytest.raises(ApiRefused, match="changed"):
                api.call("time.imported_commitment_apply", time_apply)
            with pytest.raises(ApiRefused) as spent:
                api.call("imports.proposal_apply", proposal)
            assert spent.value.reason == "no_proposal"
        assert store.read_exact(location) == approved

        absent = store.read(scope)
        restored = store.transaction()
        restored.put(current.record, absent.etag)
        restored.commit(device.table.owner)
        assert store.read(scope).etag != current.etag
        if not observe_loss:
            with pytest.raises(ApiRefused, match="changed"):
                api.call("imports.proposal_get", {"proposal": proposal["proposal"]})
            with pytest.raises(ApiRefused, match="changed"):
                api.call("time.imported_commitment_apply", time_apply)
        for op, fields in (("imports.proposal_get", {"proposal": proposal["proposal"]}),
                           ("imports.proposal_apply", proposal), ("time.imported_commitment_apply", time_apply)):
            with pytest.raises(ApiRefused) as stale:
                api.call(op, fields)
            assert stale.value.reason == "no_proposal"
        assert _review(api)["current"]["current"]["title"] != "Reviewed correction"
        fresh = api.call("time.imported_commitment_plan", {**DIRECTOR, "id": "oath", "operation": "correct",
                                                          "fields": {"title": "Fresh correction"},
                                                          "expected": _review(api)["expected"]})
        api.call("imports.proposal_apply", {"proposal": fresh["proposal"], "digest": fresh["digest"]})
        assert _review(api)["current"]["current"]["title"] == "Fresh correction"


def test_pending_commitment_correction_rejects_a_held_campaign_origin(tmp_path, tagged):
    env = Env(tmp_path)
    with closing(env.store):
        _released_ledger(tagged, env)
        raw = (env.v1 / COMMITMENTS).read_bytes()
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    phone = phone_library(tmp_path / "phone")
    pair_devices(root, phone)
    scope = ScopeRef(CAMPAIGN_ID)
    with Device(root, runtime=False) as desktop, serving(desktop) as peer:
        with Device(phone, peers={DESKTOP: peer.address}, runtime=False) as receiver:
            assert receiver("sync", peer=DESKTOP)["status"] == "synced"
            for device in (desktop, receiver):
                store = device.api.store
                current = store.read(scope)
                fields = dict(current.record.payload)
                if device is desktop:
                    del fields["v1_import"]
                else:
                    fields["title"] = "The phone's chapter"
                tx = store.transaction()
                tx.put(replace(current.record, payload=fields), current.etag)
                tx.commit(device.table.owner)
            api = AppApi(receiver.api)
            review = {
                **DIRECTOR, "id": "oath", "operation": "correct",
                "fields": {"title": "Reviewed correction"}, "expected": _review(api)["expected"],
            }
            generic = api.call("time.imported_commitment_plan", review)
            peek = api.call("time.imported_commitment_plan", {**review, "fields": {"title": "A saved review"}})
            scoped = api.call("time.imported_commitment_plan", {**review, "fields": {"title": "Another reviewed correction"}})
            unchanged = receiver.api.store.read(scope).etag
            location = manifest_path(address(coordinates(ARCHIVE, scope, CAMPAIGN_ID)))
            approved = receiver.api.store.read_exact(location)
            assert receiver("sync", peer=DESKTOP)["status"] == "conflicts"
            assert receiver.api.store.read(scope).etag == unchanged
            row = _rows(api)[0]["oath"]
            assert row["status"] == "source_unverified"
            beats = api.call("time.imported_commitment_beats", {**DIRECTOR, "id": "oath", "edition": row["edition"], "page": 1})
            assert beats["rows"][0]["text"] == "The bell keeper agreed."
            original = api.call("time.imported_commitment_original", {
                **DIRECTOR, "path": COMMITMENTS, "sha256": sha256(raw).hexdigest(),
            })
            assert b64decode(original["data"]) == raw
            with pytest.raises(ApiRefused, match="changed"):
                api.call("imports.proposal_get", {"proposal": peek["proposal"]})
            with pytest.raises(ApiRefused) as spent:
                api.call("imports.proposal_get", {"proposal": peek["proposal"]})
            assert spent.value.reason == "no_proposal"
            with pytest.raises(ApiRefused, match="changed"):
                api.call("imports.proposal_apply", {"proposal": generic["proposal"], "digest": generic["digest"]})
            with pytest.raises(ApiRefused, match="changed"):
                api.call("time.imported_commitment_apply", {
                    **DIRECTOR, "id": "oath", "proposal": scoped["proposal"], "digest": scoped["digest"],
                })
            assert receiver.api.store.read_exact(location) == approved


def test_report_checks_archived_members_and_editions_in_the_same_active_lifetime(tmp_path, tagged):
    env = Env(tmp_path)
    with closing(env.store):
        _released_ledger(tagged, env)
        oath = json.loads((env.v1 / COMMITMENTS).read_bytes())["oath"]
        write(env.v1, COMMITMENTS, json.dumps({"oath": oath}))
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        lifetime = _rows(api)[0]["oath"]["lifetime"]
        revised = json.dumps({"oath": oath}, indent=4)
        write(env.v1, COMMITMENTS, revised)
        _transfer(device, env).apply()
        assert _rows(api)[0]["oath"]["lifetime"] == lifetime and _review(api)["pending"] is None

        def report():
            item, = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": COMMITMENTS})["rows"]
            return {use["operation"]: use["status"] for use in item["uses"]}

        assert report()["correct_imported_commitments"] == "verified"
        store = device.api.store
        coords = coordinates(ARCHIVE, ScopeRef(CAMPAIGN_ID), CAMPAIGN_ID)
        from grimoire.import_v1.commitment_archive import load_document, load_index

        index, _, state = load_index(store, coords, OWNER)
        edition = state["documents"][-1]
        opened = load_document(store, index, coords, edition, OWNER)
        pin = SourceRef.parse(opened["members"]["oath"]["ref"])
        root.joinpath(*definition_parts(pin)).unlink()
        archived = api.call("time.imported_commitments", {**DIRECTOR, "edition": edition["edition"]})
        assert archived["missing_rows"] == ["oath"] and archived["rows"] == []
        uses = report()
        assert uses["read_commitment_original"] == "verified" and uses["open_imported_commitments"] == "unavailable"


@pytest.mark.parametrize("proof", ["approval", "member"])
def test_current_commitment_edits_stop_when_the_current_proof_is_lost(tmp_path, proof):
    from grimoire.import_v1.commitment_archive import load_document, load_index

    env = Env(tmp_path)
    original = {"same": {"title": "Retained vow", "kind": "threat"}}
    with closing(env.store):
        write(env.v1, COMMITMENTS, json.dumps(original))
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        _, versions = _rows(api)
        earlier = versions[0]["edition"]
        write(env.v1, COMMITMENTS, json.dumps({**original, "different": {"title": "Second commitment"}}))
        _transfer(device, env).apply()
        expected = _review(api, "same")["expected"]
        proposal = api.call("time.imported_commitment_plan", {
            **DIRECTOR, "id": "same", "operation": "correct", "expected": expected,
            "fields": {"due": "Cannot write after losing the active source"},
        })
        coords = coordinates(ARCHIVE, ScopeRef(CAMPAIGN_ID), CAMPAIGN_ID)
        index, _, state = load_index(device.api.store, coords, OWNER)
        current = state["current"]
        document = load_document(device.api.store, index, coords, current, OWNER)
        pin = SourceRef.parse(current["approval"] if proof == "approval" else document["members"]["same"]["ref"])
        root.joinpath(*definition_parts(pin)).unlink()
        env.v1.rename(tmp_path / "offline")
        with pytest.raises(ApiRefused, match="longer available|changed"):
            api.call("time.imported_commitment_apply", {
                **DIRECTOR, "id": "same", "proposal": proposal["proposal"], "digest": proposal["digest"],
            })
        with pytest.raises(ApiRefused):
            _review(api, "same")
        visible = api.call("time.imported_commitments", DIRECTOR)
        same, = [row for row in visible["rows"] if row["id"] == "same"]
        assert visible["current_unavailable"] and same["status"] == "source_unverified"
        assert _rows(api, earlier)[0]["same"]["current"]["title"] == "Retained vow"


def test_displayed_fallback_commitment_opens_its_approved_beats(tmp_path):
    env = Env(tmp_path)
    with closing(env.store):
        write(env.v1, COMMITMENTS, json.dumps({"oath": {"title": "Old promise", "beats": [{"text": "First beat."}]}}))
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        old = _rows(api)[1][0]["edition"]
        write(env.v1, COMMITMENTS, json.dumps({"oath": None, "healthy": {"title": "New promise"}}))
        _transfer(device, env).apply()
        rows, _ = _rows(api)
        row = rows["oath"]
        assert (row["status"], row["edition"], row["beat_pages"]) == ("source_unverified", old, 1)
        beats = api.call("time.imported_commitment_beats", {**DIRECTOR, "id": row["id"], "edition": row["edition"], "page": 1})
        assert beats["rows"][0]["text"] == "First beat."
        assert rows["healthy"]["status"] == "verified"
        with pytest.raises(ApiRefused):
            _review(api)


def test_held_archived_member_never_exposes_its_beats_or_blocks_its_siblings_and_original(tmp_path):
    from grimoire.import_v1.chronicle_view import held
    from grimoire.import_v1.commitment_archive import load_document, load_manifest

    env = Env(tmp_path)
    source = {"oath": {"title": "An old promise", "beats": [{"text": "An old beat."}]}, "intact": {"title": "Intact"}}
    raw = json.dumps(source).encode()
    with closing(env.store):
        write(env.v1, COMMITMENTS, raw)
        env.rescan()
        env.plan().apply()
        write(env.v1, COMMITMENTS, json.dumps({**source, "later": {"title": "Later"}}))
        env.rescan()
        env.plan().apply()
        env.v1.rename(tmp_path / "offline")
        folder = env.store.root
    secure(folder)
    phone = phone_library(tmp_path / "phone")
    pair_devices(folder, phone)
    with Device(folder, runtime=False) as desktop, serving(desktop) as peer:
        with Device(phone, peers={DESKTOP: peer.address}, runtime=False) as receiver:
            assert receiver("sync", peer=DESKTOP)["status"] == "synced"
            api = AppApi(receiver.api)
            store = receiver.api.store
            digest = sha256(raw).hexdigest()
            earlier = next(row for row in _rows(api)[1] if row["source"]["sha256"] == digest)
            coords = coordinates(ARCHIVE, ScopeRef(CAMPAIGN_ID), CAMPAIGN_ID)
            index, _ = load_manifest(store, coords, OWNER)
            document = load_document(store, index, coords, earlier, OWNER)
            parts = definition_parts(SourceRef.parse(document["members"]["oath"]["ref"]))
            approved = store.read_exact("/".join(parts))
            other = json.loads(approved)
            other["payload"]["original"]["title"] = "An unapproved alternative"
            folder.joinpath(*parts).write_text(json.dumps(other), encoding="utf-8")
            assert receiver("sync", peer=DESKTOP)["status"] == "conflicts"
            assert held(store, "/".join(parts)) and store.read_exact("/".join(parts)) == approved
            request = {**DIRECTOR, "edition": earlier["edition"]}
            page = api.call("time.imported_commitments", request)
            assert [row["id"] for row in page["rows"]] == ["intact"] and page["missing_rows"] == ["oath"]
            with pytest.raises(ApiRefused):
                api.call("time.imported_commitment_beats", {**request, "id": "oath", "page": 1})
            original = api.call("time.imported_commitment_original", {**DIRECTOR, "path": COMMITMENTS, "sha256": digest})
            assert b64decode(original["data"]) == raw


def test_commitment_file_report_marks_a_missing_beat_separately_from_original_custody(tmp_path, tagged):
    from grimoire.import_v1.commitment_archive import load_index, load_member

    env = Env(tmp_path)
    with closing(env.store):
        _released_ledger(tagged, env)
        oath = json.loads((env.v1 / COMMITMENTS).read_bytes())["oath"]
        write(env.v1, COMMITMENTS, json.dumps({"oath": oath}))
        env.rescan()
        env.plan().apply()
        env.v1.rename(tmp_path / "offline")
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        store = device.api.store
        coords = coordinates(ARCHIVE, ScopeRef(CAMPAIGN_ID), CAMPAIGN_ID)
        index, _, state = load_index(store, coords, OWNER)
        current = state["current"]
        member = load_member(store, index, coords, current, "oath", OWNER)
        beat, = member["pages"]
        root.joinpath(*definition_parts(SourceRef.parse(beat))).unlink()
        with pytest.raises(ApiRefused):
            api.call("time.imported_commitment_beats", {**DIRECTOR, "edition": current["edition"], "id": "oath"})
        row, = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": COMMITMENTS})["rows"]
        uses = {use["operation"]: use["status"] for use in row["uses"]}
        assert uses["open_imported_commitments"] == "partial" and uses["read_commitment_original"] == "verified"


def test_raw_commitment_download_rejects_matching_edits_to_the_index_and_a_chunk(tmp_path):
    from grimoire.history_original import file_records
    from grimoire.scene_material import FILE_SCHEMA
    from grimoire.store.envelope import record_document
    from grimoire.store.jsonfmt import render, thaw

    env = Env(tmp_path)
    raw = b'{"oath":{"title":"A real lantern"}}'
    with closing(env.store):
        write(env.v1, COMMITMENTS, raw)
        env.rescan()
        env.plan().apply()
        env.v1.rename(tmp_path / "offline")
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        digest = sha256(raw).hexdigest()
        request = {**DIRECTOR, "path": COMMITMENTS, "sha256": digest}
        assert b64decode(api.call("time.imported_commitment_original", request)["data"]) == raw
        pin = SourceFile(ARCHIVE, str(ScopeRef(CAMPAIGN_ID)), COMMITMENTS, "commitments_source", digest, len(raw)).pin
        definition = device.api.store.check_definition(pin)
        changed = raw.replace(b"real", b"fake")
        metadata = {"source": thaw(definition.envelope.payload["source"])}
        for record in file_records(pin, metadata, FILE_SCHEMA, changed, OWNER):
            root.joinpath(*definition_parts(record.address)).write_bytes(render(record_document(record, None)))
        with pytest.raises(ApiRefused, match="could not be verified"):
            api.call("time.imported_commitment_original", request)
        assert _rows(api)[0]["oath"]["original"]["title"] == "A real lantern"
        report, = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": COMMITMENTS})["rows"]
        uses = {use["operation"]: use["status"] for use in report["uses"]}
        assert uses["read_commitment_original"] == "unavailable" and uses["open_imported_commitments"] == "verified"


@pytest.mark.parametrize("latest", ["missing", "held_page", "malformed", "unattested", "unqualified", "wrong_size", "omitted"])
def test_earlier_commitment_original_stays_available_without_the_latest_receipt(tmp_path, monkeypatch, latest):
    from grimoire.store.layout import manifest_parts
    from grimoire.import_v1 import _receipts
    from grimoire.import_v1.chronicle_view import held
    from grimoire.store.envelope import record_document
    from grimoire.store.jsonfmt import render

    if latest in ("missing", "held_page"):
        monkeypatch.setattr(_receipts, "_RECEIPT_BYTES", 16000)
    env = Env(tmp_path)
    first = b'{"oath":{"title":"An earlier bell","beats":[{"text":"Earlier wording."}]}}'
    second = first.replace(b"earlier", b"current").replace(b"Earlier", b"Current")
    with closing(env.store):
        for raw in (first, second):
            write(env.v1, COMMITMENTS, raw)
            env.rescan()
            env.plan().apply()
        folder = env.store.root
    env.v1.rename(tmp_path / "offline")
    secure(folder)
    phone = phone_library(tmp_path / "phone")
    pair_devices(folder, phone)
    with Device(folder, runtime=False) as desktop, serving(desktop) as peer:
        with Device(phone, peers={DESKTOP: peer.address}, runtime=False) as receiver:
            assert receiver("sync", peer=DESKTOP)["status"] == "synced"
            api = AppApi(receiver.api)
            store = receiver.api.store
            old, new = ({**DIRECTOR, "path": COMMITMENTS, "sha256": sha256(raw).hexdigest()} for raw in (first, second))
            assert b64decode(api.call("time.imported_commitment_original", new)["data"]) == second
            receipt = SourceRef(f"import:{ARCHIVE}", "receipt", "runs", "r2")
            if latest == "missing":
                phone.joinpath(*definition_parts(receipt)).unlink()
            elif latest == "held_page":
                pages = store.check_definition(receipt).envelope.payload["pages"]
                page = SourceRef.parse(pages[0]["ref"])
                parts = definition_parts(page)
                source = desktop.api.store.check_definition(page)
                replacement = render(record_document(replace(source.envelope, name="Alternate page"), None))
                folder.joinpath(*parts).write_bytes(replacement)
                assert receiver("sync", peer=DESKTOP)["status"] == "conflicts"
                assert held(store, "/".join(parts))
            elif latest == "unqualified":
                target = phone.joinpath(*manifest_parts(receipt.source))
                manifest = json.loads(target.read_bytes())
                del manifest["v1_import"]
                target.write_bytes(render(manifest))
                with pytest.raises(ApiRefused):
                    api.call("time.imported_commitment_original", old)
                return
            else:
                target = phone.joinpath(*definition_parts(receipt))
                document = json.loads(target.read_bytes())
                if latest == "malformed":
                    document["payload"]["mapping"]["instruction_sources"].insert(0, {"family": "commitments_source"})
                elif latest == "unattested":
                    source = SourceFile(ARCHIVE, str(ScopeRef(CAMPAIGN_ID)), COMMITMENTS, "commitments_source",
                                        old["sha256"], len(first))
                    del document["payload"]["written"]["/".join(definition_parts(source.pin))]
                else:
                    rows = document["payload"]["mapping"]["instruction_sources"]
                    first_source = next(row for row in rows if row["path"] == COMMITMENTS and row["sha256"] == old["sha256"])
                    if latest == "wrong_size":
                        first_source["size"] += 1
                    else:
                        rows.remove(first_source)
                target.write_bytes(render(document))
            page = api.call("time.imported_commitment_original", old)
            assert page["size"] == len(first) and b64decode(page["data"]) == first
            listed = api.call("time.imported_commitment_original", DIRECTOR)["files"]
            if latest in ("unattested", "wrong_size", "omitted"):
                assert b64decode(api.call("time.imported_commitment_original", new)["data"]) == second
                assert {row["sha256"]: row["size"] for row in listed} == {old["sha256"]: len(first), new["sha256"]: len(second)}
                return
            with pytest.raises(ApiRefused):
                api.call("time.imported_commitment_original", new)
            assert [row["sha256"] for row in listed] == [old["sha256"]]


def test_archived_commitments_keep_native_cited_ledger_and_all_provider_context_separate(tmp_path, tagged):
    env = Env(tmp_path)
    with closing(env.store):
        env.plan().apply()
        root = env.store.root
        _released_ledger(tagged, env)
    secure(root)
    with Device(root, [say("Mara waits by the quay."), say("An owl calls.")]) as device:
        store = device.api.store
        api = AppApi(device.api)
        scope = ScopeRef(CAMPAIGN_ID)
        event = Event(CAMPAIGN_ID, "offer-map", "A map was offered.", Moment(1, V1_CHAT.chat_id, "t1"), "director")
        authority = device.table.owner
        EvidenceLibrary(store, authority, owner=OWNER).append(CAMPAIGN_ID, [event]).commit()
        native = CommitmentLibrary(store, authority, issued=device.table.authority.issued)
        offered = Commitment(CAMPAIGN_ID, "map-and-lantern", "mission", "Carry the map together.", (MARA,), (WINIFRED,), None)
        native.offer(scope, "offer-map-op", offered, cites=[event.event_id],
                     expected=native.read(scope, requested_by="director").etag).commit()
        original = store.read(scope).record.payload["commitments"]
        _transfer(device, env).apply()
        _commit(api, "correct", identity="Oath", title="Uppercase vow canary")
        _commit(api, "correct", title="Lowercase vow canary")
        rows = _rows(api)[0]
        assert rows["Oath"]["current"]["title"] == "Uppercase vow canary"
        assert rows["oath"]["current"]["title"] == "Lowercase vow canary"
        assert store.read(scope).record.payload["commitments"] == original
        assert native.read(scope, requested_by="director").commitment("map-and-lantern").status == "offered"
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        device("post", chat=chat, text="Is anyone standing on the quay?")
        device("generate", chat=chat, speakers=[str(MARA)], director=True)
        wires = prompts(device)
        assert len(wires) == 2 and any("You are Mara" in wire for wire in wires)
        assert all(canary not in wire for wire in wires for canary in
                   ("Uppercase vow canary", "Lowercase vow canary", "The bell keeper agreed.", "A witness arrived."))


def test_giant_beat_keeps_its_slot_and_both_readable_neighbors(tmp_path, tagged):
    env = Env(tmp_path)
    with closing(env.store):
        _released_ledger(tagged, env)
        content = json.loads((env.v1 / COMMITMENTS).read_bytes())
        content["oath"]["beats"] = [
            {"scene": "First scene", "text": "A watch begins."},
            {"scene": "Second scene", "text": "Large recorded beat. " * 9000},
            {"scene": "Third scene", "text": "A watch ends."},
        ]
        raw = json.dumps(content).encode()
        write(env.v1, COMMITMENTS, raw)
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        edition = _rows(api)[1][0]["edition"]
        beats = api.call("time.imported_commitment_beats", {**DIRECTOR, "id": "oath", "edition": edition, "page": 1})
        assert [row["position"] for row in beats["rows"]] == [1, 2, 3]
        assert beats["rows"][0]["text"] == "A watch begins." and beats["rows"][2]["text"] == "A watch ends."
        assert beats["rows"][1]["problem"] == "unrepresentable_beat"
        args = {**DIRECTOR, "path": COMMITMENTS, "sha256": sha256(raw).hexdigest()}
        first = api.call("time.imported_commitment_original", args)
        received = b64decode(first["data"]) + b"".join(
            b64decode(api.call("time.imported_commitment_original", {**args, "page": part})["data"])
            for part in range(2, first["pages"] + 1))
        assert received == raw


def test_giant_commitment_id_keeps_readable_members_and_bounded_evidence(tmp_path):
    from grimoire.scene_material import read_file
    from grimoire.store.jsonfmt import MAX_FILE_BYTES

    giant_id = "Oversized commitment " + "x" * MAX_FILE_BYTES + " trailing marker"
    raw = json.dumps({giant_id: {"title": "Oversized"}, "healthy": {"title": "Readable promise"}}).encode()
    env = Env(tmp_path)
    with closing(env.store):
        write(env.v1, COMMITMENTS, raw)
        env.rescan()
        plan = env.plan()
        findings = [row for row in plan.review()["unresolved"] if row["reason"] == "commitment_member_unrepresentable"]
        assert len(findings) == 1 and len(findings[0]["detail"]) <= 256
        assert "trailing marker" not in findings[0]["detail"]
        plan.apply()
        receipts = read_receipts(env.store, ARCHIVE)
        source, = [row for row in receipts.mapping["instruction_sources"] if row["path"] == COMMITMENTS]
        document = env.store.check_definition(SourceRef.parse(source["typed_commitments"])).envelope.payload
        problem, = document["problems"]
        assert len(problem["id"]) <= 256
        assert problem["id_digest"] == sha256(giant_id.encode()).hexdigest()
        assert read_file(env.store, SourceRef.parse(source["ref"]), OWNER) == raw
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        rows, _ = _rows(api)
        assert rows["healthy"]["current"]["title"] == "Readable promise"
        assert len(rows) == 1
        coverage, = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": COMMITMENTS})["rows"]
        uses = {use["operation"]: use for use in coverage["uses"]}
        assert uses["read_commitment_original"]["status"] == "verified"
        assert uses["open_imported_commitments"]["status"] == "partial"
        assert uses["open_imported_commitments"]["members"] == [problem["id"]]


def test_many_bad_commitments_keep_good_rows_and_page_their_findings(tmp_path, tagged):
    env = Env(tmp_path)
    count = 68_000
    raw = json.dumps({**{f"malformed-{number:05d}": None for number in range(count)},
                      "healthy": {"title": "Readable promise"}}).encode()
    with closing(env.store):
        write(env.v1, COMMITMENTS, raw)
        released = run_tagged(tagged, env, """
import json, sys
from grimoire.store import commitments
print(json.dumps([row["id"] for row in commitments.open_commitments(sys.argv[2])]))
""")
        assert released == ["healthy"]
        env.rescan()
        plan = env.plan()
        reasons = [row["reason"] for row in plan.review()["unresolved"]]
        assert reasons.count("commitment_member_unreadable") == 20
        assert "commitment_member_findings_paged" in reasons
        plan.apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        listed = api.call("time.imported_commitments", DIRECTOR)
        assert [row["id"] for row in listed["rows"]] == released
        source = listed["source_findings"]
        assert source["count"] == count
        args = {**DIRECTOR, "edition": source["edition"]}
        first = api.call("time.imported_commitment_findings", args)
        last = api.call("time.imported_commitment_findings", {**args, "page": first["pages"]})
        assert first["total"] == last["total"] == count
        assert first["rows"][0]["id"] == "malformed-00000"
        final = last["rows"][-1]
        assert final["id"] == "malformed-67999"
        assert final["id_digest"] == sha256(b"malformed-67999").hexdigest()
        with pytest.raises(ApiRefused):
            api.call("time.imported_commitment_findings", {**args, "audience": "table"})
        coverage, = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": COMMITMENTS})["rows"]
        uses = {use["operation"]: use for use in coverage["uses"]}
        assert uses["read_commitment_original"]["status"] == "verified"
        assert uses["open_imported_commitments"]["status"] == "partial"
        assert uses["open_imported_commitments"]["member_count"] == count
        assert len(uses["open_imported_commitments"]["members"]) == 20


def test_many_individually_valid_large_commitments_keep_their_catalog_and_lineages(tmp_path, tagged):
    env = Env(tmp_path)
    ids = [f"z{number:03d}" + "x" * 106_000 for number in range(81)]
    source = {"healthy": {"title": "Readable promise"}, **{identity: {"title": "Long ID"} for identity in ids}}
    raw = json.dumps(source).encode()
    with closing(env.store):
        write(env.v1, COMMITMENTS, raw)
        result = run_tagged(tagged, env, """
import json, sys
from grimoire.store import commitments
rows = commitments.open_commitments(sys.argv[2])
print(json.dumps({"total": len(rows), "first": rows[0]["id"]}))
""")
        assert result == {"total": len(source), "first": "healthy"}
        env.rescan()
        plan = env.plan()
        assert not any(row["reason"] == "commitment_admission_unavailable" for row in plan.review()["unresolved"])
        plan.apply()
        coordinates_ = coordinates(ARCHIVE, ScopeRef(CAMPAIGN_ID), CAMPAIGN_ID)
        index = address(coordinates_)
        opened = env.store.read_source(index.source)
        selector = index.at(opened.manifest.heads["index/current"])
        state = env.store.check_definition(selector).envelope.payload
        assert len(state["lineages_pages"]) > 1 and "lineages" not in state
        opened_source = SourceRef.parse(state["current"]["edition"])
        document = env.store.check_definition(opened_source).envelope.payload
        assert len(document["member_pages"]) > 1 and "members" not in document
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        shown = api.call("time.imported_commitments", DIRECTOR)
        assert shown["total"] == len(source) and shown["rows"][0]["id"] == "healthy"
        escaped = api.call("time.imported_commitment_review", {**DIRECTOR, "id": ids[-1]})
        assert escaped["current"]["original"]["id"] == ids[-1]
        _commit(api, "correct", identity="healthy", title="Approved correction")
        assert _review(api, "healthy")["current"]["current"]["title"] == "Approved correction"


def test_deep_commitment_metadata_keeps_typed_rows_and_exact_original(tmp_path, tagged):
    from grimoire.import_v1.commitment_input import decode

    shallow = b'{"proof":{"title":"Example","extra":[{"repeated":true,"repeated":false}]}}'
    previous_wire = b'["object",[["title","Example"],["extra",["array",[["object",[["repeated",true],["repeated",false]]]]]]]]'
    assert decode(shallow).rows["proof"].digest == sha256(previous_wire).hexdigest()
    raw = (b'{"deep":{"title":"Deep metadata","extra":' + b'{"next":' * 550 + b"null" + b"}" * 550
           + b'},"healthy":{"title":"Readable promise"}}')
    env = Env(tmp_path)
    with closing(env.store):
        write(env.v1, COMMITMENTS, raw)
        released = run_tagged(tagged, env, """
import json, sys
from grimoire.store import commitments
print(json.dumps({row["id"]: row["title"] for row in commitments.open_commitments(sys.argv[2])}))
""")
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        rows, _ = _rows(api)
        assert {identity: row["original"]["title"] for identity, row in rows.items()} == released
        saved = api.call("time.imported_commitment_original", {**DIRECTOR, "path": COMMITMENTS,
                         "sha256": sha256(raw).hexdigest()})
        assert b64decode(saved["data"]) == raw
