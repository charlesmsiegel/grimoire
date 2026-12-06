"""One approval for the complete prepared V1 selection, including every page of review."""
import errno
import shutil
import sys
from pathlib import Path

import pytest

from grimoire.reviewapi import ReviewRefused, preview_digest
from grimoire.reviewapi import api
from grimoire.store import etag, paged_journal
from import_fixtures import ARCHIVE, build_two_npc_library
from review_fixtures import Desk, secured


def test_review_pages_share_one_approval_and_remain_discoverable_after_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "V1_FILES_PER_PAGE", 3)
    monkeypatch.setattr(paged_journal, "PAGE_BYTES", 1100)
    v1 = build_two_npc_library(tmp_path / "v1")
    lib = secured(tmp_path / "lib")
    with Desk(lib, home=tmp_path) as desk:
        scan = desk("v1.scan", source=str(v1), archive_id=ARCHIVE)
        reads = []
        current = desk.api._current

        def counted(path):
            reads.append(path)
            return current(path)

        monkeypatch.setattr(desk.api, "_current", counted)
        proposal = desk("v1.preview", scan=scan["scan"])
        assert len(reads) == len(proposal["files"]) == 3 < proposal["writes"]
        assert len(list((lib / ".txn").glob("v1prep-*.data"))) == proposal["writes"]
        rows = list(proposal["files"])
        while len(rows) < proposal["writes"]:
            page = desk("proposal.get", proposal=proposal["proposal"], offset=len(rows))
            assert len(page["files"]) <= 3
            assert page["digest"] == proposal["digest"]
            rows.extend(page["files"])
        paths = [row["path"] for row in rows]
        assert paths == sorted(set(paths)) == reads
        shutil.rmtree(v1)
        args = {"proposal": proposal["proposal"], "digest": proposal["digest"]}
        result = desk("proposal.apply", **args)
        assert result["state"] == "applied"
        assert not list((lib / ".txn").glob("v1prep-*.data"))
        assert preview_digest("v1", {path: (lib / path).read_bytes() for path in paths}) == proposal["digest"]
    with Desk(lib, home=tmp_path) as reopened:
        latest = reopened("v1.status")
        assert latest["operation_id"] == args["proposal"]
        assert latest["written"] == len(paths)
        assert latest == reopened("v1.status", operation_id=args["proposal"])
        assert latest == reopened("v1.status", archive_id=ARCHIVE)
        assert reopened("v1.status", archive_id="other")["state"] == "unaccepted"
        assert reopened("proposal.apply", **args)["result"]["receipt"] == result["result"]["receipt"]
        with pytest.raises(ReviewRefused, match="digest"):
            reopened("proposal.apply", **{**args, "digest": "wrong"})
        assert reopened("v1.receipts", archive_id=ARCHIVE)["runs"] == 1


def test_refresh_rejection_and_restart_clear_only_unapproved_spools(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "V1_FILES_PER_PAGE", 2, raising=False)
    v1 = build_two_npc_library(tmp_path / "v1")
    lib = secured(tmp_path / "lib")
    with Desk(lib, home=tmp_path) as desk:
        args = dict(source=str(v1), archive_id=ARCHIVE)
        scan = desk("v1.scan", **args)
        old = desk("v1.preview", scan=scan["scan"])
        spools = set((lib / ".txn").glob("v1prep-*.data"))
        assert spools
        scan = desk("v1.scan", **args)
        assert all(not path.exists() for path in spools)
        with pytest.raises(ReviewRefused):
            desk("proposal.apply", proposal=old["proposal"], digest=old["digest"])
        fresh = desk("v1.preview", scan=scan["scan"])
        desk("proposal.reject", proposal=fresh["proposal"])
        assert not list((lib / ".txn").glob("v1prep-*.data"))
        abandoned = desk("v1.preview", scan=scan["scan"])
    with Desk(lib, home=tmp_path) as reopened:
        assert not list((lib / ".txn").glob("v1prep-*.data"))
        assert reopened("v1.status", operation_id=abandoned["proposal"])["state"] == "unaccepted"
        assert reopened("v1.receipts", archive_id=ARCHIVE)["runs"] == 0


