"""Tagged mechanics pack members in the normal read-only V1 inventory."""
from grimoire.migrate_v1 import scan
from v1_fixture import frontmatter, sha, write


def test_module_registry_and_pack_members_follow_v1_reads(tmp_path):
    source = tmp_path / "old"
    manifest = frontmatter([("name", "Lantern tide"), ("version", "1")], "Pack notes.")
    members = {
        "module.md": ("manifest", manifest),
        "sheets.json": ("sheets", '{"groups": {}, "sheet_types": {}}'),
        "checks.json": ("checks", "{}"),
        "rules/late tide.md": ("rule", "Rule body."),
        "content/items/lamp.md": ("content", "An ordinary lamp."),
        "content/items/lamp.sheet.json": ("content_sheet", '{"type":"gear"}'),
        "layout.json": ("layout", "{}"),
        "theme.json": ("theme", "{}"),
    }
    for rel, (_, data) in members.items():
        write(source, f"modules/lantern/{rel}", data)
    for rel in ("content/items/unlisted.sheet.json", "rules/nested/private.md",
                "content/greetings/unused.md", "draft.json"):
        write(source, f"modules/lantern/{rel}", "orphan")
    write(source, "modules/without-manifest/rules/unused.md", "unused")
    write(source, "modules/INVALID/module.md", manifest)
    result = scan(source, archive_id="fixtures", destination=tmp_path / "new",
                  home=tmp_path / "home", environ={}).manifest
    (pack,) = result["mechanics_packs"]
    assert (pack["id"], pack["name"], pack["path"]) == ("lantern", "Lantern tide", "modules/lantern")
    expected = {(f"modules/lantern/{path}", role, sha(data)) for path, (role, data) in members.items()}
    assert {(row["path"], row["role"], row["sha256"]) for row in pack["members"]} == expected
    assert pack["load_errors"] == ["content/greetings: unknown kind"]
    assert not any(row["code"] == "uninterpreted" for row in result["findings"])


def test_catalog_reviews_only_the_selected_or_effectively_bound_pack(tmp_path):
    from grimoire.import_v1.catalog import Catalog
    from image_fixtures import handle
    from import_fixtures import ARCHIVE, CAMPAIGN_ID, Env
    from store_helpers import OWNER
    from v1_fixture import CAMPAIGN

    env = Env(tmp_path)
    try:
        for name in ("lantern", "other"):
            write(env.v1, f"modules/{name}/module.md", frontmatter([("name", name)]))
            write(env.v1, f"modules/{name}/sheets.json", "{}")
        world = "worlds/saltmarch/world.md"
        header = (env.v1 / world).read_text(encoding="utf-8").replace("---\n", "---\nmodule: lantern\n", 1)
        write(env.v1, world, header)
        catalog = Catalog(env.store, home=env.home, environ={})
        def selected(**choice):
            return catalog.plan(ARCHIVE, generation, choice, handle=handle(), owner=OWNER).review()["reviewed_scope"]
        view = catalog.refresh(env.v1, ARCHIVE)
        generation = view["generation"]
        assert [p["id"] for p in view["packs"]] == ["lantern", "other"]
        assert selected(packs=["other"])["packs"] == ["other"]
        assert selected(worlds=["saltmarch"])["packs"] == ["lantern"]
        assert selected(campaigns=[CAMPAIGN_ID])["packs"] == ["lantern"]
        assert selected(whole_library=True)["packs"] == ["lantern", "other"]
        path = f"{CAMPAIGN}/campaign.md"
        data = (env.v1 / path).read_text(encoding="utf-8")
        write(env.v1, path, data.replace("---\n", "---\nmodule: none\n", 1))
        generation = catalog.refresh(env.v1, ARCHIVE)["generation"]
        assert selected(campaigns=[CAMPAIGN_ID])["packs"] == []
    finally:
        env.store.close()


