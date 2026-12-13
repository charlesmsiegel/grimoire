"""The frozen release's authoritative visibility reader supplies the expected rows."""
import json

import pytest

from import_fixtures import Env
from test_v1_portrayal_release import run_tagged, tagged  # noqa: F401
from v1_fixture import CAMPAIGN, write

SCENE = "00000000000000000000000000000001"
DOOR = "p-00000000000000000000000000000012"
KNOWLEDGE_FILE = f"{CAMPAIGN}/knowledge.json"


def statement(audience="characters:seraphine", status="unaware", *, key=DOOR, scene=SCENE):
    target = {"kind": "posts", "scene": scene, "posts": [{"key": key, "digest": "0" * 16}]}
    return {"audience": audience, "audience_name": "Seraphine", "status": status, "subject": target,
            "note": "Director ledger canary.", "source": "manual", "created": "2026-01-01T00:00:00Z"}


def document(*entries):
    return json.dumps({"version": 1, "entries": {f"k-{index:08x}": entry for index, entry in enumerate(entries)}})


def test_ledger_integrity_matches_tagged_read_checked(tmp_path, tagged):  # noqa: F811
    env = Env(tmp_path)
    try:
        cases = {
            "absent": None,
            "valid": document(statement(), statement("*", "suspects")),
            "mixed": document(statement(), {"audience": []}),
            "unsupported": '{"version":2,"entries":{}}',
            "garbled": "{",
        }
        for name, raw in cases.items():
            if raw is not None:
                write(env.v1, f"campaigns/{name}/knowledge.json", raw)
        expected = run_tagged(tagged, env, """
import json
from grimoire.store import knowledge
print(json.dumps({cid: knowledge.read_checked(cid)
                  for cid in ('absent', 'valid', 'mixed', 'unsupported', 'garbled')}))
""")
        assert expected["valid"][1] and not expected["mixed"][1]
        assert len(expected["mixed"][0]) == 1
        from grimoire.import_v1.history_knowledge import read_entries

        for name, raw in cases.items():
            ledger = read_entries(raw.encode() if raw is not None else None)
            assert (ledger.entries, ledger.intact) == tuple(expected[name])
    finally:
        env.store.close()


