"""A recovered group field and receipt are visible as one import."""
import base64
from pathlib import Path

import pytest
from grimoire.core.identity import SourceRef
from grimoire.import_v1 import group_state, read_receipts
from grimoire.store import LibraryStore, PendingRecovery
from import_fixtures import ARCHIVE, CAMPAIGN_ID, build_two_npc_library
from review_fixtures import Desk, secured
from store_helpers import OWNER
from test_v1_group_state_release import RAW, add_groups
from v1_fixture import tree_digest


def test_interrupted_group_state_import_recovers_one_field_with_its_original(tmp_path, monkeypatch):
    v1 = build_two_npc_library(tmp_path / "v1")
    add_groups(v1)
    before = tree_digest(v1)
    root = secured(tmp_path / "lib")
    with Desk(root, home=tmp_path) as desk:
        inventory = desk("v1.catalog_refresh", archive_id=ARCHIVE, source=str(v1))
        preview = desk("v1.catalog_preview", archive_id=ARCHIVE, generation=inventory["generation"],
                       selection={"whole_library": True})
        approval = {"proposal": preview["proposal"], "digest": preview["digest"]}
        ops = desk.store._access.ops
        replace = ops.replace

        class Interrupted(BaseException):
            pass

        def interrupt(source, destination):
            replace(source, destination)
            if Path(source).name.startswith("rec") and Path(destination).is_relative_to(root / "campaigns" / CAMPAIGN_ID):
                raise Interrupted

        monkeypatch.setattr(ops, "replace", interrupt)
        with pytest.raises(Interrupted):
            desk("proposal.apply", **approval)
        with LibraryStore.open(root, writable=False) as reader, pytest.raises(PendingRecovery):
            reader.campaign_presence(CAMPAIGN_ID)

    with Desk(root, home=tmp_path) as desk:
        outcome = desk("v1.status", operation_id=approval["proposal"])
        assert outcome["state"] == "applied"
        assert desk("proposal.apply", **approval)["result"]["receipt"] == outcome["receipt"]
        receipt = read_receipts(desk.store, ARCHIVE)
        fields = [row for row in receipt.mapping["portrayal_sidecars"] if row["legacy_id"].endswith("tide-wardens/state.md")]
        assert receipt.run == 1 and len(fields) == 1
        group = SourceRef.parse(fields[0]["group"])
        state = group_state.view(desk.store, None, OWNER, CAMPAIGN_ID, group)
        assert state["goals"] == "Keep the sea gate closed." and base64.b64decode(state["original"]) == RAW
    assert tree_digest(v1) == before