def test_large_pack_survives_offline_approval_and_cold_native_member_reads(tmp_path):
    import tracemalloc

    from grimoire.import_v1.catalog import Catalog
    from grimoire.core.identity import ChatRef, SourceRef
    from grimoire.mechanicsstore.v1_pack import open_pack, read_member
    from import_fixtures import ARCHIVE, Env
    from image_fixtures import handle
    from scene_fixtures import MARA, say, secure
    from store_helpers import OWNER
    from textapi_fixtures import DESKTOP, Device, pair_devices, phone_library, serving
    from v1_fixture import CAMPAIGN

    env = Env(tmp_path)
    root = env.store.root
    try:
        header = frontmatter([("name", "Signal book")], "Read by lamplight.")
        write(env.v1, "modules/signal/module.md", header)
        write(env.v1, "modules/signal/sheets.json", "{}")
        campaign_file = env.v1 / CAMPAIGN / "campaign.md"
        campaign = campaign_file.read_text(encoding="utf-8")
        write(env.v1, f"{CAMPAIGN}/campaign.md", campaign.replace("---\n", "---\nmodule: signal\n", 1))
        late = b"---\r\nalways: true\r\n---\r\nThe last lantern carries the signal."
        write(env.v1, "modules/signal/rules/zz-last.md", late)
        catalog = Catalog(env.store, home=env.home, environ={})

        def review(start, count):
            for i in range(start, count):
                raw = f"Signal {i:02d} ".encode().ljust(384 * 1024, b".")
                write(env.v1, f"modules/signal/rules/pulse-{i}.md", raw)
            view = catalog.refresh(env.v1, ARCHIVE)
            tracemalloc.start()
            try:
                plan = catalog.plan(ARCHIVE, view["generation"], {"whole_library": True},
                                    handle=handle(), owner=OWNER)
                return plan, tracemalloc.get_traced_memory()[1]
            finally:
                tracemalloc.stop()

        small_plan, small = review(0, 2)
        del small_plan
        plan, large = review(2, 10)
        assert large < 2 * small, (small, large)
        (mapping,) = plan.review()["mapping"]["rules_packs"]
        assert mapping["files"] == 13
        ref = SourceRef.parse(mapping["ref"])
        assert ref.pinned and ref.kind == "rules-pack"
        chat = ChatRef.parse(plan.review()["mapping"]["scenes"][0]["chat"])
        plan.prepare_review(lambda _: None)
        env.v1.rename(tmp_path / "unplugged")
        plan.apply()
    finally:
        env.store.close()
    secure(root)
    phone = phone_library(tmp_path / "phone")
    pair_devices(root, phone)
    with Device(root) as sender, serving(sender) as server:
        with Device(phone, peers={DESKTOP: server.address}) as receiver:
            assert receiver("sync", peer=DESKTOP)["status"] == "synced"
    with Device(phone, [say("Understood.")]) as receiver:
        store = receiver.table.store
        pack = open_pack(store, ref, owner=OWNER)
        assert pack.name == "Signal book"
        assert read_member(store, pack, "module.md", owner=OWNER) == header.encode()
        assert read_member(store, pack, "rules/zz-last.md", owner=OWNER) == late
        receiver.api.runner.seat(chat, OWNER)
        receiver.api.runner.post(chat, receiver.table.owner, '"I wait."')
        receiver.api.runner.generate(chat, receiver.table.owner, speakers=[MARA])
        [prompt] = receiver.prompts()
        assert "The last lantern carries the signal." in prompt


def test_missing_campaign_world_keeps_whole_library_rules_preview_usable(tmp_path):
    from import_fixtures import Env
    from v1_fixture import CAMPAIGN

    env = Env(tmp_path)
    try:
        world_file = env.v1 / CAMPAIGN / "campaign.md"
        original = world_file.read_text(encoding="utf-8")
        assert "world: saltmarch" in original
        write(env.v1, "modules/signal/module.md", frontmatter([("name", "Signal")]))
        write(env.v1, "modules/signal/sheets.json", "{}")
        for world, issue in (("missing-world", "campaign_semantics"), ("Saltmarch", "campaign_world")):
            write(env.v1, f"{CAMPAIGN}/campaign.md", original.replace("world: saltmarch", f"world: {world}"))
            env.rescan()
            review = env.plan().review()
            assert any(row["reason"] == issue for row in review["unresolved"])
            assert len(review["mapping"]["rules_packs"]) == 1
    finally:
        env.store.close()


