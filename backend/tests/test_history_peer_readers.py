"""A paired receiver keeps a readable story and owner-edited historical directions."""
import hashlib
import json
from dataclasses import replace

import pytest

from grimoire.core.identity import SourceRef, TranscriptRef
from grimoire.peersync import transfer
from grimoire.play.historical_pages import story_pages
from grimoire.store import ScopeRecord
from grimoire.store.layout import address_parts, manifest_parts
from peersync_helpers import DESKTOP, PHONE, paired
from test_recovered_history_view import stored_history
from textapi_fixtures import Device, serving


def _libraries(tmp_path, *, second_note=False):
    desk, phone, _ = paired(tmp_path)
    try:
        ref, _ = stored_history(desk, second_note=second_note, legacy_prefix=True)
    finally:
        desk.close()
        phone.close()
    return ref, Device(tmp_path / DESKTOP), Device(tmp_path / PHONE)


@pytest.mark.parametrize(("fault", "healthy"), [("extra", False), ("lost-prefix", False),
                                               ("extra-and-lost-prefix", False), ("extra", True)])
def test_physical_page_set_keeps_the_receivers_story_readable(tmp_path, fault, healthy):
    chat, desk, phone = _libraries(tmp_path)
    with desk, phone, serving(phone) as server:
        def sync():
            return transfer(desk.table.store, desk.table.authority, PHONE, server.address)
        if healthy:
            from grimoire.chats import CHAT_SCHEMA, ChatRecord, Launch, chat_to_payload

            stored = desk.table.store.read(chat)
            ordinary = ChatRecord.start(chat, Launch("premise", premise="Along the shore"), "2030-01-01T00:00:00Z")
            payload = {**chat_to_payload(ordinary), "v1_history": stored.record.payload}
            tx = desk.table.store.transaction()
            tx.put(replace(stored.record, schema=CHAT_SCHEMA, payload=payload), stored.etag)
            tx.commit(desk.api.owner_handle)
        assert sync().status == "synced"
        assert story_pages(phone.table.store, chat) == []
        if "extra" in fault:
            ref = TranscriptRef(chat.campaign_id, chat.chat_id, 3)
            hist = desk.table.store.read(TranscriptRef(chat.campaign_id, chat.chat_id, 2)).record
            tx = desk.table.store.transaction()
            tx.put(ScopeRecord(ref, hist.schema, hist.payload, hist.owner), None)
            tx.commit(desk.api.owner_handle)
        if "lost-prefix" in fault:
            ref = TranscriptRef(chat.campaign_id, chat.chat_id, 1)
            desk.table.store.root.joinpath(*address_parts(ref)).unlink()
        report = sync()
        assert report.status == "conflicts"
        assert story_pages(phone.table.store, chat) == []
        assert sorted(r.seq for r in phone.table.store.chat_transcript(chat).records) == [1, 2]


@pytest.mark.parametrize("fault", ["manifest-owner", "origin", "dropped-head", "ordinal", "sha", "revision-owner", "chat"])
def test_direction_integrity_preserves_the_receivers_last_verified_wording(tmp_path, fault):
    chat, desk, phone = _libraries(tmp_path)
    args = {"chat": str(chat), "page": 1}
    with desk, phone, serving(phone) as server:
        def sync():
            return transfer(desk.table.store, desk.table.authority, PHONE, server.address)
        desk("history.edit_direction", **args, ordinal=3, expected="original", text="Hold the light.")
        assert sync().status == "synced"
        store = desk.table.store
        current = store.read_source("import:fixture:history")
        manifest = current.manifest
        key, revision = next(iter(manifest.heads.items()))
        tx = store.transaction()
        if fault == "manifest-owner":
            changed = replace(manifest, owner="human:other")
        elif fault == "origin":
            changed = replace(manifest, extra={"history_directions": "other"})
        elif fault == "dropped-head":
            changed = replace(manifest, heads={})
        else:
            kind, entity = key.split("/")
            addr = SourceRef(manifest.source, kind, entity, revision)
            env = store.read(addr).envelope
            fields = {"ordinal": {"ordinal": 1}, "sha": {"original_sha256": "0" * 64},
                      "chat": {"chat": "campaign:shore#chat/a-different-scene"}, "revision-owner": {}}
            data = {**env.payload, **fields[fault], "text": "Disputed instruction."}
            # Valid content-addressing cannot turn an ordinary historical line into a stage direction.
            origin = [data["chat"], data["original_sha256"], data["ordinal"]]
            entity = "d-" + hashlib.sha256(json.dumps(origin).encode()).hexdigest()[:24]
            version = "r-" + hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:32]
            new = SourceRef(manifest.source, kind, entity, version)
            tx.put(replace(env, address=new, payload=data,
                           owner="human:other" if fault == "revision-owner" else env.owner), None)
            changed = replace(manifest, heads={**manifest.heads, f"{kind}/{entity}": new.revision})
        tx.put(changed, current.etag)
        tx.commit(desk.api.owner_handle)
        report = sync()
        assert report.status == "conflicts"
        source_path = "/".join(manifest_parts(manifest.source))
        assert any(c.path == source_path for c in report.conflicts)
        assert phone("history.page", **args, directions=True)["posts"][-1]["text"] == "Hold the light."
        assert "Hold the light." not in str(phone("history.page", **args))


