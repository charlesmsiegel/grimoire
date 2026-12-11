"""Both ends of portable recovered history independently verify native assets and post sequence."""
import base64
import hashlib
from dataclasses import replace

import pytest

from grimoire import history_original as original, recovered_history as h
from grimoire.core.identity import ChatRef, TranscriptRef
from grimoire.peersync import transfer
from grimoire.store import ScopeRecord, SourceManifest
from grimoire.store.envelope import record_document
from grimoire.store.jsonfmt import etag, render
from grimoire.store.layout import address_parts
from peersync_helpers import PHONE, paired, serving
from store_helpers import OWNER


def path(record):
    return "/".join(address_parts(record.address))


@pytest.mark.parametrize("fault", ["index-owner", "chunk-owner", "archive-owner", "original-digest", "ordinal-gap"])
def test_invalid_original_or_page_never_reports_a_synchronized_scene(tmp_path, fault):
    desktop, phone, _ = paired(tmp_path)
    try:
        ref = ChatRef("fixture", "scene")
        raw = b"shore"
        source = h.HistorySource("year", "fixture", "campaigns/fixture/scenes/shore.md",
                                 hashlib.sha256(raw).hexdigest(), len(raw), "shore")
        chunk, index = original.original_records(ref, source, raw, OWNER)
        if fault == "index-owner":
            index = replace(index, owner="human:other")
        if fault in {"chunk-owner", "original-digest"}:
            forged = b"night" if fault == "original-digest" else raw
            chunk = replace(chunk, owner="human:other" if fault == "chunk-owner" else OWNER,
                            payload={"ordinal": 1, "data": base64.b64encode(forged).decode()})
            descriptor = dict(index.payload["chunks"][0], etag=etag(render(record_document(chunk, None))),
                              sha256=hashlib.sha256(forged).hexdigest())
            index = replace(index, payload={**index.payload, "chunks": [descriptor]})
        history = h.RecoveredChat(ref, "At the shore", source, (), "cast_review_required", page_count=2)
        tx = desktop.store.transaction()
        tx.put(SourceManifest("import:year", "human:other" if fault == "archive-owner" else OWNER, "Archive"), None)
        tx.put(chunk, None)
        tx.put(index, None)
        tx.put(ScopeRecord(ref, h.RECOVERED_CHAT_SCHEMA, h.recovered_chat_to_payload(history), OWNER), None)
        for number in (1, 2):
            r = TranscriptRef(ref.campaign_id, ref.chat_id, number)
            ordinal = 4 if number == 2 and fault == "ordinal-gap" else number - 1
            p = h.HistoricalPost(ordinal, None, "You", "user", "text", str(number))
            tx.put(ScopeRecord(r, h.HISTORY_PAGE_SCHEMA, h.history_page_to_payload(h.HistoryPage(r, source.sha256, (p,))), OWNER), None)
        tx.commit(desktop.handle)
        with serving(phone) as server:
            report = transfer(desktop.store, desktop.authority, PHONE, server.address)
        assert report.status == "conflicts"
        assert any(c.path == "/".join(address_parts(ref)) for c in report.conflicts)
        assert phone.store.read_exact("/".join(address_parts(ref))) is None
    finally:
        desktop.close()
        phone.close()


