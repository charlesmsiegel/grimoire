"""Migration of the released response ceilings and their independent scope rules."""

import json

import pytest

from grimoire.core.identity import ChatRef, LegacyId, ScopeRef, SourceRef
from grimoire.history_original import OriginalUnavailable
from grimoire.import_v1 import ImportRefused, read_receipts
from grimoire.import_v1.catalog import Catalog
from grimoire.migrate_v1 import scan
from grimoire.response_lengths.editing import apply as apply_preferences, preview as preview_preferences, read_scope
from grimoire.response_lengths.library import ResponseLengthsUnavailable, imported_preferences
from grimoire.response_lengths.values import (
    BUILTIN_PRESETS,
    Preset,
    ResponseLengthError,
    budget_enabled,
    parse_turn,
    resolve,
)
from grimoire.scene_material import SourceFile, read_file
from grimoire.store.layout import address_parts
from image_fixtures import handle
from import_fixtures import ARCHIVE, CAMPAIGN_ID, Env
from store_helpers import OWNER
from test_v1_portrayal_release import run_tagged, tagged


CASES = (
    {},
    {"scene": {"response_preset": "cinematic"}},
    {"scene": {"response_preset": "custom"}},
    {"scene": {"response_preset": "custom", "length_paragraphs": "2"}},
    {"scene": {"response_preset": "invalid", "length_reply_words": "220"}},
    {"scene": {"response_preset": "style-only"}, "campaign": {"length_reply_words": "102"}},
    {"scene": {"response_preset": "missing"}, "campaign": {"response_preset": "brisk"}},
    {"scene": {"response_preset": "terse"}, "campaign": {"response_preset": "brisk"}},
    {"scene": {"response_preset": "cinematic", "response_continuation_paragraphs": "0"},
     "campaign": {"response_opening_paragraphs": "2", "response_continuation_paragraphs": "4"},
     "global": {"response_continuation_words": "180"}, "turn": {"response_opening_words": "29"}},
    {"global": {"response_opening_words": "+23", "response_opening_paragraphs": "not a number",
                "response_continuation_words": "1_000"}},
)


def native(scopes, presets):
    result = resolve(scopes, presets)
    output = {"opening": {}, "continuation": {}, "provenance": {}}
    for phase in ("opening", "continuation"):
        targets = getattr(result, phase)
        for unit in ("words", "paragraphs"):
            value = getattr(targets, unit)
            output[phase][unit] = value.count
            output["provenance"][f"{phase}.{unit}"] = {"scope": value.scope, "source": value.source}
    return output


def test_response_lengths_match_tagged_reader_and_render(tagged, tmp_path):
    env = Env(tmp_path)
    try:
        presets = env.v1 / "response_presets"
        presets.mkdir()
        (presets / "custom.md").write_text(
            "---\nname: Custom\nlength_preset: cinematic\nreply_words: 22\n---\n", encoding="utf-8")
        (presets / "invalid.md").write_text(
            "---\nlength_preset: unknown\nreply_words: 337\n---\n", encoding="utf-8")
        (presets / "style-only.md").write_text("---\nstyle_id: noir-detective\n---\n", encoding="utf-8")
        (presets / "terse.md").write_bytes(b"\xff")
        (env.v1 / "test-response-cases.json").write_text(json.dumps(CASES), encoding="utf-8")
        actual = run_tagged(tagged, env, """
import json, sys
from pathlib import Path
from grimoire import prompts
from grimoire.store import response_presets as rp, response_targets as rt
home = Path(sys.argv[1])
cases = json.loads((home / "test-response-cases.json").read_text(encoding="utf-8"))
out = [rt.resolve(turn=row.get("turn"), scene_meta=row.get("scene"), campaign_meta=row.get("campaign"),
                  config=row.get("global")) for row in cases]
stock = [row for row in rp.list_presets() if row["built_in"]]
catalog = {row["id"]: [row["name"], row["description"], rp.supplies(row)] for row in stock}
rendered = prompts.render("scene/sections/response_budget.j2", budget=out[-2]["continuation"],
                          response_actor={"name": "Mara"})
print(json.dumps({"resolve": out, "stock": catalog, "rendered": rendered}))
""")
        presets = {**BUILTIN_PRESETS,
                   "custom": Preset.from_metadata("custom", {"name": "Custom", "length_preset": "cinematic",
                                                              "reply_words": "22"}),
                   "invalid": Preset.from_metadata("invalid", {"length_preset": "unknown", "reply_words": "337"}),
                   "style-only": Preset.from_metadata("style-only", {"style_id": "noir-detective"}),
                   "terse": None}
        assert [native(case, presets) for case in CASES] == actual["resolve"]
        assert {name: [preset.name, preset.description, dict(preset.supplied)]
                for name, preset in BUILTIN_PRESETS.items()} == actual["stock"]
        assert "at most 180 words in at most 4 paragraphs." in actual["rendered"]
    finally:
        env.store.close()


@pytest.mark.parametrize("value", (0, "0", "-1", "+1", "1.0", "1_000", "１", "", True))
def test_one_shot_prose_target_uses_strict_ascii_decimal_input(value):
    with pytest.raises(ResponseLengthError, match="positive whole number"):
        parse_turn({"response_opening_words": value})


def test_one_shot_uses_one_unit_and_inherits_the_rest():
    turn = parse_turn({"response_continuation_words": " 0018 "})
    result = resolve({"turn": turn, "global": {"response_continuation_paragraphs": "6"}}, BUILTIN_PRESETS)
    assert result.continuation.words.count == 18
    assert result.continuation.words.scope == "turn"
    assert result.continuation.paragraphs.count == 6
    assert result.continuation.paragraphs.scope == "global"
    assert parse_turn(None) == {}
    assert parse_turn({"response_opening_words": None}) == {}
    with pytest.raises(ResponseLengthError, match="unknown"):
        parse_turn({"temperature": "1"})


@pytest.mark.parametrize(("layout_on", "layout", "enabled"), (
    (False, {"sections": [{"id": "response_budget", "enabled": False}]}, True),
    (True, {"sections": [{"id": "response_budget", "enabled": False}]}, False),
    (True, {"sections": [{"id": "response_budget", "enabled": True},
                         {"id": "response_budget", "enabled": False}]}, True),
    (True, {"sections": [{"id": "response_budget", "enabled": "false"}]}, True),
    (True, {"sections": [None, {"id": "prose_style", "enabled": False}]}, True),
    (True, {"sections": False}, True),
    (True, None, True),
))
def test_layout_visibility_uses_the_first_valid_row_and_only_explicit_false(layout_on, layout, enabled):
    assert budget_enabled(layout_on, layout) is enabled


def test_catalog_keeps_response_selectors_private_and_verifies_only_selected_preset_paths(tmp_path):
    env = Env(tmp_path)
    try:
        (env.v1 / "config.md").write_text(
            "---\nresponse_preset: expected-later\nresponse_opening_words: 19\n"
            "openrouter_key: synthetic-private-canary\n---\n", encoding="utf-8")
        folder = env.v1 / "response_presets"
        folder.mkdir()
        unrelated = folder / "unused.md"
        unrelated.write_text("---\nreply_words: 917\n---\n", encoding="utf-8")
        manifest = scan(env.v1, archive_id=ARCHIVE, destination=env.store.root, home=env.home, environ={}).manifest
        assert "expected-later" not in json.dumps(manifest)
        assert "synthetic-private-canary" not in json.dumps(manifest)
        catalog = Catalog(env.store, home=env.home, environ={})
        inventory = catalog.refresh(env.v1, ARCHIVE)
        assert "expected-later" not in json.dumps(inventory)
        evidence = catalog._data(catalog._binding(ARCHIVE), "evidence")["response_length_evidence"]
        assert evidence["headers"]["config.md"]["selector"] == "expected-later"
        assert "synthetic-private-canary" not in json.dumps(evidence)
        assert "response_opening_words" not in json.dumps(evidence)
        unrelated.write_text("---\nreply_words: 918\n---\n", encoding="utf-8")
        selection = {"campaigns": [CAMPAIGN_ID]}
        catalog.plan(ARCHIVE, inventory["generation"], selection, handle=handle(), owner=OWNER)
        (folder / "expected-later.md").write_text("---\nreply_words: 12\n---\n", encoding="utf-8")
        with pytest.raises(ImportRefused) as stale:
            catalog.plan(ARCHIVE, inventory["generation"], selection, handle=handle(), owner=OWNER)
        assert stale.value.reason == "source_changed"
    finally:
        env.store.close()


def test_case_distinct_presets_have_separate_native_lookups(tmp_path):
    env = Env(tmp_path)
    try:
        folder = env.v1 / "response_presets"
        folder.mkdir()
        selected, unrelated = folder / "Prompt.md", folder / "prompt.md"
        selected.write_text("---\nreply_words: 21\n---\n", encoding="utf-8")
        if unrelated.exists():
            pytest.skip("This fixture requires a source filesystem with case-distinct names.")
        unrelated.write_text("---\nreply_words: 38\n---\n", encoding="utf-8")
        (env.v1 / "config.md").write_text("---\nresponse_preset: Prompt\n---\n", encoding="utf-8")
        catalog = Catalog(env.store, home=env.home, environ={})
        inventory = catalog.refresh(env.v1, ARCHIVE)
        recorded = catalog._data(catalog._binding(ARCHIVE), "evidence")["response_length_evidence"]
        assert recorded["lookups"] == {"Prompt": ["present", "response_presets/Prompt.md"]}
        unrelated.write_text("---\nreply_words: 39\n---\n", encoding="utf-8")
        selection = {"campaigns": [CAMPAIGN_ID]}
        catalog.plan(ARCHIVE, inventory["generation"], selection, handle=handle(), owner=OWNER)
        selected.write_text("---\nreply_words: 22\n---\n", encoding="utf-8")
        with pytest.raises(ImportRefused) as stale:
            catalog.plan(ARCHIVE, inventory["generation"], selection, handle=handle(), owner=OWNER)
        assert stale.value.reason == "source_changed"
    finally:
        env.store.close()


def test_native_selection_can_reach_an_enumerated_preset_with_an_aliased_spelling(tmp_path):
    env = Env(tmp_path)
    try:
        folder = env.v1 / "Response_Presets"
        folder.mkdir()
        (folder / "Prompt.MD").write_text("---\nreply_words: 21\n---\n", encoding="utf-8")
        (env.v1 / "config.md").write_text("---\nresponse_preset: prompt\n---\n", encoding="utf-8")
        catalog = Catalog(env.store, home=env.home, environ={})
        inventory = catalog.refresh(env.v1, ARCHIVE)
        recorded = catalog._data(catalog._binding(ARCHIVE), "evidence")["response_length_evidence"]
        native_lookup = env.v1 / "response_presets" / "prompt.md"
        expected = ["present", "Response_Presets/Prompt.MD"] if native_lookup.exists() else ["absent", None]
        assert recorded["lookups"] == {"prompt": expected}
        selection = {"campaigns": [CAMPAIGN_ID]}
        catalog.plan(ARCHIVE, inventory["generation"], selection, handle=handle(), owner=OWNER)
    finally:
        env.store.close()


