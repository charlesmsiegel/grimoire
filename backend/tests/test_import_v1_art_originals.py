"""Frozen selected original bytes versus native rendering, using only synthetic libraries."""
import hashlib
import zipfile

import pytest

from grimoire.import_v1 import Selection, read_receipts
from grimoire.import_v1.catalog import Catalog
from image_fixtures import handle
from import_fixtures import ARCHIVE, CAMPAIGN_ID, CLOCK, Env
from store_helpers import OWNER
from test_v1_collection_release import released
from v1_fixture import BLUE, CAMPAIGN, MARA, write


@pytest.mark.parametrize("entry", ["catalog", "manifest"])
def test_world_bundle_art_outside_live_slots_is_downloadable_offline(tmp_path, released, entry):
    import os
    import subprocess

    from grimoire.art_original import read_original

    env = Env(tmp_path)
    world = "worlds/saltmarch"
    bundle_art = (f"{world}/maps/harbor.png", f"{MARA}/handouts/portrait.png")
    inactive = f"{MARA}/assets/default/expressions/revisions/old/rest/quiet.png"
    paths = (*bundle_art, inactive)
    outside = "unrelated.png"
    for path in (*paths, outside):
        write(env.v1, path, BLUE)
    python, sources = released
    account = tmp_path / "release-account"
    account.mkdir()
    settings = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "LANG") if k in os.environ}
    settings.update(PYTHONPATH=str(sources), PYTHONNOUSERSITE="1", GRIMOIRE_HOME=str(env.v1),
                    USERPROFILE=str(account), APPDATA=str(account), LOCALAPPDATA=str(account),
                    HOME=str(account), TMPDIR=str(account), TMP=str(account), TEMP=str(account))
    archive = account / "saltmarch.zip"
    driver = ("import sys; from pathlib import Path; from grimoire.store.world_bundle import write_bundle; "
              "write_bundle('saltmarch', Path(sys.argv[1]))")
    try:
        subprocess.run([python, "-B", "-c", driver, str(archive)], env=settings, cwd=account, check=True)
        def bundle_path(source):
            return "world/" + source.removeprefix(world + "/")
        with zipfile.ZipFile(archive) as exported:
            assert all(exported.read(bundle_path(path)) == BLUE for path in bundle_art)
            assert bundle_path(inactive) not in exported.namelist()
            assert "world/" + outside not in exported.namelist()
        if entry == "catalog":
            catalog = Catalog(env.store, home=env.home, environ={})
            generation = catalog.refresh(env.v1, ARCHIVE)["generation"]
            partial = catalog.plan(ARCHIVE, generation, {"campaigns": [CAMPAIGN_ID]}, handle=handle(), owner=OWNER)
            assert not {r["path"] for r in partial.review()["mapping"].get("art_originals", ())} & set(paths)
            partial.apply()
            plan = catalog.plan(ARCHIVE, generation, {"worlds": ["saltmarch"]}, handle=handle(), owner=OWNER)
        else:
            env.rescan()
            plan = env.plan(Selection({"saltmarch": "world:saltmarch"}))
        plan.prepare_review(lambda _: None)
        env.v1.rename(tmp_path / "offline")
        plan.apply()
        receipt = read_receipts(env.store, ARCHIVE)
        rows = {r["path"]: r for r in receipt.mapping["art_originals"]}
        assert outside not in rows
        for path in paths:
            original = rows[path]
            assert original["scope"] == "world:saltmarch"
            assert original["image"] is None
            assert read_original(env.store, original["pin"], original["scope"], OWNER) == BLUE
        assert all(not any(path in row["legacy_id"] for path in paths) for row in receipt.mapping["images"])
    finally:
        env.store.close()


def test_bundle_art_with_an_unrepresentable_name_does_not_block_a_sibling(tmp_path):
    env = Env(tmp_path)
    refused = "worlds/saltmarch/maps/un\u200brepresentable.png"
    sibling = "worlds/saltmarch/maps/harbor.png"
    try:
        for path in (refused, sibling):
            write(env.v1, path, BLUE)
        env.rescan()
        plan = env.plan()
        review = plan.review()
        assert {"path": refused, "reason": "legacy_id_refused"} in review["unresolved"]
        assert sibling in {row["path"] for row in review["mapping"]["art_originals"]}
        plan.apply()
    finally:
        env.store.close()


