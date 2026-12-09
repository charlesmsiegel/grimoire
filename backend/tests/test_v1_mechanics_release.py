"""Compare native results to a separate process running the original 0.2.1 resolver against invented files."""
import io
import json
import os
from pathlib import Path
from shutil import copytree
import subprocess
import sys
import zipfile

import pytest

from grimoire.core.identity import SourceRef
from grimoire.mechanicsstore.v1_pack import open_pack
from grimoire.mechanicsstore.v1_rules import compile_pack, effective_sheet, grade
from import_fixtures import CAMPAIGN_ID, Env
from store_helpers import OWNER
from v1_fixture import CAMPAIGN, write

V1 = "e4c4ec4abacd0beb87fc9f1cdd06e6787d5a88ce"
REPO = Path(__file__).resolve().parents[2]

DRIVER = """
import json, os, sys
from pathlib import Path
from grimoire.store import checks, proclock
# On POSIX the released lock deliberately ignores HOME. Give it the synthetic process account's lock directory.
proclock._user_home = lambda: Path(os.environ["HOME"])
cid, name = sys.argv[1:]
result = checks.resolve_check(cid, name, "characters:mara", modifier=1, seed=17)
print(json.dumps(result))
"""


@pytest.fixture(scope="module")
def release_sources(tmp_path_factory):
    if not os.environ.get("GRIMOIRE_V021_PYTHON") and not os.environ.get("GRIMOIRE_REQUIRE_MECHANICS_ORACLE"):
        pytest.skip("select a Python with the original 0.2.1 dependencies via GRIMOIRE_V021_PYTHON")
    available = subprocess.run(["git", "cat-file", "-e", V1 + "^{commit}"], cwd=REPO, capture_output=True)
    if available.returncode:
        if os.environ.get("GRIMOIRE_REQUIRE_MECHANICS_ORACLE"):
            pytest.fail("the pinned V1 mechanics oracle commit is unavailable")
        pytest.skip("requires the pinned 0.2.1 Git object")
    target = tmp_path_factory.mktemp("v1-release")
    data = subprocess.check_output(["git", "archive", "--format=zip", V1, "--", "backend/src/grimoire"], cwd=REPO)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        archive.extractall(target)
    return target / "backend" / "src"


@pytest.mark.parametrize("pack_id,kind,name,values", [
    ("d20-basic", "warrior", "athletics", {"strength": 14, "athletics": 2}),
    ("pool-basic", "medium", "brawl", {"vigor": 3, "brawl": 2}),
])
def test_named_check_matches_the_tagged_resolver(release_sources, tmp_path, pack_id, kind, name, values):
    env = Env(tmp_path)
    try:
        world = "worlds/saltmarch/world.md"
        text = (env.v1 / world).read_text(encoding="utf-8")
        write(env.v1, world, text.replace("---\n", "---\nmodule: " + pack_id + "\n", 1))
        raw = {"sheet_type": kind, "fields": values}
        write(env.v1, f"{CAMPAIGN}/sheets/characters--mara.json", json.dumps(raw))
        env.rescan()
        plan = env.plan()
        ref = SourceRef.parse(plan.review()["mapping"]["rules_packs"][0]["ref"])
        plan.apply()
        clone = copytree(env.v1, tmp_path / "released-reader-library")
        home = tmp_path / "oracle-account"
        home.mkdir()
        variables = {**os.environ, "PYTHONPATH": str(release_sources),
                     "GRIMOIRE_HOME": str(clone), "HOME": str(home), "USERPROFILE": str(home),
                     "LOCALAPPDATA": str(home / "local"), "XDG_CONFIG_HOME": str(home / "config")}
        python = os.environ.get("GRIMOIRE_V021_PYTHON") or sys.executable
        run = subprocess.run([python, "-B", "-c", DRIVER, CAMPAIGN_ID, name], cwd=tmp_path, env=variables,
                             encoding="utf-8", capture_output=True, timeout=90)
        assert run.returncode == 0, run.stderr
        original = json.loads(run.stdout)
        rules = compile_pack(env.store, open_pack(env.store, ref, owner=OWNER), owner=OWNER)
        native = grade(rules, name, effective_sheet(rules, "characters", raw), modifier=1,
                       faces=[n for d in original["result"]["dice"] for n in d["rolls"]])
        assert native["notation"] == original["notation"]
        assert native["outcome"] == original["tier"]
        assert native["warnings"] == original["tier_warnings"]
        assert native["result"] == {k: v for k, v in original["result"].items() if k != "seed"}
    finally:
        env.store.close()

