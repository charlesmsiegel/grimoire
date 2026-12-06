"""Large native journals preserve one publication decision across metadata pages."""

import json
import os
from dataclasses import replace
from types import SimpleNamespace

import pytest

from grimoire.core.identity import InstanceRef, SourceRef
from grimoire.peersync.errors import PeerRefused
from grimoire.peersync.snapshot import send_snapshot
from grimoire.store import LibraryStore, PendingRecovery, ProcessLocker, RecordEnvelope, RecoveryFailed, SourceManifest
from grimoire.store import paged_journal
from grimoire.store.import_publication import ImportOperation, review_digest
from grimoire.store.journal import Entry, Journal
from grimoire.store.jsonfmt import etag
from grimoire.testing import Crash, RootedFileOps, Target
from store_helpers import OWNER, owner_handle


def entries(count):
    digest = etag(b"synthetic record")
    return tuple(Entry(("campaigns", "demo", "instances", "character", f"actor-{n}.json"),
                       f"rec{n}.new", None, digest) for n in range(count))


def install(store, journal):
    access = store._access
    encoded, prepared = paged_journal.encode(access, journal, [])
    access.ops.write_bytes(access.journal, encoded)
    return encoded, prepared


def test_production_size_journal_roundtrips_without_one_oversized_document(tmp_path):
    original = Journal("commit", entries(40000))
    with LibraryStore.create(tmp_path / "library") as store:
        root, _ = install(store, original)
        assert len(root) < 1024
        assert paged_journal.read(store._access).entries == original.entries
        pages = list((store.root / ".txn").glob("jpage-*.new"))
        assert len(pages) > 1
        assert all(path.stat().st_size <= paged_journal.PAGE_BYTES for path in pages)


def test_fitting_ordinary_journal_keeps_its_original_bytes(tmp_path):
    journal = Journal("commit", entries(3))
    with LibraryStore.create(tmp_path / "library") as store:
        root, _ = install(store, journal)
        assert root == journal.render()
        assert paged_journal.read(store._access).entries == journal.entries


def test_legacy_boundary_and_abort_reuse_the_page_chain(tmp_path, monkeypatch):
    original = Journal("commit", entries(30))
    limit = len(original.render())
    with LibraryStore.create(tmp_path / "library") as store:
        monkeypatch.setattr(paged_journal, "JOURNAL_LIMIT", limit)
        assert install(store, original)[0] == original.render()
        monkeypatch.setattr(paged_journal, "JOURNAL_LIMIT", limit - 1)
        root, paged = install(store, original)
        before = set((store.root / ".txn").glob("jpage-*.new"))
        aborted, _ = install(store, paged.aborted())
        assert json.loads(root)["first"] == json.loads(aborted)["first"]
        assert before == set((store.root / ".txn").glob("jpage-*.new"))
        assert paged_journal.read(store._access).state == "abort"


@pytest.mark.parametrize("change", ["missing", "edited", "foreign", "hard-link", "repeated-target", "metadata-as-payload"])
def test_bad_pages_refuse_before_any_publication(tmp_path, monkeypatch, change):
    monkeypatch.setattr(paged_journal, "JOURNAL_LIMIT", 1500)
    with LibraryStore.create(tmp_path / "library") as store:
        access = store._access
        rows = list(entries(30))
        if change == "repeated-target":
            rows[-1] = replace(rows[-1], target=rows[0].target)
        if change == "metadata-as-payload":
            rows[-1] = replace(rows[-1], temp="jpage-something.new")
        root, _ = install(store, Journal("commit", tuple(rows)))
        first = store.root / ".txn" / json.loads(root)["first"]["name"]
        if change == "missing":
            first.unlink()
        if change == "hard-link":
            os.link(first, tmp_path / "alias")
        if change in ("edited", "foreign"):
            replacement = json.loads(first.read_bytes())
            replacement["generation"] = "0" * 32
            first.write_text(json.dumps(replacement), encoding="utf-8")
            if change == "foreign":
                header = json.loads(root)
                header["first"]["etag"] = etag(first.read_bytes())
                access.journal.write_text(json.dumps(header), encoding="utf-8")
        with pytest.raises(RecoveryFailed):
            store.recover()
        assert access.journal.exists()
        assert not (store.root / "campaigns").exists()


def import_transaction(store):
    txn = store.transaction()
    source = "import:fixture"
    receipt = SourceRef(source, "receipt", "runs").at("r1")
    txn.put(SourceManifest(source, OWNER, "Synthetic receipt store", {"receipt/runs": "r1"}), None)
    txn.put(RecordEnvelope(receipt, {"run": 1}), None)
    for i in range(14):
        txn.put(RecordEnvelope(InstanceRef("demo", "character", f"actor-{i}"), {"n": i}), None)
    preview = txn.preview()
    op = ImportOperation("p-demo", review_digest({p: etag(data) for p, data in preview.items()}), "fixture", str(receipt))
    return txn, op, preview


