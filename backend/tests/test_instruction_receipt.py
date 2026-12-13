"""The reviewed and saved report describes only the verified native consumers that can open their source."""
import json
import pytest

from grimoire.import_v1 import read_receipts
from import_fixtures import ARCHIVE, Env
from test_v1_history_knowledge_release import KNOWLEDGE_FILE, document, statement
from v1_fixture import CAMPAIGN, SID, write


@pytest.mark.parametrize("notes, consumed", [
    ({"campaign": {"text": "Keep the scene quiet."}, "characters": {"characters:mara": {"text": "Silence."}}}, True),
    ({"scenes": {"unrelated-identity": {"text": "Unbound."}}}, False),
    ({"characters": "malformed"}, False),
])
def test_verified_steering_and_standing_losses_match_their_exact_native_readers(tmp_path, notes, consumed):
    env = Env(tmp_path)
    steering = f"{CAMPAIGN}/scenes/{SID}.steering.json"
    authors = f"{CAMPAIGN}/authors_notes.json"
    orphan = f"{CAMPAIGN}/scenes/other.steering.json"
    write(env.v1, steering, json.dumps({"v": 1, "entries": [{"text": "Check the window."}]}))
    write(env.v1, orphan, json.dumps({"v": 1, "entries": [{"text": "Elsewhere."}]}))
    write(env.v1, authors, json.dumps(notes))
    write(env.v1, KNOWLEDGE_FILE, document(statement()))
    env.rescan()
    assert {authors, steering, orphan} <= {row["path"] for row in env.manifest["losses"]}
    plan = env.plan()
    env.v1.rename(tmp_path / "offline")
    plan.apply()
    for data in (plan.review(), read_receipts(env.store, ARCHIVE).report):
        remaining = {row["path"] for row in data["losses"]}
        assert steering not in remaining
        assert (authors not in remaining) is consumed
        assert orphan in remaining
        rows = {r["path"]: r for r in data["mapping"]["instruction_sources"]} if "mapping" in data else read_receipts(env.store, ARCHIVE).mapping["instruction_sources"]
        if isinstance(rows, dict):
            assert rows[steering]["consumers"] == ["scene.end_review", "steering.read", "steering.save"]
    env.store.close()
