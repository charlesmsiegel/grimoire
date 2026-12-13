"""Execute the prior recovered-history release against an enhanced chat and a usable control."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from grimoire.chats import SCOPE_SCHEMA, PlayScope, scope_to_payload
from grimoire.chats.schemas import knowledge_protected
from grimoire.core.identity import ChatRef, ScopeRef
from grimoire.import_v1 import plan_import
from grimoire.scenetransfer import LEAVE, SceneTransfer, TransferRefused
from grimoire.store import ScopeRecord, StaleWrite
from grimoire.testing.fileops import snapshot
from import_fixtures import CLOCK, reviewed_manifest
from scene_fixtures import card_library
from store_helpers import OWNER
from test_recovered_scene_import import CHAT, IDENTITY
from test_variant_frozen_generation import replay_scene
from test_v1_history_knowledge_release import KNOWLEDGE_FILE, document, statement
from textapi_fixtures import Device
from v1_fixture import write


STANDALONE_HISTORY = "9ee84ed914a8072cc07aa2f8394e98b2fd8be09d"
INTEGRATED_HISTORY = "2f79b2a405030ff23abc6b810784671f3ecd971c"
PRECEDING_V2 = "afca6660803f0c3d9b32f1f3491313fa1362bfc1"
PROBE = """
import json, sys
from pathlib import Path
import pytest
from grimoire import __file__ as loaded
from grimoire.chats import ChatCodecError
from grimoire.core.identity import ChatRef
from grimoire.quickstart import QuickStartRefused
from scene_fixtures import Table
from test_quickstart import quick
assert 'previous.zip' in loaded
root, control, source, regular = sys.argv[1:]
with Table(Path(root)) as app:
    chat = ChatRef.parse(source)
    with pytest.raises(ChatCodecError) as refused:
        quick(app).chats.open_chat(chat)
    assert refused.value.reason == 'unsupported_schema'
    with pytest.raises(QuickStartRefused):
        quick(app).continue_chat(chat, app.owner)
    assert not app.harness.prompts()
    assert not app.store.campaign_turns(chat.campaign_id).records
with Table(Path(control)) as app:
    chat = ChatRef.parse(regular)
    assert quick(app).continue_chat(chat, app.owner).unfinished is None
    app.runner.post(chat,app.owner,"The counterweight moves.")
    assert app.store.campaign_turns(chat.campaign_id).records
"""


@pytest.mark.parametrize("previous", [STANDALONE_HISTORY, INTEGRATED_HISTORY], ids=["standalone", "integrated"])
def test_prior_release_refuses_enhanced_history_without_harming_a_control(tmp_path, previous):
    repo = Path(__file__).resolve().parents[2]
    if subprocess.run(["git","cat-file","-e",previous+"^{commit}"], cwd=repo, capture_output=True).returncode:
        if previous == INTEGRATED_HISTORY and os.environ.get("GRIMOIRE_REQUIRE_RELEASED_READER") == "1":
            pytest.fail("The preceding integrated V2 reader is required for this compatibility check")
        pytest.skip("The previous V2 release object is unavailable in this shallow checkout")
    source, _ = replay_scene(tmp_path, [])
    folder = source.api.store.root
    source.close()
    other = tmp_path / "control"
    other.mkdir()
    control, regular, _ = card_library(other)
    zipped = tmp_path / "previous.zip"
    subprocess.run(["git","archive","--format=zip","-o",str(zipped),previous,"backend/src","backend/tests"],
                   cwd=repo,check=True)
    modules = [str(zipped / "backend" / name) for name in ("src","tests")]
    modules.extend(p for p in sys.path if p and Path(p).name == "site-packages")
    subprocess.run([sys.executable,"-S","-c",PROBE,str(folder),str(control),str(CHAT),str(regular)],
                   cwd=tmp_path,env={**os.environ,"PYTHONPATH":os.pathsep.join(modules)},check=True)


def test_played_response_choice_upgrade_refuses_the_preceding_v2_reader(tmp_path):
    repo = Path(__file__).resolve().parents[2]
    if subprocess.run(["git", "cat-file", "-e", PRECEDING_V2 + "^{commit}"], cwd=repo, capture_output=True).returncode:
        if os.environ.get("GRIMOIRE_REQUIRE_RELEASED_READER") == "1":
            pytest.fail("The preceding V2 reader is required for this compatibility check")
        pytest.skip("The preceding V2 commit is unavailable in this shallow checkout")
    zipped = tmp_path / "previous.zip"
    subprocess.run(["git", "archive", "--format=zip", "-o", str(zipped), PRECEDING_V2, "backend/src", "backend/tests"],
                   cwd=repo, check=True)
    modules = [str(zipped / "backend" / name) for name in ("src", "tests")]
    modules.extend(p for p in sys.path if p and Path(p).name == "site-packages")
    previous_env = {**os.environ, "PYTHONPATH": os.pathsep.join(modules)}
    prepare = """
