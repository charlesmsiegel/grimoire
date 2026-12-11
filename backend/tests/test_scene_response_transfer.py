"""Synthetic source custody through the ordinary V1 review transaction."""
from __future__ import annotations

import hashlib
import json

from grimoire.core.identity import SourceRef
from grimoire.import_v1 import read_receipts
from import_fixtures import ARCHIVE, Env
from store_helpers import OWNER
from v1_fixture import CAMPAIGN, SID, write


def test_prepared_scene_sidecars_apply_with_source_offline(tmp_path):
    env = Env(tmp_path)
    response_id = "a" * 32
    identity = "00000000000000000000000000000001"
    snapshot = b'{ "messages": [], "test": "private snapshot" }\r\n'
    digest = hashlib.sha256(snapshot).hexdigest()
    ref = f"{response_id}/primary-{digest}.json"
    ledger = {"scenes": {identity: {"rounds": {}, "responses": {response_id: {
        "id": response_id, "snapshot_ref": ref, "active_variant": "one",
        "variants": [{"id": "one", "content": "A lantern flickers.", "status": "complete"}]}}}}}
    files = {
        f"{CAMPAIGN}/responses.json": json.dumps(ledger).encode(),
        f"{CAMPAIGN}/response-prompts/{ref}": snapshot,
        f"{CAMPAIGN}/scenes/{SID}.steering.json": b'{"v":1,"entries":[{"text":"Inspect latch"}]}\r\n',
        f"{CAMPAIGN}/scenes/{SID}.alts.json": b'{"anchor":1,"runs":[]}',
        f"{CAMPAIGN}/authors_notes.json": b'{"campaign":{"text":"Mention fog","every":2}}',
        f"{CAMPAIGN}/default_prompt.md": b"Only a distant lamp.\r\n",
        f"{CAMPAIGN}/rewrites/{identity}.json": b'{"records":{}}',
        "worlds/saltmarch/default_prompt.md": b"A copper bell.\r\n",
    }
    try:
        for path, data in files.items():
            write(env.v1, path, data)
        env.rescan()
        plan = env.plan()
        rows = plan.review()["mapping"]["instruction_sources"]
        by_path = {row["path"]: row for row in rows}
        assert set(files) <= set(by_path)
        assert "private snapshot" not in json.dumps(plan.review())
        env.v1.rename(tmp_path / "offline")
        plan.apply()
        from grimoire.scene_material import read_file

        receipt = read_receipts(env.store, ARCHIVE)
        assert [dict(row) for row in receipt.mapping["instruction_sources"]] == rows
        for path, data in files.items():
            assert by_path[path]["sha256"] == hashlib.sha256(data).hexdigest()
            pin = SourceRef.parse(by_path[path]["ref"])
            assert read_file(env.store, pin, OWNER) == data
    finally:
        env.store.close()


def test_source_offline_recovery_finishes_the_approved_original_and_receipt_after_a_crash(tmp_path):
    import pytest
    from grimoire.store import LibraryStore, ProcessLocker
    from grimoire.testing.faults import RootedFileOps, SimulatedCrash, Crash, Target
    from grimoire.scene_material import read_file
    env=Env(tmp_path)
    prompt=b"Remember the copper bell.\r\n"
    path=f"{CAMPAIGN}/default_prompt.md"
    write(env.v1,path,prompt)
    env.rescan()
    dest=env.store.root
    env.store.close()
    ops=RootedFileOps(dest,plan=[Crash(Target("replace",target=".txn/journal.json"),"after")],max_ops=500000)
    locker=ProcessLocker()
    with LibraryStore.open(dest,ops=ops,locker=locker) as env.store:
        plan=env.plan()
        plan.prepare_review(lambda _:None)
        checked=next(r for r in plan.review()["mapping"]["instruction_sources"] if r["path"]==path)
        env.v1.rename(tmp_path/"offline")
        with pytest.raises(SimulatedCrash):
            plan.apply()
    with LibraryStore.open(dest,locker=locker) as regained:
        receipts=read_receipts(regained,ARCHIVE)
        assert receipts.run==1
        row=next(r for r in receipts.mapping["instruction_sources"] if r["path"]==path)
        assert row["ref"]==checked["ref"] and read_file(regained,SourceRef.parse(row["ref"]),OWNER)==prompt