def test_creation_and_post_raise_cost_match_the_tagged_sheet_writer(release_sources, tmp_path):
    from grimoire.mechanics.v1.economy import advancement, creation
    from grimoire.mechanics.v1 import released_packs

    env = Env(tmp_path)
    try:
        for name in released_packs.filenames("pool-basic"):
            write(env.v1, "modules/tide/" + name, released_packs.read("release-0.2.1/pool-basic/" + name))
        path = "modules/tide/sheets.json"
        schema = json.loads((env.v1 / path).read_bytes())
        schema["sheet_types"]["medium"]["advancement"]["costs"]["wits"] = "new + awareness"
        write(env.v1, path, json.dumps(schema))
        world = "worlds/saltmarch/world.md"
        text = (env.v1 / world).read_text(encoding="utf-8")
        write(env.v1, world, text.replace("---\n", "---\nmodule: tide\n", 1))
        real = copytree(env.v1, tmp_path / "released-writer-library")
        home = tmp_path / "writer-account"
        home.mkdir()
        driver = """
import json, os, sys
from pathlib import Path
from grimoire.store import proclock
from grimoire.store.sheets import advancement, creation, reader, writer
proclock._user_home = lambda: Path(os.environ["HOME"])
cid = sys.argv[1]
spends = {"attributes":{"vigor":1, "wits":2}, "abilities":{"occult":2}}
creation.write_creation(cid, "characters", "mara", "medium", spends, expected=None)
initial = reader.read(cid, "characters", "mara")
fields = {**initial["fields"], "xp":{"current":17,"max":20}}
writer.write(cid, "characters", "mara", "medium", fields, expected=initial)
after = advancement.advance(cid, "characters", "mara", "wits")
print(json.dumps([initial, after]))
"""
        variables = {**os.environ, "PYTHONPATH": str(release_sources), "GRIMOIRE_HOME": str(real),
                     "HOME": str(home), "USERPROFILE": str(home), "LOCALAPPDATA": str(home / "local")}
        python = os.environ.get("GRIMOIRE_V021_PYTHON") or sys.executable
        run = subprocess.run([python, "-B", "-c", driver, CAMPAIGN_ID], env=variables, cwd=tmp_path,
                             capture_output=True, encoding="utf-8", timeout=90)
        assert run.returncode == 0, run.stderr
        initial, after = json.loads(run.stdout)
        spends = {"attributes":{"vigor":1, "wits":2}, "abilities":{"occult":2}}
        fields = creation(schema, "medium", spends)
        assert fields == initial["fields"] and initial["creation"]
        with pytest.raises(ValueError, match="budget"):
            creation(schema, "medium", {"attributes": {"wits": 4}})
        fields["xp"] = {"current": 17, "max": 20}
        change = advancement(schema, "medium", fields, "wits")
        assert change["fields"] == after["fields"] and change["cost"] == 6
        with pytest.raises(ValueError, match="have"):
            advancement(schema, "medium", {**fields, "xp":{"current":0, "max":20}}, "wits")
    finally:
        env.store.close()


def test_native_pack_content_matches_released_reader_after_disconnection(release_sources, tmp_path):
    from grimoire.app.adapters.rules.packs import call
    from grimoire.import_v1.catalog import Catalog
    from image_fixtures import handle
    from types import SimpleNamespace

    env = Env(tmp_path)
    try:
        root = "modules/signals/"
        write(env.v1, root + "module.md", "---\nname: Signals\n---\n")
        write(env.v1, root + "sheets.json", "{}")
        paths = []
        for ident, fields in (("one", {"amount": 2}), ("two", ["a legacy value, not a field map"])):
            path = "content/items/" + ident + ".md"
            write(env.v1, root + path, "---\r\nname: Lantern\r\nkeys: dusk\r\nfinish: red\r\n---\r\nA light.\r\n")
            write(env.v1, root + path[:-3] + ".sheet.json", json.dumps({"sheet_type": "gear", "fields": fields}))
            paths.append(path)
        clone = copytree(env.v1, tmp_path / "released-content-sandbox")
        home = tmp_path / "oracle-home"
        home.mkdir()
        driver = """
import json
from grimoire.store.modules.content import read_content
print(json.dumps([read_content("signals", "items", ident) for ident in ("one", "two")]))
"""
        variables = {**os.environ, "PYTHONPATH": str(release_sources), "GRIMOIRE_HOME": str(clone),
                     "HOME": str(home), "USERPROFILE": str(home), "LOCALAPPDATA": str(home / "local")}
        python = os.environ.get("GRIMOIRE_V021_PYTHON") or sys.executable
        run = subprocess.run([python, "-B", "-c", driver], env=variables, cwd=tmp_path,
                             capture_output=True, encoding="utf-8", timeout=90)
        assert run.returncode == 0, run.stderr
        catalog = Catalog(env.store, home=env.home, environ={})
        view = catalog.refresh(env.v1, "fixture")
        plan = catalog.plan("fixture", view["generation"], {"packs": ["signals"]}, handle=handle(), owner=OWNER)
        ref = plan.review()["mapping"]["rules_packs"][0]["ref"]
        env.v1.rename(tmp_path / "unplugged")
        plan.apply()
        ctx = SimpleNamespace(store=env.store, owner=OWNER)
        for path, expected in zip(paths, json.loads(run.stdout), strict=True):
            entry = call(ctx, {"ref": ref, "path": path}, "read")["entry"]
            assert entry["body"] == expected["body"]
            assert entry["name"] == expected["name"]
            assert entry["properties"] == {"keys": expected["keys"], "finish": expected["finish"]}
            assert entry["sheet"] == {"type": expected["sheet_type"], "fields": expected["fields"]}
    finally:
        env.store.close()
