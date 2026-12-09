"""Run the previous V2 readers and Continue, with only the pinned release on their module path."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import shutil

import pytest

from grimoire import recovered_history as h
from grimoire.history_original import original_records
from grimoire.import_v1 import Selection, plan_import
from import_fixtures import CAMPAIGN_ID, CLOCK, SALTMARCH, reviewed_manifest
from grimoire.peersync import new_pairing_key, pair, transfer
from grimoire.sync import identify
from peersync_helpers import Device, PHONE, serving
from grimoire.core.identity import ChatRef, TranscriptRef
from grimoire.store import ScopeRecord
from scene_fixtures import Table
from store_helpers import OWNER


BASE = "b8a417f7c8d6fa89bb7af9cb0f4dc984a25adf9a"
BASE_PROBE = """
import json, sys
from pathlib import Path
import pytest
from grimoire import __file__ as loaded
from grimoire.chats import ChatCodecError
from grimoire.core.identity import ChatRef, TranscriptRef
from grimoire.import_v1 import Selection
from grimoire.quickstart import QuickStartRefused
from grimoire.transcripts import TranscriptError, page_from_payload
from import_fixtures import ARCHIVE, CAMPAIGN_ID, SALTMARCH, Env
from scene_fixtures import Table, card_library, secure
from test_quickstart import quick
from v1_fixture import CAMPAIGN
assert 'baseline.zip' in loaded, loaded
root, mode = Path(sys.argv[1]), sys.argv[2]
if mode == 'create':
    env = Env(root)
    selection = Selection({'saltmarch': SALTMARCH}, {CAMPAIGN_ID: CAMPAIGN_ID},
                          skip=frozenset({'v1:fixture:worlds/saltmarch/characters/seraphine/default.json'}))
    result = env.plan(selection).apply()
    (row,) = result.review['mapping']['scenes']
    chat = ChatRef.parse(row['chat'])
    (root/'legacy.json').write_text(json.dumps(str(chat)))
    env.store.close()
    secure(root/'v2')
    with Table(root/'v2') as table:
        record = quick(table).chats.open_chat(chat).record
        assert len(record.active_bindings()) == 2
        page = TranscriptRef(chat.campaign_id,chat.chat_id,1)
        envelope = table.store.read(page).record
        assert len(page_from_payload(page, envelope.schema, envelope.payload).posts) == 3
elif mode == 'prior-continue':
    chat = ChatRef.parse(json.loads((root/'legacy.json').read_text()))
    with Table(root/'previous') as table:
        assert quick(table).continue_chat(chat, table.owner).unfinished is None
        assert not table.harness.prompts()
    folder, healthy, _ = card_library(root)
    with Table(folder) as table:
        assert quick(table).continue_chat(healthy, table.owner).unfinished is None
        table.runner.post(healthy, table.owner, "I open the window.")
        assert table.store.campaign_turns(healthy.campaign_id).records
else:
    chat = ChatRef.parse(json.loads((root/'legacy.json').read_text()))
    with Table(root/('phone' if mode == 'replica' else 'v2')) as table:
        for ref in (chat, ChatRef(chat.campaign_id, 'fresh')):
            with pytest.raises(ChatCodecError) as refused:
                quick(table).chats.open_chat(ref)
            assert refused.value.reason == 'unsupported_schema'
            with pytest.raises(QuickStartRefused):
                quick(table).continue_chat(ref, table.owner)
            page = TranscriptRef(ref.campaign_id, ref.chat_id, 2 if ref == chat else 1)
            envelope = table.store.read(page).record
            with pytest.raises(TranscriptError) as refused:
                page_from_payload(page, envelope.schema, envelope.payload)
            assert refused.value.reason == 'unsupported_schema'
        assert not table.harness.prompts()
        assert not table.store.campaign_turns(chat.campaign_id).records
