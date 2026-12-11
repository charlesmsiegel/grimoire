"""The scanner reads campaign play state and nothing beside it."""
import json

import pytest

from grimoire.import_v1 import plan_import
from grimoire.migrate_v1 import ManifestMismatch
from grimoire.migrate_v1._layout import classify
from image_fixtures import handle
from import_fixtures import ARCHIVE, Env, reviewed_manifest
from store_helpers import OWNER
from v1_fixture import CAMPAIGN, write


@pytest.mark.parametrize("path, family, disposition", [
    ("campaigns/c/characters/mara/state.md", "campaign_play_state", "interpreted"),
    ("campaigns/c/pcs/winifred/play/state.md", "campaign_play_state", "interpreted"),
    ("campaigns/c/pcs/winifred/play/other.md", "actor_state", "recognized_unsupported"),
    ("campaigns/c/pcs/winifred/history/default/r1.md", "actor_state", "recognized_unsupported"),
    ("campaigns/c/pcs/winifred/state.md", "persona", "interpreted"),  # V1 would read this as a version called "state"
    ("campaigns/c/groups/guild/state.md", "record_state", "recognized_unsupported"),
    ("worlds/w/characters/mara/state.md", "actor_state", "recognized_unsupported"),
    ("worlds/w/pcs/winifred/play/state.md", "actor_state", "recognized_unsupported"),
])
def test_only_the_two_campaign_paths_are_play_state(path, family, disposition):
    layout = classify(tuple(path.split("/")), False)
    assert (layout.family, layout.disposition) == (family, disposition)


def test_state_files_are_read_not_lost_and_an_older_inventory_is_refused(tmp_path):
    env = Env(tmp_path)
    npc, pc = CAMPAIGN + "/characters/mara/state.md", CAMPAIGN + "/pcs/winifred/play/state.md"
    write(env.v1, npc, "Waiting.")
    write(env.v1, pc, "Soaked.")
    write(env.v1, CAMPAIGN + "/groups/guild/state.md", "## Goals\nCorner the salt trade.")
    try:
        manifest = reviewed_manifest(env.v1, env.store.root, env.home)
        entries = {e["path"]: e for e in manifest["entries"]}
        assert entries[npc]["disposition"] == entries[pc]["disposition"] == "interpreted"
        lost = {row["path"] for row in manifest["losses"]}
        assert npc not in lost and pc not in lost and CAMPAIGN + "/groups/guild/state.md" in lost
        assert not [f for f in manifest["findings"] if f["code"] == "uninterpreted"]
        older = json.loads(json.dumps(manifest))
        for entry in older["entries"]:
            if entry["path"] in (npc, pc):
                entry["disposition"] = "recognized_unsupported"
        with pytest.raises(ManifestMismatch):
            plan_import(env.store, env.v1, older, handle=handle(), owner=OWNER)
    finally:
        env.store.close()
