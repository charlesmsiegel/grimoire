"""Synthetic 0.2.1 scene markers through the reviewed importer and canonical store."""
import hashlib
import json

import pytest

from grimoire.core.identity import ChatRef, TranscriptRef
from grimoire.history_original import read_original
from grimoire.import_v1 import chat_id_of
from grimoire.recovered_history import RECOVERED_CHAT_SCHEMA, history_page_from_payload, recovered_chat_from_payload
from import_fixtures import ARCHIVE, CAMPAIGN_ID, Env
from store_helpers import OWNER
from v1_fixture import CAMPAIGN, SID, frontmatter, write

IDENTITY = "00000000000000000000000000000001"
SCENE = f"{CAMPAIGN}/scenes/{SID}.md"
CHAT = ChatRef(CAMPAIGN_ID, chat_id_of(f"v1:{ARCHIVE}:{CAMPAIGN}/campaign.md", IDENTITY))


@pytest.fixture
def env(tmp_path):
    env = Env(tmp_path)
    yield env
    env.store.close()


def recovered(env, ref=CHAT):
    current = env.store.read(ref).record
    assert current.schema == RECOVERED_CHAT_SCHEMA
    return recovered_chat_from_payload(ref, current.schema, current.payload)


def test_missing_version_and_presence_only_actor_preserve_exact_scene(env):
    (env.v1 / CAMPAIGN / "pcs/winifred/default.md").unlink()
    ledger = json.loads((env.v1 / CAMPAIGN / "appearances.json").read_bytes())
    ledger["characters/mara"].update(scenes=[], presence={SID: [{"start": 1, "end": 3}]})
    write(env.v1, f"{CAMPAIGN}/appearances.json", json.dumps(ledger))
    source = frontmatter([("title", "Bridge"), ("identity", IDENTITY), ("unknown", "kept only in original")],
        'unspoken preamble\n\n**You:** first\n\n**Winifred:** <!-- grimoire-response {"post_id":"id","excluded":"t"} -->\n'
        'second\n\n**Grimoire (Archivist):** <!-- grimoire-response {"post_id":"id","connection":"secret"} -->\n'
        'third\n\n**\u2063Roll:** four\n\n**\u2063Scene:** five\n\n**\u2063Note:** six\n').replace("\n","\r\n").encode()
    write(env.v1, SCENE, source)
    env.rescan()
    plan = env.plan()
    assert str(CHAT) in [r["chat"] for r in plan.review()["mapping"]["scenes"]]
    plan.apply()
    history = recovered(env)
    assert history.source.sha256 == hashlib.sha256(source).hexdigest()
    assert read_original(env.store, CHAT, history.source, OWNER) == source
    appearances = {a.ref: a for a in history.appearances}
    assert appearances["pcs/winifred"].availability == "missing_locked_version"
    assert not appearances["characters/mara"].member
    assert [(i.start, i.end) for i in appearances["characters/mara"].presence] == [(1, 3)]
    page = TranscriptRef(CAMPAIGN_ID, CHAT.chat_id, 1)
    record = env.store.read(page).record
    posts = history_page_from_payload(page, record.schema, record.payload).posts
    assert [(p.ordinal, p.original_id, p.label, p.kind, p.text) for p in posts] == [
        (0,None,"You","text","first"), (1,"id","Winifred","text","second"),
        (2,"id","Archivist","text","third"), (3,None,"\u2063Roll","roll","four"),
        (4,None,"\u2063Scene","transition","five"), (5,None,"\u2063Note","note","six")]
    assert [p.role for p in posts[:3]] == ["user", "unresolved", "assistant"]
    assert posts[1].excluded and posts[2].stamp == "Archivist"
    assert env.plan().preview() == {}


def test_duplicate_and_absent_scene_identities_remain_distinct(env):
    for i, identity in [(2, IDENTITY), (3, None)]:
        headers = [("title", "Sibling")] + ([("identity", identity)] if identity else [])
        write(env.v1, f"{CAMPAIGN}/scenes/{i:03d}--sibling.md", frontmatter(headers, f"**You:** msg-{i}"))
    env.rescan()
    plan = env.plan()
    rows = plan.review()["mapping"]["scenes"]
    assert len(rows) == 3
    plan.apply()
    histories = [recovered(env, ChatRef.parse(r["chat"])) for r in rows]
    assert len({h.ref for h in histories}) == 3
    assert {h.status for h in histories} == {"scene_identity_duplicate","scene_no_identity"}
    assert all(h.ref != CHAT for h in histories)
    assert sorted(h.source.scene_id or "" for h in histories) == ["", IDENTITY, IDENTITY]


def test_malformed_appearance_ledger_refuses_the_reviewed_inventory(env):
    from grimoire.migrate_v1 import ManifestMismatch
    write(env.v1, f"{CAMPAIGN}/appearances.json", "[invalid")
    findings = env.rescan()["findings"]
    assert any(r["code"] == "invalid_ledger" and r["severity"] == "blocking"
               and f"{CAMPAIGN}/appearances.json" in r["paths"] for r in findings)
    with pytest.raises(ManifestMismatch, match="blocked"):
        env.plan()
    assert not env.store.campaign_chats(CAMPAIGN_ID).records