def test_returned_pack_activates_the_original_world_and_inherited_campaign_sheets(tmp_path):
    from grimoire.core.identity import SourceRef
    from grimoire.mechanicsstore.v1_sheets import read_sheet, resolve_binding
    from import_fixtures import ARCHIVE, CAMPAIGN_ID, Env, SALTMARCH
    from store_helpers import OWNER
    from v1_fixture import CAMPAIGN

    env = Env(tmp_path)
    try:
        world = "worlds/saltmarch/world.md"
        data = (env.v1 / world).read_text(encoding="utf-8")
        write(env.v1, world, data.replace("---\n", "---\nmodule: signal\n", 1))
        for directory in ("worlds/saltmarch/sheets/signal", f"{CAMPAIGN}/sheets"):
            write(env.v1, directory + "/characters--mara.json", '{"sheet_type":"pilot","fields":{}}')
        env.rescan()
        first = env.plan()
        first.apply()
        scopes = (SALTMARCH, "campaign:" + CAMPAIGN_ID)
        for scope in scopes:
            assert resolve_binding(env.store, ARCHIVE, scope, owner=OWNER)["pack"] is None
        write(env.v1, "modules/signal/module.md", frontmatter([("name", "Signal")]))
        write(env.v1, "modules/signal/sheets.json", '{"sheet_types":{"pilot":{"kind":"characters","fields":[]}}}')
        env.rescan()
        retry = env.plan()
        mapping = retry.review()["mapping"]
        pin = mapping["rules_packs"][0]["ref"]
        retry.apply()
        for scope in scopes:
            assert resolve_binding(env.store, ARCHIVE, scope, owner=OWNER)["pack"] == pin
        assert {r["scope"] for r in mapping["rules_sheets"]} >= set(scopes)
        for row in mapping["rules_sheets"]:
            assert read_sheet(env.store, SourceRef.parse(row["ref"]), owner=OWNER)["pack"] == pin
        assert env.plan().preview() == {}
    finally:
        env.store.close()


def test_publishing_a_broken_checks_file_preserves_the_valid_pack_head(tmp_path):
    import pytest
    from grimoire.core.identity import SourceRef
    from grimoire.mechanicsstore.v1_pack import edit_member, open_pack, read_member
    from image_fixtures import handle
    from import_fixtures import Env
    from store_helpers import OWNER

    env = Env(tmp_path)
    try:
        write(env.v1, "modules/signal/module.md", frontmatter([("name", "Signal")]))
        write(env.v1, "modules/signal/sheets.json", '{"sheet_types":{"pilot":{"kind":"characters","fields":[]}}}')
        write(env.v1, "modules/signal/checks.json", "{}")
        env.rescan()
        plan = env.plan()
        pin = SourceRef.parse(plan.review()["mapping"]["rules_packs"][0]["ref"])
        plan.apply()
        with pytest.raises(ValueError, match="checks.json"):
            edit_member(env.store, handle(), pin, "checks.json", b"{", owner=OWNER)
        pack = open_pack(env.store, pin.unpinned(), owner=OWNER)
        assert pack.ref == pin
        assert read_member(env.store, pack, "checks.json", owner=OWNER) == b"{}"
    finally:
        env.store.close()