@pytest.mark.parametrize("damaged", [False, True])
def test_startup_recovers_or_reports_blocked_without_the_source(tmp_path, monkeypatch, damaged, capsys):
    from grimoire.app import cli
    from grimoire.app.libraries import SetupError, open_store
    from grimoire.progress import command

    class Interrupted(BaseException):
        pass

    monkeypatch.setattr(api, "V1_FILES_PER_PAGE", 2)
    monkeypatch.setattr(paged_journal, "PAGE_BYTES", 1100)
    v1 = build_two_npc_library(tmp_path / "v1")
    lib = secured(tmp_path / "lib")
    with Desk(lib, home=tmp_path) as desk:
        scan = desk("v1.scan", source=str(v1), archive_id=ARCHIVE)
        proposal = desk("v1.preview", scan=scan["scan"])
        ops = desk.store._access.ops
        replace = ops.replace
        landed = []

        def interrupt(src, dst):
            replace(src, dst)
            if Path(src).name.startswith("rec") and Path(dst).is_relative_to(lib / "sources"):
                landed.append(Path(dst))
                raise Interrupted()

        monkeypatch.setattr(ops, "replace", interrupt)
        with pytest.raises(Interrupted):
            desk("proposal.apply", proposal=proposal["proposal"], digest=proposal["digest"])
        assert landed and (lib / ".txn" / "journal.json").exists()
        assert len(list((lib / ".txn").glob("jpage-*.new"))) > 2
    shutil.rmtree(v1)
    if not damaged:
        with command("serve"), open_store(lib):
            pass
        log = capsys.readouterr().err
        assert f"Recovering approved V1 import ({proposal['writes']} processed paths)" in log
        assert ARCHIVE not in log and proposal["proposal"] not in log
        with Desk(lib, home=tmp_path) as recovered:
            status = recovered("v1.status", operation_id=proposal["proposal"])
            assert status["state"] == "applied" and status["written"] == proposal["writes"]
            assert recovered("v1.receipts", archive_id=ARCHIVE)["runs"] == 1
        return

    next((lib / ".txn").glob("rec*.new")).write_bytes(b"damaged")
    for _ in range(2):
        with pytest.raises(SetupError) as caught:
            open_store(lib)
        assert caught.value.reason == "import_recovery_blocked"
        assert (lib / ".txn" / "journal.json").exists()

    # Run the actual serve entry point, substituting only the blocking HTTP event loop.
    def inspect_server(app, peer, *, open_browser):
        try:
            status = app.call("setup.status", {})
            assert status["open"] is False
            assert status["recovery"]["state"] == "blocked"
            assert status["recovery"]["operation_id"] == proposal["proposal"]
        finally:
            app.close()

    monkeypatch.setattr(cli, "_run", inspect_server)
    assert cli.main(["serve", str(lib), "--port", "0"]) == 0


def test_tampered_prepared_file_requires_a_new_review(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "V1_FILES_PER_PAGE", 2)
    lib = secured(tmp_path / "lib")
    v1 = build_two_npc_library(tmp_path / "v1")
    with Desk(lib, home=tmp_path) as desk:
        scan = desk("v1.scan", source=str(v1), archive_id=ARCHIVE)
        proposal = desk("v1.preview", scan=scan["scan"])
        staged = next((lib / ".txn").glob("v1prep-*.data"))
        data = staged.read_bytes()
        staged.write_bytes(bytes([data[0] ^ 1]) + data[1:])
        with pytest.raises(ReviewRefused) as caught:
            desk("proposal.apply", proposal=proposal["proposal"], digest=proposal["digest"])
        assert caught.value.reason == "stale"
        assert desk("v1.status", operation_id=proposal["proposal"])["state"] == "unaccepted"
        assert desk("v1.receipts", archive_id=ARCHIVE)["runs"] == 0
        assert not list((lib / ".txn").glob("v1prep-*.data"))


