"""Scene generation and deliberate freeform rolls on an offline, synthetic imported campaign."""
import json
import os
import subprocess
import sys
from dataclasses import replace
from shutil import copytree

import pytest

from grimoire.app.appapi import AppApi
from grimoire.app.adapters.rules.rolls import configure
from grimoire.core.identity import ChatRef
from grimoire.chatstore import ChatLibrary
from grimoire.migrate_v1 import released_packs
from grimoire.textapi import ApiRefused, TextApi
from import_fixtures import CAMPAIGN_ID, Env
from card_fixtures import SCENARIO, encode, land
from chat_fixtures import Clock, Ids
from scene_fixtures import MARA_VOICE, SERAPHINE_CARD, SERAPHINE_DIR, STORM, Table, say, secure
from store_helpers import OWNER
from test_app_rules import _ask
from test_v1_mechanics_release import release_sources
from test_v1_rules_old_v2 import HISTORY_UPSTREAM, UPSTREAM, load_previous_client
from v1_fixture import CAMPAIGN, SID, frontmatter, sha, write


def _header(old, path, key, value):
    text = (old / path).read_text(encoding="utf-8")
    write(old, path, text.replace("---\n", f"---\n{key}: {value}\n", 1))


def _scene_library(tmp_path, *, binding="tide", location="jetty", scenario=False, scan_depth=None, recover=False):
    env = Env(tmp_path)
    try:
        for path in (SERAPHINE_DIR, f"{CAMPAIGN}/characters/seraphine"):
            write(env.v1, f"{path}/default.json", SERAPHINE_CARD)
        cast_path = f"{CAMPAIGN}/appearances.json"
        cast = json.loads((env.v1 / cast_path).read_bytes())
        cast["characters/seraphine"]["base"] = sha(SERAPHINE_CARD)
        write(env.v1, cast_path, json.dumps(cast))
        _header(env.v1, f"{CAMPAIGN}/campaign.md", "module", binding)
        if scan_depth is not None:
            _header(env.v1, "config.md", "context_scan_depth", str(scan_depth))
        _header(env.v1, f"{CAMPAIGN}/scenes/{SID}.md", "location_history", f"docks,{location}")
        for path in released_packs.filenames("pool-basic"):
            write(env.v1, "modules/tide/" + path, released_packs.read("release-0.2.1/pool-basic/" + path))
        documents = [("always", "always", "true"), ("typed", "sheet_types", "medium"),
                     ("place", "sheet_types", "haven"), ("invalid", "sheet_types", "shifter"),
                     ("substring", "keys", "harbo")]
        documents.extend((f"word-{n}", "keys", "harbor") for n in range(8))
        if scan_depth is not None:
            documents.append(("earlier", "keys", "knock"))
        for name, key, value in documents:
            write(env.v1, f"modules/tide/rules/{name}.md", frontmatter([(key, value)], f"Marker for {name}."))
        for place in ("jetty", "docks"):
            write(env.v1, f"{CAMPAIGN}/locations/{place}.md", frontmatter([("name", place.title())]))
        for subject, kind, fields in [
            ("characters--mara", "medium", {"quirk": "Privately counts lanterns."}),
            ("characters--seraphine", "shifter", {"vigor": 999}),
            ("locations--jetty", "haven", {}), ("locations--docks", "haven", {}),
        ]:
            write(env.v1, f"{CAMPAIGN}/sheets/{subject}.json", json.dumps({"sheet_type": kind, "fields": fields}))
        env.rescan()
        if recover:
            from test_import_v1_mapping import WITHOUT_SERAPHINE
            plan = env.plan(replace(WITHOUT_SERAPHINE, packs=frozenset({"tide"})))
        else:
            plan = env.plan()
        mapping = plan.review()["mapping"]
        plan.apply()
        if scenario:
            land(env.store, encode(SCENARIO))
        return env.store.root, ChatRef.parse(mapping["scenes"][0]["chat"])
    finally:
        env.store.close()
        secure(tmp_path / "v2")


@pytest.mark.parametrize("location", ["jetty", "deleted"])
def test_actual_speaker_requests_get_scoped_rules_and_valid_holder_context(tmp_path, location):
    folder, chat = _scene_library(tmp_path, location=location)
    with Table(folder, [say("Yes."), say("Certainly.")], voices=MARA_VOICE) as table:
        table.runner.seat(chat, OWNER)
        table.runner.post(chat, table.owner, '"The HARBOR is quiet."')
        table.runner.generate(chat, table.owner)
        prompts = table.harness.prompts()
        assert len(prompts) == 2
        mara = next(text for text in prompts if "You are Mara," in text)
        other = next(text for text in prompts if "You are Seraphine," in text)
        for prompt in prompts:
            assert "Marker for always." in prompt
            assert ("Marker for place." in prompt) == (location == "jetty")
            assert "Docks" not in prompt
            assert "Marker for invalid." not in prompt
            assert "Marker for substring." not in prompt
            assert [f"Marker for word-{i}." in prompt for i in range(8)] == [True] * 6 + [False] * 2
        assert mara.index("Marker for always.") < mara.index("Marker for typed.") < mara.index("Marker for word-0.")
        assert "Privately counts lanterns." in mara and "Vigor + Brawl" in mara
        assert "Privately counts lanterns." not in other and "Vigor + Brawl" not in other
        assert "(sheet invalid)" in other


