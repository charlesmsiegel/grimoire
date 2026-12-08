import pytest

from chat_fixtures import Clock, Ids
from context_fixtures import LORE_SCHEMA
from import_fixtures import Env
from store_helpers import OWNER, authorizer
from test_context_pack import build
from test_sourceapi import edit

from grimoire.cards.lore import read_lorebook
from grimoire.cards.v1_access import classify
from grimoire.core.identity import SourceRef
from grimoire.sourceapi import SourceApi
from grimoire.store import LibraryStore
from grimoire.textapi import ApiRefused


def test_classify_restricted_lore_and_positive_literal_keys():
    assert classify("lore", {"keys": "ferry"})["activation"] == "literal_keys"
    for field, value in (("known_by", "pcs:a"), ("owners", "items:a"), ("secrecy", "gm-only")):
        assert classify("lore", {"keys": "ferry", field: value})["audience"] == "owner"
    assert classify("lore", {})["activation"] == "pending"


@pytest.mark.parametrize(("key", "scene", "matches"), [
    ("Black-Eyed", "A BLACK-EYED gull.", True), ("Black-Eyed", "A black eyed gull.", False),
    ("ferry", "a ＦＥＲＲＹ", False), ("ferry", "the ferry.", True)])
def test_native_actor_pack_matches_the_original_literal(key, scene, matches):
    meta = {"keys": key}
    policy = classify("lore", meta)
    policy["authored_entries"] = [{"keys": [key], "content": "Bell at noon."}]
    book = {"entries": [], "v1_record": {"family": "lore", "scope": "world", "frontmatter": meta}, "v1_access": policy}
    readers = {LORE_SCHEMA: lambda payload: read_lorebook(book)}
    assert "Bell at noon." not in build(scene_text=scene, readers=readers).render()
    assert ("Bell at noon." in build(scene_text=scene, literal_seed=scene, readers=readers).render()) == matches
    book["v1_record"]["frontmatter"]["known_by"] = "pcs:unknown"
    assert "Bell at noon." not in build(scene_text=scene, literal_seed=scene, readers=readers).render()


def test_restricted_fields_remain_owner_editable_after_source_goes_offline(tmp_path):
    env = Env(tmp_path)
    for family in ("items", "lore", "greetings"):
        path = env.v1 / "worlds" / "saltmarch" / family / "chalk.md"
        path.parent.mkdir(exist_ok=True)
        path.write_text("---\nname: Chalk\nsecrecy: gm-only\nkeys: chalk\n---\nOwner chalk.", encoding="utf8")
    env.rescan()
    rows = env.plan().apply().review["mapping"]["records"]
    refs = {ref.kind: ref for row in rows if row["legacy_id"].endswith("/chalk.md")
            for ref in (SourceRef.parse(row["ref"]),)}
    root = env.store.root
    env.store.close()
    env.v1.rename(tmp_path / "offline")
    revisions = {}
    with LibraryStore.open(root) as store:
        api = SourceApi(store, authorizer("sources", "campaigns"), owner=OWNER, clock=Clock(), new_id=Ids())
        updates = {"item": {"description": "Edited chalk."},
                   "lorebook": {"entries": [{"keys": ["bell"], "content": "Edited chalk."}]},
                   "scenario": {"openings": [{"id": "new", "text": "Edited chalk."}]}}
        for kind, fields in updates.items():
            ref = str(refs[kind])
            read = api.call("sources.read", {"ref": ref})
            field = next(iter(fields))
            assert "Owner chalk." in str(read["payload"][field])
            with pytest.raises(ApiRefused):
                edit(api, ref, "sources.save_raw", payload={"description": "Owner chalk."})
            result = edit(api, ref, "sources.save", fields=fields)
            revisions[field] = SourceRef.parse(result["ref"])
    with LibraryStore.open(root) as store:
        api = SourceApi(store, authorizer("sources", "campaigns"), owner=OWNER, clock=Clock(), new_id=Ids())
        for field, ref in revisions.items():
            native = store.check_definition(ref).envelope.payload
            assert not native.get(field) and "Owner chalk." in native["v1_record"]["text"]
            assert "Edited chalk." in str(api.call("sources.read", {"ref": str(ref)})["payload"][field])
            assert not read_lorebook(native)


