"""A selected campaign, its paged receipt and its paged journal share one approval."""
import json
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

from grimoire.import_v1 import _receipts
from grimoire.reviewapi import ReviewRefused, api, preview_digest
from grimoire.store import LibraryStore, PendingRecovery, paged_journal
from import_fixtures import ARCHIVE, CAMPAIGN_ID, build_two_npc_library
from review_fixtures import Desk, secured
from v1_fixture import SID, STAMP, frontmatter


def test_selected_campaign_and_paged_receipt_recover_together_offline(tmp_path, monkeypatch):
    monkeypatch.setattr(_receipts, "_RECEIPT_BYTES", 6500)
    monkeypatch.setattr(paged_journal, "PAGE_BYTES", 1300)
    monkeypatch.setattr(api, "V1_FILES_PER_PAGE", 4)
    v1 = build_two_npc_library(tmp_path / "v1")
    shutil.copytree(v1 / "campaigns" / CAMPAIGN_ID, v1 / "campaigns" / "sibling")
    campaign = v1 / "campaigns" / CAMPAIGN_ID
    appearances = json.loads((campaign / "appearances.json").read_bytes())
    for n in range(2, 10):
        scene = f"{n:03}--synthetic"
        text = frontmatter([("title", f"Scene {n}"), ("identity", f"{n:032x}"), ("created", STAMP),
                            ("updated", STAMP)], "**Winifred:** Another entry.\n")
        (campaign / "scenes" / f"{scene}.md").write_text(text, encoding="utf-8")
        for actor in appearances.values():
            actor["scenes"].append(scene)
            actor["presence"][scene] = actor["presence"][SID]
    (campaign / "appearances.json").write_text(json.dumps(appearances), encoding="utf-8")
    lib = secured(tmp_path / "lib")
    with Desk(lib, home=tmp_path) as desk:
        inventory = desk("v1.catalog_refresh", archive_id=ARCHIVE, source=str(v1))
        selection = dict(archive_id=ARCHIVE, generation=inventory["generation"], selection={"campaigns": [CAMPAIGN_ID]})
        old = desk("v1.catalog_preview", **selection)
        spools = list((lib / ".txn").glob("v1prep-*.data"))
        assert spools
        new = desk("v1.catalog_refresh", archive_id=ARCHIVE, source=str(v1), expected_generation=inventory["generation"])
        selection["generation"] = new["generation"]
        assert all(not p.exists() for p in spools)
        with pytest.raises(ReviewRefused, match="proposal"):
            desk("proposal.apply", proposal=old["proposal"], digest=old["digest"])
        proposal = desk("v1.catalog_preview", **selection)
        files = list(proposal["files"])
        while len(files) < proposal["writes"]:
            files.extend(desk("proposal.get", proposal=proposal["proposal"], offset=len(files))["files"])
        paths = [f["path"] for f in files]
        assert any("/receipt-page/" in p for p in paths)
        assert sum("/transcripts/" in p for p in paths) >= 9
        assert any(p.startswith("sources/world/saltmarch/") for p in paths)
        assert any(p.startswith("assets/blobs/") for p in paths)
        assert not any("campaigns/sibling/" in p for p in paths)
        v1.rename(tmp_path / "offline")
        ops = desk.store._access.ops
        replace = ops.replace

        class Interrupted(BaseException):
            pass

        def interrupt(src, dst):
            replace(src, dst)
            if Path(src).name.startswith("rec") and Path(dst).is_relative_to(lib / "campaigns" / CAMPAIGN_ID):
                raise Interrupted

        monkeypatch.setattr(ops, "replace", interrupt)
        approval = {"proposal": proposal["proposal"], "digest": proposal["digest"]}
        with pytest.raises(Interrupted):
            desk("proposal.apply", **approval)
        header = json.loads((lib / ".txn" / "journal.json").read_bytes())
        assert header["pages"] > 1
        with LibraryStore.open(lib, writable=False) as reader, pytest.raises(PendingRecovery):
            reader.campaign_presence(CAMPAIGN_ID)
    with Desk(lib, home=tmp_path) as desk:
        outcome = desk("v1.status", operation_id=approval["proposal"])
        assert outcome["state"] == "applied" and outcome["written"] == len(paths)
        assert preview_digest("v1", {p: (lib / p).read_bytes() for p in paths}) == approval["digest"]
        assert desk("proposal.apply", **approval)["result"]["receipt"] == outcome["receipt"]
        assert desk("v1.receipts", archive_id=ARCHIVE)["runs"] == 1
        assert desk.store.campaign_presence("sibling") == "absent"
        saved = desk("v1.catalog_open", archive_id=ARCHIVE)
        rows = {row["id"]: row for row in saved["campaigns"]}
        assert rows[CAMPAIGN_ID]["last_import"]["run"] == 1
        assert rows["sibling"]["last_import"] is None
        (tmp_path / "offline").rename(v1)
        repeat = desk("v1.catalog_preview", **selection)
        assert repeat["state"] == "unchanged" and repeat["writes"] == 0


def test_two_simultaneous_approvals_of_one_selection_share_one_receipt(tmp_path):
    v1 = build_two_npc_library(tmp_path / "v1")
    with Desk(secured(tmp_path / "lib"), home=tmp_path) as desk:
        catalog = desk("v1.catalog_refresh", archive_id=ARCHIVE, source=str(v1))
        plan = desk("v1.catalog_preview", archive_id=ARCHIVE, generation=catalog["generation"],
                    selection={"campaigns": [CAMPAIGN_ID]})
        together = Barrier(2)

        def approve():
            together.wait(timeout=30)
            return desk("proposal.apply", proposal=plan["proposal"], digest=plan["digest"])

        with ThreadPoolExecutor(max_workers=2) as clients:
            requests = [clients.submit(approve) for _ in range(2)]
            responses = [request.result() for request in requests]
        assert all(response["state"] == "applied" for response in responses)
        assert len({response["result"]["receipt"] for response in responses}) == 1
        assert desk("v1.receipts", archive_id=ARCHIVE)["runs"] == 1


def test_no_writes_preserves_the_reason_an_entire_campaign_was_omitted(tmp_path):
    v1 = build_two_npc_library(tmp_path / "v1")
    lib = secured(tmp_path / "lib")
    occupied = lib / "campaigns" / CAMPAIGN_ID
    occupied.mkdir(parents=True)
    with Desk(lib, home=tmp_path) as desk:
        catalog = desk("v1.catalog_refresh", source=str(v1), archive_id=ARCHIVE)
        selection = dict(archive_id=ARCHIVE, generation=catalog["generation"], selection={"campaigns": [CAMPAIGN_ID]})
        plan = desk("v1.catalog_preview", **selection)
        desk("proposal.apply", proposal=plan["proposal"], digest=plan["digest"])
        repeat = desk("v1.catalog_preview", **selection)
        assert repeat["state"] == "unchanged" and repeat["writes"] == 0
        assert "campaign_exists" in {row["reason"] for row in repeat["report"]["unresolved"]["rows"]}
        assert not (occupied / "scope.json").exists()