import sys
from pathlib import Path
from grimoire import __file__ as loaded
from scene_fixtures import say
from test_recovered_scene_import import CHAT
from test_variant_frozen_generation import replay_scene
assert 'previous.zip' in loaded
device, _ = replay_scene(Path(sys.argv[1]), [say("A lantern moves.")])
with device:
    chat = str(CHAT)
    device('continue', chat=chat)
    device('post', chat=chat, text='What happened?')
    generated = device('generate', chat=chat)
    device('keep', chat=chat, take=1, turn=generated['state']['open_turn'])
    assert device.api.store.campaign_turns(CHAT.campaign_id).records
"""
    probe = """
import sys
from pathlib import Path
import pytest
from grimoire import __file__ as loaded
from grimoire.chats import ChatCodecError
from grimoire.core.identity import ChatRef
from grimoire.quickstart import QuickStartRefused
from scene_fixtures import Table
from test_quickstart import quick
assert 'previous.zip' in loaded
root, raw_chat = sys.argv[1:]
with Table(Path(root)) as app:
    chat = ChatRef.parse(raw_chat)
    with pytest.raises(ChatCodecError) as refused:
        quick(app).chats.open_chat(chat)
    assert refused.value.reason == 'unsupported_schema'
    with pytest.raises(QuickStartRefused):
        quick(app).continue_chat(chat, app.owner)
    assert not app.harness.prompts()
"""
    subprocess.run([sys.executable, "-S", "-c", prepare, str(tmp_path)],
                   cwd=tmp_path, env=previous_env, check=True)
    folder, group = tmp_path / "v2", "a" * 32
    with Device(folder) as screen:
        store = screen.api.store
        chat = str(CHAT)
        response = screen("responses.compare", chat=chat, group=group)
        target = ScopeRef("other-campaign")
        tx = store.transaction()
        tx.put(ScopeRecord(target, SCOPE_SCHEMA, scope_to_payload(PlayScope(target, CLOCK, "Other campaign")), OWNER), None)
        tx.commit(screen.table.owner)
        transfer = SceneTransfer(store, screen.table.owner, clock=lambda: CLOCK,
                                 new_id=lambda kind: "copy-" + kind, owner=OWNER)
        scan = transfer.scan(CHAT, target)
        assert not scan.history_problems
        choices = {member.actor: LEAVE for member in scan.cast}
        copy = transfer.plan(CHAT, target, cast=choices)
        before = snapshot(folder / "campaigns" / CHAT.campaign_id)
        assert store.campaign_turns(CHAT.campaign_id).records

        source = tmp_path / "v1"
        (tmp_path / "offline").rename(source)
        write(source, KNOWLEDGE_FILE, document(statement("*", key="r-" + group, scene=IDENTITY)))
        manifest = reviewed_manifest(source, folder, tmp_path / "home")
        plan = plan_import(store, source, manifest, handle=screen.table.owner, owner=OWNER,
                           home=tmp_path / "home", environ={})
        source.rename(tmp_path / "offline")
        plan.apply()

        assert knowledge_protected(store.read(CHAT).record.schema)
        assert screen("responses.compare", chat=chat, group=group)["active"] == response["active"]
        with pytest.raises(StaleWrite):
            copy.commit()
        assert any(code == "history_visibility" for code, _ in transfer.scan(CHAT, target).history_problems)
        with pytest.raises(TransferRefused) as refused:
            transfer.plan(CHAT, target, cast=choices)
        assert refused.value.reason == "history_incomplete"
        after = snapshot(folder / "campaigns" / CHAT.campaign_id)
        changed = [path for path in before if before[path] != after.get(path)]
        assert changed == [f"chats/{CHAT.chat_id}.json"]
    subprocess.run([sys.executable, "-S", "-c", probe, str(folder), str(CHAT)],
                   cwd=tmp_path, env=previous_env, check=True)
