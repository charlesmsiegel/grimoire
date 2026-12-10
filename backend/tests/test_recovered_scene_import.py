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


def test_legacy_scene_receipt_can_upgrade_with_reviewed_response_sidecar(env, monkeypatch):
    from grimoire.import_v1 import read_receipts
    from grimoire.play.historical_pages import history_record
    from grimoire.scene_responses.library import pinned_files
    from grimoire.store.layout import address_parts
    from test_archaeologystore_scenarios import prior_without_pages

    prior_without_pages(monkeypatch)
    env.plan().apply()
    monkeypatch.undo()
    path = "/".join(address_parts(CHAT))
    assert env.store.read(CHAT).record.schema == "grimoire.chat/1"
    legacy_proof = read_receipts(env.store, ARCHIVE).desired[path]
    sidecar = SCENE[:-3] + ".alts.json"
    alternate = {"guidance": "", "segments": [{"speaker": "Mara", "content": "A tide chart."}]}
    raw = json.dumps({"anchor": 1, "runs": [alternate]})
    write(env.v1, sidecar, raw)
    env.rescan()
    plan = env.plan()
    review = plan.review()
    assert any(f["code"] == "scene_history_upgrade" for f in review["flags"])
    assert "scene_provenance_unverified" not in {row["reason"] for row in review["unresolved"]}
    env.v1.rename(env.v1.with_name("offline"))
    plan.apply()
    assert read_receipts(env.store, ARCHIVE).desired[path] == legacy_proof
    record = env.store.read(CHAT).record
    history = history_record(record, CHAT)
    assert history is not None and history.status == "complete"
    assert "Winifred" in record.extra["response_players"]
    assert sidecar in pinned_files(env.store, history, record, OWNER)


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


@pytest.mark.parametrize("legacy", [False, True])
def test_identity_collision_after_receipt_keeps_one_history_per_source_file(env, monkeypatch, legacy):
    from grimoire.history_cast import CastRefused, _eligible
    from test_archaeologystore_scenarios import prior_without_pages

    if legacy:
        prior_without_pages(monkeypatch)
    env.plan().apply()
    monkeypatch.undo()
    original = (env.v1 / SCENE).read_bytes()
    other = f"{CAMPAIGN}/scenes/002--crossing.md"
    write(env.v1, other, frontmatter([("identity", IDENTITY)], "**You:** Other crossing."))
    env.rescan()
    plan = env.plan()
    rows = plan.review()["mapping"]["scenes"]
    assert len({r["chat"] for r in rows}) == 2
    assert next(r for r in rows if r["legacy_id"].endswith(SCENE))["chat"] == str(CHAT)
    plan.apply()
    refs = set(env.store.campaign_chats(CAMPAIGN_ID).records)
    assert refs == {ChatRef.parse(r["chat"]) for r in rows}
    for ref in refs:
        history = recovered(env, ref)
        assert history.status == "scene_identity_duplicate"
        with pytest.raises(CastRefused):
            _eligible(history)
    assert read_original(env.store, CHAT, recovered(env).source, OWNER) == original
    assert env.plan().preview() == {}
    (env.v1 / other).unlink()
    env.rescan()
    env.plan().apply()
    assert set(env.store.campaign_chats(CAMPAIGN_ID).records) == refs
    assert recovered(env).status in {"cast_review_required", "scene_identity_reconciled"}
    _eligible(recovered(env))
    assert env.plan().preview() == {}


def test_identity_collision_respects_local_edit(env):
    from dataclasses import replace
    from image_fixtures import handle

    env.plan().apply()
    prev = env.store.read(CHAT)
    tx = env.store.transaction()
    tx.put(replace(prev.record, payload={**prev.record.payload, "label": "Edited locally"}), prev.etag)
    tx.commit(handle())
    before = env.store.read(CHAT).etag
    write(env.v1, f"{CAMPAIGN}/scenes/002--same.md", frontmatter([("identity", IDENTITY)], "**You:** Second file."))
    env.rescan()
    plan = env.plan()
    row = next(r for r in plan.review()["mapping"]["scenes"] if r["legacy_id"].endswith(SCENE))
    assert (row["chat"], row["history_status"]) == (str(CHAT), "scene_edited_in_v2")
    plan.apply()
    assert len(env.store.campaign_chats(CAMPAIGN_ID).records) == 2
    assert env.store.read(CHAT).etag == before and env.plan().preview() == {}