def test_peer_can_edit_a_rule_and_sync_its_new_revision_with_the_original_intact(tmp_path):
    from grimoire.core.identity import SourceRef
    from grimoire.import_v1.catalog import Catalog
    from grimoire.mechanicsstore.v1_pack import edit_member, open_pack, read_member
    from grimoire.peersync import transfer
    from peersync_helpers import DESKTOP, PHONE, Device, paired, serving
    from store_helpers import OWNER
    from pytest import raises

    desktop, phone, _ = paired(tmp_path)
    source = tmp_path / "old"
    write(source, "modules/signal/module.md", frontmatter([("name", "Signal book")]))
    write(source, "modules/signal/sheets.json", "{}")
    write(source, "modules/signal/rules/channel.md", "Original channel.")
    try:
        (tmp_path / "home").mkdir()
        catalog = Catalog(desktop.store, home=tmp_path / "home", environ={})
        view = catalog.refresh(source, "fixture")
        plan = catalog.plan("fixture", view["generation"], {"whole_library": True}, handle=desktop.handle, owner=OWNER)
        pin = SourceRef.parse(plan.review()["mapping"]["rules_packs"][0]["ref"])
        source.rename(tmp_path / "disconnected")
        plan.apply()
        with serving(phone) as server:
            assert transfer(desktop.store, desktop.authority, PHONE, server.address).status == "synced"
    finally:
        desktop.close()
        phone.close()
    phone = Device.reopen(tmp_path, PHONE)
    try:
        assert read_member(phone.store, open_pack(phone.store, pin, owner=OWNER), "rules/channel.md", owner=OWNER) == b"Original channel."
        from grimoire.app.appapi import AppApi
        from grimoire.textapi import TextApi
        app = AppApi(TextApi(phone.store, phone.authority, owner=OWNER))
        assert app.call("rules.authoring", {})["packs"][0]["ref"] == str(pin)
        selection = {"ref": str(pin), "path": "rules/channel.md"}
        entry = app.call("rules.pack_member", selection)
        assert entry["text"] == "Original channel." and entry["original"] == str(pin)
        result = app.call("rules.pack_save", {**selection, "text": "New channel."})
        now = SourceRef.parse(result["ref"])
        assert app.call("rules.pack_member", {"ref": str(now), "path": "rules/channel.md"})["text"] == "New channel."
        assert now != pin and read_member(phone.store, open_pack(phone.store, now, owner=OWNER), "rules/channel.md", owner=OWNER) == b"New channel."
        with raises(ValueError, match="changed"):
            edit_member(phone.store, phone.handle, pin, "rules/channel.md", b"Stale.", owner=OWNER)
        desktop = Device.reopen(tmp_path, DESKTOP)
        try:
            with serving(desktop) as server:
                assert transfer(phone.store, phone.authority, DESKTOP, server.address).status == "synced"
            assert open_pack(desktop.store, pin.unpinned(), owner=OWNER).ref == now
            assert read_member(desktop.store, open_pack(desktop.store, pin, owner=OWNER), "rules/channel.md", owner=OWNER) == b"Original channel."
        finally:
            desktop.close()
    finally:
        phone.close()


def test_native_pack_exposes_typed_rules_and_grades_owned_sheet_semantics(tmp_path):
    import json
    from grimoire.core.identity import SourceRef
    from grimoire.mechanicsstore.v1_pack import open_pack
    from grimoire.mechanicsstore.v1_rules import compile_pack, effective_sheet, grade, rule_body
    from import_fixtures import Env
    from store_helpers import OWNER

    env = Env(tmp_path)
    try:
        for name, data in {
            "module.md": frontmatter([("name", "Signal book"), ("dice", "1d20")], "Keep watch."),
            "sheets.json": json.dumps({"groups": {"crew": {"fields": [{"key": "tide", "type": "number", "default": 3}],
                                                        "derived": {"reach": "tide // 2"}}},
                                      "sheet_types": {"pilot": {"kind": "characters", "groups": ["crew"],
                                                                "fields": [], "derived": {"range": "reach + 1"}}}}),
            "checks.json": json.dumps({"_defaults": {"difficulty": 9, "outcomes": [{"label": "default", "when": "total >= 0"}]},
                "signal": {"label": "Signal", "requires": ["crew"], "roll": "1d20+{tide + modifier} vs {difficulty}", "difficulty": 12,
                           "outcomes": [{"label": "perfect", "when": "natural == 20"}, {"label": "seen", "when": "margin >= 0"}]}}),
            "rules/stars.md": frontmatter([("keys", "star,night"), ("sheet_types", "pilot")], "Chart the stars."),
            "theme.json": json.dumps({"colors": {"bg": "#fff", "ink": "#123456", "accent": "outside"}, "dots": "square"}),
            "layout.json": json.dumps({"fragments": {"stats": {"fields": ["tide"]}}, "sheet_types": {
                "pilot": {"column": [{"use": "stats"}, {"derived": ["range"]}]}}}),
            "theme.css": "ignored by the tagged reader"
        }.items():
            write(env.v1, "modules/signal/" + name, data)
        env.rescan()
        planned = env.plan()
        chosen = SourceRef.parse(planned.review()["mapping"]["rules_packs"][0]["ref"])
        planned.apply()
        pack = open_pack(env.store, chosen, owner=OWNER)
        rules = compile_pack(env.store, pack, owner=OWNER)
        assert not rules["errors"] and rules["display_errors"]
        assert rules["theme"] == {"colors": {"bg": "#fff", "ink": "#123456"}, "dots": "square"}
        assert rules["layout"]["sheet_types"]["pilot"] == {"column": [{"fields": ["tide"]}, {"derived": ["range"]}]}
        assert any("theme.css" in entry["message"] for entry in rules["display_errors"])
        assert rule_body(env.store, pack, rules["rules"][0]["path"], owner=OWNER) == "Chart the stars."
        sheet = effective_sheet(rules, "pcs", {"sheet_type": "pilot", "fields": {"tide": 7}, "gen": "first"})
        assert sheet["derived"] == {"reach": 3, "range": 4} and not sheet["errors"]
        assert grade(rules, "signal", sheet, modifier=2, faces=[10])["outcome"] == "seen"
        assert grade(rules, "signal", sheet, modifier=0, faces=[1])["outcome"] == "failure"
        assert grade(rules, "signal", sheet, difficulty=99, modifier=0, faces=[20])["outcome"] == "perfect"
    finally:
        env.store.close()


