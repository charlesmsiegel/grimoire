"""Independent edits and named checks converge through the authenticated transfer service."""
from contextlib import closing

from grimoire.app.appapi import AppApi
from grimoire.app.adapters.rules.rolls import configure
from grimoire.peersync import new_pairing_key, pair, resolve_conflict, transfer
from grimoire.store.jsonfmt import etag
from grimoire.sync import identify
from grimoire.textapi import TextApi
from grimoire.core.identity import ChatRef
from grimoire.migrate_v1 import released_packs
from import_fixtures import CAMPAIGN_ID, SALTMARCH, Env
from peersync_helpers import DESKTOP, PHONE, Device, serving
from scene_fixtures import Table, secure
from store_helpers import OWNER
from v1_fixture import CAMPAIGN, write


def _library(tmp_path):
    env = Env(tmp_path)
    try:
        for name in ("module.md", "sheets.json", "checks.json", "rules/combat.md"):
            write(env.v1, "modules/tide/" + name, released_packs.read("release-0.2.1/pool-basic/" + name))
        for path in ("worlds/saltmarch/world.md", CAMPAIGN + "/campaign.md"):
            text = (env.v1 / path).read_text(encoding="utf-8")
            write(env.v1, path, text.replace("---\n", "---\nmodule: tide\n", 1))
        for holder in ("mara", "seraphine"):
            write(env.v1, f"{CAMPAIGN}/sheets/characters--{holder}.json",
                  '{"sheet_type":"medium","fields":{"vigor":2,"brawl":1}}')
        env.rescan()
        plan = env.plan()
        chat = ChatRef.parse(plan.review()["mapping"]["scenes"][0]["chat"])
        plan.apply()
        return env.store.root, chat
    finally:
        env.store.close()
        secure(tmp_path / "v2")


