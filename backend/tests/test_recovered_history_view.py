"""A historical V1 scene opens from Chats with original labels and explicit stage directions."""
import base64
from hashlib import sha256

import pytest

from grimoire import recovered_history as h
from grimoire.history_original import original_records
from grimoire.peersync import transfer
from grimoire.textapi import ApiRefused

from grimoire.core.identity import ChatRef, TranscriptRef
from grimoire.store import ScopeRecord, SourceManifest
from peersync_helpers import DESKTOP, PHONE, Device, paired, serving
from store_helpers import OWNER
from textapi_fixtures import Device as Screen


def stored_history(desk, *, second_note=False):
    ref = ChatRef("shore", "late-tide")
    raw = b"**You:** A bell.\n"
    source = h.HistorySource("fixture", "shore", "campaigns/shore/scenes/01--shore.md",
                             sha256(raw).hexdigest(), len(raw), "a" * 32)
    history = h.RecoveredChat(ref, "Late tide", source, (), "cast_pending", page_count=1, first_page=2)
    posts = (h.HistoricalPost(0, None, "You", "user", "text", "A bell."),
             h.HistoricalPost(1, "repeat", "Rowan", "unresolved", "text", "Faded.", excluded=True),
             h.HistoricalPost(2, "repeat", "Roll", "system", "roll", "A six."),
             h.HistoricalPost(3, None, "Note", "system", "note", "Let the bell echo."))
    if second_note:
        posts += (h.HistoricalPost(4, None, "Note", "system", "note", "Keep the light steady."),)
    address = TranscriptRef(ref.campaign_id, ref.chat_id, 2)
    first = h.HistoryPage(address, source.sha256, posts)
    txn = desk.store.transaction()
    txn.put(SourceManifest(f"import:{source.archive_id}", OWNER, "Import source files"), None)
    for record in original_records(ref, source, raw, OWNER):
        txn.put(record, None)
    txn.put(ScopeRecord(ref, h.RECOVERED_CHAT_SCHEMA, h.recovered_chat_to_payload(history), owner=OWNER), None)
    from grimoire.transcripts import TRANSCRIPT_SCHEMA, Post, Speaker, TranscriptPage, Variant, page_to_payload
    from grimoire.core.identity import LegacyId
    prefix = TranscriptRef(ref.campaign_id, ref.chat_id, 1)
    old = TranscriptPage(prefix, (Post("p1", Speaker("user", None, "You"), (Variant("A bell."),), 0),),
                         {"legacy_id": str(LegacyId(source.archive_id, source.path)), "sha256": source.sha256})
    txn.put(ScopeRecord(prefix, TRANSCRIPT_SCHEMA, page_to_payload(old), owner=OWNER), None)
    txn.put(ScopeRecord(address, h.HISTORY_PAGE_SCHEMA, h.history_page_to_payload(first), owner=OWNER), None)
    txn.commit(desk.handle)
    return ref, raw


def test_table_and_author_can_read_original_history_without_seating_anyone(tmp_path):
    desk = Device(tmp_path, DESKTOP)
    ref, _ = stored_history(desk)
    desk.close()
    with Screen(tmp_path / DESKTOP) as screen:
        opened = screen("open", chat=str(ref))
        assert opened["label"] == "Late tide"
        assert opened["recovered_history"]["status"] == "cast_pending"
        assert "Let the bell echo." not in str(opened)
        assert screen("chats", limit=50)["chats"][0]["label"] == "Late tide"
        args = {"chat": str(ref), "page": 1}
        table = screen("history.page", **args)
        assert [row["label"] for row in table["posts"]] == ["You", "Rowan", "Roll"]
        assert table["posts"][1]["excluded"] and table["posts"][1]["role"] == "unresolved"
        director = screen("history.page", **args, directions=True)
        assert director["posts"][-1]["text"] == "Let the bell echo."
        assert director["posts"][-1]["ordinal"] == 3
        edited = screen("history.edit_direction", **args, ordinal=3, expected=director["posts"][-1]["revision"],
                        text="Let the bell fall silent.")
        assert edited["posts"][-1]["text"] == "Let the bell fall silent."
        assert edited["posts"][-1]["ordinal"] == 3 and edited["posts"][-1]["kind"] == "note"
        with pytest.raises(ApiRefused, match="changed"):
            screen("history.edit_direction", **args, ordinal=3, expected=director["posts"][-1]["revision"], text="A race.")
        assert "Let the bell fall silent." not in str(screen("history.page", **args))
        assert not screen.prompts()


def test_owner_edits_synced_direction_and_reopens_unchanged_original_on_both_devices(tmp_path):
    desktop, phone, _ = paired(tmp_path)
    try:
        ref, raw = stored_history(desktop)
        with serving(phone) as server:
            assert transfer(desktop.store, desktop.authority, PHONE, server.address).status == "synced"
    finally:
        phone.close()
        desktop.close()

    args = {"chat": str(ref), "page": 1}
    with Screen(tmp_path / PHONE) as receiver:
        note = receiver("history.page", **args, directions=True)["posts"][-1]
        receiver("history.edit_direction", **args, ordinal=note["ordinal"], expected=note["revision"], text="Hold here.")
        assert base64.b64decode(receiver("history.original", **args)["data"]) == raw
        assert receiver.prompts() == []

    phone = Device.reopen(tmp_path, PHONE)
    desktop = Device.reopen(tmp_path, DESKTOP)
    try:
        with serving(desktop) as server:
            assert transfer(phone.store, phone.authority, DESKTOP, server.address).status == "synced"
            assert transfer(phone.store, phone.authority, DESKTOP, server.address).status == "synced"
    finally:
        phone.close()
        desktop.close()

    with Screen(tmp_path / DESKTOP) as sender:
        assert sender("history.page", **args, directions=True)["posts"][-1]["text"] == "Hold here."
        assert "Hold here." not in str(sender("history.page", **args))
        assert base64.b64decode(sender("history.original", **args)["data"]) == raw
        assert sender.prompts() == []