def test_campaign_and_world_sheets_keep_distinct_qualified_holders_and_binding(tmp_path):
    import json
    from grimoire.core.identity import SourceRef
    from grimoire.mechanicsstore.v1_sheets import read_sheet, resolve_binding
    from import_fixtures import CAMPAIGN_ID, Env
    from store_helpers import OWNER
    from v1_fixture import CAMPAIGN

    env = Env(tmp_path)
    try:
        write(env.v1, "modules/signal/module.md", frontmatter([("name", "Signal book")]))
        schema = {"sheet_types": {"pilot": {"kind": "characters", "fields": [
                    {"key": "tide", "type": "number"}], "derived": {"mark": "tide + 1"}}}}
        write(env.v1, "modules/signal/sheets.json", json.dumps(schema))
        world = "worlds/saltmarch/world.md"
        data = (env.v1 / world).read_text(encoding="utf-8")
        write(env.v1, world, data.replace("---\n", "---\nmodule: signal\n", 1))
        world_path = "worlds/saltmarch/sheets/signal/characters--mara.json"
        campaign_path = f"{CAMPAIGN}/sheets/characters--mara.json"
        for path, tide in ((world_path, 2), (campaign_path, 8)):
            write(env.v1, path, json.dumps({"sheet_type":"pilot", "fields":{"tide":tide},
                                            "creation":True, "gen":"v1-sheet", "extension":"kept"}))
        env.rescan()
        planned = env.plan()
        rows = planned.review()["mapping"]["rules_sheets"]
        assert {row["path"] for row in rows} >= {world_path, campaign_path}
        planned.apply()
        bind = resolve_binding(env.store, "fixture", "campaign:" + CAMPAIGN_ID, owner=OWNER)
        assert bind["setting"] == "inherit" and SourceRef.parse(bind["pack"]).pinned
        by_path = {r["path"]: r for r in rows}
        for path, value in ((world_path, 3), (campaign_path, 9)):
            detail = read_sheet(env.store, SourceRef.parse(by_path[path]["ref"]), owner=OWNER)
            assert detail["sheet"]["derived"]["mark"] == value
            assert detail["sheet"]["creation"] and detail["sheet"]["gen"] == "v1-sheet"
            assert json.loads(detail["original"])["extension"] == "kept"
        from grimoire.mechanicsstore.v1_pack import edit_member, open_pack
        from grimoire.mechanicsstore.v1_sheets import edit_sheet
        from image_fixtures import handle
        from pytest import raises

        campaign_pin = SourceRef.parse(by_path[campaign_path]["ref"])
        changed = edit_sheet(env.store, handle(), campaign_pin, "pilot", {"tide": 12}, owner=OWNER)
        saved = read_sheet(env.store, changed, owner=OWNER)
        assert saved["sheet"]["derived"]["mark"] == 13 and saved["sheet"]["creation"]
        assert saved["sheet"]["gen"] == "v1-sheet" and saved["current"]["extension"] == "kept"
        assert json.loads(saved["original"])["fields"]["tide"] == 8
        with raises(ValueError, match="changed"):
            edit_sheet(env.store, handle(), campaign_pin, "pilot", {"tide": 100}, owner=OWNER)
        pack = SourceRef.parse(bind["pack"])
        edit_member(env.store, handle(), pack, "module.md", b"---\nname: Updated book\n---\n", owner=OWNER)
        assert open_pack(env.store, pack.unpinned(), owner=OWNER).ref != pack
        again = env.plan()
        assert not any(r["reason"] == "rules_record_changed_or_removed" for r in again.review()["unresolved"])
        assert resolve_binding(env.store, "fixture", "campaign:" + CAMPAIGN_ID, owner=OWNER)["pack"] == str(pack)
        from grimoire.mechanicsstore.v1_sheets import authorize_actor_sheet
        native_actor = next(a.ref for c in again.desired.campaigns if c.campaign_id == CAMPAIGN_ID for a in c.actors
                            if a.extras["v1"]["ref"] == "characters/mara")
        assert authorize_actor_sheet(env.store, changed, native_actor, owner=OWNER)["ref"] == str(changed)
        other_actor = next(a.ref for c in again.desired.campaigns if c.campaign_id == CAMPAIGN_ID for a in c.actors
                           if a.extras["v1"]["ref"] != "characters/mara")
        with raises(ValueError, match="holder"):
            authorize_actor_sheet(env.store, changed, other_actor, owner=OWNER)
        assert env.plan().preview() == {}
    finally:
        env.store.close()


