"""Imported owner-authored content survives paired library transfer with V1 and the sender offline."""

from contextlib import closing, contextmanager
from hashlib import sha256

import pytest

from grimoire.cards.lore import read_lorebook
from grimoire.core.identity import SourceRef
from grimoire.import_v1 import read_receipt_payload
from grimoire.import_v1.authored_scope import campaign_authored_records
from grimoire.import_v1.catalog import Catalog
from grimoire.peersync import transfer
from grimoire.quickstart import QuickStartRefused, Selection
from grimoire.sourceapi import SourceApi
from grimoire.store.layout import address_parts

from import_fixtures import ARCHIVE, CAMPAIGN_ID, CLOCK, WINIFRED_REF, build_two_npc_library
from peersync_helpers import DESKTOP, PHONE, Device, paired, serving
from scene_fixtures import Table
from store_helpers import OWNER
from test_quickstart import quick
from test_sourceapi import edit
from v1_fixture import CAMPAIGN, tree_digest, write


WORLD = "worlds/saltmarch"
CAST = f"cast:{ARCHIVE}:{CAMPAIGN_ID}"
LOCAL_ITEM = f"{CAMPAIGN}/items/coil.md"
GROUP = f"{WORLD}/groups/crew.md"
LORE = f"{WORLD}/lore/secret.md"
GREETING = f"{WORLD}/greetings/locked.md"

# Exact input, native kind, and effective campaign ownership independently chosen by the fixture.
# The world coil remains in Sources, but its distinct campaign-local counterpart shadows it.
FILES = {
    f"{WORLD}/locations/quay.md": ("location", True, "", "A salt-stained quay."),
    f"{WORLD}/items/coil.md": ("item", None, "", "A world coil."),
    LOCAL_ITEM: ("item", False, "secrecy: gm-only", "A local coil."),
    f"{WORLD}/creatures/wren.md": ("creature", True, "", "A blue wren."),
    GROUP: ("organization", True, "members: characters:mara, characters:absent", "One bell each dawn."),
    LORE: ("lorebook", True, "secrecy: gm-only\nkeys: quay\nshelf_label: world:old/item/bell@r1",
           "The quay hides a tunnel."),
    GREETING: ("scenario", True, "requires_tags: diver", "The gate opens underwater."),
}


def original(path):
    _, _, fields, body = FILES[path]
    name = path.rsplit("/", 1)[1][:-3].title()
    header = f"name: {name}\n" + (fields + "\n" if fields else "")
    return f"---\n{header}---\n\n{body}\n".replace("\n", "\r\n").encode()


def pin(path):
    digest = sha256(original(path)).hexdigest()
    coordinate = sha256(path.encode()).hexdigest()
    source = CAST if path.startswith(CAMPAIGN + "/") else "world:saltmarch"
    return SourceRef(source, FILES[path][0], f"v1-{coordinate[:24]}", f"v1-{digest[:16]}")


def owner_api(device):
    return SourceApi(device.store, device.authority, owner=OWNER)


def exchange(sender, receiver):
    with serving(receiver) as server:
        return transfer(sender.store, sender.authority, receiver.name, server.address)


def import_archive(device, root):
    v1 = build_two_npc_library(root / "v1")
    for path in FILES:
        write(v1, path, original(path))
    before = tree_digest(v1)
    home = root / "importer-home"
    home.mkdir()
    catalog = Catalog(device.store, home=home, environ={}, clock=lambda: CLOCK)
    generation = catalog.refresh(v1, ARCHIVE)["generation"]
    plan = catalog.plan(ARCHIVE, generation, {"whole_library": True}, handle=device.handle, owner=OWNER)
    assert plan.preview()
    result = plan.apply()
    assert result.receipt == SourceRef(f"import:{ARCHIVE}", "receipt", "runs", "r1")
    assert tree_digest(v1) == before
    v1.rename(root / "disconnected-v1")
    home.rename(root / "disconnected-catalog")
    return result.receipt


