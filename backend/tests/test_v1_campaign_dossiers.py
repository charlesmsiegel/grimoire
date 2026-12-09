"""Campaign-local dossiers remain editable by their owner after unplugging V1."""
import base64

import pytest

from grimoire.app.appapi import AppApi
from grimoire.import_v1.catalog import Catalog
from grimoire.textapi import ApiRefused
from image_fixtures import handle
from import_fixtures import ARCHIVE, CAMPAIGN_ID, Env, MARA_DEFAULT_REF
from scene_fixtures import secure
from store_helpers import OWNER
from textapi_fixtures import Device
from v1_fixture import CAMPAIGN, write


def test_owner_reads_edits_and_clears_the_exact_campaign_dossier(tmp_path):
    env = Env(tmp_path)
    path = CAMPAIGN + "/characters/mara/dossier.md"
    original = b"  The courier waits at the southern gate.\r\n"
    write(env.v1, path, original)
    write(env.v1, "worlds/saltmarch/characters/mara/dossier.md", b"Wrong world paragraph.")
    try:
        catalog = Catalog(env.store, home=env.home, environ={})
        generation = catalog.refresh(env.v1, ARCHIVE)["generation"]
        proposal = catalog.plan(ARCHIVE, generation, {"whole_library": True}, handle=handle(), owner=OWNER)
        env.v1.rename(tmp_path / "offline")
        mapping = proposal.apply().review["mapping"]
        actor = next(row["ref"] for row in mapping["actors"] if row["v1_ref"] == "characters/mara")
        folder = env.store.root
    finally:
        env.store.close()
    secure(folder)
    with Device(folder) as device:
        api = AppApi(device.api)
        args = {"campaign": CAMPAIGN_ID, "actor": actor, "audience": "director"}
        opened = api.call("chronicle.campaign_dossier", args)
        assert opened["text"] == original.decode().strip()
        assert opened["path"] == path and base64.b64decode(opened["original"]) == original
        for audience in ("table", "actor"):
            with pytest.raises(ApiRefused):
                api.call("chronicle.campaign_dossier", {**args, "audience": audience})
        with pytest.raises(ApiRefused):
            api.call("sources.guidance", {"ref": str(MARA_DEFAULT_REF), "campaign": CAMPAIGN_ID, "field": "dossier"})
        saved = api.call("chronicle.save_campaign_dossier", {**args, "expected": opened["etag"], "text": "At sea."})
        with pytest.raises(ApiRefused, match="changed"):
            api.call("chronicle.save_campaign_dossier", {**args, "expected": opened["etag"], "text": "Superseded."})
        blank = api.call("chronicle.save_campaign_dossier", {**args, "expected": saved["etag"], "text": " "})
        assert blank["text"] == "" and base64.b64decode(blank["original"]) == original


def test_a_dossier_by_itself_never_claims_a_character_card(tmp_path):
    env = Env(tmp_path)
    try:
        path = CAMPAIGN + "/characters/previous-courier/dossier.md"
        write(env.v1, path, "A retired courier.")
        manifest = env.rescan()
        entry = next(e for e in manifest["entries"] if e["path"] == path)
        assert entry["family"] == "campaign_dossier"
        assert all(actor["path"] != path.rsplit("/", 1)[0] for actor in manifest["actors"])
        catalog = Catalog(env.store, home=env.home, environ={})
        generation = catalog.refresh(env.v1, ARCHIVE)["generation"]
        plan = catalog.plan(ARCHIVE, generation, {"campaigns": [CAMPAIGN_ID]}, handle=handle(), owner=OWNER)
        fields = plan.review()["mapping"]["portrayal_sidecars"]
        assert any(row["legacy_id"].endswith(path) and row["status"] == "unattached" for row in fields)
    finally:
        env.store.close()