def test_disjoint_sheets_bindings_and_named_receipts_converge_and_replay(tmp_path):
    folder, chat = _library(tmp_path)
    (tmp_path / "v1").rename(tmp_path / "disconnected")
    scope = str(chat.scope)
    with Table(folder) as desk, closing(Device(tmp_path, PHONE)) as phone:
        identify(desk.store, DESKTOP)
        key = new_pairing_key()
        pair(desk.store, desk.authority, PHONE, key, granted_by=OWNER)
        pair(phone.store, phone.authority, DESKTOP, key, granted_by=OWNER)
        desk.runner.seat(chat, OWNER)
        def sync(status="synced"):
            with serving(phone) as srv:
                report = transfer(desk.store, desk.authority, PHONE, srv.address)
            assert report.status == status, report
            return report
        def resolve_all(report, count, keep):
            conflicts = report.passes[-1].conflicts
            assert len(conflicts) == count, conflicts
            with serving(phone) as srv:
                for conflict in conflicts:
                    path = conflict.path
                    versions = {name: etag((peer.store.root / path).read_bytes())
                                for name, peer in ((DESKTOP, desk), (PHONE, phone))}
                    result = resolve_conflict(desk.store, desk.authority, PHONE, srv.address, path, versions[keep], versions)
                    assert result.status == "resolved", result
            sync()
        sync()
        apps, draws = [], []
        for device, face in ((desk, 10), (phone, 1)):
            api = TextApi(device.store, device.authority, owner=OWNER)
            configure(api, lambda sides, face=face: draws.append(sides) or face)
            app = AppApi(api)
            app.call("continue", {"chat": str(chat)})
            apps.append(app)
        audience = {"audience": "director"}
        view = {**audience, "campaign": CAMPAIGN_ID, "chat": str(chat)}
        sheet_view = {**audience, "scope": scope}
        sheets = {s["holder"]: s for s in apps[0].call("rules.scope_sheets", sheet_view)["sheets"]}
        recorded = []
        for n, app in enumerate(apps):
            args = {**view, "actor": sheets["mara"]["actor"], "sheet": sheets["mara"]["ref"],
                    "check": "brawl", "modifier": 0, "request_id": f"offline-{n}"}
            proposal = app.call("rules.roll_plan", args)["plan"]
            request = {**args, "review": proposal["review"]}
            recorded.append((request, app.call("rules.roll", request)["roll"]))
        count = len(draws)
        assert count > 0
        expected = []
        for app, holder, tid, values in ((apps[0], "mara", "medium", {"vigor": 2, "brawl": 1}),
                                         (apps[1], "seraphine", "medium", {"vigor": 3})):
            original = sheets[holder]["ref"]
            saved = app.call("rules.save_sheet", {**sheet_view, "ref": original, "type": tid, "fields": values})
            assert saved["ref"] != original
            expected.append(saved["ref"])
        sync()
        for app in apps:
            active = app.call("rules.scope_sheets", sheet_view)
            assert set(expected) <= {r["ref"] for r in active["sheets"]}
            assert {r["request_id"] for r in app.call("rules.rolls", view)["named_rolls"]} == {"offline-0", "offline-1"}
            for request, result in recorded:
                replay = app.call("rules.roll", request)
                assert replay["roll"] == result and not replay["done"]["drawn"]
        assert len(draws) == count
        collided = []
        for n, app in enumerate(apps):
            args = {**view, "actor": sheets["mara"]["actor"], "sheet": expected[0],
                    "check": "brawl", "modifier": 0, "request_id": "same-offline"}
            token = app.call("rules.roll_plan", args)["plan"]["review"]
            request = {**args, "review": token}
            collided.append((request, app.call("rules.roll", request)["roll"]))
            app.call("rules.save_sheet", {**sheet_view, "ref": expected[0], "type": "medium", "fields": {"vigor": n + 1}})
        assert collided[0][1]["result"] != collided[1][1]["result"]
        # This campaign had its own explicit selection. Editing it and editing its world act independently.
        for app, target in zip(apps, (SALTMARCH, scope)):
            args = {**audience, "scope": target, "setting": "none", "pack": None}
            review = app.call("rules.binding_plan", args)
            app.call("rules.set_binding", {**args, "review": review["review"]})
        resolve_all(sync("conflicts"), 2, PHONE)
        for app in apps:
            for target in (SALTMARCH, scope):
                assert app.call("rules.scope_sheets", {**audience, "scope": target})["binding"]["setting"] == "none"
            assert app.call("rules.roll", collided[1][0]) == {"roll": collided[1][1], "done": {"drawn": False}}
        # Two choices for the same campaign each retain their own revision until the owner picks one.
        for app, setting, pin in ((apps[0], "explicit", active["binding"]["pack"]), (apps[1], "inherit", None)):
            args = {**audience, "scope": scope, "setting": setting, "pack": pin}
            review = app.call("rules.binding_plan", args)
            app.call("rules.set_binding", {**args, "review": review["review"]})
        resolve_all(sync("conflicts"), 1, DESKTOP)
        for app in apps:
            assert app.call("rules.scope_sheets", sheet_view)["binding"]["pack"] == active["binding"]["pack"]
        # One device starts inheriting the former default while the other device changes the world.
        for app, target, setting, pin in ((apps[0], SALTMARCH, "explicit", active["binding"]["pack"]),
                                          (apps[1], scope, "inherit", None)):
            args = {**audience, "scope": target, "setting": setting, "pack": pin}
            review = app.call("rules.binding_plan", args)
            app.call("rules.set_binding", {**args, "review": review["review"]})
        sync()
        for app in apps:
            pending = app.call("rules.scope_sheets", sheet_view)["binding"]
            assert pending["pack"] is None and "independently" in pending["errors"][0]
        args = {**sheet_view, "setting": "inherit", "pack": None}
        reviewed = apps[0].call("rules.binding_plan", args)
        apps[0].call("rules.set_binding", {**args, "review": reviewed["review"]})
        assert apps[0].call("rules.scope_sheets", sheet_view)["binding"]["pack"] == active["binding"]["pack"]