def assert_received(device, receipt):
    api = owner_api(device)
    report = read_receipt_payload(device.store, receipt)
    mapped = {row["legacy_id"]: row["ref"] for row in report["mapping"]["records"]}
    campaign = {row["ref"]: row for row in campaign_authored_records(device.store, CAMPAIGN_ID)}
    for path, (kind, inherited, _, body) in FILES.items():
        ref, raw = pin(path), original(path)
        assert mapped[f"v1:{ARCHIVE}:{path}"] == str(ref)
        detail = api.call("sources.read", {"ref": str(ref)})
        assert detail["is_head"] and detail["entity"] == str(ref.unpinned())
        payload = detail["payload"]
        if kind == "scenario":
            text = payload["openings"][0]["text"]
        elif kind == "lorebook":
            text = payload["entries"][0]["content"]
        else:
            text = payload["description"]
        assert text == body + "\n"
        evidence = payload["v1_record"]
        assert (evidence["path"], evidence["sha256"], evidence["text"].encode()) == (
            path, sha256(raw).hexdigest(), raw)
        if inherited is None:
            assert str(ref) not in campaign
        else:
            assert campaign[str(ref)]["inherited"] is inherited
    group = pin(GROUP)
    refs = api.call("sources.read", {"ref": str(group)})["authored_references"]
    assert refs == campaign[str(group)]["refs"] == report["reference_evidence"][str(group)]["refs"]
    assert {(r["field"], r["target"], r["status"]) for r in refs} == {
        ("members", "characters:mara", "resolved"), ("members", "characters:absent", "dangling")}
    assert not read_lorebook(device.store.read(pin(LORE)).envelope.payload)


@contextmanager
def reopen_pair(root):
    with closing(Device.reopen(root, DESKTOP)) as desktop, closing(Device.reopen(root, PHONE)) as phone:
        yield desktop, phone


def assert_offline_edits_conflict(desktop, phone, item):
    versions = {}
    paths = {}
    for device in (desktop, phone):
        description = f"Coil edited on {device.name}."
        saved = edit(owner_api(device), str(item), "sources.save", fields={"description": description})
        head = SourceRef.parse(saved["ref"])
        paths[device.name] = "/".join(address_parts(head))
        versions[device.name] = device.store.read_exact(paths[device.name])
    assert paths[DESKTOP] == paths[PHONE] and versions[DESKTOP] != versions[PHONE]

    raced = exchange(phone, desktop)
    assert raced.status == "conflicts", (raced.reason, raced.conflicts)
    conflict = raced.passes[-1].conflict(paths[DESKTOP])
    assert conflict is not None and conflict.kept == {DESKTOP: True, PHONE: True}
    for device, other in ((desktop, phone), (phone, desktop)):
        detail = owner_api(device).call("sources.read", {"ref": str(item.unpinned())})
        assert detail["payload"]["description"] == f"Coil edited on {device.name}."
        assert versions[other.name] in {
            p.read_bytes() for p in (device.store.root / ".conflicts").rglob("*") if p.is_file()}


def test_authored_content_round_trips_over_paired_devices(tmp_path):
    desktop, phone, _ = paired(tmp_path)
    with closing(desktop), closing(phone):
        receipt = import_archive(desktop, tmp_path)
        report = exchange(desktop, phone)
        assert report.status == "synced", (report.reason, report.conflicts)

    # The cold reader cannot consult V1, its registration, or the first V2 library.
    desk_path = tmp_path / DESKTOP
    desk_path.rename(tmp_path / "disconnected-desktop")
    item = pin(LOCAL_ITEM)
    with closing(Device.reopen(tmp_path, PHONE)) as phone:
        assert_received(phone, receipt)
        edited = edit(owner_api(phone), str(item), "sources.save", fields={"description": "Rewound on the phone."})
        assert SourceRef.parse(edited["ref"]) != item
    with Table(tmp_path / PHONE, runtime=False) as table:
        with pytest.raises(QuickStartRefused) as caught:
            quick(table).start(Selection.scenario(pin(GREETING)), table.player(), persona=WINIFRED_REF,
                               opening="opening-1")
        assert caught.value.reason == "opening_pending"

    (tmp_path / "disconnected-desktop").rename(desk_path)
    with reopen_pair(tmp_path) as (desktop, phone):
        report = exchange(phone, desktop)
        assert report.status == "synced" and report.copied, (report.reason, report.conflicts)

    with reopen_pair(tmp_path) as (desktop, phone):
        api = owner_api(desktop)
        current = api.call("sources.read", {"ref": str(item.unpinned())})
        assert current["ref"] == edited["ref"] and current["payload"]["description"] == "Rewound on the phone."
        assert current["payload"]["v1_record"]["text"].encode() == original(LOCAL_ITEM)
        stored = desktop.store.read(SourceRef.parse(edited["ref"])).envelope.payload
        assert not stored.get("description") and stored["v1_access"]["audience"] == "owner"
        original_item = api.call("sources.read", {"ref": str(item)})
        assert original_item["payload"]["description"] == FILES[LOCAL_ITEM][-1] + "\n"
        assert original_item["payload"]["v1_record"]["text"].encode() == original(LOCAL_ITEM)
        clean = exchange(phone, desktop)
        assert clean.status == "synced" and clean.copied == clean.deleted == ()
        assert_offline_edits_conflict(desktop, phone, item)
