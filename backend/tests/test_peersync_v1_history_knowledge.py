"""History policy travels with an authentic peer import and cannot be downgraded."""
import json
from contextlib import closing
from dataclasses import replace

from grimoire.chats.schemas import KNOWLEDGE_BINDING, base_schema, knowledge_protected
from grimoire.core.identity import ScopeRef, SourceRef
from grimoire.import_v1.catalog import Catalog
from grimoire.import_v1.history_knowledge import campaign_ledger, policy_for
from grimoire.play.historical_pages import history_record
from grimoire.scene_material import file_descriptors
from grimoire.store.layout import address_parts, definition_parts, manifest_parts
from grimoire.sync.history import invalid_changes
from grimoire.testing.fileops import snapshot
from import_fixtures import ARCHIVE, CAMPAIGN_ID, build_two_npc_library
from peersync_helpers import PHONE, Device, paired
from scene_fixtures import MARA, V1_CHAT, say
from store_helpers import OWNER
from test_peersync_v1_authored import exchange
from test_v1_history_knowledge_release import KNOWLEDGE_FILE, document, statement
from test_v1_play_state_wire import prompts
from textapi_fixtures import Device as AppDevice
from v1_fixture import write


def test_cold_peer_verifies_policy_and_refuses_old_chat_downgrade(tmp_path):
    desktop, peer, _ = paired(tmp_path)
    with closing(desktop), closing(peer):
        source = build_two_npc_library(tmp_path / "v1")
        write(source, KNOWLEDGE_FILE, document(statement("characters:mara")))
        home = tmp_path / "catalog"
        home.mkdir()
        catalog = Catalog(desktop.store, home=home, environ={})
        generation = catalog.refresh(source, ARCHIVE)["generation"]
        plan = catalog.plan(ARCHIVE, generation, {"whole_library": True}, handle=desktop.handle, owner=OWNER)
        plan.apply()
        source.rename(tmp_path / "offline")
        report = exchange(desktop, peer)
        assert report.status == "synced", report
    with AppDevice(tmp_path / PHONE, [say("Mara waits.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        device("post", chat=chat, text="What happened?")
        device("generate", chat=chat, speakers=[str(MARA)])
        wire, = prompts(device)
        assert "The door opens." not in wire
        assert "Someone waits inside." in wire
    with closing(Device.reopen(tmp_path, PHONE)) as peer:
        stored = peer.store.read(V1_CHAT).record
        assert knowledge_protected(stored.schema)
        history = history_record(stored, V1_CHAT)
        assert policy_for(peer.store, stored, history).intact
        assert campaign_ledger(peer.store, OWNER, ScopeRef(CAMPAIGN_ID))["rows"][0]["status"] == "unaware"

        current = {key: value for key, value in snapshot(peer.store.root).items() if value is not None}
        path = "/".join(address_parts(V1_CHAT))
        lowered = json.loads(current[path])
        lowered["schema"] = base_schema(stored.schema)
        lowered.get("extra", {}).pop(KNOWLEDGE_BINDING, None)
        assert path in invalid_changes(current, {path: json.dumps(lowered).encode()})

        pin = SourceRef.parse(stored.extra[KNOWLEDGE_BINDING]["file"])
        record = peer.store.check_definition(pin).envelope
        first = SourceRef.parse(file_descriptors(pin, record)[0]["ref"])
        peer.store.root.joinpath(*definition_parts(first)).unlink()
        assert not policy_for(peer.store, stored, history).intact
    with AppDevice(tmp_path / PHONE, runtime=False) as peer:
        assert any(code == "imported_visibility_unavailable" and "Repair" in text
                   for code, text in peer.api.runner.open(V1_CHAT).problems)


def test_kept_conflict_in_an_archive_dependency_withholds_history(tmp_path):
    desktop, peer, _ = paired(tmp_path)
    with closing(desktop), closing(peer):
        source = build_two_npc_library(tmp_path / "v1")
        write(source, KNOWLEDGE_FILE, document(statement()))
        home = tmp_path / "catalog"
        home.mkdir()
        catalog = Catalog(desktop.store, home=home, environ={})
        generation = catalog.refresh(source, ARCHIVE)["generation"]
        catalog.plan(ARCHIVE, generation, {"whole_library": True}, handle=desktop.handle, owner=OWNER).apply()
        source.rename(tmp_path / "offline")
        assert exchange(desktop, peer).status == "synced"
        scene = peer.store.read(V1_CHAT).record
        history = history_record(scene, V1_CHAT)
        policy = SourceRef.parse(scene.extra[KNOWLEDGE_BINDING]["file"])
        assert policy_for(peer.store, scene, history).intact

        for device, title in ((desktop, "Archive on desktop"), (peer, "Archive on phone")):
            manifest = device.store.check_source(policy.source)
            tx = device.store.transaction()
            tx.put(replace(manifest.manifest, title=title), manifest.etag)
            tx.commit(device.handle)
        report = exchange(desktop, peer)
        assert any(row.path == "/".join(manifest_parts(policy.source)) for row in report.conflicts)
        assert not policy_for(peer.store, scene, history).intact
    with AppDevice(tmp_path / PHONE, runtime=False) as peer:
        assert any(code == "imported_visibility_unavailable" for code, _ in peer.api.runner.open(V1_CHAT).problems)
