"""Selected shared-file members retain exact source values without transferring a declined sibling."""
import json
from dataclasses import replace
from grimoire.import_v1 import Selection
from grimoire.core.identity import SourceRef
from grimoire.scene_material import read_file
from import_fixtures import Env, ARCHIVE
from store_helpers import OWNER
from test_recovered_scene_import import IDENTITY
from v1_fixture import CAMPAIGN, frontmatter, sha, write


def test_declining_a_scene_transfers_exact_selected_members_and_parent_commitment(tmp_path):
    env = Env(tmp_path)
    other = "f" * 32
    skip = f"{CAMPAIGN}/scenes/002--another.md"
    write(env.v1, skip, frontmatter([("identity",other)], "**You:** Elsewhere.\n"))
    keep = '{ "text" : "Keep this note.", "future" : [ 1, 3 ] }'
    original = '{"scenes":{"' + IDENTITY + '":' + keep + ',"' + other + '":{"text":"Omitted confidential sibling."}}}'
    write(env.v1, f"{CAMPAIGN}/authors_notes.json", original)
    env.rescan()
    selection = replace(Selection.proposed(env.manifest), skip=frozenset({f"v1:{ARCHIVE}:{skip}"}))
    plan = env.plan(selection)
    rows = plan.review()["mapping"]["instruction_sources"]
    row = next(r for r in rows if r["family"] == "authors_notes")
    assert row["custody"] == "selected_members" and row["parent_sha256"] == sha(original)
    assert ["scenes", IDENTITY] in row["members"]
    plan.apply()
    data = read_file(env.store, SourceRef.parse(row["ref"]), OWNER)
    assert keep.encode() in data
    assert "Omitted confidential sibling." not in data.decode() and other not in data.decode()
    assert json.loads(data)["scenes"][IDENTITY]["future"] == [1,3]
    assert any(r["path"] == row["path"] for r in plan.review()["losses"])
    env.store.close()


def test_a_narrower_rerun_keeps_prior_full_custody_active(tmp_path):
    from test_recovered_scene_import import CHAT
    env=Env(tmp_path)
    sid="f"*32
    skip=f"{CAMPAIGN}/scenes/002--another.md"
    write(env.v1,skip,frontmatter([("identity",sid)],"**You:** Elsewhere.\n"))
    write(env.v1,f"{CAMPAIGN}/authors_notes.json",json.dumps({"scenes":{IDENTITY:{"text":"Keep."},sid:{"text":"Other."}}}))
    env.rescan()
    full=env.plan()
    original=next(r["ref"] for r in full.review()["mapping"]["instruction_sources"] if r["family"]=="authors_notes")
    full.apply()
    before=env.store.read(CHAT)
    assert original in before.record.extra["response_files"]
    narrower=env.plan(replace(Selection.proposed(env.manifest), skip=frozenset({f"v1:{ARCHIVE}:{skip}"})))
    narrower.apply()
    current=env.store.read(CHAT)
    assert current.etag == before.etag
    assert original in current.record.extra["response_files"]
    env.store.close()


def test_knowledge_with_a_declined_scene_needs_reviewed_whole_file_custody(tmp_path):
    from contextlib import closing

    from grimoire.chats.schemas import KNOWLEDGE_BINDING
    from test_recovered_scene_import import CHAT
    from test_v1_history_knowledge_release import KNOWLEDGE_FILE, document, statement

    env = Env(tmp_path)
    with closing(env.store):
        excluded = f"{CAMPAIGN}/scenes/002--another.md"
        write(env.v1, excluded, frontmatter([("identity", "f" * 32)], "**You:** Elsewhere.\n"))
        write(env.v1, KNOWLEDGE_FILE, document(statement(), statement(scene="f" * 32)))
        env.rescan()
        selection = replace(Selection.proposed(env.manifest), skip=frozenset({f"v1:{ARCHIVE}:{excluded}"}))

        narrow = env.plan(selection)
        assert not any(row["family"] == "history_knowledge" for row in narrow.review()["mapping"].get("instruction_sources", ()))
        narrow.apply()
        entry = env.store.read(CHAT).record.extra[KNOWLEDGE_BINDING]
        assert entry["file"] is None and entry["pending"] == "knowledge_source_unavailable"

        env.plan(Selection.proposed(env.manifest)).apply()
        before = env.store.read(CHAT)
        assert before.record.extra[KNOWLEDGE_BINDING]["pending"] is None
        env.plan(selection).apply()
        assert env.store.read(CHAT).etag == before.etag
