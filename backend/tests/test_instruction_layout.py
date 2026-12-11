"""A reviewed layout orders the native sections; its inspector labels stay out of provider messages."""
import json
import pytest
from import_fixtures import Env
from scene_fixtures import MARA, say, secure
from test_recovered_scene_import import CHAT, SCENE, IDENTITY
from textapi_fixtures import Device
from v1_fixture import CAMPAIGN, frontmatter, write


@pytest.mark.parametrize("enabled", [True, False])
def test_layout_toggle_applies_to_real_wire_without_transferring_device_settings(tmp_path, enabled):
    env = Env(tmp_path)
    write(env.v1, "config.md", frontmatter([("inference_format","2"), ("inference_retired","1"),
        ("prompt_layout_enabled", "on" if enabled else "off"), ("device_secret", "synthetic-config-only")]))
    write(env.v1, "prompt_layout.json", json.dumps({"sections":[{"id":"scene_focus","label":"My focus"},
        {"id":"world_default_prompt","enabled":False},{"id":"campaign_default_prompt","enabled":True}]}))
    write(env.v1, SCENE, frontmatter([("identity",IDENTITY),("focus","Local focus.")], "**You:** Hello.\n\n**Mara:** Hello.\n"))
    write(env.v1, "worlds/saltmarch/default_prompt.md", "World prose.")
    write(env.v1, f"{CAMPAIGN}/default_prompt.md", "Campaign prose.")
    env.rescan()
    plan = env.plan()
    assert all(b"synthetic-config-only" not in data for data in plan.preview().values())
    env.v1.rename(tmp_path / "offline")
    plan.apply()
    dest = env.store.root
    env.store.close()
    secure(dest)
    with Device(dest,[say("A bell.")]) as screen:
        args = {"chat":str(CHAT)}
        layout = screen("instructions.read", **args)["layout"]
        assert layout["enabled"] is enabled
        if enabled:
            assert layout["sections"][0] == {"level":"focus","label":"My focus","enabled":True}
        screen("continue", **args)
        screen("generate", **args, speakers=[str(MARA)])
        wire = json.loads(screen.table.harness.transport.sends[0].body)["messages"][0]["content"]
        if enabled:
            assert "World prose." not in wire
            assert wire.index("Local focus.") < wire.index("Campaign prose.")
        else:
            assert wire.index("World prose.") < wire.index("Campaign prose.") < wire.index("Local focus.")
        assert "synthetic-config-only" not in wire and "My focus" not in wire
