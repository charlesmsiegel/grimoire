"""The director's imported group editor grants no prompt or table access."""
from grimoire.app.appapi import AppApi
from scene_fixtures import MARA, SERAPHINE, V1_CHAT, say
from test_v1_group_state_release import ARGS, INHERITED, RAW
from test_v1_play_state_wire import library, prompts, scenario
from textapi_fixtures import Device


def test_group_text_is_kept_out_of_model_requests(tmp_path):
    root = library(tmp_path, **{INHERITED: RAW})
    with Device(root, [say("Mara waits."), say("Evening."), say("The tide rises.")]) as device:
        app = AppApi(device.api)
        group, = app.call("chronicle.group_states", ARGS)["groups"]
        state = app.call("chronicle.group_state", {**ARGS, "group": group["ref"]})
        assert state["secrets"] == "Synthetic secret canary."
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        device("post", chat=chat, text="Is anyone nearby?")
        device("generate", chat=chat, director=True, speakers=[str(MARA), str(SERAPHINE)])
        sent = prompts(device)
        assert len(sent) == 3 and all("Synthetic secret canary." not in prompt for prompt in sent)