@pytest.mark.parametrize("whole", [False, True])
def test_import_receipt_approves_preset_values_and_exact_originals(tmp_path, whole):
    env = Env(tmp_path)
    try:
        data = b"---\r\nname: Coin toss\r\nreply_words: 95\r\nblocks: 3\r\n---\r\n"
        path = "response_presets/chosen.md"
        (env.v1 / "response_presets").mkdir()
        (env.v1 / path).write_bytes(data)
        (env.v1 / "response_presets/unused.md").write_text("---\nreply_words: 66\n---\n", encoding="utf-8")
        (env.v1 / "config.md").write_text(
            "---\nresponse_preset: chosen\nresponse_opening_words: 117\n"
            "unknown_provider_value: synthetic-must-stay-local\n---\n", encoding="utf-8")
        catalog = Catalog(env.store, home=env.home, environ={})
        inventory = catalog.refresh(env.v1, ARCHIVE)
        selection = {"whole_library": True} if whole else {"campaigns": [CAMPAIGN_ID]}
        def proposed():
            return catalog.plan(ARCHIVE, inventory["generation"], selection, handle=handle(), owner=OWNER)

        plan = proposed()
        review = plan.review()
        assert review["provider_calls"] == 0
        uses = review["file_coverage"][path]["uses"]
        assert any(row["operation"] == "retain_response_length_field" and row["field"] == "blocks" for row in uses)
        assert any(row["operation"] == "read_response_preset_original" and row["status"] == "planned" for row in uses)
        assert ("response_presets/unused.md" in review["file_coverage"]) is whole
        plan.apply()
        receipt = read_receipts(env.store, ARCHIVE)
        heads = {row["scope"]: row for row in receipt.mapping["response_length_heads"]}
        assert (f"library:{ARCHIVE}" in heads) is whole
        campaign = env.store.check_definition(SourceRef.parse(heads[str(ScopeRef(CAMPAIGN_ID))]["ref"]))
        library = env.store.check_definition(SourceRef.parse(campaign.envelope.payload["library"]))
        settings = library.envelope.payload
        assert settings["header"]["values"]["response_opening_words"] == 117
        assert "synthetic-must-stay-local" not in str(settings)
        from grimoire.import_v1.file_coverage import receipt_page

        verified = receipt_page(env.store, receipt.report["file_coverage"], ARCHIVE, OWNER, path=path)["rows"][0]
        assert any(use["operation"] == "read_response_preset_original" and use["status"] == "verified"
                   for use in verified["uses"])
        expected = {path, "response_presets/unused.md"} if whole else {path}
        assert {row["path"] for row in settings["presets"]} == expected
        chosen = settings["choices"]["chosen"]
        preset = env.store.check_definition(SourceRef.parse(chosen["ref"])).envelope.payload
        assert dict(preset["explicit"]) == {"reply_words": "95", "blocks": "3"}
        original = SourceFile(ARCHIVE, f"library:{ARCHIVE}", path, "response_preset",
                              preset["source"]["sha256"], preset["source"]["size"]).pin
        assert read_file(env.store, original, OWNER) == data
        assert not proposed().preview()
        chat = ChatRef.parse(receipt.mapping["scenes"][0]["chat"])
        env.v1.rename(tmp_path / "disconnected-v1")
        current = imported_preferences(env.store, chat, OWNER)
        assert current.targets.opening.words.count == 117
        assert current.targets.opening.words.scope == "global"
        assert current.targets.continuation.words.count == 95
        assert current.targets.continuation.words.source == "legacy"
        assert current.show_budget
        root = env.store.check_definition(original).envelope.payload
        chunk = SourceRef.parse(root["chunks"][0]["ref"])
        env.store.root.joinpath(*address_parts(chunk)).unlink()
        with pytest.raises(OriginalUnavailable):
            read_file(env.store, original, OWNER)
        assert imported_preferences(env.store, chat, OWNER) == current
        env.store.root.joinpath(*address_parts(SourceRef.parse(chosen["ref"]))).unlink()
        with pytest.raises(ResponseLengthsUnavailable):
            imported_preferences(env.store, chat, OWNER)
    finally:
        env.store.close()


def test_native_response_edit_survives_source_reapproval_and_old_drafts_refuse(tmp_path):
    env = Env(tmp_path)
    try:
        config = env.v1 / "config.md"
        config.write_text("---\nresponse_continuation_words: 180\n---\n", encoding="utf-8")
        catalog = Catalog(env.store, home=env.home, environ={})

        def approve():
            inventory = catalog.refresh(env.v1, ARCHIVE)
            catalog.plan(ARCHIVE, inventory["generation"], {"whole_library": True},
                         handle=handle(), owner=OWNER).apply()

        approve()
        chat = ChatRef.parse(read_receipts(env.store, ARCHIVE).mapping["scenes"][0]["chat"])
        opened = read_scope(env.store, OWNER, chat)
        edits = {"response_continuation_words": "23", "budget_enabled": False}
        draft = preview_preferences(env.store, OWNER, chat, edits, opened.expected)
        changed = apply_preferences(env.store, OWNER, handle(), chat, edits, opened.expected, draft["digest"])
        assert changed.edits == {"response_continuation_words": 23, "budget_enabled": False}
        active = imported_preferences(env.store, chat, OWNER)
        assert active.targets.continuation.words.count == 23 and not active.show_budget

        pending = {"response_continuation_words": "51"}
        second_draft = preview_preferences(env.store, OWNER, chat, pending, changed.expected)
        config.write_text("---\nresponse_continuation_words: 222\n---\n", encoding="utf-8")
        approve()
        current = read_scope(env.store, OWNER, chat)
        assert current.field == changed.field
        assert current.edits == changed.edits
        assert current.expected != changed.expected
        assert imported_preferences(env.store, chat, OWNER).targets.continuation.words.count == 23
        with pytest.raises(ResponseLengthError, match="changed since"):
            apply_preferences(env.store, OWNER, handle(), chat, pending, changed.expected, second_draft["digest"])
        clear = {"budget_enabled": None}
        reviewed_clear = preview_preferences(env.store, OWNER, chat, clear, current.expected)
        inherited = apply_preferences(env.store, OWNER, handle(), chat, clear, current.expected, reviewed_clear["digest"])
        assert inherited.edits == {"response_continuation_words": 23, "budget_enabled": None}
        assert imported_preferences(env.store, chat, OWNER).show_budget
    finally:
        env.store.close()


def test_native_campaign_adoption_replaces_only_the_explicit_archive_layer(tmp_path):
    from chat_fixtures import Clock, Ids
    from grimoire.chats import Launch
    from grimoire.chatstore import ChatLibrary
    from grimoire.core.identity import ScopeRef

    env = Env(tmp_path)
    try:
        (env.v1 / "config.md").write_text("---\nresponse_continuation_words: 74\n---\n", encoding="utf-8")
        catalog = Catalog(env.store, home=env.home, environ={})
        inventory = catalog.refresh(env.v1, ARCHIVE)
        catalog.plan(ARCHIVE, inventory["generation"], {"whole_library": True}, handle=handle(), owner=OWNER).apply()
        source_chat = ChatRef.parse(read_receipts(env.store, ARCHIVE).mapping["scenes"][0]["chat"])
        chats = ChatLibrary(env.store, handle(), clock=Clock(), new_id=Ids(), owner=OWNER)
        incoming = Launch("premise", premise="A sealed letter.")
        native = chats.start_chat(incoming).commit().chat
        other = chats.start_chat(incoming).commit().chat
        assert imported_preferences(env.store, native, OWNER) is None

        def apply(scope, edits):
            expected = read_scope(env.store, OWNER, scope).expected
            reviewed = preview_preferences(env.store, OWNER, scope, edits, expected)
            return apply_preferences(env.store, OWNER, handle(), scope, edits, expected, reviewed["digest"])

        campaign = ScopeRef(native.campaign_id)
        expected = read_scope(env.store, OWNER, ScopeRef(source_chat.campaign_id)).expected
        with pytest.raises(ResponseLengthError, match="already inherits"):
            preview_preferences(env.store, OWNER, ScopeRef(source_chat.campaign_id), {"adopt_archive": ARCHIVE}, expected)
        apply(campaign, {"adopt_archive": ARCHIVE})
        assert imported_preferences(env.store, native, OWNER).targets.continuation.words.count == 74
        assert imported_preferences(env.store, other, OWNER) is None
        apply(native, {"response_continuation_paragraphs": 6})
        assert imported_preferences(env.store, native, OWNER).targets.continuation.paragraphs.count == 6
        apply(campaign, {"adopt_archive": None})
        local = imported_preferences(env.store, native, OWNER).targets
        assert local.continuation.words.count == 150 and local.continuation.paragraphs.count == 6
        apply(native, {"response_continuation_paragraphs": None})
        assert imported_preferences(env.store, native, OWNER) is None
    finally:
        env.store.close()


def test_response_preferences_api_edits_an_unused_preset_and_keeps_its_reviewed_original(tmp_path):
    from base64 import b64decode

    from grimoire.textapi import ApiRefused
    from scene_fixtures import V1_CHAT, secure
    from textapi_fixtures import Device
    from v1_fixture import write

    env = Env(tmp_path)
    raw = b"---\r\nname: A spare preset\r\nreply_words: 70\r\nstyle_id: silver\r\n---\r\n"
    source = "response_presets/spare.md"
    write(env.v1, source, raw)
    write(env.v1, "config.md", "---\nlength_blocks: 8\nlength_speakers: 7\nlength_blocks_per_speaker: 6\n---\n")
    catalog = Catalog(env.store, home=env.home, environ={})
    inventory = catalog.refresh(env.v1, ARCHIVE)
    catalog.plan(ARCHIVE, inventory["generation"], {"whole_library": True}, handle=handle(), owner=OWNER).apply()
    env.v1.rename(tmp_path / "unplugged")
    root = env.store.root
    env.store.close()
    secure(root)
    scope = {"scope": f"library:{ARCHIVE}"}
    locator = {"archive": ARCHIVE, "key": source}
    preset = {**scope, "preset": locator}
    with Device(root) as device:
        assert device("response_lengths.archives") == {"archives": [ARCHIVE]}
        model = device("response_lengths.read", **scope)
        assert model["source"] == {"length_blocks": 8, "length_speakers": 7, "length_blocks_per_speaker": 6}
        assert locator in [{key: row[key] for key in locator} for row in model["catalog"]["presets"]]
        opened = device("response_lengths.read", **preset)
        assert opened["style"] == "silver"
        assert b64decode(device("response_lengths.original", **preset)["data"]) == raw
        edits = {"name": "Edited preset", "description": "Edited in V2.", "named_length": "",
                 "explicit": {"reply_words": 81, "paragraphs": 4}}
        draft = device("response_lengths.preview", **preset, edits=edits, expected=opened["expected"])
        updated = device("response_lengths.apply", **preset, edits=edits,
                         expected=opened["expected"], digest=draft["digest"])
        assert updated["source"]["name"] == "A spare preset" and updated["current"] == edits
        assert b64decode(device("response_lengths.original", **preset, run=opened["run"])["data"]) == raw
        with pytest.raises(ApiRefused, match="changed since it was opened"):
            device("response_lengths.apply", **preset, edits=edits, expected=opened["expected"], digest=draft["digest"])
        builtin = {**scope, "preset": {"archive": None, "key": "terse"}}
        with pytest.raises(ApiRefused, match="immutable"):
            device("response_lengths.preview", **builtin, edits=edits, expected=None)
        changes = {"preset_choice": locator}
        decision = device("response_lengths.preview", **scope, edits=changes, expected=model["expected"])
        device("response_lengths.apply", **scope, edits=changes, expected=model["expected"], digest=decision["digest"])
        active = device("response_lengths.read", scope=str(V1_CHAT))
        assert active["targets"]["continuation"]["words"] == {"count": 81, "scope": "global", "source": "legacy"}
        assert active["targets"]["continuation"]["paragraphs"]["count"] == 4
        assert not device.prompts()


def test_declined_selected_preset_is_excluded_from_use_edits_and_originals(tmp_path):
    from dataclasses import replace

    from grimoire.import_v1 import Selection
    from grimoire.response_lengths.presets import list_presets
    from grimoire.response_lengths.records import original_file
    from v1_fixture import write

    env = Env(tmp_path)
    path = "response_presets/declined.md"
    raw = b"---\nname: Declined\nreply_words: 417\n---\n"
    write(env.v1, path, raw)
    write(env.v1, "config.md", "---\nresponse_preset: declined\n---\n")
    try:
        inventory = env.rescan()
        legacy = f"v1:{ARCHIVE}:{path}"
        selection = replace(Selection.proposed(inventory), skip=frozenset({legacy}))
        plan = env.plan(selection)
        report = plan.review()
        file = report["file_coverage"][path]
        assert {use["operation"]: use["status"] for use in file["uses"]} == {
            "use_response_preset": "excluded", "edit_response_preset": "excluded",
            "read_response_preset_original": "excluded",
        }
        plan.apply()
        receipt = read_receipts(env.store, ARCHIVE)
        assert receipt.report["selection_skip"] == [legacy]
        chat = ChatRef.parse(receipt.mapping["scenes"][0]["chat"])
        assert all(row["key"] != path for row in list_presets(env.store, chat, OWNER)["presets"])
        pin = original_file(ARCHIVE, {"path": path, "sha256": file["sha256"], "size": len(raw)}).pin
        assert env.store.read_exact("/".join(address_parts(pin))) is None
        with pytest.raises(ResponseLengthsUnavailable):
            imported_preferences(env.store, chat, OWNER)
    finally:
        env.store.close()


def test_interrupted_response_preset_publication_recovers_typed_and_exact_original(tmp_path):
    from grimoire.response_lengths.presets import original
    from grimoire.store import LibraryStore, ProcessLocker
    from grimoire.testing.faults import Crash, RootedFileOps, SimulatedCrash, Target
    from v1_fixture import write

    env = Env(tmp_path)
    path = "response_presets/recovery.md"
    raw = b"---\r\nname: Recovery\r\nreply_words: 34\r\n---\r\n"
    write(env.v1, path, raw)
    write(env.v1, "config.md", "---\nresponse_preset: recovery\n---\n")
    env.rescan()
    dest = env.store.root
    env.store.close()
    ops = RootedFileOps(dest, plan=[Crash(Target("replace", target=".txn/journal.json"), "after")], max_ops=500000)
    locker = ProcessLocker()
    with LibraryStore.open(dest, ops=ops, locker=locker) as env.store:
        plan = env.plan()
        plan.prepare_review(lambda _: None)
        env.v1.rename(tmp_path / "disconnected")
        with pytest.raises(SimulatedCrash):
            plan.apply()
    with LibraryStore.open(dest, locker=locker) as regained:
        receipt = read_receipts(regained, ARCHIVE)
        assert receipt.run == 1
        chat = ChatRef.parse(receipt.mapping["scenes"][0]["chat"])
        assert imported_preferences(regained, chat, OWNER).targets.continuation.words.count == 34
        assert original(regained, chat, OWNER, {"archive": ARCHIVE, "key": path}, 1)[2] == raw


