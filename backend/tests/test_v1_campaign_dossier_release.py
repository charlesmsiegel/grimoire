"""Compare the off-scene roster to the released reader on an isolated library."""
import json

from grimoire.import_v1.campaign_dossiers import offstage
from import_fixtures import CAMPAIGN_ID, Env
from scene_fixtures import V1_CHAT, secure
from store_helpers import OWNER
from test_v1_portrayal_release import run_tagged, tagged  # noqa: F401
from textapi_fixtures import Device
from v1_fixture import CAMPAIGN, SID, frontmatter, write


def test_offstage_dossier_scope_and_order_match_the_tagged_directory(tagged, tmp_path):
    env = Env(tmp_path)
    for actor, text in (("mara", "On stage."), ("seraphine", "At the lighthouse.")):
        write(env.v1, f"{CAMPAIGN}/characters/{actor}/dossier.md", text)
    write(env.v1, f"{CAMPAIGN}/characters/seraphine/character.md",
          frontmatter([("name", "Lighthouse Keeper"), ("default_version", "default")]))
    path = f"{CAMPAIGN}/appearances.json"
    roster = json.loads((env.v1 / path).read_text(encoding="utf-8"))
    roster["characters/seraphine"].update(scenes=["elsewhere"], presence={})
    write(env.v1, path, json.dumps(roster))
    write(env.v1, f"{CAMPAIGN}/pcs/winifred/dossier.md", "Private PC note.")
    expected = run_tagged(tagged, env, """
import json, sys
from pathlib import Path
from grimoire.store.context.cast import _cast_directory_data
root = Path(sys.argv[1]) / 'campaigns' / sys.argv[2]
print(json.dumps(_cast_directory_data(root, sys.argv[2], """ + repr(SID) + """)[0]))
""")
    assert expected == [{"name": "Lighthouse Keeper", "ref": "characters:seraphine", "dossier": "At the lighthouse."}]
    env.rescan()
    env.plan().apply()
    root = env.store.root
    env.store.close()
    env.v1.rename(tmp_path / "offline")
    secure(root)
    with Device(root) as device:
        scene = device.table.runner.open(V1_CHAT)
        assert scene.chat.campaign_id == CAMPAIGN_ID
        assert offstage(device.table.store, OWNER, scene) == expected