def test_offline_owner_can_edit_the_scoped_sheet_after_pairing(tmp_path):
    import base64
    import json
    from grimoire.app.appapi import AppApi
    from grimoire.import_v1.catalog import Catalog
    from grimoire.peersync import transfer
    from grimoire.textapi import ApiRefused, TextApi
    from peersync_helpers import DESKTOP, PHONE, Device, paired, serving
    from pytest import raises
    from store_helpers import OWNER

    old = tmp_path / "old"
    write(old, "worlds/harbor/world.md", frontmatter([("name", "Harbor"), ("module", "signal")]))
    write(old, "modules/signal/module.md", frontmatter([("name", "Signal")]))
    write(old, "modules/signal/sheets.json", json.dumps({"sheet_types": {
        "vessel": {"kind": "items", "fields": [{"key": "speed", "type": "number"}],
                   "derived": {"range": "speed * 2"}}}}))
    original = b'{"sheet_type":"vessel","fields":{"speed":4},"gen":"voyage"}\r\n'
    write(old, "worlds/harbor/sheets/signal/items--launch.json", original)
    desk, phone, _ = paired(tmp_path)
    try:
        home = tmp_path / "home"
        home.mkdir()
        catalog = Catalog(desk.store, home=home, environ={})
        view = catalog.refresh(old, "fixture")
        plan = catalog.plan("fixture", view["generation"], {"worlds": ["harbor"]}, handle=desk.handle, owner=OWNER)
        old.rename(tmp_path / "unplugged")
        plan.apply()
        with serving(phone) as srv:
            assert transfer(desk.store, desk.authority, PHONE, srv.address).status == "synced"
    finally:
        desk.close()
        phone.close()
    phone = Device.reopen(tmp_path, PHONE)
    try:
        api = AppApi(TextApi(phone.store, phone.authority, owner=OWNER))
        scope = {"scope": "world:harbor", "audience": "director"}
        result = api.call("rules.scope_sheets", scope)
        (row,) = result["sheets"]
        assert row["holder"] == "launch" and result["binding"]["requested"] == "signal"
        params = {**scope, "ref": row["ref"]}
        assert api.call("rules.open_sheet", params)["sheet"]["derived"] == {"range": 8}
        assert base64.b64decode(api.call("rules.sheet_original", params)["base64"]) == original
        with raises(ApiRefused):
            api.call("rules.save_sheet", {**params, "scope": "world:another", "type": "vessel", "fields": {"speed": 100}})
        with raises(ApiRefused):
            api.call("rules.save_sheet", {**params, "type": "vessel", "fields": {"speed": "invalid"}})
        result = api.call("rules.save_sheet", {**params, "type": "vessel", "fields": {"speed": 6}})
        assert result["sheet"]["derived"] == {"range": 12}
        desk = Device.reopen(tmp_path, DESKTOP)
        try:
            with serving(desk) as srv:
                assert transfer(phone.store, phone.authority, DESKTOP, srv.address).status == "synced"
            api = AppApi(TextApi(desk.store, desk.authority, owner=OWNER))
            assert api.call("rules.open_sheet", {**scope, "ref": result["ref"]})["sheet"]["fields"]["speed"] == 6
            assert base64.b64decode(api.call("rules.sheet_original", params)["base64"]) == original
        finally:
            desk.close()
    finally:
        phone.close()