"""


def test_released_continue_refuses_fresh_future_and_upgraded_envelopes(tmp_path):
    repo = Path(__file__).resolve().parents[2]
    if subprocess.run(["git", "cat-file", "-e", BASE + "^{commit}"], cwd=repo,
                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode:
        if os.environ.get("GRIMOIRE_REQUIRE_RELEASED_READER") == "1":
            pytest.fail(f"required released-reader Git object {BASE} is missing")
        pytest.skip("the previous V2 Git object is unavailable in this shallow checkout")
    zipped = tmp_path / "baseline.zip"
    subprocess.run(["git", "archive", "--format=zip", "-o", str(zipped), BASE, "backend/src", "backend/tests"],
                   cwd=repo, check=True)
    modules = [str(zipped / "backend" / s) for s in ("src", "tests")]
    modules += [part for part in sys.path if part and Path(part).name == "site-packages"]
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(modules)}
    def baseline(mode):
        subprocess.run([sys.executable, "-S", "-c", BASE_PROBE, str(tmp_path), mode],
                       cwd=tmp_path, env=env, check=True)
    baseline("create")
    shutil.copytree(tmp_path / "v2", tmp_path / "previous")
    baseline("prior-continue")
    legacy = ChatRef.parse(json.loads((tmp_path / "legacy.json").read_text()))
    original = b"**You:** Old"
    source = h.HistorySource("fixture", "test", "campaigns/test/scenes/01--old.md",
                             hashlib.sha256(original).hexdigest(), len(original), "old")
    with Table(tmp_path / "v2") as table:
        v1 = tmp_path / "v1"
        home = tmp_path / "home"
        manifest = reviewed_manifest(v1, table.store.root, home)
        selection = Selection({"saltmarch": SALTMARCH}, {CAMPAIGN_ID: CAMPAIGN_ID},
                              skip=frozenset({"v1:fixture:worlds/saltmarch/characters/seraphine/default.json"}))
        plan_import(table.store, v1, manifest, selection=selection, handle=table.owner, owner=OWNER,
                    clock=lambda: CLOCK, home=home, environ={}).apply()
        upgraded = table.store.read(legacy).record
        assert h.recovered_chat_from_payload(legacy, upgraded.schema, upgraded.payload).first_page == 2
        txn = table.store.transaction()
        fresh = ChatRef(legacy.campaign_id, "fresh")
        history = h.RecoveredChat(fresh, "Historical", source, (), "cast_pending", page_count=1)
        for attachment in original_records(fresh, source, original, OWNER):
            txn.put(attachment, None)
        txn.put(ScopeRecord(fresh, h.RECOVERED_CHAT_SCHEMA, h.recovered_chat_to_payload(history), OWNER), None)
        page_ref = TranscriptRef(fresh.campaign_id, fresh.chat_id, history.first_page)
        page = h.HistoryPage(page_ref, source.sha256, (h.HistoricalPost(0, None, "You", "user", "text", "Old"),))
        txn.put(ScopeRecord(page_ref, h.HISTORY_PAGE_SCHEMA, h.history_page_to_payload(page), OWNER), None)
        txn.commit(table.owner)
    baseline("verify")
    from textapi_fixtures import Device as Screen
    from test_recovered_future_cast import choices, control
    from scene_fixtures import MARA, WINIFRED
    from grimoire.core.authority import DIRECTOR
    with Screen(tmp_path / "v2") as screen:
        control(screen, WINIFRED, OWNER)
        control(screen, MARA, DIRECTOR)
        reviewed = screen("history.cast_preview", chat=str(legacy), bindings=choices(screen))
        assert screen("history.cast_apply", chat=str(legacy), **reviewed)["applied"]
        assert screen.api.quick.continue_chat(legacy, screen.table.owner).unfinished is None
    baseline("approved")
    phone = Device(tmp_path, PHONE)
    try:
        with Table(tmp_path / "v2") as desktop:
            identify(desktop.store, "desktop")
            key = new_pairing_key()
            pair(desktop.store, desktop.authority, PHONE, key, granted_by=OWNER)
            pair(phone.store, phone.authority, "desktop", key, granted_by=OWNER)
            with serving(phone) as server:
                report = transfer(desktop.store, desktop.authority, PHONE, server.address)
                assert report.status == "synced", report
    finally:
        phone.close()
    baseline("replica")