def test_prepared_import_releases_source_images_and_applies_without_rerendering_static_records(tmp_path, monkeypatch):
    from grimoire.import_v1 import plan_import
    from grimoire.store import RecordEnvelope, ScopeRecord, SourceManifest
    from grimoire.store.library import Transaction
    from import_fixtures import reviewed_manifest
    from store_helpers import OWNER

    v1 = build_two_npc_library(tmp_path / "v1")
    lib = secured(tmp_path / "lib")
    with Desk(lib, home=tmp_path) as desk:
        plan = plan_import(desk.store, v1, reviewed_manifest(v1, lib, tmp_path),
                           handle=desk.api.handle, owner=OWNER, home=tmp_path, environ={})
        blob = next(data for path, data in plan.preview().items() if path.startswith("assets/blobs/"))
        spool = plan.prepare_review(lambda n: None)
        # CPython versions differ in whether the argument itself adds a reference.
        control = bytes(bytearray(blob))
        assert control is not blob
        retained, baseline = sys.getrefcount(blob), sys.getrefcount(control)
        assert retained == baseline
        put = Transaction.put

        def put_again(self, envelope, expected):
            assert not isinstance(envelope, (RecordEnvelope, ScopeRecord, SourceManifest)), "review rendered twice"
            return put(self, envelope, expected)

        monkeypatch.setattr(Transaction, "put", put_again)
        result = plan.apply()
        assert result.receipt and len(result.etags) == len(spool)
        spool.close()


@pytest.mark.parametrize("lost_after_decision", [False, True])
def test_apply_reports_disk_full_and_correct_durable_state(tmp_path, monkeypatch, lost_after_decision):
    v1 = build_two_npc_library(tmp_path / "v1")
    lib = secured(tmp_path / "lib")
    with Desk(lib, home=tmp_path) as desk:
        scan = desk("v1.scan", source=str(v1), archive_id=ARCHIVE)
        shown = desk("v1.preview", scan=scan["scan"])
        ops = desk.store._access.ops
        replace = ops.replace

        def fail(src, dst):
            before = Path(dst) == lib / ".txn" / "journal.json" and Path(src).name.startswith("journal")
            after = Path(src).name.startswith("rec") and Path(dst).is_relative_to(lib / "sources")
            if (lost_after_decision and after) or (not lost_after_decision and before):
                raise OSError(errno.ENOSPC, "exhausted")
            replace(src, dst)

        monkeypatch.setattr(ops, "replace", fail)
        with pytest.raises(ReviewRefused) as caught:
            desk("proposal.apply", proposal=shown["proposal"], digest=shown["digest"])
        assert caught.value.reason == "disk_full"
        status = desk("v1.status", operation_id=shown["proposal"])
        assert status["state"] == ("recovery_required" if lost_after_decision else "unaccepted")


def test_unreadable_decision_opens_status_without_a_private_path(tmp_path, monkeypatch, capsys):
    from grimoire.app import cli
    lib = secured(tmp_path / "private-library")
    (lib / ".txn" / "journal.json").write_bytes(b"broken")

    def served(app, peer, *, open_browser):
        try:
            status = app.call("setup.status", {})
            assert not status["open"] and status["recovery"]["state"] == "blocked"
        finally:
            app.close()

    monkeypatch.setattr(cli, "_run", served)
    assert cli.main(["serve", str(lib), "--port", "0"]) == 0
    assert str(lib) not in capsys.readouterr().err


