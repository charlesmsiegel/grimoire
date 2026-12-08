"""Pinned archive pages are usable after an authenticated transfer with both stores reopened."""
import hashlib
from dataclasses import replace

import pytest

from grimoire.chats import CHAT_SCHEMA, ChatRecord, Launch, chat_to_payload
from grimoire.core.identity import ChatRef, TranscriptRef
from grimoire.peersync import transfer
from grimoire.store import ScopeRecord, SourceManifest
from peersync_helpers import Device, PHONE, paired, serving
from store_helpers import OWNER


def test_receiver_reopens_the_exact_original_and_native_history(tmp_path, monkeypatch):
    from grimoire import history_original as files, recovered_history as h
    monkeypatch.setattr(files, "CHUNK_BYTES", 25)
    original = b"---\r\ntitle: Two stars\r\n---\r\n<!-- authored remark -->\r\n**You:** A star.\r\n"
    ref = ChatRef("tide", "two-stars")
    source = h.HistorySource("archive", "tide", "campaigns/tide/scenes/01--stars.md",
                             hashlib.sha256(original).hexdigest(), len(original), "scene-identity")
    desktop, phone, _ = paired(tmp_path)
    try:
        transaction = desktop.store.transaction()
        transaction.put(SourceManifest("import:archive", OWNER, "V1 import receipts"), None)
        records = files.original_records(ref, source, original, OWNER)
        assert len(records) > 2 and records[-1].address == source.original_ref(ref)
        for record in records:
            transaction.put(record, None)
        chat = h.RecoveredChat(ref, "Two stars", source, (), "cast_pending", page_count=1)
        transaction.put(ScopeRecord(ref, h.RECOVERED_CHAT_SCHEMA, h.recovered_chat_to_payload(chat), OWNER), None)
        page_ref = TranscriptRef(ref.campaign_id, ref.chat_id, 1)
        page = h.HistoryPage(page_ref, source.sha256, (h.HistoricalPost(0, None, "You", "user", "text", "world:missing/character/test@r1"),
                                                      h.HistoricalPost(1, None, "Note", "system", "note", "Only here")))
        transaction.put(ScopeRecord(page_ref, h.HISTORY_PAGE_SCHEMA, h.history_page_to_payload(page), OWNER), None)
        transaction.commit(desktop.handle)
        from grimoire.sourceapi import SourceApi
        from grimoire.textapi import ApiRefused
        from grimoire.reviewapi.views import file_views
        catalog = SourceApi(desktop.store, desktop.authority, owner=OWNER)
        assert not catalog.call("sources.catalog", {"source": "import:archive"})["entries"]
        for attachment in records:
            with pytest.raises(ApiRefused):
                catalog.call("sources.read", {"ref": str(attachment.address)})
        for row in file_views(transaction.preview(), desktop.store.read_exact):
            if "scene-file" in row["path"] or "/transcripts/" in row["path"]:
                assert row["text"] is row["diff"] is None
                assert row["size"] > 0 and len(row["sha256"]) == 64
        with serving(phone) as server:
            assert transfer(desktop.store, desktop.authority, PHONE, server.address).status == "synced"
            assert transfer(desktop.store, desktop.authority, PHONE, server.address).status == "synced"
    finally:
        desktop.close()
        phone.close()
    phone = Device.reopen(tmp_path, PHONE)
    try:
        envelope = phone.store.read(ref).record
        received = h.recovered_chat_from_payload(ref, envelope.schema, envelope.payload)
        assert files.read_original(phone.store, ref, received.source, OWNER) == original
        envelope = phone.store.read(page_ref).record
        assert h.history_page_from_payload(page_ref, envelope.schema, envelope.payload) == page
        page_bytes, total = files.original_page(phone.store, ref, source, OWNER, 1)
        assert page_bytes == original[:25] and total == len(records) - 1
        for wrong in (replace(source, size=40), replace(source, scene_id="different")):
            with pytest.raises(ValueError):
                files.read_original(phone.store, ref, wrong, OWNER)
        with pytest.raises(ValueError):
            files.read_original(phone.store, ref, source, "human:foreign")
        manifest = phone.store.read_source("import:archive")
        tx = phone.store.transaction()
        tx.put(replace(manifest.manifest, owner="human:other"), manifest.etag)
        tx.commit(phone.handle)
        with pytest.raises(files.OriginalUnavailable):
            files.read_original(phone.store, ref, source, OWNER)
    finally:
        phone.close()



def test_missing_source_chunk_holds_back_index_on_both_first_contact_views(tmp_path):
    from grimoire import history_original as files, recovered_history as h
    from grimoire.store.layout import definition_parts
    desktop, phone, _ = paired(tmp_path)
    try:
        raw = b"unavailable"
        ref = ChatRef("test", "scene")
        source = h.HistorySource("archive", "test", "campaigns/test/scenes/01--scene.md",
                                 hashlib.sha256(raw).hexdigest(), len(raw), "identity")
        pages = files.original_records(ref, source, raw, OWNER)
        tx = desktop.store.transaction()
        tx.put(SourceManifest("import:archive", OWNER, "V1 import receipts"), None)
        tx.put(pages[-1], None)  # valid native JSON referencing unavailable immutable bytes
        history = h.RecoveredChat(ref, "Healthy", source, (), "complete")
        chat = ChatRecord(ref, Launch("premise", premise="An empty hall"), "2026-01-01T00:00:00Z",
                          "2026-01-01T00:00:00Z", extras={"v1_history": h.recovered_chat_to_payload(history)})
        tx.put(ScopeRecord(ref, CHAT_SCHEMA, chat_to_payload(chat), OWNER), None)
        tx.commit(desktop.handle)
        with serving(phone) as server:
            report = transfer(desktop.store, desktop.authority, PHONE, server.address)
        assert report.status == "conflicts"
        assert any(c.code == "head_dependency" and "original chunk missing" in c.detail for c in report.conflicts)
        assert phone.store.read_exact("/".join(definition_parts(pages[-1].address))) is None
        assert any(c.code == "head_dependency" and "original-file index missing" in c.detail for c in report.conflicts)
    finally:
        phone.close()
        desktop.close()
