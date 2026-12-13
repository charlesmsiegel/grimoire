"""A Chronicle edition is published together with its current admission and receipt."""
from pathlib import Path

import pytest
from grimoire.core.identity import ScopeRef
from grimoire.import_v1 import read_receipts
from grimoire.import_v1.chronicle_records import campaign_index
from grimoire.import_v1.chronicle_view import view
from grimoire.store import LibraryStore, PendingRecovery
from grimoire.store.layout import manifest_parts
from import_fixtures import ARCHIVE, CAMPAIGN_ID, build_two_npc_library
from review_fixtures import Desk, secured
from store_helpers import OWNER
from test_v1_chronicle_release import chronicle_source
from v1_fixture import tree_digest


def test_interrupted_chronicle_apply_recovers_one_searchable_edition(tmp_path, monkeypatch):
    v1 = build_two_npc_library(tmp_path / "v1")
    chronicle_source(v1)
    before = tree_digest(v1)
    scope = ScopeRef(CAMPAIGN_ID)
    root = secured(tmp_path / "lib")
    admission = root.joinpath(*manifest_parts(campaign_index(ARCHIVE, scope).source))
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
            if Path(source).name.startswith("rec") and Path(destination) == admission:
                raise Interrupted

        monkeypatch.setattr(ops, "replace", interrupt)
        with pytest.raises(Interrupted):
            desk("proposal.apply", **approval)
        with LibraryStore.open(root, writable=False) as reader, pytest.raises(PendingRecovery):
            view(reader, OWNER, scope)
    with Desk(root, home=tmp_path) as desk:
        status = desk("v1.status", operation_id=approval["proposal"])
        assert status["state"] == "applied"
        assert desk("proposal.apply", **approval)["result"]["receipt"] == status["receipt"]
        assert read_receipts(desk.store, ARCHIVE).run == 1
        assert view(desk.store, OWNER, scope, query="brass compass")["matches"]["total"] == 2
    assert tree_digest(v1) == before