def test_default_rerun_of_an_incomplete_history_retains_earlier_deselection(env):
    from test_import_v1_mapping import WITHOUT_SERAPHINE
    first = env.plan(WITHOUT_SERAPHINE)
    first.apply()
    review = env.plan().review()
    assert not any("seraphine.default/" in path or "/character/seraphine.json" in path for path in review["writes"])
    history = recovered(env)
    assert [a.availability for a in history.appearances if a.ref == "characters/seraphine"] == ["deselected"]


def test_scene_coordinate_is_verified_against_own_campaign_before_read(env):
    from copy import deepcopy
    from grimoire.import_v1._map import Selection, desired_state
    manifest = deepcopy(env.manifest)
    scene = next(s for s in manifest["scenes"] if s["path"] == SCENE)
    scene["path"] = f"worlds/saltmarch/characters/mara/default.json"
    result = desired_state(manifest, Selection.proposed(manifest), lambda p: (env.v1 / p).read_bytes(), OWNER)
    assert result.campaigns[0].scenes == []
    assert "scene_path_refused" in {r["reason"] for r in result.unresolved}


def test_legacy_second_player_upgrade_preserves_chat_and_rechecks_new_turns(env, monkeypatch):
    from grimoire.core.identity import TurnRef
    from grimoire.store import ScopeRecord, StaleWrite
    from image_fixtures import handle
    from test_archaeologystore_scenarios import prior_without_pages
    from test_import_v1_mapping import _add_second_player
    _add_second_player(env, frontmatter([("name", "Wren")], "A diver."))
    prior_without_pages(monkeypatch)
    env.plan().apply()
    monkeypatch.undo()
    before = env.store.read(CHAT)
    assert before.record.schema == "grimoire.chat/1"
    pending = env.plan()
    assert any(f["code"] == "scene_history_upgrade" for f in pending.review()["flags"])
    turn = TurnRef(CAMPAIGN_ID, "local-turn")
    txn = env.store.transaction()
    txn.put(ScopeRecord(turn, "grimoire.turn/1", {"chat": CHAT.chat_id}, owner=OWNER), None)
    txn.commit(handle())
    with pytest.raises(StaleWrite):
        pending.apply()
    assert env.store.read(CHAT).etag == before.etag
    review = env.plan()
    assert [r["history_status"] for r in review.review()["mapping"]["scenes"]] == ["scene_played_or_referenced"]
    review.apply()
    assert env.store.read(CHAT).etag == before.etag
    assert not env.store.chat_transcript(CHAT).records
    assert env.plan().preview() == {}


def test_existing_incomplete_legacy_edits_and_deletion_survive(env, monkeypatch):
    from dataclasses import replace
    from grimoire.store.layout import address_parts
    from image_fixtures import handle
    from test_archaeologystore_scenarios import prior_without_pages
    from test_import_v1_mapping import WITHOUT_SERAPHINE
    prior_without_pages(monkeypatch)
    env.plan(WITHOUT_SERAPHINE).apply()
    monkeypatch.undo()
    before = env.store.read(CHAT)
    txn = env.store.transaction()
    txn.put(replace(before.record, payload={**before.record.payload, "label": "A local edit"}), before.etag)
    txn.commit(handle())
    edited = env.store.read(CHAT).etag
    plan = env.plan(WITHOUT_SERAPHINE)
    assert [r["history_status"] for r in plan.review()["mapping"]["scenes"]] == ["scene_edited_in_v2"]
    plan.apply()
    assert env.store.read(CHAT).etag == edited and not env.store.chat_transcript(CHAT).records
    env.store.root.joinpath(*address_parts(CHAT)).unlink()
    plan = env.plan(WITHOUT_SERAPHINE)
    assert "scene_deleted_in_v2" in {r["reason"] for r in plan.review()["unresolved"]}
    assert plan.preview() == {}


def test_duplicate_historical_player_names_and_html_comments_do_not_attribute_private_text(env):
    from test_import_v1_mapping import _add_second_player
    _add_second_player(env, frontmatter([("name", "Winifred")], "A different player."))
    write(env.v1, SCENE, frontmatter([("identity", IDENTITY)],
                                    "**Winifred:** Spoken.<!-- private-remark -->\n\n**You:** Fixed."))
    env.rescan()
    env.plan().apply()
    history = recovered(env)
    page = TranscriptRef(CAMPAIGN_ID, CHAT.chat_id, 1)
    record = env.store.read(page).record
    posts = history_page_from_payload(page, record.schema, record.payload).posts
    assert [(p.role, p.text) for p in posts] == [("unresolved", "Spoken."), ("user", "Fixed.")]
    assert b"private-remark" in read_original(env.store, CHAT, history.source, OWNER)