@pytest.mark.parametrize("missing", [False, True])
def test_departed_player_retains_presence_without_changing_an_ordinary_speaker_role(env, missing):
    ledger = json.loads((env.v1 / CAMPAIGN / "appearances.json").read_bytes())
    ledger["pcs/winifred"].update(scenes=[], presence={SID: [{"start": 0, "end": 1}]})
    write(env.v1, f"{CAMPAIGN}/appearances.json", json.dumps(ledger))
    if missing:
        (env.v1 / CAMPAIGN / "pcs/winifred/default.md").unlink()
    write(env.v1, SCENE, frontmatter([("identity", IDENTITY)], "**You:** Before.\n\n**Winifred:** After departure."))
    scene = env.rescan()["scenes"][0]
    assert [p["role"] for p in scene["posts"]] == ["user", "assistant"]
    env.plan().apply()
    departed = next(a for a in recovered(env).appearances if a.ref == "pcs/winifred")
    assert not departed.member and departed.presence[0].end == 1
    address = TranscriptRef(CAMPAIGN_ID, CHAT.chat_id, 1)
    page = env.store.read(address).record
    assert [(p.label, p.role) for p in history_page_from_payload(address, page.schema, page.payload).posts] == [
        ("You", "user"), ("Winifred", "assistant")]


def test_duplicate_first_survivor_retains_its_file_address_for_deliberate_future_review(env):
    from grimoire.history_cast import _eligible
    other = f"{CAMPAIGN}/scenes/002--sibling.md"
    write(env.v1, other, frontmatter([("identity", IDENTITY)], "**You:** On the quay."))
    env.rescan()
    rows = env.plan().apply().review["mapping"]["scenes"]
    survivor = ChatRef.parse(next(row["chat"] for row in rows if row["legacy_id"].endswith(SCENE)))
    before = {ref: p.etag for ref, p in env.store.chat_transcript(survivor).records.items()}
    (env.v1 / other).unlink()
    env.rescan()
    assert env.plan().apply().review["mapping"]["scenes"][0]["chat"] == str(survivor)
    history = recovered(env, survivor)
    _eligible(history)
    assert history.status == "scene_identity_reconciled"
    from grimoire.historical_stage import stage_base_ref
    stage = env.store.check_definition(stage_base_ref(history))
    assert stage.envelope.payload["chat"] == str(survivor)
    assert stage.envelope.payload["source"] == history.source.sha256
    assert {ref: p.etag for ref, p in env.store.chat_transcript(survivor).records.items()} == before
    assert env.plan().preview() == {}
    from scene_fixtures import secure
    from textapi_fixtures import Device
    folder = env.store.root
    env.store.close()
    secure(folder)
    with Device(folder) as screen:
        options = screen("history.cast_options", chat=str(survivor))
        assert options["slots"]
        bindings = [{"slot": s["slot"], "actor": None, "role": None, "pin": None} for s in options["slots"]]
        preview = screen("history.cast_preview", chat=str(survivor), bindings=bindings)
        assert screen("history.cast_apply", chat=str(survivor), **preview)["applied"]


def test_new_file_cannot_inherit_a_different_absent_files_previous_identity(env):
    from grimoire.history_cast import _eligible

    env.plan().apply()
    original = env.store.read(CHAT)
    (env.v1 / SCENE).unlink()
    other = f"{CAMPAIGN}/scenes/002--renamed.md"
    write(env.v1, other, frontmatter([("identity", IDENTITY)], "**You:** Separate original."))
    env.rescan()
    row = env.plan().apply().review["mapping"]["scenes"][0]
    ref = ChatRef.parse(row["chat"])
    assert ref != CHAT and ref.chat_id.startswith("file-")
    assert env.store.read(CHAT).etag == original.etag
    assert recovered(env, ref).source.path == other
    _eligible(recovered(env, ref))
    assert env.plan().preview() == {}


