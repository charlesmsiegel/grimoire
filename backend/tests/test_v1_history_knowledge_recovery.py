"""Interrupted publication cannot separate imported play from its team visibility."""
from pathlib import Path

import pytest
from grimoire.chats.schemas import knowledge_protected
from grimoire.import_v1 import read_receipts
from grimoire.import_v1.history_knowledge import policy_for
from grimoire.play.historical_pages import history_record
from grimoire.store import LibraryStore, PendingRecovery
from import_fixtures import ARCHIVE, build_two_npc_library
from review_fixtures import Desk, secured
from scene_fixtures import V1_CHAT
from test_v1_history_knowledge_release import KNOWLEDGE_FILE, document, statement
from v1_fixture import tree_digest, write


def test_interrupted_visibility_publication_recovers_chat_policy_and_receipt_together(tmp_path, monkeypatch):
    source = build_two_npc_library(tmp_path / "v1")
    write(source, KNOWLEDGE_FILE, document(statement()))
    before = tree_digest(source)
    root = secured(tmp_path / "lib")
    with Desk(root, home=tmp_path) as desk:
        inventory = desk("v1.catalog_refresh", archive_id=ARCHIVE, source=str(source))
        preview = desk("v1.catalog_preview", archive_id=ARCHIVE, generation=inventory["generation"],
                       selection={"whole_library": True})
        approval = {"proposal": preview["proposal"], "digest": preview["digest"]}
        ops = desk.store._access.ops
        replace = ops.replace

        class Interrupted(BaseException):
            pass

        def interrupt(staged, destination):
            replace(staged, destination)
            if Path(staged).name.startswith("rec") and Path(destination).name == V1_CHAT.chat_id + ".json":
                raise Interrupted

        monkeypatch.setattr(ops, "replace", interrupt)
        with pytest.raises(Interrupted):
            desk("proposal.apply", **approval)
        with LibraryStore.open(root, writable=False) as reader, pytest.raises(PendingRecovery):
            reader.read(V1_CHAT)
    with Desk(root, home=tmp_path) as desk:
        recovered = desk("v1.status", operation_id=approval["proposal"])
        assert recovered["state"] == "applied"
        assert desk("proposal.apply", **approval)["result"]["receipt"] == recovered["receipt"]
        assert read_receipts(desk.store, ARCHIVE).run == 1
        record = desk.store.read(V1_CHAT).record
        assert knowledge_protected(record.schema)
        assert policy_for(desk.store, record, history_record(record, V1_CHAT)).intact
    assert tree_digest(source) == before