def test_explicit_none_requires_deliberate_freeform_before_a_draw(tmp_path):
    folder, chat = _scene_library(tmp_path, binding="none")
    with Table(folder, [say("Yes.")], voices=MARA_VOICE) as table:
        table.runner.seat(chat, OWNER)
        api = TextApi(table.store, table.authority, owner=OWNER)
        draws = []
        configure(api, lambda sides: draws.append(sides) or 10)
        app = AppApi(api)
        actor = table.runner.open(chat).npcs[0]
        args = _ask(chat, str(actor), audience="director")
        with pytest.raises(ApiRefused, match="freeform"):
            app.call("rules.roll_plan", args)
        with pytest.raises(ApiRefused, match="freeform"):
            app.call("rules.roll", {**args, "review": "old review"})
        assert not draws
        explicit = {**args, "mode": "freeform"}
        plan = app.call("rules.roll_plan", explicit)["plan"]
        committed = app.call("rules.roll", {**explicit, "review": plan["review"]})["roll"]
        assert committed["mode"] == "freeform" and draws == [20]
        table.runner.post(chat, table.owner, '"The harbor is quiet."')
        table.runner.generate(chat, table.owner, speakers=[actor])
        assert "Marker for" not in table.harness.prompts()[0]


def test_private_keyword_and_director_sheet_projection(tmp_path):
    folder, chat = _scene_library(tmp_path, scenario=True)
    with Table(folder, [say("Yes."), say("Certainly."), say("The rain falls.")], voices=MARA_VOICE) as table:
        chats = ChatLibrary(table.store, table.owner, owner=OWNER, clock=Clock(), new_id=Ids())
        _, etag = chats.read_chat(chat)
        chats.attach_source(chat, STORM, "scenario", expected=etag).commit()
        table.runner.seat(chat, OWNER)
        table.runner.post(chat, table.owner, 'I whisper to Mara, "The harbor is quiet."')
        table.runner.generate(chat, table.owner, director=True)
        prompts = table.harness.prompts()
        mara = next(text for text in prompts if text.startswith("You are Mara,"))
        other = next(text for text in prompts if text.startswith("You are Seraphine,"))
        director = next(text for text in prompts if text not in (mara, other))
        assert "Marker for word-0." in mara and "Marker for word-0." not in other
        assert "Privately counts lanterns." in director and "Seraphine: (sheet invalid)" in director
        assert "Marker for always." in director and "Marker for invalid." not in director


def test_global_scan_depth_zero_excludes_earlier_imported_lines(tmp_path):
    folder, chat = _scene_library(tmp_path, scan_depth=0)
    with Table(folder, [say("Yes.")], voices=MARA_VOICE) as table:
        table.runner.seat(chat, OWNER)
        mara = next(ref for ref, name in table.runner.open(chat).names.items() if name == "Mara")
        table.runner.post(chat, table.owner, '"I wait."')
        table.runner.generate(chat, table.owner, speakers=[mara])
        assert "Marker for earlier." not in table.harness.prompts()[0]


