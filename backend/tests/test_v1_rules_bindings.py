"""Scope changes are reviewed against current V2 revisions and preserve imported sheet originals."""
from grimoire.app.appapi import AppApi
from grimoire.core.identity import SourceRef
from grimoire.mechanicsstore.v1_pack import edit_member
from grimoire.textapi import ApiRefused
from image_fixtures import handle
from import_fixtures import CAMPAIGN_ID, SALTMARCH, Env
from store_helpers import OWNER
from textapi_fixtures import Device, secure
from v1_fixture import CAMPAIGN, frontmatter, write


def test_offline_edits_to_distinct_rules_packs_sync_independently(tmp_path):
    from contextlib import closing
    from grimoire.import_v1.catalog import Catalog
    from grimoire.mechanicsstore.v1_pack import _head_ref, open_pack, read_member
    from grimoire.peersync import resolve_conflict, transfer
    from grimoire.store.jsonfmt import etag
    from grimoire.store.layout import manifest_parts
    from peersync_helpers import DESKTOP, PHONE, paired, serving

    old = tmp_path / "old"
    for name in ("lantern", "signal"):
        write(old, f"modules/{name}/module.md", frontmatter([("name", name)]))
        write(old, f"modules/{name}/sheets.json", "{}")
        write(old, f"modules/{name}/rules/watch.md", "Original rule.")
    desk, phone, _ = paired(tmp_path)
    with closing(desk), closing(phone):
        home = tmp_path / "home"
        home.mkdir()
        catalog = Catalog(desk.store, home=home, environ={})
        generation = catalog.refresh(old, "fixture")["generation"]
        plan = catalog.plan("fixture", generation, {"whole_library": True}, handle=desk.handle, owner=OWNER)
        pins = [SourceRef.parse(r["ref"]) for r in plan.review()["mapping"]["rules_packs"]]
        plan.apply()
        old.rename(tmp_path / "unplugged")
        assert len(pins) == 2
        with serving(phone) as srv:
            assert transfer(desk.store, desk.authority, PHONE, srv.address).status == "synced"
        edits = [b"Morning watch.", b"Evening watch."]
        for peer, pin, text in zip((desk, phone), pins, edits):
            edit_member(peer.store, peer.handle, pin, "rules/watch.md", text, owner=OWNER)
        with serving(phone) as srv:
            report = transfer(desk.store, desk.authority, PHONE, srv.address)
        assert report.status == "synced", report
        for peer in (desk, phone):
            for pin, text in zip(pins, edits):
                pack = open_pack(peer.store, pin.unpinned(), owner=OWNER)
                assert read_member(peer.store, pack, "rules/watch.md", owner=OWNER) == text
                original = open_pack(peer.store, pin, owner=OWNER)
                assert read_member(peer.store, original, "rules/watch.md", owner=OWNER) == b"Original rule."
        for peer, text in ((desk, b"Clear."), (phone, b"Cloudy.")):
            current = open_pack(peer.store, pins[0].unpinned(), owner=OWNER)
            edit_member(peer.store, peer.handle, current.ref, "rules/watch.md", text, owner=OWNER)
        with serving(phone) as srv:
            conflict = transfer(desk.store, desk.authority, PHONE, srv.address)
            path = "/".join(manifest_parts(_head_ref(pins[0].unpinned()).source))
            assert conflict.status == "conflicts" and conflict.passes[-1].conflict(path)
            expected = {device.name: etag((device.store.root / path).read_bytes()) for device in (desk, phone)}
            resolved = resolve_conflict(desk.store, desk.authority, PHONE, srv.address, path, expected[DESKTOP], expected)
            assert resolved.status == "resolved", resolved
            assert transfer(desk.store, desk.authority, PHONE, srv.address).status == "synced"
        for device in (desk, phone):
            chosen = open_pack(device.store, pins[0].unpinned(), owner=OWNER)
            assert read_member(device.store, chosen, "rules/watch.md", owner=OWNER) == b"Clear."


def test_reviewed_world_pack_rebind_updates_inheritors_and_keeps_an_explicit_opt_out(tmp_path):
    import json
    import pytest

    env = Env(tmp_path)
    updated_book = frontmatter([("name", "Second edition")])
    try:
        world = "worlds/saltmarch/world.md"
        write(env.v1, world, (env.v1 / world).read_text(encoding="utf-8").replace("---\n", "---\nmodule: signal\n", 1))
        write(env.v1, "modules/signal/module.md", frontmatter([("name", "Original edition")]))
        write(env.v1, "modules/signal/sheets.json", json.dumps({"sheet_types": {"pilot": {"kind": "characters", "fields": []}}}))
        write(env.v1, f"{CAMPAIGN}/sheets/characters--mara.json", b'{"sheet_type":"pilot","fields":{}}\r\n')
        env.rescan()
        plan = env.plan()
        old = SourceRef.parse(plan.review()["mapping"]["rules_packs"][0]["ref"])
        plan.apply()
        new = edit_member(env.store, handle(), old, "module.md", updated_book.encode(), owner=OWNER)
        folder = env.store.root
    finally:
        env.store.close()
    secure(folder)
    campaign = "campaign:" + CAMPAIGN_ID
    def choice(scope, setting, pack=None):
        return {"audience": "director", "scope": scope, "setting": setting, "pack": pack}
    with Device(folder) as device:
        api = AppApi(device.api)
        def decide(args):
            proposal = api.call("rules.binding_plan", args)
            return api.call("rules.set_binding", {**args, "review": proposal["review"]})
        def sheets(scope):
            return api.call("rules.scope_sheets", {"scope": scope, "audience": "director"})
        row = sheets(campaign)["sheets"][0]
        original = api.call("rules.sheet_original", {"ref": row["ref"], "audience": "director", "scope": campaign})
        first = choice(SALTMARCH, "explicit", str(new))
        preview = api.call("rules.binding_plan", first)
        assert set(preview["scopes"]) == {campaign, SALTMARCH}
        assert sheets(campaign)["binding"]["pack"] == str(old)
        decide(choice(campaign, "none"))
        with pytest.raises(ApiRefused, match="changed"):
            api.call("rules.set_binding", {**first, "review": preview["review"]})
        decide(first)
        assert sheets(SALTMARCH)["binding"]["pack"] == str(new)
        assert sheets(campaign)["binding"]["pack"] is None
        decide(choice(campaign, "inherit"))
        listing = sheets(campaign)
        assert listing["binding"]["setting"] == "inherit" and listing["binding"]["pack"] == str(new)
        current = {"ref": listing["sheets"][0]["ref"], "audience": "director", "scope": campaign}
        assert api.call("rules.open_sheet", current)["pack"] == str(new)
        assert api.call("rules.sheet_original", current) == original