def test_tagged_classifier_withholds_the_same_synthetic_history(tmp_path, tagged):  # noqa: F811
    env = Env(tmp_path)
    scene_statement = statement("*")
    scene_statement["subject"] = {"kind": "scene", "scene": SCENE, "digest": "0" * 64}
    response = statement("*", key="r-" + "a" * 32)
    grant = statement(status="knows")
    cases = {
        "direct": document(statement()),
        "group": document(statement("groups:unknown")),
        "suspects": document(statement(status="suspects")),
        "whole_scene": document(scene_statement),
        "reply_author": document(response),
        "overlapping_grant": document(statement("groups:unknown"), grant),
        "incomplete": document(statement(), {}),
    }
    try:
        for case, raw in cases.items():
            write(env.v1, f"campaigns/{case}/knowledge.json", raw)
        oracle = run_tagged(tagged, env, """
import json
from grimoire.store import knowledge as k
from grimoire.store.context.epistemic import _classification as c

scene = '0' * 31 + '1'
rid = 'a' * 32
door = '0' * 30 + '12'
actors = ('characters:mara', 'characters:seraphine')
presence = {actor.replace(':', '/'): {'presence': {'dock': [{'start': 0}]}} for actor in actors}
audiences = k.Audiences({'characters:mara': 'Mara', 'characters:seraphine': 'Seraphine'})
messages = [{'post_id': door}, {'response_id': rid}, {'post_id': door, 'legacy_unkeyed': True},
            {'response_id': rid, 'response_part': 'resume'}, {}]
facts = k.SceneFacts({('p-' + door, ''): ('', '0' * 16, False),
                      ('r-' + rid, ''): ('alternate', 'f' * 16, False)})
result = {}
for case in ('direct', 'group', 'suspects', 'whole_scene', 'reply_author', 'overlapping_grant', 'incomplete'):
    entries, intact = k.read_checked(case)
    src = c._Source(case, True, presence, entries, audiences, {}, {})
    sc = c._Scene('dock', scene, messages, (), (), {}, (), {rid: actors[0]}, facts, '', None, True)
    env = c._Env(src, sc, c._overrides(entries, audiences, scene) if intact else None)
    result[case] = [[c._post_class(env, actor, i)[0] for actor in actors] for i in range(len(messages))]
print(json.dumps(result))
""")
        assert oracle["direct"][0] == ["witnessed", "narrator_only"]
        assert oracle["group"][0] == ["unknown", "unknown"]
        assert oracle["suspects"][0] == ["witnessed", "suspected"]
        assert oracle["whole_scene"][0] == ["narrator_only", "narrator_only"]
        assert oracle["direct"][2] == ["unknown", "narrator_only"]
        assert oracle["direct"][4] == ["unknown", "unknown"]
        assert oracle["reply_author"][1] == ["witnessed", "narrator_only"]
        assert oracle["reply_author"][3] == ["witnessed", "witnessed"]
        assert all(row == ["unknown", "unknown"] for row in oracle["incomplete"])
        assert oracle["overlapping_grant"][0] == ["unknown", "known"]

        from grimoire.import_v1.history_knowledge import (
            read_entries,
            restrict_witnesses,
        )

        actors = {"mara": "characters:mara", "seraphine": "characters:seraphine"}
        probes = [(DOOR, "", False, None), ("r-" + "a" * 32, "", False, actors["mara"]),
                  (DOOR, "", True, None), ("r-" + "a" * 32, "resume", False, actors["mara"]), ("", "", False, None)]
        for case, raw in cases.items():
            ledger = read_entries(raw.encode())
            for (key, part, unkeyed, author), expected in zip(probes, oracle[case], strict=True):
                witnesses = restrict_witnesses(ledger, key, part, unkeyed, frozenset(actors), actors, author=author)
                assert witnesses == {actor for actor, status in zip(actors, expected, strict=True) if status == "witnessed"}
    finally:
        env.store.close()


def test_return_to_previously_approved_bytes_updates_the_current_ledger(tmp_path):
    import base64
    import hashlib
    from contextlib import closing

    from grimoire.core.identity import ScopeRef
    from grimoire.import_v1 import read_receipts
    from grimoire.import_v1.file_coverage import receipt_page
    from grimoire.import_v1.history_knowledge import campaign_ledger, policy_for
    from grimoire.play.historical_pages import history_record
    from import_fixtures import ARCHIVE, CAMPAIGN_ID
    from scene_fixtures import V1_CHAT
    from store_helpers import OWNER

    env = Env(tmp_path)
    first = document(statement()).encode()
    second = document(statement("*")).encode()
    with closing(env.store):
        for raw in (first, second, first):
            write(env.v1, KNOWLEDGE_FILE, raw)
            env.rescan()
            env.plan().apply()
            current = env.store.read(V1_CHAT).record
            policy = policy_for(env.store, current, history_record(current, V1_CHAT))
            assert policy.intact
            inspector = campaign_ledger(env.store, OWNER, ScopeRef(CAMPAIGN_ID))
            assert base64.b64decode(inspector["original"]) == raw
            assert [r["audience"] for r in inspector["rows"]] == [r["audience"] for r in policy.entries.values()]
            receipt = read_receipts(env.store, ARCHIVE)
            files = receipt.report["file_coverage"]
            row, = receipt_page(env.store, files, ARCHIVE, OWNER, path=KNOWLEDGE_FILE)["rows"]
            assert row["sha256"] == hashlib.sha256(raw).hexdigest()
            assert row["uses"][0]["status"] == "verified"


