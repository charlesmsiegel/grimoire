"""Embedded visual occurrences belong to their exact imported document."""
import json

from grimoire.mediaapi import MediaSyncApi
from import_fixtures import Env, MARA_DEFAULT_REF
from scene_fixtures import secure
from textapi_fixtures import Device
from v1_fixture import MARA, RED, write


def test_repeated_card_occurrences_keep_order_and_only_load_owner_art(tmp_path):
    env = Env(tmp_path)
    path = f"{MARA}/default.json"
    card = json.loads((env.v1 / path).read_text())
    local = "/api/worlds/saltmarch/characters/mara/versions/default/images/avatar"
    card["data"]["description"] = f"![one]({local}) ![two]({local}) ![private](https://outside.invalid/a) ![lost](/absent)"
    write(env.v1, path, json.dumps(card))
    env.rescan()
    env.plan().apply()
    env.store.close()
    env.v1.rename(tmp_path / "offline")
    secure(env.store.root)
    with Device(env.store.root, runtime=False) as device:
        ref = device.table.store.check_definition(MARA_DEFAULT_REF.unpinned()).ref
        result = MediaSyncApi(device.api).call("media.embeds", {"ref": str(ref)})
        rows = result["occurrences"]
        assert [r["alt"] for r in rows] == ["one", "two", "private", "lost"]
        assert [r["status"] for r in rows] == ["shown", "shown", "external", "unrecognized"]
        assert rows[0]["image"] == rows[1]["image"]
        assert device.api.image(rows[0]["image"])[1] == RED
        assert [r["offset"] for r in rows] == sorted({r["offset"] for r in rows})
        assert all("image" not in r for r in rows[2:])


def test_reviewed_opener_and_lore_use_exact_fields_and_same_world_target(tmp_path):
    from grimoire.core.identity import SourceRef
    from grimoire.import_v1._authored_records import record_id
    from import_fixtures import SALTMARCH
    env = Env(tmp_path)
    url = "/api/worlds/saltmarch/characters/mara/versions/default/images/avatar"
    lore = "worlds/saltmarch/lore/the-salt-pact.md"
    file = env.v1 / lore
    write(env.v1, lore, file.read_text() + f"\n![Figure]({url})")
    env.rescan()
    env.plan().apply()
    env.store.close()
    secure(env.store.root)
    with Device(env.store.root, runtime=False) as device:
        media = MediaSyncApi(device.api)
        for kind, path, field, label in [
            ("scenario", "worlds/saltmarch/greetings/harbour-dawn.md", "openings/0/text", "Mara"),
            ("lorebook", lore, "entries/0/content", "Figure"),
        ]:
            ref = device.table.store.check_definition(SourceRef(SALTMARCH, kind, record_id(path))).ref
            rows = media.call("media.embeds", {"ref": str(ref)})["occurrences"]
            assert [(r["field"], r["alt"], r["status"]) for r in rows] == [(field, label, "shown")]
            assert device.api.image(rows[0]["image"])[1] == RED

def test_embedded_collection_cover_skips_hole_but_member_address_preserves_it(tmp_path):
    from test_import_v1_art_collections import COLLECTION, collection_path
    from v1_fixture import MISSING_ID, RED_ID

    env = Env(tmp_path)
    url = f"/api/worlds/saltmarch/image-collections/{COLLECTION}"
    path = f"{MARA}/default.json"
    card = json.loads((env.v1 / path).read_text())
    card["data"]["description"] = " ".join(
        f"![{part}]({url}/{part})" for part in ("image", "members/0", "members/1", "members/01"))
    write(env.v1, path, json.dumps(card))
    write(env.v1, collection_path("saltmarch"), json.dumps({"format": 2, "members": [MISSING_ID, RED_ID]}))
    env.rescan()
    env.plan().apply()
    env.store.close()
    env.v1.rename(tmp_path / "offline")
    secure(env.store.root)
    with Device(env.store.root, runtime=False) as device:
        ref = device.table.store.check_definition(MARA_DEFAULT_REF.unpinned()).ref
        rows = MediaSyncApi(device.api).call("media.embeds", {"ref": str(ref)})["occurrences"]
        assert [r["status"] for r in rows] == ["shown", "missing", "shown", "missing"]
        assert rows[0]["image"] == rows[2]["image"]
        assert device.api.image(rows[2]["image"])[1] == RED


def test_campaign_opener_uses_its_own_overlay_after_v1_disconnects(tmp_path):
    from grimoire.core.identity import SourceRef
    from grimoire.import_v1._authored_records import record_id
    from import_fixtures import ARCHIVE, CAMPAIGN_ID
    from v1_fixture import BLUE, BLUE_ID, CAMPAIGN, frontmatter, placement

    env = Env(tmp_path)
    path = f"{CAMPAIGN}/greetings/wharf.md"
    url = f"/api/{CAMPAIGN}/characters/mara/versions/default/images/avatar"
    write(env.v1, f"{CAMPAIGN}/characters/mara/assets/default/image-refs/avatar.json", placement(BLUE_ID))
    text = (f"![Seen]({url}) ![Lost]({url[:-6]}missing) ![Hidden]({url[:-6]}gallery_1) "
            f"![Other]({url.replace(CAMPAIGN, 'campaigns/foreign')})")
    write(env.v1, path, frontmatter([("name", "Wharf")], text))
    env.rescan()
    env.plan().apply()
    folder = env.store.root
    env.store.close()
    env.v1.rename(tmp_path / "offline")
    secure(folder)
    with Device(folder, runtime=False) as device:
        ref = SourceRef(f"cast:{ARCHIVE}:{CAMPAIGN_ID}", "scenario", record_id(path))
        current = device.table.store.check_definition(ref).ref
        rows = MediaSyncApi(device.api).call("media.embeds", {"ref": str(current)})["occurrences"]
        assert [(r["alt"], r["status"]) for r in rows] == [
            ("Seen", "shown"), ("Lost", "missing"), ("Hidden", "missing"), ("Other", "outside_owner")]
        assert device.api.image(rows[0]["image"])[1] == BLUE