@pytest.mark.parametrize("fault", ["other-campaign", "foreign-address", "two-owners", "forged-pin"])
def test_receipt_cannot_redirect_scene_or_create_an_extra_owner(env, fault):
    from grimoire.store.layout import address_parts

    first = env.plan().apply()
    before = env.store.read(CHAT).etag
    receipt_file = env.store.root.joinpath(*address_parts(first.receipt))
    document = json.loads(receipt_file.read_bytes())
    rows = document["payload"]["mapping"]["scenes"]
    other = str(ChatRef("elsewhere", CHAT.chat_id)) if fault == "other-campaign" else str(ChatRef(CAMPAIGN_ID, "foreign"))
    if fault == "two-owners":
        rows.append({**rows[0], "chat": other})
    elif fault == "forged-pin":
        rows[0]["original"] += "other"
    else:
        rows[0]["chat"] = other
    receipt_file.write_text(json.dumps(document), encoding="utf-8")
    write(env.v1, f"{CAMPAIGN}/scenes/002--twin.md", frontmatter([("identity", IDENTITY)], "**You:** Second."))
    env.rescan()
    plan = env.plan()
    assert not any(row["legacy_id"].endswith(SCENE) for row in plan.review()["mapping"]["scenes"])
    assert any(row["reason"] == "scene_provenance_unverified" and row["legacy_id"].endswith(SCENE)
               for row in plan.review()["unresolved"])
    plan.apply()
    assert env.store.read(CHAT).etag == before
    assert len(env.store.campaign_chats(CAMPAIGN_ID).records) == 2


@pytest.mark.parametrize("change", ["turn", "direction", "deleted"])
def test_identity_collision_rechecks_existing_owner_at_apply_and_preserves_new_local_state(env, change):
    from grimoire import history_directions
    from grimoire.core.identity import TurnRef
    from grimoire.play.historical_pages import history_record
    from grimoire.store import RecordEnvelope, ScopeRecord, SourceManifest, StaleWrite
    from grimoire.store.layout import address_parts
    from image_fixtures import handle

    write(env.v1, SCENE, frontmatter([("identity", IDENTITY)], "**You:** A bell.\n\n**\u2063Note:** Wait."))
    env.rescan()
    env.plan().apply()
    original = env.store.read(CHAT)
    history = history_record(original.record, CHAT)
    write(env.v1, f"{CAMPAIGN}/scenes/002--sibling.md", frontmatter([("identity", IDENTITY)], "**You:** Another pier."))
    env.rescan()
    pending = env.plan()
    if change == "deleted":
        env.store.root.joinpath(*address_parts(CHAT)).unlink()
    else:
        txn = env.store.transaction()
        if change == "turn":
            txn.put(ScopeRecord(TurnRef(CAMPAIGN_ID, "local-turn"), "grimoire.turn/1", {"chat": CHAT.chat_id}, OWNER), None)
        else:
            ref = history_directions.direction_ref(history, 1)
            data = {"chat": str(CHAT), "ordinal": 1, "original_sha256": history.source.sha256,
                    "previous": "original", "text": "Hold here instead."}
            version = history_directions.revision_of(data)
            txn.put(RecordEnvelope(ref.at(version), data, owner=OWNER, extra={"schema": history_directions.SCHEMA}), None)
            txn.put(SourceManifest(ref.source, OWNER, "Scene directions", heads={f"{ref.kind}/{ref.entity_id}": version},
                                   extra={"history_directions": ARCHIVE}), None)
        txn.commit(handle())
    with pytest.raises(StaleWrite):
        pending.apply()
    assert len(env.store.campaign_chats(CAMPAIGN_ID).records) == (0 if change == "deleted" else 1)
    expected = {"deleted": "scene_deleted_in_v2", "turn": "scene_played_or_referenced", "direction": "scene_edited_in_v2"}[change]
    for _ in range(2):
        plan = env.plan()
        assert any(r["reason"] == expected and r["legacy_id"].endswith(SCENE) for r in plan.review()["unresolved"])
        plan.apply()
    if change != "deleted":
        assert env.store.read(CHAT).etag == original.etag
    assert env.plan().preview() == {}