def test_secondary_opening_uses_active_campaign_even_with_a_forged_choice(tmp_path):
    from import_fixtures import CAMPAIGN_ID, WINIFRED_REF
    from scene_fixtures import ANA, Table, say, secure
    from test_quickstart import quick
    from v1_fixture import CAMPAIGN, write
    from grimoire.chats import Launch
    from grimoire.core.identity import ScopeRef
    from grimoire.quickstart import QuickStartRefused, Selection
    from grimoire.scene import SceneRefused

    env = Env(tmp_path)
    write(env.v1, "worlds/saltmarch/lore/atoll.md", "---\nkeys: Black-Eyed\n---\nATOLL-TOKEN.")
    write(env.v1, "worlds/saltmarch/lore/owner.md", "---\nkeys: Black-Eyed\nknown_by: pcs:one\n---\nOWNER-TOKEN.")
    write(env.v1, f"{CAMPAIGN}/lore/atoll.md", "---\nkeys: Black-Eyed\n---\nLOCAL-TOKEN.")
    write(env.v1, "worlds/saltmarch/greetings/dock.md", "An old dock, {{user}}.")
    write(env.v1, "worlds/saltmarch/greetings/locked.md", "---\nrequires_tags: diver\n---\nA locked gate.")
    write(env.v1, f"{CAMPAIGN}/plotmap.json", '{"earlier":{"leads_to":["dock"]}}')
    env.rescan()
    review = env.plan().apply().review
    rows = review["mapping"]["records"]
    for scope in ("worlds/saltmarch", CAMPAIGN):
        omissions = [row for row in review["not_imported"] if row.get("legacy_id", "").endswith(f"{scope}/lore/atoll.md")]
        assert [row["reason"] for row in omissions] == ["authored_runtime_pending"]
        assert set(omissions[0]["gates"]) == {"earlier-post key matching", "recursive lore activation"}
    refs = {row["legacy_id"].rsplit("/", 1)[-1]: SourceRef.parse(row["ref"]) for row in rows}
    world_lore = next(SourceRef.parse(row["ref"]) for row in rows
                      if row["legacy_id"].endswith("worlds/saltmarch/lore/atoll.md"))
    local_lore = next(SourceRef.parse(row["ref"]) for row in rows
                      if row["legacy_id"].endswith(f"{CAMPAIGN}/lore/atoll.md"))
    root = env.store.root
    env.store.close()
    env.v1.rename(tmp_path / "offline")
    secure(root)
    with Table(root, [say("A gull lands."), say("A gull leaves."), say("A local gull calls.")]) as table:
        qs, ana = quick(table), table.player()
        selection = Selection.scenario(refs["locked.md"])
        before = qs.chats.navigation().by_source(refs["locked.md"].unpinned())
        for choice in (None, "opening-1"):
            with pytest.raises(QuickStartRefused, match="reviewed map"):
                qs.start(selection, ana, persona=WINIFRED_REF, opening=choice)
        assert qs.chats.navigation().by_source(refs["locked.md"].unpinned()) == before
        selection = Selection.scenario(refs["dock.md"])
        assert qs.options(selection).default_opening == "opening-1"
        opened = qs.start(selection, ana, persona=WINIFRED_REF)
        assert opened.opening.takes[0].lines[0].text == "An old dock, {{user}}."
        chat = qs.chats.start_chat(Launch("premise", premise="A public quay."), persona=WINIFRED_REF,
                                   scope=ScopeRef(CAMPAIGN_ID), attach=[(refs["dock.md"], "scenario")]).commit().chat
        table.runner.seat(chat, ANA)
        with pytest.raises(SceneRefused) as caught:
            table.runner.begin(chat, ana, opening="opening-1")
        assert caught.value.reason == "unknown_opening" and not table.runner.open(chat).records
        assert table.runner.begin(chat, ana).takes[0].lines[0].text == "A public quay."

        chat = qs.chats.start_chat(Launch("premise", premise="At sea."), persona=WINIFRED_REF,
                                   attach=[(world_lore, "lorebook"), (refs["owner.md"], "lorebook")]).commit().chat
        table.runner.seat(chat, ANA)
        for words, should_trigger in (("black eyed", False), ("Black-Eyed", True)):
            table.runner.post(chat, ana, f'"Look, a {words} gull."')
            take = table.runner.generate(chat, ana, director=True)
            prompt = table.harness.prompts()[-1]
            assert ("ATOLL-TOKEN" in prompt) == should_trigger and "OWNER-TOKEN" not in prompt
            table.runner.keep(chat, ana, take.take)

        chat = qs.chats.start_chat(Launch("premise", premise="At sea."), persona=WINIFRED_REF,
                                   scope=ScopeRef(CAMPAIGN_ID),
                                   attach=[(world_lore, "lorebook"), (local_lore, "lorebook")]).commit().chat
        table.runner.seat(chat, ANA)
        table.runner.post(chat, ana, '"A black-eyed gull."')
        table.runner.generate(chat, ana, director=True)
        prompt = table.harness.prompts()[-1]
        assert "LOCAL-TOKEN" in prompt and "ATOLL-TOKEN" not in prompt


