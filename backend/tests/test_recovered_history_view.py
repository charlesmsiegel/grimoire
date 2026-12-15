"""A historical V1 scene opens from Chats with original labels and explicit stage directions."""
import base64
import json
from dataclasses import replace
from hashlib import sha256

import pytest

from grimoire import recovered_history as h
from grimoire.core.identity import ChatRef, LegacyId, ScopeRef, SourceRef, TranscriptRef
from grimoire.import_v1 import plan_import, read_receipts
from grimoire.peersync import transfer
from grimoire.store import ScopeRecord
from grimoire.store.envelope import scope_record_document
from grimoire.store.jsonfmt import render
from grimoire.store.layout import address_parts
from grimoire.textapi import ApiRefused
from grimoire.transcripts import TRANSCRIPT_SCHEMA, Post, Speaker, TranscriptPage, Variant, page_to_payload
from import_fixtures import ARCHIVE, CLOCK, build_two_npc_library, reviewed_manifest
from peersync_helpers import DESKTOP, PHONE, Device, paired, serving
from store_helpers import OWNER
from textapi_fixtures import Device as Screen
from v1_fixture import CAMPAIGN, SID, STAMP, frontmatter, write


def stored_history(desk, *, second_note=False, legacy_prefix=False):
    root = desk.store.root.parent
    v1 = build_two_npc_library(root / "v1")
    home = root / "home"
    home.mkdir()
    path = f"{CAMPAIGN}/scenes/{SID}.md"
    ledger = v1 / CAMPAIGN / "appearances.json"
    appearances = json.loads(ledger.read_text(encoding="utf-8"))
    appearances["pcs/winifred"]["version"] = "missing"
    ledger.write_text(json.dumps(appearances), encoding="utf-8")
    body = (
        "**You:** A bell.\n\n"
        '**Rowan:** <!-- grimoire-response {"excluded": "2026-01-01T00:00:00Z"} -->\nFaded.\n\n'
        "**\u2063Roll:** A six.\n\n"
        "**\u2063Note:** Let the bell echo.\n"
    )
    if second_note:
        body += "\n**\u2063Note:** Keep the light steady.\n"
    raw = frontmatter([("title", "Late tide"), ("created", STAMP), ("updated", STAMP),
                       ("identity", "00000000000000000000000000000001")], body).encode()
    write(v1, path, raw)
    reviewed = reviewed_manifest(v1, desk.store.root, home)
    plan_import(desk.store, v1, reviewed, handle=desk.handle, owner=OWNER,
                clock=lambda: CLOCK, home=home, environ={}).apply()
    scene, = read_receipts(desk.store, ARCHIVE).mapping["scenes"]
    ref = ChatRef.parse(scene["chat"])
    assert scene["legacy_id"] == str(LegacyId(ARCHIVE, path))
    assert scene["sha256"] == sha256(raw).hexdigest() and scene["original"]
    v1.rename(root / "offline")
    if legacy_prefix:
        _add_legacy_prefix(desk, ref)
    return ref, raw


def _add_legacy_prefix(desk, ref):
    """Keep the test's mixed older prefix plus verified typed page layout."""
    stored = desk.store.read(ref)
    history = h.recovered_chat_from_payload(ref, stored.record.schema, stored.record.payload)
    assert history.first_page == 1 and history.page_count == 1
    prefix = TranscriptRef(ref.campaign_id, ref.chat_id, 1)
    typed = desk.store.read(prefix)
    following = TranscriptRef(ref.campaign_id, ref.chat_id, 2)
    old = TranscriptPage(prefix, (Post("p1", Speaker("user", None, "You"), (Variant("A bell."),), 0),),
                         {"legacy_id": str(LegacyId(history.source.archive_id, history.source.path)),
                          "sha256": history.source.sha256})
    txn = desk.store.transaction()
    txn.put(replace(stored.record, payload=h.recovered_chat_to_payload(replace(history, first_page=2))), stored.etag)
    txn.put(replace(typed.record, address=following), None)
    txn.commit(desk.handle)
    # Build the older store layout before it is ever read or synced by this test.
    # The native transaction API correctly treats transcript pages as create-only.
    legacy = ScopeRecord(prefix, TRANSCRIPT_SCHEMA, page_to_payload(old), owner=OWNER)
    desk.store.root.joinpath(*address_parts(prefix)).write_bytes(render(scope_record_document(legacy, None)))


def test_table_and_author_can_read_original_history_without_seating_anyone(tmp_path):
    desk = Device(tmp_path, DESKTOP)
    ref, _ = stored_history(desk)
    desk.close()
    with Screen(tmp_path / DESKTOP) as screen:
        opened = screen("open", chat=str(ref))
        assert opened["label"] == "Late tide"
        assert opened["recovered_history"]["status"] == "cast_review_required"
        assert not opened["state"]["seated"]
        assert "Let the bell echo." not in str(opened)
        assert screen("chats", limit=50)["chats"][0]["label"] == "Late tide"
        args = {"chat": str(ref), "page": 1}
        table = screen("history.page", **args)
        assert [row["label"].removeprefix("\u2063") for row in table["posts"]] == ["You", "Rowan", "Roll"]
        assert (table["posts"][2]["kind"], table["posts"][2]["text"]) == ("roll", "A six.")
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


@pytest.mark.parametrize("missing", ("scope", "receipt"))
def test_incomplete_replay_scope_holds_ordinary_history_and_checks_independent_original(tmp_path, missing):
    desk = Device(tmp_path, DESKTOP)
    try:
        chat, raw = stored_history(desk)
        root = desk.store.root
        approval = (ScopeRef(chat.campaign_id) if missing == "scope"
                    else SourceRef(f"import:{ARCHIVE}", "receipt", "runs", "r1"))
    finally:
        desk.close()
    root.joinpath(*address_parts(approval)).unlink()
    with Screen(root) as screen:
        args = {"chat": str(chat), "page": 1}
        table = screen("history.page", **args)
        assert table["posts"] == [] and table["replay_review_required"]
        assert screen("history.page", **args, directions=True)["posts"] == []
        with pytest.raises(ApiRefused) as edit:
            screen("history.edit_direction", **args, ordinal=3, expected="original", text="Changed.")
        assert edit.value.reason == "replay_review_required"
        with pytest.raises(ApiRefused) as table_original:
            screen("history.original", **args)
        assert table_original.value.reason == "original_requires_director"
        if missing == "scope":
            original = screen("history.original", **args, audience="director")
            assert base64.b64decode(original["data"]) == raw
        else:
            with pytest.raises(ApiRefused) as director_original:
                screen("history.original", **args, audience="director")
            assert director_original.value.reason == "original_unavailable"
        assert not screen.prompts()


def test_original_of_previously_edited_chat_opens_via_its_receipt(tmp_path, monkeypatch):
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
