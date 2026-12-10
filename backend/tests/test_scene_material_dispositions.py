"""Receipts keep the actionable reason for damaged or deferred members alongside working neighbors."""
import json
from import_fixtures import ARCHIVE, Env
from test_recovered_scene_import import IDENTITY
from v1_fixture import CAMPAIGN,write


def test_receipt_distinguishes_nonfunctional_evidence_from_readable_members(tmp_path):
    env = Env(tmp_path)
    write(env.v1,f"{CAMPAIGN}/responses.json",json.dumps({"scenes":{IDENTITY:{
        "responses":{"a"*32:{"id":"a"*32,"variants":42}},
        "rounds":{"paused":{"status":"paused"}}}}}))
    write(env.v1,f"{CAMPAIGN}/regex.json",json.dumps({"rules":[{"id":"good","pattern":"bell","replacement":"gate"},
            {"id":"bad","pattern":"x+","replacement":"q"}]}))
    env.rescan()
    plan=env.plan()
    rows={r["family"]:r for r in plan.review()["mapping"]["instruction_sources"]}
    assert rows["responses"]["limitations"]["unreadable_response"] == 1
    assert "tracker" in rows["responses"]["pending_consumers"]
    assert rows["campaign_regex"]["rule_issues"] == [{"id":"bad","reason":"unbounded_pattern"}]
    assert "responses.export" in rows["campaign_regex"]["consumers"]
    plan.apply()
    from grimoire.import_v1 import read_receipts
    receipt=read_receipts(env.store,ARCHIVE).mapping["instruction_sources"]
    assert next(r for r in receipt if r["family"]=="campaign_regex")["rule_issues"] == rows["campaign_regex"]["rule_issues"]