def test_offline_direction_edits_keep_both_versions_and_owner_can_resolve_the_head(tmp_path):
    from grimoire.peersync import resolve_conflict

    chat, desk, phone = _libraries(tmp_path)
    args = {"chat": str(chat), "page": 1, "ordinal": 3}
    with desk, phone, serving(phone) as server:
        def sync():
            return transfer(desk.table.store, desk.table.authority, PHONE, server.address)
        first = desk("history.edit_direction", **args, expected="original", text="Wait at the quay.")["posts"][-1]
        assert sync().status == "synced"
        for device, wording in ((desk, "Ring the bell."), (phone, "Dim the lights.")):
            device("history.edit_direction", **args, expected=first["revision"], text=wording)
        path = "/".join(manifest_parts("import:fixture:history"))
        assert any(c.path == path for c in sync().conflicts)
        versions = {name: device.table.store.read_source("import:fixture:history").etag
                    for name, device in ((DESKTOP, desk), (PHONE, phone))}
        assert phone("history.page", **args, directions=True)["posts"][-1]["text"] == "Dim the lights."
        report = resolve_conflict(desk.table.store, desk.table.authority, PHONE, server.address,
                                  path, versions[DESKTOP], versions)
        assert report.status == "resolved", report
        assert sync().status == "synced"
        assert phone("history.page", **args, directions=True)["posts"][-1]["text"] == "Ring the bell."
        # An older revision is a consumed semantic dependency even after a new head is selected.
        manifest = desk.table.store.read_source("import:fixture:history").manifest
        entity = next(iter(manifest.head_refs()))
        previous = "/".join(address_parts(entity.at(first["revision"])))
        desk.table.store.root.joinpath(previous).unlink()
        result = sync()
        assert any(c.path == previous for c in result.conflicts)
        assert phone.table.store.read_exact(previous) is not None


def test_new_pair_does_not_publish_direction_manifest_for_the_wrong_owner(tmp_path):
    chat, desk, phone = _libraries(tmp_path)
    with desk, phone, serving(phone) as server:
        desk("history.edit_direction", chat=str(chat), page=1, ordinal=3, expected="original", text="Late tide.")
        source = desk.table.store.read_source("import:fixture:history")
        tx = desk.table.store.transaction()
        tx.put(replace(source.manifest, owner="human:other"), source.etag)
        tx.commit(desk.api.owner_handle)
        result = transfer(desk.table.store, desk.table.authority, PHONE, server.address)
        path = "/".join(manifest_parts("import:fixture:history"))
        assert result.status == "conflicts" and any(c.path == path for c in result.conflicts)
        assert phone.table.store.read_exact(path) is None


def test_receiver_with_unreadable_transcript_directory_never_reports_story_as_synced(tmp_path):
    chat, desk, phone = _libraries(tmp_path)
    with desk, phone, serving(phone) as server:
        def sync():
            return transfer(desk.table.store, desk.table.authority, PHONE, server.address)
        assert sync().status == "synced"
        ref = TranscriptRef(chat.campaign_id, chat.chat_id, 1)
        assert story_pages(phone.table.store, chat) == []
        assert not phone("history.page", chat=str(chat)).get("replay_review_required")
        folder = phone.table.store.root.joinpath(*address_parts(ref)).parent
        (folder / "misfiled.json").write_text("{}", encoding="utf-8")
        with pytest.raises(ValueError, match="page_gap"):
            story_pages(phone.table.store, chat)
        report = sync()
        assert any(c.path == "/".join(address_parts(chat)) for c in report.conflicts)


def test_explicit_choice_of_offline_manifest_preserves_unselected_direction_revision(tmp_path):
    from grimoire.peersync import resolve_conflict

    ref, desk, phone = _libraries(tmp_path, second_note=True)
    args = {"chat": str(ref), "page": 1}
    with desk, phone, serving(phone) as server:
        def sync():
            return transfer(desk.table.store, desk.table.authority, PHONE, server.address)
        assert sync().status == "synced"
        desk("history.edit_direction", **args, ordinal=3, expected="original", text="Lower the bell.")
        phone("history.edit_direction", **args, ordinal=4, expected="original", text="Darken the lamp.")
        source = "import:fixture:history"
        path = "/".join(manifest_parts(source))
        assert any(c.path == path for c in sync().conflicts)
        versions = {name: device.table.store.read_source(source).etag for name, device in ((DESKTOP, desk), (PHONE, phone))}
        old = phone.table.store.read_source(source).manifest
        unselected, version = next(iter(old.head_refs().items()))
        chosen = resolve_conflict(desk.table.store, desk.table.authority, PHONE, server.address,
                                  path, versions[DESKTOP], versions)
        assert chosen.status == "resolved", chosen
        assert sync().status == "synced"
        for device in (desk, phone):
            notes = [p["text"] for p in device("history.page", **args, directions=True)["posts"] if p["kind"] == "note"]
            assert notes == ["Lower the bell.", "Keep the light steady."]
            assert device.table.store.read(unselected.at(version)).envelope.payload["text"] == "Darken the lamp."