def test_original_of_previously_edited_chat_opens_via_its_receipt(tmp_path, monkeypatch):
    from dataclasses import replace
    from grimoire.app.appapi import AppApi
    from image_fixtures import handle
    from import_fixtures import ARCHIVE, Env
    from scene_fixtures import V1_CHAT, secure
    from test_archaeologystore_scenarios import prior_without_pages
    from test_import_v1_mapping import WITHOUT_SERAPHINE
    from v1_fixture import CAMPAIGN, SID

    env = Env(tmp_path)
    original = (env.v1 / CAMPAIGN / "scenes" / (SID + ".md")).read_bytes()
    with monkeypatch.context() as prior:
        prior_without_pages(prior)
        env.plan(WITHOUT_SERAPHINE).apply()
    stored = env.store.read(V1_CHAT)
    txn = env.store.transaction()
    txn.put(replace(stored.record, payload={**stored.record.payload, "label": "My revised title"}), stored.etag)
    txn.commit(handle())
    env.plan(WITHOUT_SERAPHINE).apply()
    env.store.close()
    env.v1.rename(tmp_path / "offline")
    folder = tmp_path / "v2"
    secure(folder)
    with Screen(folder) as screen:
        view = screen("open", chat=str(V1_CHAT))
        assert view["label"] == "My revised title"
        assert view["recovered_history"]["status"] == "scene_edited_in_v2"
        result = screen("history.original", chat=str(V1_CHAT), page=1)
        assert base64.b64decode(result["data"]) == original
        assert result["sha256"] == sha256(original).hexdigest()
        coverage = AppApi(screen.api).call("imports.v1_file_coverage", {
            "archive_id": ARCHIVE, "path": f"{CAMPAIGN}/scenes/{SID}.md",
        })
        statuses = {use["operation"]: use["status"] for use in coverage["rows"][0]["uses"]}
        assert statuses == {"read_transcript": "pending", "read_original": "verified"}
        assert not screen.prompts()


def test_approved_future_cast_and_title_open_through_the_normal_chat_view(tmp_path):
    from grimoire.core.authority import DIRECTOR
    from scene_fixtures import MARA, V1_CHAT, WINIFRED
    from test_recovered_future_cast import choices, control, imported

    with Screen(imported(tmp_path)) as screen:
        chat = str(V1_CHAT)
        pending = screen("open", chat=chat)
        control(screen, WINIFRED, OWNER)
        control(screen, MARA, DIRECTOR)
        preview = screen("history.cast_preview", chat=chat, bindings=choices(screen))
        screen("history.cast_apply", chat=chat, **preview)
        view = screen("open", chat=chat)
        assert view["label"] == pending["label"]
        assert view["recovered_history"]["playable"]
        assert view["scope"]["campaign"] == V1_CHAT.campaign_id
        assert {member["actor"] for member in view["cast"]} == {str(MARA), str(WINIFRED)}
        assert screen("continue", chat=chat)["turns"] == []


def test_grimoire_label_survives_normal_chat_and_copy_without_becoming_actor_dialogue(tmp_path):
    from grimoire.play.history import history_pages
    from grimoire.scene.transcript import imported_history, imported_table
    from grimoire.scenetransfer.history import page_items
    from grimoire.transcripts import TranscriptPage
    from scene_fixtures import MARA, V1_CHAT, v1_library

    line = "The lanterns dim."
    folder = v1_library(tmp_path, append_scene="**Grimoire:** " + line)
    with Screen(folder) as screen:
        assert {"speaker": "Grimoire", "text": line} in screen("open", chat=str(V1_CHAT))["history"]
        pages, problems = history_pages(screen.table.store, V1_CHAT)
        assert not problems
        item, = [i for i in page_items(V1_CHAT, pages, [MARA], {}, None) if i.post.variants[0].text == line]
        assert item.heard_by is None
        copied = TranscriptPage(pages[0].ref, (item.post,), {})
        assert imported_table([copied], {}) == (("Grimoire", line),)
        assert not imported_history([copied], [MARA], {}).heard


def test_malformed_old_attachment_leaves_the_current_chat_readable(tmp_path):
    from dataclasses import replace
    from textapi_fixtures import desktop_library

    folder, chat = desktop_library(tmp_path)
    with Screen(folder) as screen:
        store = screen.table.store
        stored = store.read(chat)
        expected = screen("open", chat=str(chat))
        transaction = store.transaction()
        transaction.put(replace(stored.record, payload={**stored.record.payload, "v1_import": {"legacy_id": 17}}),
                        stored.etag)
        transaction.commit(screen.table.owner)
        scene = screen("open", chat=str(chat))
        assert scene["label"] == expected["label"] and scene["cast"] == expected["cast"]
        assert any(issue["code"] == "history_unreadable" for issue in scene["problems"])
        with pytest.raises(ApiRefused) as attachment:
            screen("history.original", chat=str(chat))
        assert attachment.value.reason == "history_unreadable"
        assert screen.prompts() == []
