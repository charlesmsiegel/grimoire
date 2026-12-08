"""Imported testimony reaches an actor only inside an attested V1 presence interval."""
import json

from grimoire.core.identity import InstanceRef
from grimoire.effective import chat_snapshot
from grimoire.play.history import chat_history, chat_transcript, history_pages, imported_cast
from grimoire.scene import heard_for
from grimoire.scenetransfer.history import page_items
from import_fixtures import CAMPAIGN_ID, Env
from scene_fixtures import V1_CHAT
from v1_fixture import CAMPAIGN, SID, write


def test_confirmed_original_actor_hears_only_ordinary_present_lines(tmp_path):
    env = Env(tmp_path)
    ledger = json.loads((env.v1 / CAMPAIGN / "appearances.json").read_bytes())
    ledger["characters/mara"]["presence"] = {SID: [{"start": 1, "end": 2}]}
    write(env.v1, f"{CAMPAIGN}/appearances.json", json.dumps(ledger))
    scene_file = f"{CAMPAIGN}/scenes/{SID}.md"
    original = (env.v1 / scene_file).read_text(encoding="utf-8")
    preamble = original.split("---", 2)[:2]
    body = ("**You:** BEFORE-ARRIVAL\n\n**You:** IN-THE-ROOM\n\n**You:** AFTER-DEPARTURE"
            '\n\n**You:** <!-- grimoire-response {"excluded":"t"} -->\nEXCLUDED'
            "\n\n**\u2063Note:** DIRECTOR-ONLY\n\n**\u2063Roll:** SYSTEM-ROLL")
    write(env.v1, scene_file, "---".join(preamble) + "---\n\n" + body)
    env.rescan()
    env.plan().apply()
    captured = chat_snapshot(env.store.load(), V1_CHAT)
    record, snapshot = captured.chat, captured.snapshot
    before, problems = chat_history(env.store, V1_CHAT, record, snapshot)
    assert not problems and before is not None
    actor = next(a for a in imported_cast(record) if a.instance_id == "mara")
    lines = heard_for((), actor, {}, before=before)
    assert [(line.speaker, line.text) for line in lines] == [("You", "IN-THE-ROOM")]
    assert not heard_for((), InstanceRef(CAMPAIGN_ID, "character", "late"), {}, before=before)
    human, problems = chat_transcript(env.store, V1_CHAT, record, snapshot)
    assert not problems and ("You", "BEFORE-ARRIVAL") in human
    assert all(word not in str(before.table) for word in ("EXCLUDED", "DIRECTOR-ONLY", "SYSTEM-ROLL"))
    pages, problems = history_pages(env.store, V1_CHAT)
    assert not problems
    copies = page_items(V1_CHAT, pages, imported_cast(record), {}, None)
    assert all(word not in str(copies) for word in ("DIRECTOR-ONLY", "SYSTEM-ROLL", "EXCLUDED"))
    by_text = {item.post.text: item for item in copies}
    assert actor in by_text["IN-THE-ROOM"].heard_by
    assert actor not in by_text["BEFORE-ARRIVAL"].heard_by
    env.store.close()