def test_future_review_of_a_file_address_requires_the_actual_unique_import_receipt(env):
    from dataclasses import replace
    from grimoire.recovered_history import recovered_chat_to_payload
    from grimoire.textapi import ApiRefused
    from image_fixtures import handle
    from scene_fixtures import secure
    from textapi_fixtures import Device

    different = f"{CAMPAIGN}/scenes/002--cast.md"
    write(env.v1, different, frontmatter([("identity", IDENTITY)], "**You:** Along the beach."))
    env.rescan()
    rows = env.plan().apply().review["mapping"]["scenes"]
    chosen = ChatRef.parse(next(r["chat"] for r in rows if r["legacy_id"].endswith(different)))
    saved = env.store.read(chosen)
    forged = replace(recovered(env, chosen), status="scene_identity_reconciled")
    tx = env.store.transaction()
    tx.put(replace(saved.record, payload=recovered_chat_to_payload(forged)), saved.etag)
    tx.commit(handle())
    folder = env.store.root
    env.store.close()
    secure(folder)
    with Device(folder) as screen:
        with pytest.raises(ApiRefused) as refused:
            screen("history.cast_preview", chat=str(chosen), bindings=[])
        assert refused.value.reason == "history_review_required"


def _old_receipt(env, ref):
    from grimoire.store.layout import address_parts
    path = env.store.root.joinpath(*address_parts(ref))
    doc = json.loads(path.read_bytes())
    del doc["payload"]["scene_identities"]
    path.write_text(json.dumps(doc), encoding="utf-8")


@pytest.mark.parametrize("layout", ["legacy", "paged"])
def test_eligible_history_remains_reviewable_through_existing_and_paged_receipts(env, layout, monkeypatch):
    from grimoire.import_v1 import _receipts
    from scene_fixtures import secure
    from test_import_v1_mapping import WITHOUT_SERAPHINE
    from textapi_fixtures import Device

    if layout == "paged":
        monkeypatch.setattr(_receipts, "_RECEIPT_BYTES", 6000)
    result = env.plan(WITHOUT_SERAPHINE).apply()
    if layout == "legacy":
        _old_receipt(env, result.receipt)
    else:
        assert env.store.read(result.receipt).envelope.extra["schema"] == _receipts.INDEX_SCHEMA
    folder = env.store.root
    env.store.close()
    secure(folder)
    with Device(folder) as screen:
        assert screen("history.cast_options", chat=str(CHAT))["slots"]


def test_invalid_receipted_scene_proof_refuses_import(env):
    from grimoire.import_v1 import ImportRefused
    from grimoire.store.layout import address_parts

    ref = env.plan().apply().receipt
    path = env.store.root.joinpath(*address_parts(ref))
    doc = json.loads(path.read_bytes())
    doc["payload"]["scene_identities"] = {str(CHAT): {"identity": []}}
    path.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(ImportRefused) as refused:
        env.plan()
    assert refused.value.reason == "receipt_unavailable"


@pytest.mark.parametrize("operation", ["options", "preview", "apply"])
def test_duplicate_at_canonical_address_cannot_claim_an_eligible_status(env, operation):
    from dataclasses import replace
    from grimoire.recovered_history import recovered_chat_to_payload
    from grimoire.textapi import ApiRefused
    from image_fixtures import handle
    from scene_fixtures import secure
    from textapi_fixtures import Device

    env.plan().apply()
    twin = f"{CAMPAIGN}/scenes/002--second.md"
    write(env.v1, twin, frontmatter([("identity", IDENTITY)], "**You:** Two."))
    env.rescan()
    env.plan().apply()
    saved = env.store.read(CHAT)
    blocked = recovered(env)
    assert blocked.status == "scene_identity_duplicate"
    fake = replace(blocked, status="cast_review_required")
    tx = env.store.transaction()
    tx.put(replace(saved.record, payload=recovered_chat_to_payload(fake)), saved.etag)
    tx.commit(handle())
    folder = env.store.root
    env.store.close()
    secure(folder)
    with Device(folder) as screen:
        absent = [{"slot": a.ref, "actor": None, "role": None, "pin": None} for a in fake.appearances]
        with pytest.raises(ApiRefused) as refused:
            screen("history.cast_" + operation, chat=str(CHAT), bindings=absent, expected="x" * 64)
        assert refused.value.reason == "history_review_required"


