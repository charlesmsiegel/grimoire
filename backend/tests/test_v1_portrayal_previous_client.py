"""The prior V2 reader must treat guidance as unavailable, including when handed its exact pin."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import zipfile

import pytest

from import_fixtures import ARCHIVE, Env

PRE_GUIDANCE = "07a0a249f97eae4999f3ad99d8c8f1d5c3a41828"
REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def previous(tmp_path_factory):
    if subprocess.run(["git", "cat-file", "-e", PRE_GUIDANCE + "^{commit}"], cwd=REPO, capture_output=True).returncode:
        pytest.skip("The pinned pre-guidance client is unavailable in this checkout.")
    old = tmp_path_factory.mktemp("previous-client")
    data = subprocess.check_output(["git", "archive", "--format=zip", PRE_GUIDANCE, "--", "backend/src/grimoire"], cwd=REPO)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        archive.extractall(old)
    return old


def run_previous(old, env, driver, *args):
    modules = os.pathsep.join([str(old / "backend/src"), str(REPO / "backend/tests")])
    variables = {**os.environ, "PYTHONPATH": modules, "HOME": str(env.home), "USERPROFILE": str(env.home)}
    result = subprocess.run([sys.executable, "-B", "-c", driver, *map(str, args)], cwd=old, env=variables,
                            capture_output=True, encoding="utf-8", timeout=90)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_previous_v2_cannot_follow_an_exact_imported_guidance_pin(tmp_path, previous):
    env = Env(tmp_path)
    (env.v1 / "worlds/saltmarch/characters/mara/tagline.md").write_text("Private original canary.", encoding="utf-8")
    env.rescan()
    report = env.plan().apply().review
    pin = report["mapping"]["portrayal_sidecars"][0]["ref"]
    store = env.store.root
    env.store.close()
    driver = """
import json, sys
from grimoire.core.identity import SourceRef
from grimoire.store import LibraryStore
ref = SourceRef.parse(sys.argv[2])
with LibraryStore.open(sys.argv[1], writable=False) as store:
    reader = store.check_definition(ref)
    print(json.dumps({"readable": not isinstance(reader, str), "source_in_catalog": ref.source in store.load().sources}))
"""
    assert run_previous(previous, env, driver, store, pin) == {"readable": False, "source_in_catalog": False}


def test_scene_presentation_upgrades_without_changing_the_previous_chat_digest(tmp_path, previous):
    from grimoire.import_v1 import read_receipts
    from grimoire.import_v1._plan import _digest, _path_of
    from grimoire.store import LibraryStore
    from scene_fixtures import V1_CHAT
    from v1_fixture import CAMPAIGN, SID, write

    env = Env(tmp_path)
    path = f"{CAMPAIGN}/scenes/{SID}.md"
    text = (env.v1 / path).read_text(encoding="utf-8")
    write(env.v1, path, text.replace("---\n", "---\npcless: true\ndismissed: noddy\ntime_history: 2024-06-01\n", 1))
    root = env.store.root
    env.store.close()
    original = run_previous(previous, env, """
import json, sys
from pathlib import Path
from grimoire.import_v1 import plan_import, read_receipts
from grimoire.import_v1._plan import _path_of
from grimoire.store import LibraryStore
from image_fixtures import handle
from import_fixtures import ARCHIVE, CLOCK, reviewed_manifest
from store_helpers import OWNER
from grimoire.core.identity import ChatRef
source, root, home = map(Path, sys.argv[1:4])
with LibraryStore.open(root) as store:
    plan_import(store, source, reviewed_manifest(source, root, home), handle=handle(), owner=OWNER,
                home=home, environ={}, clock=lambda: CLOCK).apply()
    receipt = read_receipts(store, ARCHIVE)
    path = _path_of(ChatRef.parse(sys.argv[4]))
    print(json.dumps([receipt.written[path], receipt.desired[path]]))
""", env.v1, root, env.home, V1_CHAT)
    with LibraryStore.open(root) as env.store:
        env.rescan()
        plan = env.plan()
        target = next(s for c in plan.desired.campaigns for s in c.scenes if s.ref == V1_CHAT)
        assert _digest({"label": target.label, "extras": target.extras}) == original[1]
        env.v1.rename(tmp_path / "offline")
        plan.apply()
        receipt = read_receipts(env.store, ARCHIVE)
        path = _path_of(V1_CHAT)
        assert receipt.desired[path] == original[1]
        record = env.store.read(V1_CHAT)
        assert receipt.written[path] == record.etag != original[0]
        from grimoire.play.historical_pages import history_record
        history = history_record(record.record, V1_CHAT)
        assert history.source == target.history.source