def test_large_healthy_import_and_cold_paired_reader_use_bounded_chat_metadata(tmp_path_factory, monkeypatch):
    from grimoire import historical_stage
    from grimoire.store import StoredDefinition
    from grimoire.textapi import ApiRefused
    from import_fixtures import Env
    from scene_fixtures import V1_CHAT, secure
    from test_recovered_scene_import import SCENE, IDENTITY
    from textapi_fixtures import Device, pair_devices, phone_library, serving as serving_screen
    from v1_fixture import frontmatter, write

    tmp_path = tmp_path_factory.mktemp("long-history")
    env = Env(tmp_path)
    count = 40_000
    last_id = "000000000000000000000000000000ff"
    body = ("**You:** abc\n\n" * (count - 1) +
            f'**You (Winifred):** <!-- grimoire-response {{"post_id":"{last_id}"}} -->\nend\n')
    raw = frontmatter([("title", "At the quay"), ("identity", IDENTITY),
                       ("location_history", "tidewatch-keep")], body).encode()
    write(env.v1, SCENE, raw)
    env.rescan()
    result = env.plan().apply()
    assert not any("/historical-stage/" in address for address in result.etags)
    assert sum("/historical-stage-base/" in address for address in result.etags) == 1
    assert not any(row["reason"] in ("file_too_large", "unstorable_record", "transcript_unrepresentable")
                   for row in result.review["unresolved"])
    env.store.close()
    folder = tmp_path / "v2"
    secure(folder)
    phone = phone_library(tmp_path / "phone")
    pair_devices(folder, phone)
    with Device(folder) as desk, Device(phone) as receiver:
        chat = desk.table.store.read(V1_CHAT).record
        assert len(desk.table.store.read_exact(path(chat))) < 64 * 1024
        assert chat.schema == "grimoire.chat/1" and chat.payload["v1_history"]["page_count"] >= 40
        with serving_screen(receiver) as server:
            assert transfer(desk.table.store, desk.table.authority, "phone", server.address, timeout=120).status == "synced"
    with Device(phone) as receiver:
        chat = receiver.table.store.read(V1_CHAT).record
        history = h.recovered_chat_from_payload(V1_CHAT, h.RECOVERED_CHAT_SCHEMA, chat.payload["v1_history"])
        assert original.read_original(receiver.table.store, V1_CHAT, history.source, OWNER) == raw
        args = {"chat": str(V1_CHAT), "page": history.page_count}
        lookups = []
        verifications = []
        check = receiver.table.store.check_definition
        verify = historical_stage._stage_evidence

        def counted(ref, *args, **kwargs):
            if ref.kind in ("historical-stage", "historical-stage-base", "stage-presentation"):
                lookups.append(ref.kind)
            return check(ref, *args, **kwargs)

        def verified(found, *args):
            if isinstance(found, StoredDefinition) and found.ref.kind == "historical-stage-base":
                verifications.append(found.ref)
            return verify(found, *args)

        with monkeypatch.context() as reading:
            reading.setattr(receiver.table.store, "check_definition", counted)
            reading.setattr(historical_stage, "_stage_evidence", verified)
            before, last = receiver("history.page", **args)["posts"][-2:]
        assert lookups == ["historical-stage-base"]
        assert len(verifications) == 1
        assert (last["ordinal"], last["text"], last["original_id"], last["stamp"]) == (count - 1, "end", last_id, "Winifred")
        assert last["stage"]["status"] == "legacy_cast"
        assert last["stage"]["location_id"] == "tidewatch-keep"
        assert before["stage"]["revision"] != last["stage"]["revision"]
        edit = {**args, "source": history.source.sha256, "expected": last["stage"]["revision"],
                "actors": {}, "background": "none"}
        with pytest.raises(ApiRefused, match="changed"):
            receiver("history.edit_stage", ordinal=before["ordinal"], post_id=before["original_id"], **edit)
        neighbor, edited = receiver("history.edit_stage", ordinal=last["ordinal"], post_id=last_id, **edit)["posts"][-2:]
        assert neighbor["stage"]["revision"] == before["stage"]["revision"]
        assert edited["stage"]["override"]["background"] == "none"
        marker = chat.payload["v1_import"]
        assert marker["post_count"] == count and marker["sha256"] == hashlib.sha256(raw).hexdigest()
        assert len(marker["proof_digest"]) == 71


@pytest.mark.parametrize("edit", ["page-removed", "archive-owner", "both-removed"])
def test_later_transfer_preserves_a_good_reader_when_only_consumed_dependency_changes(tmp_path, edit):
    from grimoire.store.layout import manifest_parts
    desktop, phone, _ = paired(tmp_path)
    try:
        ref = ChatRef("fixture", "later")
        raw = b"an earlier observation"
        source = h.HistorySource("book", "fixture", "campaigns/fixture/scenes/later.md",
                                 hashlib.sha256(raw).hexdigest(), len(raw), "one")
        history = h.RecoveredChat(ref, "At dusk", source, (), "cast_review_required", page_count=1)
        page_ref = TranscriptRef(ref.campaign_id, ref.chat_id, 1)
        post = h.HistoricalPost(0, None, "You", "user", "text", "The glass was blue.")
        page = ScopeRecord(page_ref, h.HISTORY_PAGE_SCHEMA,
                           h.history_page_to_payload(h.HistoryPage(page_ref, source.sha256, (post,))), OWNER)
        tx = desktop.store.transaction()
        tx.put(SourceManifest("import:book", OWNER, "Archive"), None)
        for attachment in original.original_records(ref, source, raw, OWNER):
            tx.put(attachment, None)
        tx.put(ScopeRecord(ref, h.RECOVERED_CHAT_SCHEMA, h.recovered_chat_to_payload(history), OWNER), None)
        tx.put(page, None)
        tx.commit(desktop.handle)
        with serving(phone) as server:
            assert transfer(desktop.store, desktop.authority, PHONE, server.address).status == "synced"
            if edit == "archive-owner":
                current = desktop.store.read_source("import:book")
                tx = desktop.store.transaction()
                tx.put(replace(current.manifest, owner="human:other"), current.etag)
                tx.commit(desktop.handle)
                changed = "/".join(manifest_parts("import:book"))
            else:
                changed = path(page)
                desktop.store.root.joinpath(changed).unlink()  # an external edit to the synthetic fixture
                if edit == "both-removed":
                    phone.store.root.joinpath(changed).unlink()
            report = transfer(desktop.store, desktop.authority, PHONE, server.address)
            assert report.status == "conflicts"
            assert any(c.path == ("/".join(address_parts(ref)) if edit == "both-removed" else changed)
                       for c in report.conflicts)
            assert original.read_original(phone.store, ref, source, OWNER) == raw
            if edit != "both-removed":
                assert phone.store.read(page_ref).record == page
    finally:
        desktop.close()
        phone.close()