def test_transferred_scope_owner_blocks_recovery_of_previously_omitted_scene(env):
    from dataclasses import replace
    from grimoire.core.identity import ScopeRef
    from grimoire.import_v1 import Selection
    from image_fixtures import handle
    from import_fixtures import SALTMARCH
    skipped = frozenset({f"v1:{ARCHIVE}:{SCENE}"})
    explicit = Selection({"saltmarch": SALTMARCH}, {CAMPAIGN_ID: CAMPAIGN_ID})
    env.plan(replace(explicit, skip=skipped)).apply()
    stored = env.store.read(ScopeRef(CAMPAIGN_ID))
    txn = env.store.transaction()
    txn.put(replace(stored.record, owner="human:other"), stored.etag)
    txn.commit(handle())
    plan = env.plan(explicit)
    assert not plan.review()["mapping"]["scenes"]
    assert "campaign_owner_mismatch" in {r["reason"] for r in plan.review()["unresolved"]}
    assert not any("/scene-file/" in p or "/chats/" in p for p in plan.review()["writes"])


def test_preview_and_receipt_explain_deferred_scene_consumers(env):
    from grimoire.import_v1 import read_receipts

    steering, notes = f"{CAMPAIGN}/scenes/{SID}.steering.json", f"{CAMPAIGN}/authors_notes.json"
    write(env.v1, steering, "[]")
    write(env.v1, notes, "[]")
    env.rescan()
    plan = env.plan()
    plan.apply()
    for report in (plan.review(), read_receipts(env.store, ARCHIVE).report):
        details = {loss["path"]: loss["detail"] for loss in report["losses"]}
        assert all(word in details[steering] for word in ("reroll", "scene review"))
        assert all(word in details[notes] for word in ("standing", "scope", "cadence"))


def test_comments_spanning_markers_keep_hidden_labels_and_text_in_the_original(env):
    from grimoire.play.historical_pages import history_record, story_pages
    from grimoire.reviewapi.views import file_views
    from grimoire.store.layout import address_parts

    text = ("<!-- preamble\n\n**secret speaker:** secret preamble post -->"
            "\n\n**You:** On deck.<!-- long remark\n\n**secret label:** secret dialogue --> Unattributed tail."
            "\n\n**Grimoire:** On shore. <!-- unfinished\n\n**You:** secret ending")
    original = frontmatter([("identity", IDENTITY)], text)
    write(env.v1, SCENE, original)
    env.rescan()
    path = "/".join(address_parts(CHAT))
    plan = env.plan()
    preview = plan.preview()
    displayed = next(row for row in file_views(preview, env.store.read_exact) if row["path"] == path)
    assert "secret" not in str(displayed)
    plan.apply()
    current = env.store.read(CHAT).record
    assert "secret" not in str(current.payload)
    assert env.plan().preview() == {}

    # A reviewed upgrade may replace a chat containing the released scanner's raw speaker stamps.
    # Its unified before/after diff must not reintroduce the hidden label.
    old = json.loads(preview[path])
    old["payload"].pop("v1_history")
    old["payload"]["v1_import"]["posts"] = [{"speaker": "secret legacy speaker"}]
    views = file_views({path: preview[path]}, lambda _: json.dumps(old).encode())
    assert "secret" not in str(views)
    source = history_record(current, CHAT).source
    assert read_original(env.store, CHAT, source, OWNER) == original.encode("utf-8")
    address = TranscriptRef(CAMPAIGN_ID, CHAT.chat_id, 1)
    page = env.store.read(address).record
    posts = history_page_from_payload(address, page.schema, page.payload).posts
    assert [p.ordinal for p in posts] == list(range(5))
    assert "secret" not in str(posts)
    assert any("On deck." in p.text for p in posts)
    assert any("On shore." in p.text for p in posts)
    tail = next(p for p in posts if "Unattributed tail." in p.text)
    assert tail.role == "unresolved" and not tail.label
    witnessed = story_pages(env.store, CHAT)
    assert "secret" not in str(witnessed) and "Unattributed tail." not in str(witnessed)



@pytest.mark.parametrize("world", [None, "missing-parent"])
def test_local_scene_opens_with_its_original_when_parent_world_is_unavailable(env, world):
    from grimoire.import_v1 import Selection
    from grimoire.play.historical_pages import history_record

    fields = [("name", "An isolated campaign"), ("world_copy", "overlay")]
    if world:
        fields.append(("world", world))
    write(env.v1, f"{CAMPAIGN}/campaign.md", frontmatter(fields))
    original = (env.v1 / SCENE).read_bytes()
    env.rescan()
    plan = env.plan(Selection({}, {CAMPAIGN_ID: CAMPAIGN_ID}))
    plan.apply()
    history = history_record(env.store.read(CHAT).record, CHAT)
    assert history.status != "complete"
    assert read_original(env.store, CHAT, history.source, OWNER) == original
    assert plan.review()["mapping"]["scenes"][0]["chat"] == str(CHAT)