@pytest.mark.parametrize("revision", [UPSTREAM, HISTORY_UPSTREAM])
def test_mechanics_context_is_added_to_an_already_imported_chat(tmp_path, revision):
    from grimoire.import_v1.catalog import Catalog
    from import_fixtures import ARCHIVE
    from grimoire.play.historical_pages import history_record

    sources = load_previous_client(tmp_path, revision)
    seed = tmp_path / "seed"
    seed.mkdir()
    _, chat = _scene_library(seed, scan_depth=0)
    older = tmp_path / "older"
    older.mkdir()
    old = Env(older)
    root, home, v1 = old.store.root, old.home, seed / "v1"
    old.store.close()
    driver = """
import sys
from pathlib import Path
from grimoire.import_v1.catalog import Catalog
from grimoire.store import LibraryStore
from grimoire.security import Authorizer, Grant, Permission, ResourcePath
root, source, home, archive = sys.argv[1:]
owner = "human:owner"
authority = Authorizer([owner])
for name in ("sources", "campaigns", "assets"):
    authority.add_grant(Grant(name, owner, frozenset({Permission.APPLY}), ResourcePath.parse(name), owner))
with LibraryStore.open(Path(root)) as store:
    catalog = Catalog(store, home=Path(home), environ={})
    found = catalog.refresh(Path(source), archive)
    catalog.plan(archive, found["generation"], {"whole_library": True},
                 handle=authority.handle_for(owner, trusted=True), owner=owner).apply()
"""
    variables = {**os.environ, "PYTHONPATH": str(sources), "USERPROFILE": str(home)}
    run = subprocess.run([sys.executable, "-B", "-c", driver, str(root), str(v1), str(home), ARCHIVE],
                         cwd=tmp_path, env=variables, capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stderr
    secure(root)
    with Table(root, [say("Yes."), say("Certainly.")], voices=MARA_VOICE) as table:
        before = table.store.read(chat)
        app = AppApi(TextApi(table.store, table.authority, owner=OWNER))
        catalog = Catalog(table.store, home=home, environ={})
        found = catalog.refresh(v1, ARCHIVE)
        plan = catalog.plan(ARCHIVE, found["generation"], {"whole_library": True},
                            handle=app.api.owner_handle, owner=OWNER)
        assert plan.review()["mapping"]["scenes"][0]["history_status"] == "complete"
        plan.apply()
        current = table.store.read(chat)
        assert history_record(current.record, chat) is not None
        if revision == HISTORY_UPSTREAM:
            assert current.etag == before.etag
        v1.rename(seed / "offline")
        table.runner.seat(chat, OWNER)
        table.runner.post(chat, table.owner, '"I wait."')
        table.runner.generate(chat, table.owner)
        for prompt in table.harness.prompts():
            assert "Marker for place." in prompt
            assert "Marker for earlier." not in prompt


def test_reviewed_recovered_cast_gets_the_same_scoped_rules(tmp_path):
    from grimoire.core.authority import DIRECTOR
    from grimoire.recovered_history import RECOVERED_CHAT_SCHEMA
    from scene_fixtures import MARA, WINIFRED
    from test_recovered_future_cast import choices, control
    from textapi_fixtures import Device

    folder, chat = _scene_library(tmp_path, recover=True)
    with Device(folder, [say("Yes.")]) as device:
        assert device.table.store.read(chat).record.schema == RECOVERED_CHAT_SCHEMA
        control(device, WINIFRED, OWNER)
        control(device, MARA, DIRECTOR)
        plan = device("history.cast_preview", chat=str(chat), bindings=choices(device))
        device("history.cast_apply", chat=str(chat), **plan)
        device.api.quick.continue_chat(chat, device.table.owner)
        device.api.runner.post(chat, device.table.owner, '"I wait."')
        device.api.runner.generate(chat, device.table.owner, speakers=[MARA])
        [prompt] = device.prompts()
        assert "Marker for always." in prompt
        assert "Marker for place." in prompt
        assert "Privately counts lanterns." in prompt


def test_provider_rule_order_and_sheet_checks_match_tagged_context(release_sources, tmp_path):
    folder, chat = _scene_library(tmp_path)
    source = copytree(tmp_path / "v1", tmp_path / "tagged-library")
    account = tmp_path / "tagged-account"
    account.mkdir()
    driver = """
import json, os, sys
from pathlib import Path
from grimoire.store import proclock
from grimoire.store.context.mechanics import _mechanics
proclock._user_home = lambda: Path(os.environ["HOME"])
cast = [{"kind": "characters", "id": "mara", "name": "Mara"}]
print(json.dumps(_mechanics(sys.argv[1], sys.argv[2], cast, "The HARBOR is quiet.")))
"""
    env = {**os.environ, "PYTHONPATH": str(release_sources), "GRIMOIRE_HOME": str(source),
           "HOME": str(account), "USERPROFILE": str(account), "LOCALAPPDATA": str(account / "local"),
           "XDG_CONFIG_HOME": str(account / "config")}
    tagged = subprocess.run([os.environ.get("GRIMOIRE_V021_PYTHON") or sys.executable, "-B", "-c", driver,
                             CAMPAIGN_ID, SID], cwd=tmp_path, env=env, capture_output=True,
                            timeout=90, encoding="utf-8", check=True)
    original = json.loads(tagged.stdout)
    with Table(folder, [say("Yes."), say("Certainly.")], voices=MARA_VOICE) as table:
        table.runner.seat(chat, OWNER)
        table.runner.post(chat, table.owner, '"The HARBOR is quiet."')
        table.runner.generate(chat, table.owner)
        prompt = next(text for text in table.harness.prompts() if "You are Mara," in text)
    selected = [text for text in original["mechanics_rules"] if text.startswith("Marker for")]
    assert selected and [prompt.index(text) for text in selected] == sorted(prompt.index(text) for text in selected)
    for sheet in original["mechanics_sheets"]:
        for line in sheet["lines"]:
            assert line in prompt
    for row in original["mechanics_checks"]:
        for _, label in row["checks"]:
            assert label in prompt