def test_truncated_picture_is_an_owner_original_and_never_a_native_gallery_image(tmp_path):
    from grimoire.art_original import CHUNK_BYTES, read_original

    env = Env(tmp_path)
    try:
        folder = f"{CAMPAIGN}/assets/images"
        broken = BLUE[:8] + (b"invalid image data" * CHUNK_BYTES)
        write(env.v1, f"{folder}/broken.png", broken)
        write(env.v1, f"{folder}/healthy.png", BLUE)
        catalog = Catalog(env.store, home=env.home, environ={}, clock=lambda: CLOCK)
        generation = catalog.refresh(env.v1, ARCHIVE)["generation"]
        plan = catalog.plan(ARCHIVE, generation, {"campaigns": [CAMPAIGN_ID]}, handle=handle(), owner=OWNER)
        plan.prepare_review(lambda _: None)
        env.v1.rename(tmp_path / "source-offline")
        plan.apply()
        rows = read_receipts(env.store, ARCHIVE).mapping["art_originals"]
        originals = {r["path"]: r for r in rows}
        bad = originals[f"{folder}/broken.png"]
        assert bad["status"] == "opaque"
        assert bad["sha256"] == hashlib.sha256(broken).hexdigest()
        assert read_original(env.store, bad["pin"], f"campaign:{CAMPAIGN_ID}", OWNER) == broken
        good = originals[f"{folder}/healthy.png"]
        assert good["status"] == "image"
        assert read_original(env.store, good["pin"], f"campaign:{CAMPAIGN_ID}", OWNER) == BLUE
        assert all("broken.png" not in row["legacy_id"] for row in read_receipts(env.store, ARCHIVE).mapping["images"])
        env.store.close()
        from scene_fixtures import secure
        from test_app import Running
        from textapi_fixtures import DESKTOP, Device, pair_devices, phone_library, serving
        from urllib.parse import urlencode

        desk = env.store.root
        secure(desk)
        phone = phone_library(tmp_path / "peer")
        pair_devices(desk, phone)
        with Device(desk) as sender, serving(sender) as service:
            with Device(phone, peers={DESKTOP: service.address}) as receiver:
                assert receiver("sync", peer=DESKTOP)["status"] == "synced"
        for store_path in (desk, phone):
            with Device(store_path, runtime=False) as device:
                app = Running(device)
                try:
                    status, listing = app.call("media.originals", scope=f"campaign:{CAMPAIGN_ID}", limit=100)
                    assert status == 200
                    assert {bad["pin"], good["pin"]} <= {item["pin"] for item in listing["originals"]}
                    for row, original in ((bad, broken), (good, BLUE)):
                        url = "/api/art-original?" + urlencode({"ref": row["pin"], "scope": row["scope"]})
                        response, body = app.request("GET", url)
                        assert response.status == 200 and body == original
                        assert response.getheader("Content-Length") == str(len(original))
                        assert response.getheader("Content-Type") == "application/octet-stream"
                        assert response.getheader("X-Content-Type-Options") == "nosniff"
                        assert response.getheader("Content-Disposition").startswith("attachment; filename=")
                        denied, _ = app.request("GET", url, token=None)
                        assert denied.status == 401
                        wrong = "/api/art-original?" + urlencode({"ref": row["pin"], "scope": "world:saltmarch"})
                        denied, _ = app.request("GET", wrong)
                        assert denied.status in (400, 403, 404)
                finally:
                    app.close()
    finally:
        env.store.close()


def test_raw_shared_sidecar_requires_explicit_whole_library_and_keeps_original_bytes(tmp_path):
    import json
    from grimoire.art_original import read_original
    from v1_fixture import BLUE_ID, sidecar

    env = Env(tmp_path)
    try:
        path = f"assets/image-store/objects/{BLUE_ID[4:6]}/{BLUE_ID}.json"
        raw = json.loads(sidecar(BLUE_ID, BLUE))
        raw.update(sources=["unrelated-source-secret"], description_conflicts=[{"text": "private-conflict"}],
                   extension={"private": "another-owner"})
        data = (json.dumps(raw, indent=4) + "\r\n").encode()
        write(env.v1, path, data)
        catalog = Catalog(env.store, home=env.home, environ={}, clock=lambda: CLOCK)
        generation = catalog.refresh(env.v1, ARCHIVE)["generation"]
        scoped = catalog.plan(ARCHIVE, generation, {"campaigns": [CAMPAIGN_ID]}, handle=handle(), owner=OWNER)
        assert all(b"unrelated-source-secret" not in body for body in scoped.preview().values())
        scoped.apply()
        assert not any(r["path"] == path for r in read_receipts(env.store, ARCHIVE).mapping.get("art_originals", []))
        full = catalog.plan(ARCHIVE, generation, {"whole_library": True}, handle=handle(), owner=OWNER)
        full.apply()
        original = next(r for r in read_receipts(env.store, ARCHIVE).mapping["art_originals"] if r["path"] == path)
        assert original["scope"] == "import:" + ARCHIVE
        env.v1.rename(tmp_path / "offline")
        assert read_original(env.store, original["pin"], original["scope"], OWNER) == data
    finally:
        env.store.close()


def test_decoder_checks_complete_animation_and_limits_cumulative_pixels(monkeypatch):
    from io import BytesIO
    from PIL import Image
    from grimoire import art_original

    source = BytesIO()
    frames = [Image.new("RGB", (7, 9), color) for color in ("red", "blue")]
    frames[0].save(source, format="GIF", save_all=True, append_images=frames[1:])
    data = source.getvalue()
    assert art_original.decoded_extension(data) == "gif"
    assert art_original.decoded_extension(data[:-5]) is None
    monkeypatch.setattr(art_original, "MAX_TOTAL_PIXELS", 100)
    assert art_original.decoded_extension(data) is None
    assert art_original.decoded_extension(BLUE) == "png"