@pytest.mark.parametrize("legacy_receipt", [False, True])
def test_approved_canonical_history_loses_play_authority_when_later_review_finds_a_duplicate(env, legacy_receipt):
    from grimoire.effective import chat_snapshot
    from grimoire.history_cast import CastRefused
    from grimoire.scene import SceneRefused
    from grimoire.textapi import ApiRefused
    from scene_fixtures import secure
    from test_import_v1_mapping import WITHOUT_SERAPHINE
    from textapi_fixtures import Device

    env.plan(WITHOUT_SERAPHINE).apply()
    folder = env.store.root
    env.store.close()
    secure(folder)
    with Device(folder) as screen:
        env.store = screen.table.store
        history = recovered(env)
        absent = [{"slot": a.ref, "actor": None, "role": None, "pin": None} for a in history.appearances]
        review = screen("history.cast_preview", chat=str(CHAT), bindings=absent)
        screen("history.cast_apply", chat=str(CHAT), **review)
        previous = env.store.read(CHAT)
        write(env.v1, f"{CAMPAIGN}/scenes/002--overlap.md", frontmatter([("identity", IDENTITY)], "**You:** Two."))
        env.rescan()
        result = env.plan(WITHOUT_SERAPHINE, grant=screen.table.owner).apply()
        if legacy_receipt:
            _old_receipt(env, result.receipt)
        assert env.store.read(CHAT).etag == previous.etag
        with pytest.raises(CastRefused, match="identity"):
            chat_snapshot(screen.table.store.load(), CHAT)
        with pytest.raises(SceneRefused) as refused:
            screen.api.runner.post(CHAT, screen.table.owner, "A new line.")
        assert refused.value.reason == "history_review_required"
        assert not screen("open", chat=str(CHAT))["recovered_history"]["playable"]
        with pytest.raises(ApiRefused) as stopped:
            screen("continue", chat=str(CHAT))
        assert stopped.value.reason == "history_review_required"


@pytest.mark.parametrize("identical", [True, False])
def test_renamed_former_survivor_never_allocates_a_third_chat(env, identical):
    from dataclasses import replace
    from image_fixtures import handle

    twin = f"{CAMPAIGN}/scenes/002--twin.md"
    raw = (env.v1 / SCENE).read_bytes()
    write(env.v1, twin, raw if identical else frontmatter([("identity", IDENTITY)], "**You:** Different."))
    env.rescan()
    rows = env.plan().apply().review["mapping"]["scenes"]
    survivor = ChatRef.parse(next(r["chat"] for r in rows if r["legacy_id"].endswith(SCENE)))
    (env.v1 / twin).unlink()
    env.rescan()
    env.plan().apply()
    assert recovered(env, survivor).status == "scene_identity_reconciled"
    saved = env.store.read(survivor)
    tx = env.store.transaction()
    tx.put(replace(saved.record, payload={**saved.record.payload, "label": "My revised label"}), saved.etag)
    tx.commit(handle())
    before = {r: d.etag for r, d in env.store.campaign_chats(CAMPAIGN_ID).records.items()}
    new = f"{CAMPAIGN}/scenes/003--renamed.md"
    (env.v1 / SCENE).rename(env.v1 / new)
    env.rescan()
    for _ in range(2):
        plan = env.plan()
        assert not any("/chats/" in path for path in plan.review()["writes"])
        assert any(row["reason"] in {"v1_changed", "scene_provenance_unverified"}
                   and row["legacy_id"].endswith(new) for row in plan.review()["unresolved"])
        plan.apply()
        assert {r: d.etag for r, d in env.store.campaign_chats(CAMPAIGN_ID).records.items()} == before

def test_reviewed_response_sources_survive_scene_identity_reconciliation(env):
    from grimoire.scene_responses.schemas import PLAYABLE_CHOICES, RECOVERED_CHOICES

    write(env.v1, SCENE[:-3] + ".steering.json", json.dumps({"v": 1, "entries": [{"text": "Check the lamp."}]}))
    env.rescan()
    env.plan().apply()
    original = env.store.read(CHAT).record
    assert original.schema == PLAYABLE_CHOICES
    pins = original.extra["response_files"]
    assert pins
    other = f"{CAMPAIGN}/scenes/002--crossing.md"
    write(env.v1, other, frontmatter([("identity", IDENTITY)], "**You:** Other crossing."))
    env.rescan()
    env.plan().apply()
    fenced = env.store.read(CHAT).record
    assert fenced.schema == RECOVERED_CHOICES
    assert fenced.extra["response_files"] == pins
    assert fenced.payload["status"] == "scene_identity_duplicate"
    (env.v1 / other).unlink()
    env.rescan()
    env.plan().apply()
    restored = env.store.read(CHAT).record
    assert restored.schema == RECOVERED_CHOICES
    assert restored.extra["response_files"] == pins
    assert restored.payload["status"] == "scene_identity_reconciled"
