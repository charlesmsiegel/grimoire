"""The owner can audit authored transfers after disconnecting the synthetic V1 source."""
import pytest

from grimoire.app.appapi import AppApi
from grimoire.textapi import ApiRefused
from import_fixtures import ARCHIVE, CAMPAIGN_ID, Env
from textapi_fixtures import Device
from v1_fixture import CAMPAIGN, write


def test_campaign_and_receipt_distinguish_authored_transfer_from_play(tmp_path):
    env = Env(tmp_path)
    path = f"{CAMPAIGN}/locations/blue-cove.md"
    write(env.v1, path, "---\nname: Blue Cove\nsecrecy: gm-only\n---\nA red star.\n")
    env.rescan()
    env.plan().apply()
    root = env.store.root
    env.store.close()
    env.v1.rename(tmp_path / "offline")
    with Device(root) as device:
        app = AppApi(device.api)
        for audience in ("table", None):
            with pytest.raises(ApiRefused) as caught:
                app.call("campaign.authored_records", {"campaign": CAMPAIGN_ID, "audience": audience})
            assert caught.value.reason == "director_required"
        args = {"campaign": CAMPAIGN_ID, "audience": "director"}
        rows = app.call("campaign.authored_records", {**args, "q": "blue cove", "limit": 1})
        assert rows["total"] == 1
        row, = rows["records"]
        assert row["name"] == "Blue Cove" and not row["inherited"]
        assert app.call("campaign.authored_records", {**args, "q": "blue cove", "offset": 1})["records"] == []
        report = app.call("imports.v1_receipts", {"archive_id": ARCHIVE})["report"]
        legacy = f"v1:{ARCHIVE}:{path}"
        assert {r["ref"] for r in report["authored_records"]["rows"] if r["legacy_id"] == legacy} == {row["ref"]}
        assert any(r["legacy_id"] == legacy for r in report["authored_play_pending"]["rows"])
        assert not any(r.get("legacy_id") == legacy for r in report["not_imported"]["rows"])


def test_multiple_gates_have_one_authored_outcome_and_unmapped_files_remain_visible():
    from grimoire.reviewapi.api import _v1_review_view

    records = [{"legacy_id": "mapped", "ref": "world:harbor/scenario/cove@r1"}]
    rows = [{"legacy_id": "mapped", "reason": "authored_runtime_pending", "gates": ["present"]},
            {"legacy_id": "mapped", "reason": "authored_runtime_pending", "gates": ["plot exclusion"]},
            {"legacy_id": "declined", "reason": "authored_runtime_pending", "gates": ["present"]}]
    review = _v1_review_view({"mapping": {"records": records}, "not_imported": rows})
    assert review["authored_play_pending"]["total"] == 1
    assert review["authored_play_pending"]["rows"][0]["gates"] == ["present", "plot exclusion"]
    assert review["not_imported"]["rows"] == rows[-1:]
