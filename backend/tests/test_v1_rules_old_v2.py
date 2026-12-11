"""An upstream V2 reader encountering an explicit opt-out cannot execute a named check or change the binding."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import zipfile

import pytest

from grimoire.app.appapi import AppApi
from grimoire.textapi import TextApi
from import_fixtures import CAMPAIGN_ID
from scene_fixtures import Table
from store_helpers import OWNER
from test_v1_rules_offline import _library


UPSTREAM = "07a0a249f97eae4999f3ad99d8c8f1d5c3a41828"
HISTORY_UPSTREAM = "2f79b2a405030ff23abc6b810784671f3ecd971c"


def load_previous_client(tmp_path, revision=UPSTREAM):
    repo = Path(__file__).resolve().parents[2]
    result = subprocess.run(["git", "cat-file", "-e", revision + "^{commit}"], cwd=repo, capture_output=True)
    if result.returncode and not os.environ.get("GRIMOIRE_REQUIRE_MECHANICS_ORACLE"):
        pytest.skip("requires the upstream V2 Git object")
    assert result.returncode == 0
    tree = tmp_path / "upstream"
    archive = subprocess.check_output(["git", "archive", "--format=zip", revision, "backend/src/grimoire"], cwd=repo)
    with zipfile.ZipFile(io.BytesIO(archive)) as source:
        source.extractall(tree)
    return tree / "backend/src"


def test_upstream_rules_reader_refuses_named_requests_and_cannot_rebind(tmp_path):
    sources = load_previous_client(tmp_path)
    folder, chat = _library(tmp_path)
    scope = {"scope": str(chat.scope), "audience": "director"}
    with Table(folder) as table:
        table.runner.seat(chat, OWNER)
        api = AppApi(TextApi(table.store, table.authority, owner=OWNER))
        listing = api.call("rules.scope_sheets", scope)
        sheet = next(r for r in listing["sheets"] if r["holder"] == "mara")
        bind = {**scope, "setting": "none", "pack": None}
        api.call("rules.set_binding", {**bind, "review": api.call("rules.binding_plan", bind)["review"]})
        named = {"campaign": CAMPAIGN_ID, "actor": sheet["actor"], "chat": str(chat), "audience": "director",
                 "check": "brawl", "sheet": sheet["ref"], "request_id": "old-client", "modifier": 0}
    driver = """
import json, sys
from pathlib import Path
from grimoire.app.appapi import AppApi
from grimoire.app.adapters.rules import configure
from grimoire.ledgers import DurableAuthority
from grimoire.store import LibraryStore
from grimoire.textapi import ApiRefused, TextApi
with LibraryStore.open(Path(sys.argv[1])) as store:
    api = TextApi(store, DurableAuthority.open(store, ["human:owner"]), owner="human:owner")
    def refused_draw(sides):
        raise AssertionError("a named request drew dice on an incompatible client")
    configure(api, refused_draw)
    app = AppApi(api)
    named, bind = json.loads(sys.argv[2])
    for operation, args in [("rules.roll_plan", named), ("rules.roll", {**named,"review":"unknown"}),
                            ("rules.set_binding", bind)]:
        try:
            app.call(operation, args)
        except ApiRefused:
            continue
        raise AssertionError(operation + " unexpectedly accepted")
"""
    account = tmp_path / "upstream-account"
    account.mkdir()
    env = {**os.environ, "PYTHONPATH": str(sources), "HOME": str(account), "USERPROFILE": str(account),
           "GRIMOIRE_V2_HOME": str(account / "disposable")}
    run = subprocess.run([sys.executable, "-B", "-c", driver, str(folder), json.dumps([named, bind])],
                         cwd=tmp_path, env=env, capture_output=True, text=True, timeout=90)
    assert run.returncode == 0, run.stderr
    with Table(folder) as table:
        api = AppApi(TextApi(table.store, table.authority, owner=OWNER))
        assert api.call("rules.scope_sheets", scope)["binding"]["setting"] == "none"


def test_unrelated_source_cannot_hide_a_campaigns_named_checks(tmp_path):
    from grimoire.store import SourceManifest

    folder, chat = _library(tmp_path)
    with Table(folder) as table:
        table.runner.seat(chat, OWNER)
        api = AppApi(TextApi(table.store, table.authority, owner=OWNER))
        view = {"campaign": CAMPAIGN_ID, "chat": str(chat), "audience": "director"}
        expected = api.call("rules.rolls", view)["named_checks"]
        assert expected
        txn = table.store.transaction()
        txn.put(SourceManifest("import:fixture:receipt-rules-roll-unrelated", OWNER), None)
        txn.commit(api.api.owner_handle)
        actual = api.call("rules.rolls", view)
        assert actual["named_checks"] == expected and not actual["named_rolls"]