def test_unusable_authored_bodies_remain_editable_and_cannot_start_a_chat(tmp_path):
    from import_fixtures import WINIFRED_REF
    from scene_fixtures import Table, secure
    from test_quickstart import quick
    from v1_fixture import write
    from grimoire.quickstart import QuickStartRefused, Selection

    env = Env(tmp_path)
    for path, body in {"lore/long": "x" * 8001, "lore/blank": "", "greetings/spaces": "  \n ",
                       "greetings/empty": "", "greetings/long": "x" * 20001}.items():
        write(env.v1, f"worlds/saltmarch/{path}.md", "---\nkeys: chalk\n---\n" + body)
    env.rescan()
    review = env.plan().apply().review
    refs = {row["legacy_id"].split("worlds/saltmarch/")[-1]: SourceRef.parse(row["ref"])
            for row in review["mapping"]["records"]}
    pending = {row["legacy_id"].split("worlds/saltmarch/")[-1] for row in review["not_imported"]
               if row.get("reason") == "authored_runtime_pending" and any("nonblank" in condition for condition in row["gates"])}
    assert {"lore/long.md", "lore/blank.md", "greetings/long.md", "greetings/spaces.md", "greetings/empty.md"} <= pending
    api = SourceApi(env.store, authorizer("sources", "campaigns"), owner=OWNER, clock=Clock(), new_id=Ids())
    lore = refs["lore/long.md"]
    assert "8000" in api.call("sources.read", {"ref": str(lore)})["authored_content_issue"]
    assert not read_lorebook(env.store.check_definition(lore).envelope.payload)
    edited = edit(api, str(lore), "sources.save", fields={"entries": [{"keys": ["chalk"], "content": "x" * 8000}]})
    assert read_lorebook(env.store.check_definition(SourceRef.parse(edited["ref"])).envelope.payload)
    assert api.call("sources.read", {"ref": edited["ref"]})["authored_content_issue"] is None
    short = edit(api, str(refs["greetings/long.md"]), "sources.save",
                 fields={"openings": [{"id": "opening-1", "text": "x" * 20000}]})
    assert api.call("sources.read", {"ref": short["ref"]})["authored_content_issue"] is None
    enlarged = edit(api, short["ref"], "sources.save", fields={"openings": [{"id": "opening-1", "text": "x" * 20001}]})
    assert "20000" in api.call("sources.read", {"ref": enlarged["ref"]})["authored_content_issue"]
    refs["edited-long"] = SourceRef.parse(enlarged["ref"])
    root = env.store.root
    env.store.close()
    secure(root)
    with Table(root) as table:
        qs = quick(table)
        before = set(table.store.load().scopes)
        for name in ("greetings/empty.md", "greetings/spaces.md", "greetings/long.md", "edited-long"):
            selection = Selection.scenario(refs[name])
            with pytest.raises(QuickStartRefused):
                qs.options(selection)
            for choice in (None, "opening-1"):
                with pytest.raises(QuickStartRefused):
                    qs.start(selection, table.player(), persona=WINIFRED_REF, opening=choice)
        assert set(table.store.load().scopes) == before
        valid = Selection.scenario(SourceRef.parse(short["ref"]))
        assert qs.options(valid).default_opening == "opening-1"
        started = qs.start(valid, table.player(), persona=WINIFRED_REF)
        assert started.opening.takes[0].lines[0].text == "x" * 20000