@pytest.mark.parametrize("ledger_present", [True, False], ids=["present", "temporarily-absent"])
def test_a_new_ledger_edition_preserves_prior_scene_identity_readmission(tmp_path, ledger_present):
    from contextlib import closing

    from grimoire.import_v1._scene_identity import verified_identity
    from grimoire.play.historical_pages import history_record
    from scene_fixtures import V1_CHAT
    from v1_fixture import frontmatter

    env = Env(tmp_path)
    with closing(env.store):
        write(env.v1, KNOWLEDGE_FILE, document(statement()))
        env.rescan()
        env.plan().apply()
        if not ledger_present:
            (env.v1 / KNOWLEDGE_FILE).unlink()
        duplicate = f"{CAMPAIGN}/scenes/002--duplicate.md"
        write(env.v1, duplicate, frontmatter([("identity", SCENE)], "**You:** Another scene.\n"))
        env.rescan()
        env.plan().apply()
        (env.v1 / duplicate).unlink()
        env.rescan()
        env.plan().apply()

        def witnessed_identity():
            current = env.store.read(V1_CHAT)
            history = history_record(current.record, V1_CHAT)
            return verified_identity(env.store.load(), history, current)

        witness = witnessed_identity()
        assert isinstance(witness, str) and witness.startswith("sha256:")
        write(env.v1, KNOWLEDGE_FILE, document(statement("*")))
        env.rescan()
        env.plan().apply()
        assert witnessed_identity() == witness


def test_preview_distinguishes_missing_and_malformed_visibility(tmp_path):
    from contextlib import closing

    env = Env(tmp_path)
    with closing(env.store):
        absent, = env.plan().review()["knowledge_sources"]
        assert absent["path"] == KNOWLEDGE_FILE and absent["state"] == "verified_absence"
        write(env.v1, KNOWLEDGE_FILE, document(statement(), {"status": "unknown"}))
        env.rescan()
        malformed, = env.plan().review()["knowledge_sources"]
        assert malformed["path"] == KNOWLEDGE_FILE and malformed["state"] == "knowledge_source_incomplete"
        assert malformed["entries"] == {"k-00000001": "unreadable_entry"}


def test_case_conflict_retains_both_files_and_neither_is_carried_into_play(tmp_path):
    import base64
    from contextlib import closing

    from grimoire.core.identity import ScopeRef, SourceRef
    from grimoire.import_v1 import read_receipts
    from grimoire.import_v1.history_knowledge import campaign_ledger
    from grimoire.store.layout import definition_parts
    from import_fixtures import ARCHIVE, CAMPAIGN_ID
    from store_helpers import OWNER

    env = Env(tmp_path)
    with closing(env.store):
        alternate = f"{CAMPAIGN}/Knowledge.json"
        main, other = document(statement()).encode(), document(statement("*")).encode()
        write(env.v1, KNOWLEDGE_FILE, main)
        if (env.v1 / alternate).exists():
            pytest.skip("This filesystem cannot store both V1 filename spellings")
        write(env.v1, alternate, other)
        env.rescan()
        plan = env.plan()
        conflict, = plan.review()["knowledge_sources"]
        assert conflict["state"] == "knowledge_path_ambiguous" and conflict["alternates"] == [alternate]
        plan.apply()
        ledger = campaign_ledger(env.store, OWNER, ScopeRef(CAMPAIGN_ID))
        assert all(row["applicability"] == "pending" for row in ledger["rows"])
        assert base64.b64decode(ledger["original"]) == main
        extra, = ledger["alternatives"]
        assert extra["path"] == alternate and base64.b64decode(extra["original"]) == other
        originals = {row["path"]: SourceRef.parse(row["ref"]) for row in
                     read_receipts(env.store, ARCHIVE).mapping["instruction_sources"] if row["family"] == "history_knowledge"}
        primary = env.store.root.joinpath(*definition_parts(originals[KNOWLEDGE_FILE]))
        sibling = env.store.root.joinpath(*definition_parts(originals[alternate]))
        saved = primary.read_bytes()
        primary.unlink()
        available = campaign_ledger(env.store, OWNER, ScopeRef(CAMPAIGN_ID))
        assert available["original"] is None
        assert base64.b64decode(available["alternatives"][0]["original"]) == other
        primary.write_bytes(saved)
        sibling.unlink()
        available = campaign_ledger(env.store, OWNER, ScopeRef(CAMPAIGN_ID))
        assert base64.b64decode(available["original"]) == main
        assert available["alternatives"][0]["original"] is None