@pytest.mark.parametrize("failure", ["missing-page", "outcome-path"])
def test_unrecoverable_preparation_refuses_before_decision(tmp_path, monkeypatch, failure):
    with LibraryStore.create(tmp_path / "lib") as store:
        txn, op, _ = import_transaction(store)
        access = store._access
        if failure == "missing-page":
            original = access.ops.write_bytes

            def damage(path, data):
                original(path, data)
                if json.loads(data).get("format") == paged_journal.FORMAT:
                    (store.root / ".txn" / json.loads(data)["first"]["name"]).unlink()

            monkeypatch.setattr(access.ops, "write_bytes", damage)
        else:
            original = access.guard.check_write

            def deny(parts, **kwargs):
                if parts[-1].startswith("import-archive-"):
                    raise RecoveryFailed("simulated unusable outcome location")
                return original(parts, **kwargs)

            monkeypatch.setattr(access.guard, "check_write", deny)
        with pytest.raises(RecoveryFailed):
            txn.commit(owner_handle(), import_operation=op)
        assert not access.journal.exists()
        assert store.campaign_presence("demo") == "absent"
        assert store.import_outcome(op.operation_id) is None


@pytest.mark.parametrize("when", ["before-decision", "after-decision", "mid-publication", "after-cleanup"])
def test_one_approved_campaign_across_restarts(tmp_path, monkeypatch, when):
    monkeypatch.setattr(paged_journal, "JOURNAL_LIMIT", 1600)
    library = tmp_path / "lib"
    locker = ProcessLocker()
    LibraryStore.create(library, locker=locker).close()
    target = Target("replace", target="lib/.txn/journal.json")
    if when == "mid-publication":
        target = Target("replace", target="lib/campaigns/demo/instances/character/actor-5.json")
    if when == "after-cleanup":
        target = Target("remove", path="lib/.txn/journal.json")
    ops = RootedFileOps(tmp_path, plan=[Crash(target, "before" if when == "before-decision" else "after")], record=False)
    with LibraryStore.open(library, ops=ops, locker=locker) as writer:
        txn, op, preview = import_transaction(writer)
        with pytest.raises(BaseException) as failed:
            txn.commit(owner_handle(), import_operation=op)
        assert "crash" in type(failed.value).__name__.lower()
    if when == "before-decision":
        assert not (library / "campaigns" / "demo").exists()
    if when in ("after-decision", "mid-publication"):
        with LibraryStore.open(library, writable=False) as reader:
            assert reader.pending_import()["operation_id"] == op.operation_id
            with pytest.raises(PendingRecovery):
                reader.campaign_presence("demo")
    with LibraryStore.open(library, locker=locker) as recovered:
        if when == "before-decision":
            assert recovered.latest_import_outcome() is None
            txn, op, _ = import_transaction(recovered)
            txn.commit(owner_handle(), import_operation=op)
        assert recovered.latest_import_outcome() == recovered.import_outcome(op.operation_id)
        assert recovered.latest_import_outcome()["written"] == len(preview)
        assert all(recovered.read_exact(path) == data for path, data in preview.items())
        assert not list((library / ".txn").glob("*.new"))


@pytest.mark.parametrize("corruption", ["missing-file", "clear-approval", "replace-approval"])
def test_damaged_publication_remains_blocked_after_partial_publication(tmp_path, corruption):
    library = tmp_path / "lib"
    locker = ProcessLocker()
    LibraryStore.create(library, locker=locker).close()
    ops = RootedFileOps(tmp_path, plan=[Crash(Target("replace", target="lib/campaigns/demo/instances/character/actor-1.json"), "after")])
    with LibraryStore.open(library, ops=ops, locker=locker) as writer:
        txn, op, _ = import_transaction(writer)
        with pytest.raises(BaseException) as failed:
            txn.commit(owner_handle(), import_operation=op)
        assert "crash" in type(failed.value).__name__.lower()
    with LibraryStore.open(library, writable=False) as reader:
        journal = paged_journal.read(reader._access)
        temp = next(e.temp for e in journal.entries if e.target[-1] == "actor-9.json")
        (library / ".txn" / temp).unlink()
        if corruption != "missing-file":
            root = library / ".txn" / "journal.json"
            header = json.loads(root.read_bytes())
            header["operation"] = (None if corruption == "clear-approval" else
                                   {**header["operation"], "operation_id": "p-different"})
            root.write_text(json.dumps(header), encoding="utf-8")
    for _ in range(2):
        with pytest.raises(RecoveryFailed):
            LibraryStore.open(library, locker=locker)
        with LibraryStore.open(library, writable=False) as reader:
            with pytest.raises(PendingRecovery):
                reader.load()
            if corruption == "missing-file":
                assert reader.pending_import()["digest"] == op.digest


def test_an_already_open_reader_detects_a_whole_publication_during_capture(tmp_path):
    library = tmp_path / "lib"
    with LibraryStore.create(library) as writer, LibraryStore.open(library, writable=False) as reader:
        with pytest.raises(PendingRecovery, match="during this read"):
            with reader.lock:
                assert reader.campaign_presence("demo") == "absent"
                txn, op, _ = import_transaction(writer)
                txn.commit(owner_handle(), import_operation=op)
                reader.load()
        assert reader.campaign_presence("demo") == "present"


def test_a_network_snapshot_cannot_complete_across_publication(tmp_path):
    with LibraryStore.create(tmp_path / "lib") as store:
        txn, op, _ = import_transaction(store)
        messages = []

        def send(header, body=None):
            messages.append(header["t"])
            if header["t"] == "scan":
                txn.commit(owner_handle(), import_operation=op)

        with pytest.raises(PeerRefused, match="snapshot_changed"):
            send_snapshot(SimpleNamespace(send=send), store, SimpleNamespace(active_grants=lambda: ()), "phone")
        assert "end" not in messages