def test_declined_config_cannot_enable_its_response_budget_layout(tmp_path):
    from dataclasses import replace

    from grimoire.import_v1 import Selection
    from v1_fixture import write

    env = Env(tmp_path)
    write(env.v1, "config.md", "---\nprompt_layout_enabled: on\nresponse_continuation_words: 38\n---\n")
    write(env.v1, "prompt_layout.json", '{"sections":[{"id":"response_budget","enabled":false}]}')
    try:
        inventory = env.rescan()
        declined = f"v1:{ARCHIVE}:config.md"
        plan = env.plan(replace(Selection.proposed(inventory), skip=frozenset({declined})))
        file = plan.review()["file_coverage"]["config.md"]
        assert {use["status"] for use in file["uses"]} == {"excluded"}
        plan.apply()
        receipt = read_receipts(env.store, ARCHIVE)
        head = next(row for row in receipt.mapping["response_length_heads"] if row["scope"] == str(ScopeRef(CAMPAIGN_ID)))
        campaign = env.store.check_definition(SourceRef.parse(head["ref"])).envelope.payload
        portable = env.store.check_definition(SourceRef.parse(campaign["library"])).envelope.payload
        assert portable["header"]["status"] == "excluded" and not portable["header"]["values"]
        assert portable["budget"]["layout_on"] is False and portable["budget"]["enabled"] is True
    finally:
        env.store.close()


@pytest.mark.parametrize("explicit", [False, True])
def test_native_preset_preferences_survive_partial_reapproval_and_source_removal(tmp_path, explicit):
    from grimoire.response_lengths import presets
    from v1_fixture import write

    env = Env(tmp_path)
    try:
        path = "response_presets/spare.md"
        raw = "---\nname: Spare\nreply_words: 67\n---\n"
        if not explicit:
            write(env.v1, "config.md", "---\nresponse_preset: spare\n---\n")
        write(env.v1, path, raw)
        catalog = Catalog(env.store, home=env.home, environ={})

        def approve(selection):
            inventory = catalog.refresh(env.v1, ARCHIVE)
            return catalog.plan(ARCHIVE, inventory["generation"], selection, handle=handle(), owner=OWNER).apply()

        approve({"whole_library": True})
        chat = ChatRef.parse(read_receipts(env.store, ARCHIVE).mapping["scenes"][0]["chat"])
        archive = f"library:{ARCHIVE}"
        locator = {"archive": ARCHIVE, "key": path}
        if explicit:
            previous = read_scope(env.store, OWNER, archive)
            changes = {"preset_choice": locator}
            draft = preview_preferences(env.store, OWNER, archive, changes, previous.expected)
            apply_preferences(env.store, OWNER, handle(), archive, changes, previous.expected, draft["digest"])
        original = presets.read_preset(env.store, archive, OWNER, locator)
        edits = {"name": "Edited spare", "description": "", "named_length": "", "explicit": {"reply_words": 81}}
        draft = presets.preview(env.store, archive, OWNER, locator, edits, original["expected"])
        presets.apply(env.store, archive, OWNER, handle(), locator, edits, draft["expected"], draft["digest"])
        assert imported_preferences(env.store, chat, OWNER).targets.continuation.words.count == 81
        approve({"campaigns": [CAMPAIGN_ID]})
        assert imported_preferences(env.store, chat, OWNER).targets.continuation.words.count == 81
        (env.v1 / path).unlink()
        approve({"whole_library": True})
        assert imported_preferences(env.store, chat, OWNER).targets.continuation.words.count == 81
        assert presets.read_preset(env.store, chat, OWNER, locator)["current"] == edits
        assert presets.original(env.store, archive, OWNER, locator, original["run"])[2] == raw.encode()
        current_run = read_receipts(env.store, ARCHIVE).run
        approve({"whole_library": True})
        assert read_receipts(env.store, ARCHIVE).run == current_run
    finally:
        env.store.close()


@pytest.mark.parametrize("whole", [False, True])
def test_historical_original_download_requires_a_catalog_approved_by_that_campaign(tmp_path, whole):
    from grimoire.response_lengths import presets
    from v1_fixture import CAMPAIGN, write

    env = Env(tmp_path)
    try:
        path = "response_presets/first-edition-only.md"
        raw = "---\nname: Former\nreply_words: 67\n---\n"
        write(env.v1, path, raw)
        source_campaign = env.v1 / CAMPAIGN
        parked = tmp_path / "parked"
        source_campaign.rename(parked)
        catalog = Catalog(env.store, home=env.home, environ={})

        def approve(selection):
            found = catalog.refresh(env.v1, ARCHIVE)
            catalog.plan(ARCHIVE, found["generation"], selection, handle=handle(), owner=OWNER).apply()

        approve({"whole_library": True})
        first = read_receipts(env.store, ARCHIVE).run
        parked.rename(source_campaign)
        (env.v1 / path).unlink()
        approve({"whole_library": True} if whole else {"campaigns": [CAMPAIGN_ID]})
        chat = ChatRef.parse(read_receipts(env.store, ARCHIVE).mapping["scenes"][0]["chat"])
        locator = {"archive": ARCHIVE, "key": path}
        with pytest.raises(ResponseLengthError, match="did not approve"):
            presets.original(env.store, chat, OWNER, locator, first)
        assert not any(row["key"] == path for row in presets.list_presets(env.store, chat, OWNER)["presets"])
        with pytest.raises(ResponseLengthsUnavailable):
            presets.original(env.store, chat, OWNER, locator, None)
        assert presets.original(env.store, f"library:{ARCHIVE}", OWNER, locator, first)[2] == raw.encode()
    finally:
        env.store.close()


def test_partial_multi_campaign_review_keeps_each_campaign_preset_catalog_scoped(tmp_path):
    from shutil import copytree

    from grimoire.response_lengths import presets
    from grimoire.response_lengths.values import ResponseLengthError
    from v1_fixture import CAMPAIGN, write

    env = Env(tmp_path)
    sibling = "second-campaign"
    first_path, second_path = "response_presets/first.md", "response_presets/second.md"
    try:
        copytree(env.v1 / CAMPAIGN, env.v1 / "campaigns" / sibling)
        for campaign, selector, words in ((CAMPAIGN_ID, "first", 43), (sibling, "second", 97)):
            campaign_file = f"campaigns/{campaign}/campaign.md"
            content = (env.v1 / campaign_file).read_text(encoding="utf-8")
            write(env.v1, campaign_file, content.replace("---\n", f"---\nresponse_preset: {selector}\n", 1))
            write(env.v1, f"response_presets/{selector}.md", f"---\nname: {selector}\nreply_words: {words}\n---\n")
        catalog = Catalog(env.store, home=env.home, environ={})
        inventory = catalog.refresh(env.v1, ARCHIVE)
        selection = {"campaigns": [CAMPAIGN_ID, sibling]}
        catalog.plan(ARCHIVE, inventory["generation"], selection, handle=handle(), owner=OWNER).apply()
        receipt = read_receipts(env.store, ARCHIVE)
        first, second = ScopeRef(CAMPAIGN_ID), ScopeRef(sibling)
        for scope, path, unapproved in ((first, first_path, second_path), (second, second_path, first_path)):
            local = presets.list_presets(env.store, scope, OWNER)["presets"]
            assert {row["key"] for row in local if row["archive"] == ARCHIVE} == {path}
            locator = {"archive": ARCHIVE, "key": unapproved}
            with pytest.raises(ResponseLengthError):
                presets.original(env.store, scope, OWNER, locator, receipt.run)
    finally:
        env.store.close()


@pytest.mark.parametrize("campaign", [False, True])
@pytest.mark.parametrize("lost", ["catalog", "receipt"])
def test_earlier_preset_download_survives_loss_of_the_current_edition(tmp_path, campaign, lost):
    import base64
    from grimoire.core.identity import SourceRef
    from grimoire.import_v1._plan import receipt_source
    from grimoire.response_lengths.records import library_scope
    from grimoire.store.layout import definition_parts
    from grimoire.textapi import ApiRefused
    from scene_fixtures import secure
    from textapi_fixtures import Device
    from v1_fixture import write

    env = Env(tmp_path)
    key = "response_presets/example.md"
    raw = b"---\nname: First review\nreply_words: 43\n---\n"
    try:
        catalog = Catalog(env.store, home=env.home, environ={})
        for version in (raw, raw.replace(b"First review", b"Second review")):
            write(env.v1, key, version)
            inventory = catalog.refresh(env.v1, ARCHIVE)
            catalog.plan(ARCHIVE, inventory["generation"], {"whole_library": True},
                         handle=handle(), owner=OWNER).apply()
        receipt = read_receipts(env.store, ARCHIVE)
        heads = {row["scope"]: row["ref"] for row in receipt.mapping["response_length_heads"]}
        scope = f"campaign:{CAMPAIGN_ID}" if campaign else library_scope(ARCHIVE)
        ref = SourceRef.parse(heads[scope])
        if lost == "receipt":
            ref = SourceRef(receipt_source(ARCHIVE), "receipt", "runs", f"r{receipt.run}")
        elif campaign:
            ref = SourceRef.parse(env.store.check_definition(ref).envelope.payload["library"])
        root = env.store.root
        env.v1.rename(tmp_path / "offline")
        root.joinpath(*definition_parts(ref)).unlink()
    finally:
        env.store.close()
    secure(root)
    args = {"scope": scope, "preset": {"archive": ARCHIVE, "key": key}}
    with Device(root, runtime=False) as device:
        with pytest.raises(ApiRefused) as refused:
            device("response_lengths.original", **args)
        expected = "receipt_unavailable" if lost == "receipt" else "response_lengths_unavailable"
        assert refused.value.reason == expected
        original = device("response_lengths.original", **args, run=receipt.run - 1)
        assert original["path"] == key and base64.b64decode(original["data"]) == raw


def test_reapprove_scene_length_without_replacing_its_history_and_hold_a_new_lifetime(tmp_path):
    env = Env(tmp_path)
    try:
        catalog = Catalog(env.store, home=env.home, environ={})
        selection = {"campaigns": [CAMPAIGN_ID]}

        def approve():
            inventory = catalog.refresh(env.v1, ARCHIVE)
            return catalog.plan(ARCHIVE, inventory["generation"], selection, handle=handle(), owner=OWNER).apply()

        approve()
        previous = read_receipts(env.store, ARCHIVE).mapping["scenes"][0]
        chat = ChatRef.parse(previous["chat"])
        file = env.v1 / LegacyId.parse(previous["legacy_id"]).path
        active = env.store.read(chat).etag
        raw = file.read_bytes()
        updated = raw.replace(b"---\n", b"---\nresponse_continuation_words: 73\n", 1)
        file.write_bytes(updated)
        approve()
        assert env.store.read(chat).etag == active
        assert imported_preferences(env.store, chat, OWNER).targets.continuation.words.count == 73
        file.write_bytes(raw)
        approve()
        assert imported_preferences(env.store, chat, OWNER).targets.continuation.words.count == 150

        choices = env.v1 / "response_presets"
        choices.mkdir()
        reads = b"---\nreply_words: 88\n---\n"
        path = "response_presets/new-lifetime.md"
        (env.v1 / path).write_bytes(reads)
        new_file = raw.replace(b"identity: 00000000000000000000000000000001",
                               b"identity: 000000000000000000000000000000ff\nresponse_preset: new-lifetime")
        assert new_file != raw
        file.write_bytes(new_file)
        approve()
        with pytest.raises(ResponseLengthsUnavailable):
            imported_preferences(env.store, chat, OWNER)
        receipt = read_receipts(env.store, ARCHIVE)
        campaign = next(row for row in receipt.mapping["response_length_heads"]
                        if row["scope"] == str(ScopeRef(CAMPAIGN_ID)))
        campaign_record = env.store.check_definition(SourceRef.parse(campaign["ref"])).envelope.payload
        library = env.store.check_definition(SourceRef.parse(campaign_record["library"])).envelope.payload
        assert "new-lifetime" not in library["choices"]
        assert all(row["path"] != path for row in library["presets"])
    finally:
        env.store.close()


