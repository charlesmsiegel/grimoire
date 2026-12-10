"""Execute the prior recovered-history release against an enhanced chat and a usable control."""
import json
import os
from pathlib import Path
import subprocess
import sys
import pytest
from grimoire.core.identity import ChatRef
from scene_fixtures import card_library
from test_recovered_scene_import import CHAT
from test_variant_frozen_generation import replay_scene


STANDALONE_HISTORY = "9ee84ed914a8072cc07aa2f8394e98b2fd8be09d"
INTEGRATED_HISTORY = "2f79b2a405030ff23abc6b810784671f3ecd971c"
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