def test_bound_builtin_uses_the_released_pack_and_user_shadow_even_when_invalid(tmp_path):
    from grimoire.core.identity import SourceRef
    from grimoire.import_v1.catalog import Catalog
    from grimoire.mechanicsstore.v1_pack import open_pack, read_member
    from grimoire.mechanicsstore.v1_rules import compile_pack
    from image_fixtures import handle
    from import_fixtures import Env
    from store_helpers import OWNER

    env = Env(tmp_path)
    try:
        world = "worlds/saltmarch/world.md"
        head = (env.v1 / world).read_text(encoding="utf-8")
        write(env.v1, world, head.replace("---\n", "---\nmodule: d20-basic\n", 1))
        catalog = Catalog(env.store, home=env.home, environ={})
        view = catalog.refresh(env.v1, "fixture")
        def preview(view):
            return catalog.plan("fixture", view["generation"], {"worlds": ["saltmarch"]}, handle=handle(), owner=OWNER)
        plan = preview(view)
        (row,) = plan.review()["mapping"]["rules_packs"]
        assert row["origin"] == "release-0.2.1"
        plan.apply()
        pack = open_pack(env.store, SourceRef.parse(row["ref"]), owner=OWNER)
        assert not compile_pack(env.store, pack, owner=OWNER)["errors"]
        assert sha(read_member(env.store, pack, "sheets.json", owner=OWNER)) == "a107efbbf8461d3d768d4d6370906b8a650f1d11af01593fbb4c20a57611766f"
        write(env.v1, "modules/d20-basic/module.md", frontmatter([("name", "User-owned broken shadow")]))
        write(env.v1, "modules/d20-basic/sheets.json", "bad JSON")
        again = preview(catalog.refresh(env.v1, "fixture"))
        (shadow,) = again.review()["mapping"]["rules_packs"]
        assert shadow["origin"] == "user" and shadow["ref"] != row["ref"]
        again.apply()
        custom = open_pack(env.store, SourceRef.parse(shadow["ref"]), owner=OWNER)
        assert custom.name == "User-owned broken shadow" and compile_pack(env.store, custom, owner=OWNER)["errors"]
        assert read_member(env.store, pack, "sheets.json", owner=OWNER).startswith(b"{")
    finally:
        env.store.close()