def test_wrong_kind_preset_root_uses_the_tagged_lookup_fallback_without_importing_its_bytes(tmp_path, tagged):
    env = Env(tmp_path)
    try:
        (env.v1 / "response_presets").write_text("---\nreply_words: 52\n---\n", encoding="utf-8")
        (env.v1 / "config.md").write_text("---\nresponse_preset: brisk\n---\n", encoding="utf-8")
        released = run_tagged(tagged, env, """
import json
from grimoire.store import config, response_targets
print(json.dumps(response_targets.resolve(config=config.read_config())["continuation"]["words"]))
""")
        catalog = Catalog(env.store, home=env.home, environ={})
        inventory = catalog.refresh(env.v1, ARCHIVE)
        plan = catalog.plan(ARCHIVE, inventory["generation"], {"campaigns": [CAMPAIGN_ID]}, handle=handle(), owner=OWNER)
        assert any(row["reason"] == "response_preset_root_wrong_kind" for row in plan.review()["unresolved"])
        plan.apply()
        receipt = read_receipts(env.store, ARCHIVE)
        chat = ChatRef.parse(receipt.mapping["scenes"][0]["chat"])
        assert imported_preferences(env.store, chat, OWNER).targets.continuation.words.count == released == 300
    finally:
        env.store.close()