def test_disk_full_during_preparation_exposes_no_approval(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "V1_FILES_PER_PAGE", 2)
    v1 = build_two_npc_library(tmp_path / "v1")
    lib = secured(tmp_path / "lib")
    with Desk(lib, home=tmp_path) as desk:
        scan = desk("v1.scan", source=str(v1), archive_id=ARCHIVE)
        ops = desk.store._access.ops
        write_bytes = ops.write_bytes

        def fail(path, data):
            if Path(path).name.startswith("v1prep-"):
                raise OSError(errno.ENOSPC, "out of space")
            write_bytes(path, data)

        monkeypatch.setattr(ops, "write_bytes", fail)
        with pytest.raises(ReviewRefused) as caught:
            desk("v1.preview", scan=scan["scan"])
        assert caught.value.reason == "disk_full"
        assert len(desk.api.proposals) == 0
        assert not list((lib / ".txn").glob("v1prep-*.data"))
        assert desk("v1.receipts", archive_id=ARCHIVE)["runs"] == 0


@pytest.mark.parametrize("page_size", [2, 100])
def test_newly_present_blob_invalidates_exact_review_before_any_writes(tmp_path, monkeypatch, page_size):
    monkeypatch.setattr(api, "V1_FILES_PER_PAGE", page_size)
    v1 = build_two_npc_library(tmp_path / "v1")
    lib = secured(tmp_path / "lib")
    with Desk(lib, home=tmp_path) as desk:
        scan = desk("v1.scan", source=str(v1), archive_id=ARCHIVE)
        proposal = desk("v1.preview", scan=scan["scan"])
        preview = desk.api.proposals.get(proposal["proposal"]).preview()
        blob = next(p for p in preview if p.startswith("assets/blobs/"))
        target = lib / blob
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(preview[blob])
        with pytest.raises(ReviewRefused) as refused:
            desk("proposal.apply", proposal=proposal["proposal"], digest=proposal["digest"])
        assert refused.value.reason == "stale"
        assert desk("v1.receipts", archive_id=ARCHIVE)["runs"] == 0


@pytest.mark.parametrize("edit", ["remove", "damage"])
def test_prepared_review_rechecks_an_already_deduplicated_blob(tmp_path, monkeypatch, edit):
    monkeypatch.setattr(api, "V1_FILES_PER_PAGE", 2)
    v1 = build_two_npc_library(tmp_path / "v1")
    lib = secured(tmp_path / "lib")
    with Desk(lib, home=tmp_path) as desk:
        scan = desk("v1.scan", source=str(v1), archive_id=ARCHIVE)
        first = desk("v1.preview", scan=scan["scan"])
        source = desk.api.proposals.get(first["proposal"]).preview()
        blob = next(p for p in source if p.startswith("assets/blobs/"))
        blob_bytes = source[blob]
        desk("proposal.reject", proposal=first["proposal"])
        target = lib / blob
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(blob_bytes)
        second = desk("v1.preview", scan=scan["scan"])
        assert blob not in desk.api.proposals.get(second["proposal"]).preview()
        if edit == "remove":
            target.unlink()
        else:
            target.write_bytes(b"damaged")
        with pytest.raises(ReviewRefused) as caught:
            desk("proposal.apply", proposal=second["proposal"], digest=second["digest"])
        assert caught.value.reason == "stale"
        assert desk("v1.receipts", archive_id=ARCHIVE)["runs"] == 0


def test_operation_requires_exact_archive_receipt_and_matches_existing_review_format():
    from grimoire.store.import_publication import ImportOperation, review_digest

    preview = {"a/é": b"1", "two": b"2"}
    digest = preview_digest("v1", preview)
    assert digest == "sha256:7ae7f1c50e0f1f5858ddec411c5a6ad2a871ee31cd334f6505224bada6b7c004"
    assert review_digest({k: etag(v) for k, v in preview.items()}) == digest
    op = ImportOperation("p-1", digest, "archive", "import:archive/receipt/runs@r1")
    assert ImportOperation.parse(op.document()) == op
    for fields in ({"operation_id": "../id"}, {"digest": "invalid"}, {"receipt": "import:other/receipt/runs@r1"},
                   {"receipt": "import:archive/receipt/runs"}, {"unexpected": 1}):
        with pytest.raises(ValueError):
            ImportOperation.parse({**op.document(), **fields})