def test_named_roll_requires_qualified_sheet_and_replays_without_drawing(tmp_path):
    import json
    from grimoire.app.appapi import AppApi
    from grimoire.app.adapters.rules import configure
    from grimoire.import_v1.catalog import Catalog
    from grimoire.textapi import ApiRefused, TextApi
    from import_fixtures import CAMPAIGN_ID, build_two_npc_library
    from peersync_helpers import Device
    from pytest import raises
    from store_helpers import OWNER
    from v1_fixture import CAMPAIGN

    old = build_two_npc_library(tmp_path / "old")
    world = "worlds/saltmarch/world.md"
    header = (old / world).read_text(encoding="utf-8")
    write(old, world, header.replace("---\n", "---\nmodule: pool-basic\n", 1))
    write(old, f"{CAMPAIGN}/sheets/characters--mara.json", json.dumps({
        "sheet_type":"medium", "fields":{"vigor":2, "brawl":1}}))
    home = tmp_path / "home"
    home.mkdir()
    device = Device(tmp_path, "console")
    try:
        catalog = Catalog(device.store, home=home, environ={})
        view = catalog.refresh(old, "fixture")
        plan = catalog.plan("fixture", view["generation"], {"whole_library":True}, handle=device.handle, owner=OWNER)
        mapping = plan.review()["mapping"]
        sheet = next(r["ref"] for r in mapping["rules_sheets"] if r["path"].endswith("characters--mara.json"))
        actor = next(r["ref"] for r in mapping["actors"] if r["v1_ref"] == "characters/mara")
        other = next(r["ref"] for r in mapping["actors"] if r["v1_ref"] == "characters/seraphine")
        chat = mapping["scenes"][0]["chat"]
        old.rename(tmp_path / "removed")
        plan.apply()
        text_api = TextApi(device.store, device.authority, owner=OWNER)
        calls = []
        def draw(sides):
            calls.append(sides)
            return 8
        configure(text_api, draw)
        api = AppApi(text_api)
        api.call("continue", {"chat": chat})
        args = {"campaign":CAMPAIGN_ID,"chat":chat,"audience":"director","actor":actor,"check":"brawl",
                "sheet":sheet,"request_id":"first-brawl","modifier":0}
        with raises(ApiRefused):
            api.call("rules.roll_plan", {**args, "actor":other})
        with raises(ApiRefused):
            api.call("rules.roll_plan", {**args, "audience":"table"})
        director_args = {"campaign":CAMPAIGN_ID, "chat":chat, "audience":"director"}
        opened = api.call("rules.rolls", director_args)
        assert any(r["actor"] == actor and ["brawl","Vigor + Brawl"] in r["checks"] for r in opened["named_checks"])
        assert not any(r["actor"] == other for r in opened["named_checks"])
        assert not api.call("rules.rolls", {**director_args, "audience":"table"})["named_checks"]
        reviewed = api.call("rules.roll_plan", args)["plan"]
        assert reviewed["notation"] == "3d10 t6" and not calls
        with raises(ApiRefused):
            api.call("rules.roll", {**args, "review":reviewed["review"], "result":{"successes":100}})
        with raises(ApiRefused):
            api.call("rules.roll", {**args, "review":reviewed["review"], "modifier":1})
        assert not calls
        first = api.call("rules.roll", {**args, "review":reviewed["review"]})
        assert first["roll"]["outcome"] == "success" and first["roll"]["result"]["successes"] == 3
        assert calls == [10, 10, 10]
        assert api.call("rules.roll", {**args, "review":reviewed["review"]})["roll"] == first["roll"]
        assert calls == [10, 10, 10]
        assert api.call("rules.rolls", director_args)["named_rolls"][0]["request_id"] == "first-brawl"
        assert not api.call("rules.rolls", {**director_args, "audience":"table"})["named_rolls"]
        next_args = {**args, "request_id":"another-brawl"}
        next_plan = api.call("rules.roll_plan", next_args)["plan"]
        api.call("rules.save_sheet", {"scope":"campaign:"+CAMPAIGN_ID,"audience":"director","ref":sheet,
                                     "type":"medium","fields":{"vigor":1,"brawl":1}})
        with raises(ApiRefused):
            api.call("rules.roll", {**next_args, "review":next_plan["review"]})
        assert calls == [10, 10, 10]
        current = api.call("rules.scope_sheets", {"scope":"campaign:"+CAMPAIGN_ID, "audience":"director"})
        sheet = next(r["ref"] for r in current["sheets"] if r["holder"]=="mara")
        params = {"scope":"campaign:"+CAMPAIGN_ID, "audience":"director", "ref":sheet}
        created = {**params, "actor":actor, "operation":"creation", "request_id":"create-mara",
                   "spends":{"attributes":{"vigor":1, "wits":2}, "abilities":{"occult":2}}}
        with raises(ApiRefused):
            api.call("rules.sheet_change_plan", {**created, "spends":{"attributes":{"wits":4}}})
        creation = api.call("rules.sheet_change_plan", created)
        assert creation["after"]["creation"] and creation["after"]["fields"]["wits"] == 2
        changed = api.call("rules.sheet_change", {**created, "review":creation["review"]})
        assert changed["ref"] != sheet and changed["sheet"]["creation"]
        with raises(ApiRefused):
            api.call("rules.sheet_change", {**created, "review":creation["review"], "actor":other})
        raised = {**params, "ref":changed["ref"], "actor":actor,"operation":"advance","field":"wits","request_id":"raise-wits"}
        preview = api.call("rules.sheet_change_plan", raised)
        assert preview["cost"] == 9 and preview["after"]["fields"]["wits"] == 3
        done = api.call("rules.sheet_change", {**raised, "review":preview["review"]})
        assert done["sheet"]["fields"]["xp"]["current"] == changed["sheet"]["fields"]["xp"]["current"] - 9
        repeated = api.call("rules.sheet_change", {**raised, "review":preview["review"]})
        assert repeated["ref"] == done["ref"] and repeated["sheet"] == done["sheet"]
        assert calls == [10, 10, 10]
    finally:
        device.close()