def test_preset_and_layout_directories_match_the_released_fallback_on_the_wire(tmp_path, tagged):
    from scene_fixtures import MARA, V1_CHAT, say, secure
    from test_v1_play_state_wire import prompts, scenario
    from textapi_fixtures import Device
    from v1_fixture import CAMPAIGN, write

    env = Env(tmp_path)
    with env.store:
        (env.v1 / "response_presets" / "brisk.md").mkdir(parents=True)
        (env.v1 / "prompt_layout.json").mkdir()
        write(env.v1, "config.md", "---\nprompt_layout_enabled: on\nresponse_continuation_paragraphs: 5\n---\n")
        campaign = f"{CAMPAIGN}/campaign.md"
        text = (env.v1 / campaign).read_text(encoding="utf-8")
        write(env.v1, campaign, text.replace("---\n", "---\nresponse_preset: brisk\n", 1))
        released = run_tagged(tagged, env, """
import json
from grimoire.store import config, response_targets
from grimoire.store.context import layout
targets = response_targets.resolve(config=config.read_config(), campaign_meta={"response_preset": "brisk"})
print(json.dumps([targets["continuation"]["words"], targets["continuation"]["paragraphs"],
                  "response_budget" in layout.enabled_ids(("response_budget",))]))
""")
        assert released == [150, 5, True]
        env.rescan()
        plan = env.plan()
        reasons = {row["reason"] for row in plan.review()["unresolved"]}
        assert {"response_preset_wrong_kind", "response_budget_layout_wrong_kind"} <= reasons
        plan.apply()
        env.v1.rename(tmp_path / "offline")
        root = env.store.root
    secure(root)
    with Device(root, [say("The watch begins.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        device("post", chat=chat, text="What do you see?")
        device("generate", chat=chat, speakers=[str(MARA)])
        assert "At most 150 words and 5 paragraphs." in prompts(device)[0]


def test_layout_file_alias_is_verified_and_separate_stock_template_alias_requires_review(tagged, tmp_path):
    env = Env(tmp_path)
    try:
        (env.v1 / "config.md").write_text(
            "---\nresponse_preset: BRISK\nprompt_layout_enabled: on\n---\n", encoding="utf-8")
        (env.v1 / "Prompt_Layout.JSON").write_text(
            '{"sections":[{"id":"response_budget","enabled":false}]}', encoding="utf-8")
        actual = run_tagged(tagged, env, """
import json
from grimoire.store import config, response_targets
from grimoire.store.context import layout
print(json.dumps([response_targets.resolve(config=config.read_config())["continuation"]["words"],
                  "response_budget" in layout.enabled_ids(("response_budget",))]))
""")
        catalog = Catalog(env.store, home=env.home, environ={})
        inventory = catalog.refresh(env.v1, ARCHIVE)
        selection = {"whole_library": True}
        plan = catalog.plan(ARCHIVE, inventory["generation"], selection, handle=handle(), owner=OWNER)
        assert any(row["reason"] == "response_builtin_spelling_unverified" and row["legacy_id"].endswith("config.md")
                   for row in plan.review()["unresolved"])
        plan.apply()
        chat = ChatRef.parse(read_receipts(env.store, ARCHIVE).mapping["scenes"][0]["chat"])
        with pytest.raises(ResponseLengthsUnavailable):
            imported_preferences(env.store, chat, OWNER)
        from grimoire.response_lengths.library import source_settings

        scope = f"library:{ARCHIVE}"
        assert source_settings(env.store, scope, OWNER)["response_preset"] == "BRISK"
        proposal = read_scope(env.store, OWNER, scope)
        edits = {"preset_choice": {"archive": None, "key": "brisk"}}
        expected = preview_preferences(env.store, OWNER, scope, edits, proposal.expected)
        apply_preferences(env.store, OWNER, handle(), scope, edits, proposal.expected, expected["digest"])
        native = imported_preferences(env.store, chat, OWNER)
        assert native.targets.continuation.words.count == 300
        assert native.show_budget == actual[1]
    finally:
        env.store.close()


def test_tagged_single_contribution_and_opening_ignore_legacy_speaker_and_block_limits(tagged, tmp_path):
    from v1_fixture import SID

    env = Env(tmp_path)
    try:
        result = run_tagged(tagged, env, f"""
import json, sys
from pathlib import Path
from grimoire.store import config, length_drift, response_targets
from grimoire.store.context import assemble
home = Path(sys.argv[1])
cid, sid = sys.argv[2], {SID!r}
common = "response_preset: sample\\nresponse_opening_words: 84\\nresponse_continuation_words: 29\\n"
preset = home / "response_presets" / "sample.md"
preset.parent.mkdir()
def snapshot(scope, preset_fields):
    (home / "config.md").write_text("---\\n" + common + scope + "---\\n", encoding="utf-8")
    preset.write_text("---\\n" + preset_fields + "---\\n", encoding="utf-8")
    turn = list(assemble.compose_turn(cid, sid, actor_ref="characters:mara", describe=False)[0])
    director = list(assemble.compose_opener(cid, sid, "At dawn.", describe=False)[0])
    actor = list(assemble.compose_opener(cid, sid, "At dawn.", actor_ref="characters:mara", describe=False)[0])
    return [[row["content"] for row in messages] for messages in (turn, director, actor)]
initial = snapshot("length_blocks: 1\\nlength_speakers: 1\\nlength_blocks_per_speaker: 1\\n", "")
scope_changed = snapshot("length_blocks: 9\\nlength_speakers: 8\\nlength_blocks_per_speaker: 7\\n", "")
preset_changed = snapshot("", "blocks: 9\\nspeakers: 8\\nblocks_per_speaker: 7\\n")
line = "tide tide tide tide tide tide tide tide\\n\\ntide tide tide tide"
roll = "\\n\\n```roll\\nlots of extra words that are not part of this reply\\n```"
image = '\\n\\n![pictured words](image.png "picture title")'
msgs = [{{"role":"assistant", "speaker":None, "response_id":"id", "response_can_reroll":True,
          "content":line + roll + image}}]
print(json.dumps([initial == scope_changed == preset_changed,
                  ["at most 29 words" in str(initial[0]), "at most 84 words" in str(initial[1]),
                   "at most 29 words" in str(initial[2])],
                  length_drift.measure_contributions(msgs, "Grimoire", {{"words":9,"paragraphs":1}}),
                  length_drift.measure_contributions(msgs, "Mara", {{"words":9,"paragraphs":1}})]))
""")
        assert result[:2] == [True, [True, True, True]]
        assert result[2]["totals"] == [12] and result[2]["tier"] == "trim" and result[2]["paragraphs"]
        assert result[3] is None
        from grimoire.response_lengths.drift import observe

        measured = observe("fixture", "tide " * 8 + "\n\n" + "tide " * 4
                           + "\n\n```roll\nextra words\n```\n\n![pictured words](image.png \"picture title\")")
        assert (measured.words, measured.paragraphs) == (12, 2)
    finally:
        env.store.close()


def test_format_character_response_preset_preserves_each_tagged_selection_and_original(tmp_path, tagged):
    from hashlib import sha256

    from grimoire.import_v1.file_coverage import receipt_page
    from grimoire.response_lengths import presets
    from v1_fixture import write

    env = Env(tmp_path)
    choices = {"Quiet\u200bNight": (62, 1), "QuietNight": (93, 4)}
    files = {name: f"---\r\nreply_words: {words}\r\nparagraphs: {paragraphs}\r\n---\r\n".encode()
             for name, (words, paragraphs) in choices.items()}
    try:
        for name, contents in files.items():
            write(env.v1, f"response_presets/{name}.md", contents)
        found = run_tagged(tagged, env, f"""
import json
from grimoire.store import response_presets as rp, response_targets as rt
names = {tuple(choices)!r}
custom = {{row["id"] for row in rp.list_presets() if not row["built_in"]}}
print(json.dumps({{name: [rp.read_preset(name)["meta"]["id"],
                         rt.resolve(config={{"response_preset": name}})["continuation"]]
                  for name in names if name in custom}}))
""")
        assert set(found) == set(choices)
        for name, (words, paragraphs) in choices.items():
            assert found[name][0] == name
            assert (found[name][1]["words"], found[name][1]["paragraphs"]) == (words, paragraphs)

        catalog = Catalog(env.store, home=env.home, environ={})
        for selected in ("", *choices):
            if selected:
                write(env.v1, "config.md", f"---\nresponse_preset: {selected}\n---\n")
            inventory = catalog.refresh(env.v1, ARCHIVE)
            plan = catalog.plan(ARCHIVE, inventory["generation"], {"whole_library": True}, handle=handle(), owner=OWNER)
            plan.apply()
            receipt = read_receipts(env.store, ARCHIVE)
            chat = ChatRef.parse(receipt.mapping["scenes"][0]["chat"])
            for name, contents in files.items():
                path = f"response_presets/{name}.md"
                locator = {"archive": ARCHIVE, "key": path}
                shown = presets.read_preset(env.store, chat, OWNER, locator)
                assert shown["source_sha256"] == sha256(contents).hexdigest()
                assert shown["status"] == "readable" and shown["key"] == path
                original = presets.original(env.store, chat, OWNER, locator, shown["run"])
                assert original == (path, sha256(contents).hexdigest(), contents)
                coverage, = receipt_page(env.store, receipt.report["file_coverage"], ARCHIVE, OWNER, path=path)["rows"]
                use = {item["operation"]: item["status"] for item in coverage["uses"]}
                assert use["read_response_preset_original"] == use["use_response_preset"] == "verified"
            if selected:
                targets = imported_preferences(env.store, chat, OWNER).targets.continuation
                assert (targets.words.count, targets.paragraphs.count) == choices[selected]
    finally:
        env.store.close()



def test_format_character_response_preset_uses_witnessed_mixed_case_path(tmp_path, tagged):
    from hashlib import sha256

    from grimoire.response_lengths import presets
    from v1_fixture import write

    env = Env(tmp_path)
    identity = "Quiet\u200bNight"
    path = f"Response_Presets/{identity}.MD"
    data = b"---\nreply_words: 61\nparagraphs: 3\n---\n"
    try:
        write(env.v1, path, data)
        listed = run_tagged(tagged, env, """
import json
from grimoire.store import response_presets as rp
print(json.dumps([row["id"] for row in rp.list_presets() if not row["built_in"]]))
""")
        catalog = Catalog(env.store, home=env.home, environ={})
        inventory = catalog.refresh(env.v1, ARCHIVE)
        catalog.plan(ARCHIVE, inventory["generation"], {"whole_library": True}, handle=handle(), owner=OWNER).apply()
        receipt = read_receipts(env.store, ARCHIVE)
        chat = ChatRef.parse(receipt.mapping["scenes"][0]["chat"])
        rows = [row for row in presets.list_presets(env.store, chat, OWNER)["presets"] if row["archive"] == ARCHIVE]
        assert [row["key"] for row in rows] == ([path] if listed == [identity] else [])
        if rows:
            assert presets.original(env.store, chat, OWNER, {"archive": ARCHIVE, "key": path}, receipt.run) == (
                path, sha256(data).hexdigest(), data)
    finally:
        env.store.close()


@pytest.mark.parametrize("state", ("absent", "skipped", "nested"))
def test_unavailable_format_character_response_preset_never_uses_plain_sibling(tmp_path, tagged, state):
    from dataclasses import replace
    from hashlib import sha256

    from grimoire.import_v1 import Selection
    from grimoire.response_lengths import presets
    from v1_fixture import write

    env = Env(tmp_path)
    identity = "Quiet\u200bNight" if state != "nested" else "nested/Quiet\u200bNight"
    plain = "response_presets/QuietNight.md"
    requested = f"response_presets/{identity}.md"
    plain_data = b"---\nreply_words: 93\nparagraphs: 4\n---\n"
    secondary = b"---\nreply_words: 62\nparagraphs: 1\n---\n"
    try:
        write(env.v1, plain, plain_data)
        env.rescan()
        env.plan().apply()
        previous = read_receipts(env.store, ARCHIVE)
        chat = ChatRef.parse(previous.mapping["scenes"][0]["chat"])
        locator = {"archive": ARCHIVE, "key": plain}
        plain_approval = presets.read_preset(env.store, chat, OWNER, locator)
        assert presets.original(env.store, chat, OWNER, locator, previous.run)[2] == plain_data

        write(env.v1, "config.md", f"---\nresponse_preset: {identity}\n---\n")
        if state != "absent":
            write(env.v1, requested, secondary)
        tagged_targets = run_tagged(tagged, env, f"""
import json
from grimoire.store import response_targets
print(json.dumps(response_targets.resolve(config={{"response_preset": {identity!r}}})["continuation"]))
""")
        inventory = env.rescan()
        selection = None
        if state == "skipped":
            assert tagged_targets["words"] == 62 and tagged_targets["paragraphs"] == 1
            selection = replace(Selection.proposed(inventory), skip=frozenset({f"v1:{ARCHIVE}:{requested}"}))
        else:
            assert tagged_targets["words"] == 150 and tagged_targets["paragraphs"] == 2
        env.plan(selection).apply()

        locator_for_exact = {"archive": ARCHIVE, "key": requested}
        current = read_receipts(env.store, ARCHIVE)
        with pytest.raises(ResponseLengthsUnavailable):
            presets.read_preset(env.store, chat, OWNER, locator_for_exact)
        assert all(row["key"] != requested for row in presets.originals(env.store, chat, OWNER, current.run)["presets"])
        assert presets.original(env.store, chat, OWNER, locator, previous.run) == (
            plain, sha256(plain_data).hexdigest(), plain_data)
        plain_after = presets.read_preset(env.store, chat, OWNER, locator)
        assert (plain_after["source_sha256"], plain_after["version"], plain_after["source"]) == (
            plain_approval["source_sha256"], plain_approval["version"], plain_approval["source"])
        if state == "skipped":
            with pytest.raises(ResponseLengthsUnavailable):
                imported_preferences(env.store, chat, OWNER)
        else:
            targets = imported_preferences(env.store, chat, OWNER).targets.continuation
            assert targets.words.count == 150 and targets.paragraphs.count == 2
    finally:
        env.store.close()



@pytest.mark.parametrize("target", ("preset", "scene"))
def test_native_response_revisions_preserve_independent_source_metadata(tmp_path, target):
    from grimoire.app.appapi import AppApi
    from grimoire.response_lengths.editing import scope_field
    from grimoire.response_lengths.library import preset_field
    from scene_fixtures import V1_CHAT, secure
    from textapi_fixtures import Device
    from v1_fixture import write

    env = Env(tmp_path)
    path = "response_presets/tide.md"
    try:
        write(env.v1, path, "---\nname: Tide\nreply_words: 77\n---\n")
        env.rescan()
        env.plan().apply()
        root = env.store.root
    finally:
        env.store.close()
    secure(root)
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        store = device.api.store
        if target == "preset":
            subject = {"scope": f"library:{ARCHIVE}", "preset": {"archive": ARCHIVE, "key": path}}
            field = preset_field(ARCHIVE, path, OWNER)
        else:
            subject = {"scope": str(V1_CHAT)}
            field, _ = scope_field(store, OWNER, V1_CHAT)

        def change(count):
            original = app.call("response_lengths.read", subject)
            edits = ({"name": "Tide", "description": "", "named_length": "", "explicit": {"reply_words": count}}
                     if target == "preset" else {"response_continuation_words": count})
            args = {**subject, "expected": original["expected"], "edits": edits}
            reviewed = app.call("response_lengths.preview", args)
            app.call("response_lengths.apply", {**args, "digest": reviewed["digest"]})

        change(101)
        source = store.read_source(field.ref.source)
        title = "Owner response source"
        app.call("sources.rename_source", {"source": field.ref.source, "expected": source.etag, "title": title})
        change(122)
        assert store.read_source(field.ref.source).manifest.title == title
        changed = app.call("response_lengths.read", subject)
        if target == "preset":
            assert changed["current"]["explicit"]["reply_words"] == 122
        else:
            assert changed["targets"]["continuation"]["words"]["count"] == 122


def test_ordinary_generation_uses_scoped_ceiling_and_one_turn_override_on_the_wire(tmp_path):
    from scene_fixtures import MARA, SERAPHINE, V1_CHAT, say
    from test_v1_play_state_wire import library, prompts, scenario
    from textapi_fixtures import Device

    root = library(tmp_path, **{"config.md": "---\nresponse_continuation_words: 31\n"
                                             "response_continuation_paragraphs: 4\n---\n"})
    with Device(root, [say("Mara speaks."), say("Seraphine listens."), say("Fog gathers."), say("The quay is quiet.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        device("post", chat=chat, text="What is happening?")
        device("generate", chat=chat, speakers=[str(MARA), str(SERAPHINE)], director=True,
               response={"response_continuation_words": "22"})
        first = prompts(device)
        assert len(first) == 3 and all("At most 22 words and 4 paragraphs." in body for body in first)
        device("generate", chat=chat, speakers=[str(MARA)])
        assert "At most 31 words and 4 paragraphs." in prompts(device)[-1]


@pytest.mark.parametrize("director", [False, True])
def test_response_guidance_obeys_input_budget_without_standing_instructions(tmp_path, director):
    from grimoire.context.model import Budget
    from grimoire.textapi import ApiRefused
    from scene_fixtures import MARA, V1_CHAT, say
    from test_v1_play_state_wire import library, prompts, scenario
    from textapi_fixtures import Device

    root = library(tmp_path, **{"config.md": "---\nresponse_continuation_words: 31\n---\n"})
    with Device(root, [say("Welcome.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        testimony = "Describe the gatehouse, each sentry, the boats and what happened before we arrived. "
        device("post", chat=chat, text=testimony * 12)
        device.api.runner.budget = Budget(400)
        with pytest.raises(ApiRefused) as refused:
            device("generate", chat=chat, director=director, speakers=[] if director else [str(MARA)],
                   response={"response_continuation_words": "9" * 4_000})
        assert refused.value.reason == "budget_too_small" and not prompts(device)
        device.api.runner.budget = Budget(185)
        with pytest.raises(ApiRefused) as context_too_large:
            device("generate", chat=chat, director=director, speakers=[] if director else [str(MARA)])
        assert context_too_large.value.reason == "budget_too_small" and not prompts(device)
        if not director:
            device.api.runner.budget = Budget(17)
            with pytest.raises(ApiRefused) as cannot_fit_identity:
                device("generate", chat=chat, speakers=[str(MARA)])
            assert cannot_fit_identity.value.reason == "budget_too_small" and not prompts(device)


def test_director_response_budget_failure_preserves_a_completed_actor_line(tmp_path):
    from grimoire.context.model import Budget
    from scene_fixtures import MARA, V1_CHAT, say
    from test_v1_play_state_wire import library, prompts, scenario
    from textapi_fixtures import Device

    root = library(tmp_path, **{"config.md": "---\nresponse_continuation_words: 31\n---\n"})
    reply = "Mara heard the harbor bells. " + "The bells carried far across this channel. " * 35
    with Device(root, [say(reply)]) as device:
        chat = str(V1_CHAT)
        runner = device.api.runner
        device("continue", chat=chat)
        scenario(device, chat)
        device("post", chat=chat, text="Who is at the gate?")
        runner.budget = Budget(390)
        result = device("generate", chat=chat, speakers=[str(MARA)], director=True)
        assert "budget_too_small" in json.dumps(result)
        assert len(prompts(device)) == 1
        running = runner.read_scene(V1_CHAT).records[-1].takes[-1]
        actor, = running.lines
        assert actor.text == reply.strip()


@pytest.mark.parametrize("enabled", [False, True])
def test_bare_actor_request_counts_the_guidance_in_a_fitting_prompt_budget(tmp_path, enabled):
    from grimoire.context.model import Budget, estimate_tokens
    from grimoire.textapi import ApiRefused
    from scene_fixtures import MARA, V1_CHAT, say
    from test_v1_play_state_wire import library, scenario
    from textapi_fixtures import Device

    path = library(tmp_path, **{
        "config.md": "---\nprompt_layout_enabled: on\nresponse_continuation_words: 31\n---\n",
        "prompt_layout.json": json.dumps({"sections": [{"id": "response_budget", "enabled": enabled}]}),
    })
    budget = 276
    with Device(path, [say("Welcome aboard.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        device("post", chat=chat, text="Who stepped onto the quay?")
        device.api.runner.budget = Budget(budget, {"lore": budget})
        try:
            device("generate", chat=chat, speakers=[str(MARA)])
        except ApiRefused as error:
            assert enabled and error.reason == "budget_too_small" and not device.prompts()
            return
        request, = device.table.harness.transport.sends
        messages = json.loads(request.body)["messages"]
        assert sum(estimate_tokens(row["content"]) + 4 for row in messages) <= budget
        assert ("At most 31 words" in messages[0]["content"]) is enabled


@pytest.mark.parametrize("request_kind", ["offscreen_actor", "offscreen_director", "steering"])
def test_specialized_generation_preserves_its_existing_prompt(tmp_path, request_kind):
    from scene_fixtures import MARA, say, secure
    from test_recovered_scene_import import CHAT, IDENTITY, SCENE
    from test_v1_play_state_wire import prompts, scenario
    from textapi_fixtures import Device
    from v1_fixture import CAMPAIGN, frontmatter, write

    env = Env(tmp_path)
    try:
        write(env.v1, "config.md", "---\nresponse_continuation_words: 31\n---\n")
        appearances = f"{CAMPAIGN}/appearances.json"
        cast = json.loads((env.v1 / appearances).read_text(encoding="utf-8"))
        write(env.v1, appearances, json.dumps({key: value for key, value in cast.items() if not key.startswith("pcs/")}))
        write(env.v1, SCENE, frontmatter([("identity", IDENTITY)], "**Mara:** A quiet road.\n"))
        env.rescan()
        env.plan().apply()
        root = env.store.root
    finally:
        env.store.close()
    secure(root)
    with Device(root, [say("Welcome.")]) as device:
        chat = str(CHAT)
        device("continue", chat=chat)
        if request_kind == "steering":
            scenario(device, chat)
            target = device("play.direct_target", chat=chat)
            device("play.direct", chat=chat, **target, request_id="direct-one", text="Look toward the pier.")
        else:
            device("scene.generate_offscreen", chat=chat, speaker=str(MARA) if request_kind == "offscreen_actor" else "director")
        prompt, = prompts(device)
        assert "At most 31 words" not in prompt


def test_both_director_openers_use_the_opening_targets_and_validate_before_any_write(tmp_path):
    from grimoire.app.appapi import AppApi
    from grimoire.textapi import ApiRefused
    from scene_fixtures import V1_CHAT, say
    from test_v1_play_state_wire import library, prompts
    from textapi_fixtures import Device

    root = library(tmp_path, **{"config.md": "---\nresponse_opening_words: 94\nresponse_opening_paragraphs: 5\n"
                                             "response_continuation_words: 21\n---\n"})
    with Device(root, [say("Dawn arrives."), say("The gate opens.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        app = AppApi(device.api)
        before = device.table.runner.open(V1_CHAT).records
        for operation, args in [("post", {"text": "Wait here."}), ("play.post", {"text": "Wait here."}),
                                ("scene.generate_opener", {"mode": "generate"})]:
            with pytest.raises(ApiRefused) as refused:
                app.call(operation, {**args, "chat": chat, "response": {"response_opening_words": "-8"}})
            assert refused.value.reason == "invalid_field"
        assert not prompts(device) and device.table.runner.open(V1_CHAT).records == before
        device("scene.generate_opener", chat=chat, mode="generate", seed="First light.")
        device("scene.generate_opener", chat=chat, mode="adapt", seed="A silver gate.",
               response={"response_opening_words": "55"})
        generated, adapted = prompts(device)
        assert "At most 94 words and 5 paragraphs." in generated
        assert "At most 55 words and 5 paragraphs." in adapted
        assert "First light." in generated and "A silver gate." in adapted
        assert "At most 21 words" not in generated + adapted


def test_a_preference_edit_during_provider_connection_prevents_a_stale_write(tmp_path, monkeypatch):
    from scene_fixtures import MARA, V1_CHAT, say
    from test_v1_play_state_wire import library, prompts
    from textapi_fixtures import Device

    root = library(tmp_path, **{"config.md": "---\nresponse_continuation_words: 38\n---\n"})
    with Device(root, [say("This response must not be sent.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        device("post", chat=chat, text="Where has the tide gone?")
        store = device.table.store
        transport = device.table.harness.transport
        connect = transport.connect
        original = read_scope(store, OWNER, V1_CHAT)
        edits = {"response_continuation_words": 15}
        proposal = preview_preferences(store, OWNER, V1_CHAT, edits, original.expected)

        def change_then_connect(*args, **kwargs):
            apply_preferences(store, OWNER, device.api.owner_handle, V1_CHAT, edits, original.expected,
                              proposal["digest"])
            return connect(*args, **kwargs)

        monkeypatch.setattr(transport, "connect", change_then_connect)
        result = device("generate", chat=chat, speakers=[str(MARA)])
        assert "response_lengths_changed" in json.dumps(result)
        assert not prompts(device)
        assert imported_preferences(store, V1_CHAT, OWNER).targets.continuation.words.count == 15


def test_quick_reply_validates_and_forwards_its_one_turn_response_override(tmp_path):
    from grimoire.app.appapi import AppApi
    from grimoire.textapi import ApiRefused
    from scene_fixtures import MARA, V1_CHAT, say
    from test_v1_play_state_wire import prompts
    from test_v1_quick_reply_release import imported_library
    from textapi_fixtures import Device

    root, _ = imported_library(tmp_path)
    with Device(root, [say("Welcome."), say("Please continue.")]) as device:
        chat = str(V1_CHAT)
        app = AppApi(device.api)
        device("continue", chat=chat)
        menu = app.call("play.quick_replies", {"chat": chat})
        args = {"chat": chat, "expected": menu["revision"], "shortcut": "speak", "activation": "reviewed"}
        with pytest.raises(ApiRefused) as refused:
            app.call("play.quick_reply_send", {**args, "response": {"response_continuation_words": "0"}})
        assert refused.value.reason == "invalid_field" and not device.table.runner.open(V1_CHAT).records
        lengths = {"response_continuation_words": "27"}
        sent = app.call("play.quick_reply_send", {**args, "response": lengths})
        app.call("play.quick_reply_answer", {"chat": chat, "turn": sent["turn"], "revision": sent["revision"],
                                            "activation": args["activation"], "response": lengths})
        assert len(prompts(device)) == 1 and "At most 27 words" in prompts(device)[0]
        device("generate", chat=chat, speakers=[str(MARA)])
        assert len(prompts(device)) == 2 and "At most 150 words" in prompts(device)[1]


def test_ordinary_actor_and_director_correct_only_their_own_kept_generated_length(tmp_path):
    from scene_fixtures import MARA, V1_CHAT, say
    from test_v1_play_state_wire import library, prompts, scenario
    from textapi_fixtures import Device

    root = library(tmp_path, **{"config.md": "---\nresponse_continuation_words: 9\n"
                                             "response_continuation_paragraphs: 1\n---\n"})
    long_actor = "I remember the pale markers carved into every post along the river before the docks were built."
    long_director = ("A pale curtain of mist crosses the road and the silent crows gather on a branch.\n\n"
                     "The doors open at dawn.")
    with Device(root, [say(long_actor), say(long_director), say("Mara pauses."), say("Morning breaks.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        device("post", chat=chat, text="What did you find on the quay?")
        device("generate", chat=chat, speakers=[str(MARA)], director=True)
        first = device.table.runner.open(V1_CHAT).pending
        device.table.runner.keep(V1_CHAT, device.table.owner, first.takes[-1].take, turn=first.turn_id)
        device("post", chat=chat, text="What happens now?")
        device("generate", chat=chat, speakers=[str(MARA)], director=True)
        first_actor, first_director, actor, director = prompts(device)
        assert "recent contributions have run long" not in first_actor + first_director
        assert f"They used {len(long_actor.split())} words" in actor
        assert f"They used {len(long_director.split())} words" in director
        assert "Recent contributions used more than 1 paragraph." not in actor
        assert "Recent contributions used more than 1 paragraph." in director


def test_mixed_keep_counts_the_selected_call_and_excludes_its_rejected_alternative(tmp_path):
    from grimoire.response_lengths.drift import KEPT_ORIGINS
    from scene_fixtures import MARA, V1_CHAT, say
    from test_v1_play_state_wire import library, prompts, scenario
    from textapi_fixtures import Device

    root = library(tmp_path, **{"config.md": "---\nresponse_continuation_words: 10\n---\n"})
    narration = " ".join(["tide"] * 20)
    rejected = " ".join(["storm"] * 50)
    replies = ["I will wait.", rejected, "I can see the ship.", narration, "Yes.", "Water rises."]
    with Device(root, [say(reply) for reply in replies]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        device("post", chat=chat, text="What is that?")
        for _ in range(2):
            device("generate", chat=chat, speakers=[str(MARA)], director=True)
        runner = device.table.runner
        pending = runner.open(V1_CHAT).pending
        chosen = [pending.takes[0].shown()[0].line_id, pending.takes[1].shown()[1].line_id]
        kept = runner.keep_lines(V1_CHAT, device.table.owner, chosen, turn=pending.turn_id)
        assert set(kept.extras[KEPT_ORIGINS].values()) == set(chosen)
        device("post", chat=chat, text="What happens now?")
        device("generate", chat=chat, speakers=[str(MARA)], director=True)
        actor, director = prompts(device)[-2:]
        assert "recent contributions have run long" not in actor
        assert "They used 20 words" in director and "50 words" not in director


@pytest.mark.parametrize(("narrated", "frozen", "shortened"), [
    (False, True, False), (True, True, False), (True, False, False), (False, True, True), (True, True, True),
    pytest.param("human", False, False, id="human-director"),
])
def test_imported_length_correction_uses_only_the_attributed_visible_frozen_response(tmp_path, narrated, frozen, shortened):
    from hashlib import sha256

    from grimoire.context import Budget
    from scene_fixtures import MARA, V1_CHAT, say
    from test_recovered_scene_import import IDENTITY, SCENE
    from test_v1_play_state_wire import library, prompts, scenario
    from textapi_fixtures import Device
    from v1_fixture import CAMPAIGN, frontmatter

    rid, pid, vid = "a" * 32, "b" * 32, "c" * 32
    speaker = None if narrated else "Mara"
    text = " ".join(["tide"] * 1100) + "\n\nDawn approaches."
    hidden = " ".join(["secret"] * 1430)
    snapshot = json.dumps({"version": 1, "profiles": {}, "unprofiled": [
        [{"role": "user", "content": "A frozen original request."}], None]})
    filename = f"{rid}/primary-{sha256(snapshot.encode()).hexdigest()}.json"
    variant = {"id": vid, "status": "complete", "content": text, "post_id": pid}
    record = {"id": rid, "status": "complete", "actor_ref": "grimoire" if narrated else "characters:mara",
              "speaker": speaker, "snapshot_ref": filename, "active_variant": vid, "variants": [
                  variant, {"id": "d" * 32, "content": hidden, "status": "complete"}]}
    metadata = json.dumps({"post_id": pid, "response_id": rid})
    marker = "" if narrated == "human" else f" <!-- grimoire-response {metadata} -->"
    scene = (f"**You:** {hidden}\n\n**{speaker or 'Grimoire'}:**{marker}\n"
             + text + "\n\n**\u2063Note:** " + hidden + "\n")
    files = {
        "config.md": "---\nresponse_continuation_words: 30\nresponse_continuation_paragraphs: 1\n"
                     "prompt_layout_enabled: on\n---\n",
        "prompt_layout.json": '{"sections":[{"id":"response_budget","enabled":false}]}',
        SCENE: frontmatter([("identity", IDENTITY)], scene),
    }
    if marker:
        files[f"{CAMPAIGN}/responses.json"] = json.dumps({"scenes": {IDENTITY: {"responses": {rid: record}}}})
    if frozen:
        files[f"{CAMPAIGN}/response-prompts/{filename}"] = snapshot
    if shortened:
        files[f"{CAMPAIGN}/regex.json"] = json.dumps({"rules": [{"id": "prompt-only", "pattern": "tide ",
            "replacement": "", "applies": ["prompt"], "targets": ["model"]}]})
    root = library(tmp_path, **files)
    with Device(root, [say("Mara listens."), say("The fog clears.")]) as device:
        chat = str(V1_CHAT)
        # The long source material is intentional; keep the budget centered on attribution here.
        device.api.runner.budget = Budget(6_000)
        device("continue", chat=chat)
        scenario(device, chat)
        device("post", chat=chat, text="What happens on the quay?")
        device("generate", chat=chat, speakers=[str(MARA)], director=True)
        actor, director = prompts(device)
        assert all("At most 30 words" not in request for request in (actor, director))
        assert "1430 words" not in actor + director
        should_correct = frozen and not shortened
        assert ("They used 1102 words" in actor) is (should_correct and not narrated)
        assert ("They used 1102 words" in director) is (should_correct and narrated)
        assert ("Recent contributions used more than 1 paragraph." in actor) is (frozen and not narrated)
        assert ("Recent contributions used more than 1 paragraph." in director) is (frozen and narrated)



def test_first_native_response_preference_holds_the_prepared_director_request(tmp_path, monkeypatch):
    from grimoire.app.appapi import AppApi
    from scene_fixtures import say
    from test_app_inference import _premise_chat
    from textapi_fixtures import Device, phone_library

    root = phone_library(tmp_path / "library")
    with Device(root, [say("The stale request must never reach the provider.")]) as device:
        chat = _premise_chat(device)
        app = AppApi(device.api)
        scope = {"scope": chat}
        before = app.call("response_lengths.read", scope)
        edits = {"response_continuation_words": 47}
        review = app.call("response_lengths.preview", {**scope, "edits": edits, "expected": before["expected"]})
        transport = device.table.harness.transport
        connect = transport.connect

        def approve_lengths(*args):
            connection = connect(*args)
            app.call("response_lengths.apply", {**scope, "edits": edits, "expected": before["expected"],
                                               "digest": review["digest"]})
            return connection

        monkeypatch.setattr(transport, "connect", approve_lengths)
        device("generate", chat=chat, director=True, speakers=[])
        current = app.call("response_lengths.read", scope)
        assert current["targets"]["continuation"]["words"]["count"] == 47
        assert len(transport.connects) == 1 and not transport.sends



@pytest.mark.parametrize("limit", (185, 200))
def test_director_fits_schedule_with_the_approved_response_ceiling(tmp_path, tagged, limit):
    from contextlib import closing

    from grimoire.context.model import Budget, estimate_tokens
    from import_fixtures import Env
    from scene_fixtures import V1_CHAT, say, secure
    from test_v1_play_state_wire import scenario
    from test_v1_scheduled_events import SCENE, _sealed_clock, released_events
    from textapi_fixtures import Device
    from v1_fixture import write

    env = Env(tmp_path)
    with closing(env.store):
        released_events(tagged, env)
        original = (env.v1 / SCENE).read_text(encoding="utf8")
        write(env.v1, SCENE, original.replace("---\n", "---\ntime_history: 2041-08-05\n", 1))
        write(env.v1, "config.md", "---\nresponse_continuation_words: 47\n---\n")
        env.rescan()
        env.plan().apply()
        root = env.store.root
        env.v1.rename(tmp_path / "v1-offline")
    secure(root)
    with Device(root, [say("The quay is busy.")]) as device:
        _sealed_clock(device)
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        device.api.runner.budget = Budget(limit)
        device("post", chat=chat, text='"What happens today?"')
        device("generate", chat=chat, director=True, speakers=[])
        sent, = device.table.harness.transport.sends
        messages = json.loads(sent.body)["messages"]
        body = "\n".join(message["content"] for message in messages)
        assert "At most 47 words" in body
        assert ("Today:" in body) == (limit == 200)
        assert sum(estimate_tokens(message["content"]) + 4 for message in messages) <= limit


@pytest.mark.parametrize(("location", "invalid"), (
    ("scene", ["bad count"]), ("scene", "72"), ("preset", ["bad count"]), ("preset", "unapproved raw count"),
))
def test_cold_unsupported_native_length_cannot_widen_the_active_request(tmp_path, location, invalid):
    from base64 import b64decode

    from grimoire.response_lengths.editing import scope_field
    from grimoire.response_lengths.library import preset_field
    from grimoire.scene_instructions.records import current, stage
    from grimoire.textapi import ApiRefused
    from import_fixtures import ARCHIVE
    from scene_fixtures import MARA, V1_CHAT, say
    from test_v1_play_state_wire import library, scenario
    from textapi_fixtures import Device

    path = "response_presets/quiet.md"
    raw = "---\nname: Quiet\nreply_words: 31\n---\n"
    root = library(tmp_path, **{"config.md": "---\nresponse_preset: quiet\n---\n", path: raw})
    with Device(root, runtime=False) as device:
        store, owner = device.api.store, device.api.owner
        chat = str(V1_CHAT)
        active = device("response_lengths.read", scope=chat)
        assert active["targets"]["continuation"]["words"]["count"] == 31
        device("continue", chat=chat)
        scenario(device, chat)
        device("post", chat=chat, text='"Is anyone there?"')
        if location == "scene":
            field, _ = scope_field(store, owner, V1_CHAT)
            edit = {"response_continuation_words": invalid}
        else:
            field = preset_field(ARCHIVE, path, owner)
            edit = {"name": "Quiet", "description": "", "named_length": "", "explicit": {"reply_words": invalid}}
        _, version, _ = current(store, field, owner)
        txn = store.transaction()
        assert stage(store, txn, field, owner, edit, version)
        txn.commit(device.api.owner_handle)
    with Device(root, [say("A fallback ceiling should never be sent.")]) as device:
        if location == "scene":
            with pytest.raises(ApiRefused) as refusal:
                device("response_lengths.read", scope=chat)
            assert refusal.value.reason == "response_lengths_review"
        else:
            assert device("response_lengths.read", scope=chat)["issue"] == "response_lengths_unavailable"
        with pytest.raises(ApiRefused) as refused:
            device("generate", chat=chat, speakers=[str(MARA)])
        assert refused.value.reason == "response_lengths_unavailable"
        assert not device.prompts()
        ledger = device("response_lengths.original", scope=f"library:{ARCHIVE}", preset={"key": path, "archive": ARCHIVE})
        assert b64decode(ledger["data"]) == raw.encode()


@pytest.mark.parametrize("initial", ("whole-library", "campaign-only"))
def test_current_native_preset_can_retain_a_reviewed_earlier_raw_count(tmp_path, initial):
    from contextlib import closing

    from image_fixtures import handle
    from import_fixtures import ARCHIVE, CAMPAIGN_ID, Env
    from store_helpers import OWNER
    from scene_fixtures import V1_CHAT, secure
    from textapi_fixtures import Device
    from v1_fixture import write

    env = Env(tmp_path)
    scope = str(V1_CHAT.scope)
    path = "response_presets/quiet.md"
    raw = "---\nname: Quiet\nreply_words: unknown-in-v1\nparagraphs: 3\n---\n"
    with closing(env.store):
        write(env.v1, "config.md", "---\nresponse_preset: quiet\n---\n")
        write(env.v1, path, raw)
        catalog = Catalog(env.store, home=env.home, environ={})
        source = catalog.refresh(env.v1, ARCHIVE)
        selected = {"whole_library": True} if initial == "whole-library" else {"campaigns": [CAMPAIGN_ID]}
        catalog.plan(ARCHIVE, source["generation"], selected, owner=OWNER, handle=handle()).apply()
        root = env.store.root
    secure(root)
    locator = {"scope": scope, "preset": {"key": path, "archive": ARCHIVE}}
    with Device(root, runtime=False) as device:
        opened = device("response_lengths.read", **locator)
        assert opened["current"]["explicit"]["reply_words"] == "unknown-in-v1"
        edit = {**opened["current"], "name": "Reviewed quiet"}
        draft = device("response_lengths.preview", **locator, expected=opened["expected"], edits=edit)
        device("response_lengths.apply", **locator, expected=opened["expected"], edits=edit, digest=draft["digest"])
        write(env.v1, path, raw.replace("unknown-in-v1", "62"))
        catalog = Catalog(device.api.store, home=env.home, environ={})
        source = catalog.refresh(env.v1, ARCHIVE)
        catalog.plan(ARCHIVE, source["generation"], {"whole_library": True},
                     owner=device.api.owner, handle=device.api.owner_handle).apply()
        env.v1.rename(tmp_path / "offline")
    with Device(root, runtime=False) as device:
        opened = device("response_lengths.read", **locator)
        assert opened["current"]["name"] == "Reviewed quiet"
        assert opened["current"]["explicit"]["reply_words"] == "unknown-in-v1"
        assert opened["source"]["explicit"]["reply_words"] == "62"
        active = device("response_lengths.read", scope=str(V1_CHAT))
        assert active["issue"] is None and active["targets"]["continuation"]["paragraphs"]["count"] == 3


def test_cold_invalid_native_adoption_does_not_erase_the_archive_ceiling(tmp_path):
    from grimoire.response_lengths.editing import scope_field
    from grimoire.scene_instructions.records import current, stage
    from grimoire.textapi import ApiRefused
    from import_fixtures import ARCHIVE
    from scene_fixtures import say
    from test_app_inference import _premise_chat
    from test_v1_play_state_wire import library
    from textapi_fixtures import Device

    root = library(tmp_path, **{"config.md": "---\nresponse_continuation_words: 74\n---\n"})
    with Device(root, runtime=False) as device:
        chat = _premise_chat(device)
        current_view = device("response_lengths.read", scope=chat)
        edit = {"edits": {"adopt_archive": ARCHIVE}, "expected": current_view["expected"]}
        draft = device("response_lengths.preview", scope=chat, **edit)
        active = device("response_lengths.apply", scope=chat, digest=draft["digest"], **edit)
        assert active["targets"]["continuation"]["words"]["count"] == 74
        store, owner = device.api.store, device.api.owner
        field, _ = scope_field(store, owner, ChatRef.parse(chat))
        _, version, _ = current(store, field, owner)
        txn = store.transaction()
        assert stage(store, txn, field, owner, {"adopt_archive": ""}, version)
        txn.commit(device.api.owner_handle)
    with Device(root, [say("A reply without its reviewed ceiling would be stale.")]) as device:
        with pytest.raises(ApiRefused) as review:
            device("response_lengths.read", scope=chat)
        assert review.value.reason == "response_lengths_unavailable"
        with pytest.raises(ApiRefused) as send:
            device("generate", chat=chat, speakers=[], director=True)
        assert send.value.reason == "response_lengths_unavailable"
        assert not device.prompts()


@pytest.mark.parametrize("case", (
    "accepted", "unprotected", "waiting", "missing-frozen", "frozen-at-connect",
    "unrelated-at-connect", "within-target-at-connect", "restored-at-connect",
))
def test_imported_drift_uses_only_verified_accepted_replay_parts(tmp_path, tagged, monkeypatch, case):
    from contextlib import closing
    from dataclasses import replace
    from hashlib import sha256

    from grimoire.import_v1 import Selection
    from grimoire.play.historical_pages import history_record
    from grimoire.play.imported_response_drift import imported_windows
    from grimoire.scene_material import file_descriptors
    from grimoire.scene_responses.library import source_files
    from grimoire.textapi import ApiRefused
    from scene_fixtures import MARA, SERAPHINE, SERAPHINE_CARD, SERAPHINE_DIR, V1_CHAT, say, secure
    from test_v1_play_state_wire import prompts, scenario
    from test_v1_replay_release import REPLAY, SPLIT_AFTER, SPLIT_BEFORE, _released_split_response
    from textapi_fixtures import Device
    from v1_fixture import CAMPAIGN, SID, sha, write

    env = Env(tmp_path)
    parts = (SPLIT_BEFORE, SPLIT_AFTER)
    show_base = case in ("waiting", "missing-frozen")
    at_connect = case.endswith("-at-connect")
    parked_at_start = case in ("missing-frozen", "restored-at-connect")
    with closing(env.store):
        for folder in (SERAPHINE_DIR, f"{CAMPAIGN}/characters/seraphine"):
            write(env.v1, folder + "/default.json", SERAPHINE_CARD)
        appearances_path = f"{CAMPAIGN}/appearances.json"
        appearances = json.loads((env.v1 / appearances_path).read_bytes())
        appearances["characters/seraphine"]["base"] = sha(SERAPHINE_CARD)
        write(env.v1, appearances_path, json.dumps(appearances))
        observed = _released_split_response(tagged, env, "waiting" if case == "waiting" else "accepted")
        write(env.v1, "config.md", "---\nresponse_continuation_words: 3\nresponse_continuation_paragraphs: 2\n"
              "prompt_layout_enabled: on\n---\n")
        write(env.v1, "prompt_layout.json", json.dumps({"sections": [{"id": "response_budget", "enabled": show_base}]}))
        oracle = run_tagged(tagged, env, f"""
import json, sys
from grimoire.store import length_drift, scenes
messages = scenes.read_scene(sys.argv[2], {SID!r})['messages']
def count(words):
    return length_drift.measure_contributions(messages, 'Mara', {{'words': words, 'paragraphs': 2}})
print(json.dumps({{'short': count(3), 'fitting': count(6)}}))
""")
        assert oracle["short"]["totals"] == [6, 6] and oracle["short"]["tier"] == "cut"
        assert not oracle["fitting"]["tier"]
        if case == "unprotected":
            (env.v1 / REPLAY).unlink()
        env.rescan()
        selection = Selection.proposed(env.manifest)
        if case != "unprotected":
            choice, = env.plan().review()["replay_candidates"]
            selection = replace(selection, replay_bindings=(choice,))
        plan = env.plan(selection)
        original = (env.v1 / f"{CAMPAIGN}/scenes/{SID}.md").read_bytes()
        env.v1.rename(tmp_path / "offline")
        plan.apply()
        root = env.store.root
    secure(root)

    with Device(root, [say("The quay is quiet.") for _ in range(5)]) as device:
        chat = str(V1_CHAT)
        store = device.api.store
        history = device("history.page", chat=chat)["posts"]
        assert tuple(post["text"] for post in history if post["text"] in parts) == (() if case == "waiting" else parts)
        if case != "unprotected":
            with pytest.raises(ApiRefused, match="accepted V1 replay history"):
                device("responses.reroll", chat=chat, request_id="protected", group=observed["rid"], variant=observed["variant"])
        device("continue", chat=chat)
        if case in ("accepted", "unrelated-at-connect"):
            scenario(device, chat)
        device("post", chat=chat, text='"What do you notice?"')
        args = {"chat": chat, "speakers": [str(MARA)]}
        if parked_at_start or at_connect:
            saved = store.read(V1_CHAT).record
            history_ref = history_record(saved, V1_CHAT)
            files = source_files(store, history_ref, OWNER, saved)
            responses = json.loads(read_file(store, files[f"{CAMPAIGN}/responses.json"], OWNER))
            record = responses["scenes"][history_ref.source.scene_id]["responses"][observed["rid"]]
            snapshot = files[f"{CAMPAIGN}/response-prompts/{record['snapshot_ref']}"]
            chunk, = file_descriptors(snapshot, store.check_definition(snapshot).envelope)
            frozen_file = root.joinpath(*address_parts(SourceRef.parse(chunk["ref"])))
            parked = tmp_path / "offline-frozen-primary"
            if parked_at_start:
                frozen_file.rename(parked)
                assert [post["text"] for post in device("history.page", chat=chat)["posts"] if post["text"] in parts] == list(parts)

        observed_parts = imported_windows(store, V1_CHAT, OWNER, {MARA: 3}).get(MARA, ())
        measured = [(item.sha256, item.words, item.paragraphs) for item in observed_parts]
        expected = [] if show_base or parked_at_start else [(sha256(text.encode()).hexdigest(), 6, 1) for text in parts]
        assert measured == expected
        assert len({item.identity for item in observed_parts}) == len(observed_parts)
        transport = device.table.harness.transport
        correction = "used 6, 6 words against a configured 3-word upper limit. Cut back substantially."
        if at_connect:
            request = dict(args)
            if case == "unrelated-at-connect":
                request.update(speakers=[str(SERAPHINE), str(MARA)], director=True)
            elif case == "within-target-at-connect":
                request["response"] = {"response_continuation_words": "6"}
            connect = transport.connect
            changed = False

            def change_frozen_primary(*args, **kwargs):
                nonlocal changed
                connection = connect(*args, **kwargs)
                if not changed:
                    if case == "restored-at-connect":
                        parked.rename(frozen_file)
                    else:
                        frozen_file.rename(parked)
                    changed = True
                return connection

            with monkeypatch.context() as patch:
                patch.setattr(transport, "connect", change_frozen_primary)
                device("generate", **request)
            assert changed
            assert [post["text"] for post in device("history.page", chat=chat)["posts"] if post["text"] in parts] == list(parts)
            if case in ("unrelated-at-connect", "within-target-at-connect"):
                wire, = prompts(device)
                speaker = "Seraphine" if case == "unrelated-at-connect" else "Mara"
                assert f"You are {speaker}" in wire and "recent contributions" not in wire
            else:
                assert not transport.sends

            if case != "within-target-at-connect":
                take = device.api.runner.read_scene(V1_CHAT).pending.takes[-1]
                call, = [call for call in take.calls if call.actor_id == MARA.instance_id]
                attempt = call.attempts[-1]
                assert call.reason == "response_lengths_changed" and attempt.outcome == "not_sent"
                assert attempt.usage.input_tokens == attempt.usage.output_tokens == 0
            if case == "unrelated-at-connect":
                device("generate", chat=chat, speakers=[], director=True)
                assert len(prompts(device)) == 2 and correction not in prompts(device)[-1]
            if case == "frozen-at-connect":
                assert not imported_windows(store, V1_CHAT, OWNER, {MARA: 3}).get(MARA, ())
            if case == "restored-at-connect":
                assert len(imported_windows(store, V1_CHAT, OWNER, {MARA: 3})[MARA]) == 2

        if case == "accepted":
            device("generate", chat=chat, speakers=[str(MARA), str(SERAPHINE)], director=True)
            wires = prompts(device)
            assert len(wires) == 3
            mara, = (wire for wire in wires if "You are Mara" in wire)
            assert correction in mara and all(part in mara for part in parts)
            assert "At most 3 words" not in mara and all(correction not in wire for wire in wires if wire != mara)
            device("generate", **args, response={"response_continuation_words": "6"})
            assert "recent contributions" not in prompts(device)[-1] and "At most 6 words" not in prompts(device)[-1]
        elif not at_connect or case == "frozen-at-connect":
            device("generate", **args)
            wire, = prompts(device)
            assert (correction in wire) == (case == "unprotected")
            assert ("At most 3 words" in wire) == show_base
        if parked_at_start or at_connect:
            if parked.exists():
                parked.rename(frozen_file)
            device("generate", **args)
            assert correction in prompts(device)[-1]
        if case != "unprotected":
            from base64 import b64decode

            downloaded = device("history.original", chat=chat, audience="director")
            assert b64decode(downloaded["data"]) == original


def test_imported_drift_uses_ordinary_history_in_a_reopened_replay_sibling(tmp_path, tagged):
    from contextlib import closing
    from dataclasses import replace

    from grimoire.chats.schemas import replay_protected
    from grimoire.import_v1 import Selection
    from grimoire.import_v1.replay_safety import dispatch_basis
    from grimoire.play.imported_response_drift import imported_windows
    from scene_fixtures import MARA, say, secure
    from test_v1_play_state_wire import prompts
    from test_v1_replay_release import SCENE, _released_replay
    from textapi_fixtures import Device
    from v1_fixture import CAMPAIGN, SID, write

    text = "Six stones line the hidden harbor."
    env = Env(tmp_path)
    with closing(env.store):
        branch = run_tagged(tagged, env, f"""
import json, sys
from grimoire.store import length_drift, responses, scenes
from grimoire.store.branch import branch_scene
cid, main = sys.argv[2], {SID!r}
sid = branch_scene(cid, main, 1, title='Separate watch')
actor = 'characters:mara'
frozen = {{'version':1,'primary_model':'model-a','profiles':{{}},
           'unprofiled':[[{{'role':'system','content':'Act as Mara.'}},{{'role':'user','content':'Speak.'}}],None]}}
turn = responses.new_round(cid, sid, eligible=[{{'ref':actor}}], automatic=False,
                           post=len(scenes.read_scene(cid, sid)['messages']), run_id='synthetic', actor_ref=actor)
rid = responses.prepare(cid, sid, turn['id'], actor, 'Mara', frozen)['id']
responses.save_variant(cid, sid, rid, {text!r}, 'complete')
responses.update_round(cid, sid, turn['id'], status='complete', completed_response=rid)
drift = length_drift.measure_contributions(scenes.read_scene(cid, sid)['messages'], 'Mara', {{'words':3,'paragraphs':2}})
print(json.dumps({{'scene':sid,'drift':drift}}))
""")
        assert branch["drift"]["totals"] == [6] and branch["drift"]["tier"] == "cut"
        _released_replay(tagged, env)
        write(env.v1, "config.md", "---\nresponse_continuation_words: 3\nprompt_layout_enabled: on\n---\n")
        write(env.v1, "prompt_layout.json", '{"sections":[{"id":"response_budget","enabled":false}]}')
        env.rescan()
        first = env.plan().apply().review["mapping"]["scenes"]
        source = f"{CAMPAIGN}/scenes/{branch['scene']}.md"
        row, = [row for row in first if row["legacy_id"].endswith(source)]
        sibling = ChatRef.parse(row["chat"])
        assert dispatch_basis(env.store, sibling).accepted == 0
        env.rescan()
        selection = Selection.proposed(env.manifest)
        choice, = [entry for entry in env.plan(selection).review()["replay_candidates"] if entry["scene_path"] == SCENE]
        env.plan(replace(selection, replay_bindings=(choice,))).apply()
        assert replay_protected(env.store.read(sibling).record.schema)
        assert dispatch_basis(env.store, sibling).accepted is None
        env.v1.rename(tmp_path / "offline")
        root = env.store.root
    secure(root)

    with Device(root, [say("Mara waits.")]) as device:
        chat = str(sibling)
        assert text in str(device("history.page", chat=chat))
        measured, = imported_windows(device.api.store, sibling, OWNER, {MARA: 3})[MARA]
        assert measured.words == 6 and measured.paragraphs == 1
        device("continue", chat=chat)
        device("post", chat=chat, text='"What happens at the quay?"')
        device("generate", chat=chat, speakers=[str(MARA)])
        request, = prompts(device)
        assert "used 6 words against a configured 3-word upper limit. Cut back substantially." in request
        assert "At most 3 words" not in request


def _response_coverage(device, path):
    from grimoire.app.appapi import AppApi

    row, = AppApi(device.api).call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": path})["rows"]
    return row["sha256"], {use["operation"]: use["status"] for use in row["uses"]}


def test_response_coverage_tracks_the_current_approved_file_editions(tmp_path):
    from base64 import b64decode
    from contextlib import closing
    from hashlib import sha256

    from grimoire.response_lengths.records import library_scope
    from scene_fixtures import V1_CHAT, secure
    from textapi_fixtures import DESKTOP, Device, pair_devices, phone_library, serving
    from v1_fixture import write

    preset = "response_presets/watch.md"
    unselected = "response_presets/unused.md"
    paths = ("config.md", "prompt_layout.json", preset)
    settings = (
        ("---\nresponse_preset: watch\nresponse_continuation_words: 43\nprompt_layout_enabled: on\n---\n",
         '{"sections":[{"id":"response_budget","enabled":false}]}', "---\nreply_words: 56\n---\n"),
        ("---\nresponse_preset: watch\nresponse_continuation_words: 73\nresponse_continuation_paragraphs: 4\n"
         "prompt_layout_enabled: on\n---\n", '{"sections":[{"id":"response_budget","enabled":true}]}',
         "---\nreply_words: 84\n---\n"),
    )
    old_unselected = b"---\nreply_words: 92\n---\n"
    env = Env(tmp_path)
    with closing(env.store):
        catalog = Catalog(env.store, home=env.home, environ={})
        write(env.v1, unselected, old_unselected)
        for values in settings:
            for path, value in zip(paths, values, strict=True):
                write(env.v1, path, value)
            inventory = catalog.refresh(env.v1, ARCHIVE)
            catalog.plan(ARCHIVE, inventory["generation"], {"whole_library": True}, handle=handle(), owner=OWNER).apply()
        write(env.v1, unselected, "---\nreply_words: 101\n---\n")
        inventory = catalog.refresh(env.v1, ARCHIVE)
        catalog.plan(ARCHIVE, inventory["generation"], {"campaigns": [CAMPAIGN_ID]},
                     handle=handle(), owner=OWNER).apply()
        env.v1.rename(tmp_path / "offline")
        root = env.store.root
    secure(root)
    phone = phone_library(tmp_path / "phone")
    pair_devices(root, phone)
    with Device(root, runtime=False) as desktop, serving(desktop) as server:
        with Device(phone, runtime=False, peers={DESKTOP: server.address}) as device:
            assert device("sync", peer=DESKTOP)["status"] == "synced"
            current = imported_preferences(device.api.store, V1_CHAT, OWNER)
            assert current.targets.continuation.words.count == 73
            assert current.targets.continuation.paragraphs.count == 4 and current.show_budget
            operations = ({"read_response_lengths": "verified"}, {"read_response_budget_visibility": "verified"},
                          {"use_response_preset": "verified", "edit_response_preset": "supported",
                           "read_response_preset_original": "verified"})
            for path, value, required in zip(paths, settings[-1], operations, strict=True):
                actual, uses = _response_coverage(device, path)
                assert actual == sha256(value.encode()).hexdigest(), path
                assert {operation: uses[operation] for operation in required} == required, path
            actual, uses = _response_coverage(device, unselected)
            assert actual == sha256(old_unselected).hexdigest()
            assert uses["read_response_preset_original"] == "verified"
            for number, values in enumerate(settings, 1):
                data = device("response_lengths.original", scope=library_scope(ARCHIVE),
                              preset={"archive": ARCHIVE, "key": preset}, run=number)["data"]
                assert b64decode(data) == values[-1].encode()


def test_clearing_the_last_response_opinion_updates_file_coverage(tmp_path):
    from contextlib import closing
    from hashlib import sha256

    from grimoire.testing.fileops import snapshot
    from scene_fixtures import V1_CHAT, secure
    from textapi_fixtures import Device
    from v1_fixture import write

    current = b"---\nui_label: Local library label\n---\n"
    env = Env(tmp_path)
    with closing(env.store):
        catalog = Catalog(env.store, home=env.home, environ={})
        for data in (b"---\nresponse_continuation_words: 43\n---\n", current):
            write(env.v1, "config.md", data)
            before = snapshot(env.store.root)
            inventory = catalog.refresh(env.v1, ARCHIVE)
            plan = catalog.plan(ARCHIVE, inventory["generation"], {"whole_library": True},
                                handle=handle(), owner=OWNER)
            assert plan.review()["provider_calls"] == 0
            assert snapshot(env.store.root) == before
            plan.apply()
        env.v1.rename(tmp_path / "offline")
        root = env.store.root
    secure(root)
    with Device(root, runtime=False) as device:
        before = snapshot(root)
        actual, uses = _response_coverage(device, "config.md")
        assert actual == sha256(current).hexdigest()
        assert uses["read_response_lengths"] == "excluded"
        active = imported_preferences(device.api.store, V1_CHAT, OWNER)
        assert active.targets.continuation.words.count == 150
        assert snapshot(root) == before


def test_response_coverage_preserves_other_proof_for_the_same_scene_edition(tmp_path):
    from base64 import b64decode
    from contextlib import closing
    from hashlib import sha256

    from scene_fixtures import MARA, V1_CHAT, say, secure
    from textapi_fixtures import Device
    from v1_fixture import CAMPAIGN, SID, write

    env = Env(tmp_path)
    source = f"{CAMPAIGN}/scenes/{SID}.md"
    file = env.v1 / source
    earlier = file.read_bytes().replace(b"---\n", b"---\nresponse_continuation_words: 43\n", 1)
    current = earlier.replace(b"response_continuation_words: 43", b"response_continuation_words: 73")

    def approve(store, owner_handle):
        catalog = Catalog(store, home=env.home, environ={})
        inventory = catalog.refresh(env.v1, ARCHIVE)
        catalog.plan(ARCHIVE, inventory["generation"], {"campaigns": [CAMPAIGN_ID]},
                     handle=owner_handle, owner=OWNER).apply()

    with closing(env.store):
        write(env.v1, source, earlier)
        approve(env.store, handle())
        approve(env.store, handle())
        root = env.store.root
    secure(root)

    chat = str(V1_CHAT)
    with Device(root, [say("Mara looks out.")]) as device:
        actual, uses = _response_coverage(device, source)
        assert actual == sha256(earlier).hexdigest()
        assert all(uses[name] == "verified" for name in ("read_transcript", "read_original", "read_response_lengths"))
        device("continue", chat=chat)
        device("post", chat=chat, text='"What happened?"')
        answer = device("generate", chat=chat, speakers=[str(MARA)])
        device("keep", chat=chat, turn=answer["state"]["open_turn"], take=1)
        write(env.v1, source, current)
        approve(device.api.store, device.table.owner)
        env.v1.rename(tmp_path / "offline")

    with Device(root, runtime=False) as device:
        actual, uses = _response_coverage(device, source)
        assert actual == sha256(current).hexdigest() and uses["read_response_lengths"] == "verified"
        assert uses.get("read_transcript") != "verified" and uses.get("read_original") != "verified"
        saved = device("history.original", chat=chat, audience="director")
        assert b64decode(saved["data"]) == earlier
        assert imported_preferences(device.api.store, V1_CHAT, OWNER).targets.continuation.words.count == 73
