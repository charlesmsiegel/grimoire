"""Known gaps in V1 transfer must stay visible across approval and restart."""
import ast
import hashlib
import re

import pytest

from grimoire.import_v1 import ImportRefused, read_receipts
from grimoire.import_v1._plan import _report_of
from grimoire.import_v1.catalog import Catalog
from grimoire.reviewapi.api import _receipt_report_view, _v1_review_view
from image_fixtures import handle
from import_fixtures import ARCHIVE, Env
from store_helpers import OWNER
from test_v1_portrayal_release import REPO, tagged  # noqa: F401
from v1_fixture import CAMPAIGN, tree_digest, write


def test_fixed_filename_candidates_have_a_disposition(tagged):
    _, src = tagged
    candidates = set()
    for reader in (src / "grimoire").rglob("*.py"):
        for node in ast.walk(ast.parse(reader.read_bytes())):
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div) and isinstance(node.right, ast.Constant):
                name = node.right.value
                if isinstance(name, str) and re.fullmatch(r"[\w.-]+\.(?:json|md|txt|zip|jsonl|yaml|toml|py)", name):
                    candidates.add(name)
    assert {"plot.json", "world.md", "config.md"} <= candidates
    matrix = (REPO / "docs/V1_TRANSFER.md").read_text(encoding="utf-8")
    rows = [line.split("|") for line in matrix.splitlines() if line.startswith("| ")]
    documented = {name for row in rows if len(row) == 7 and all(col.strip() for col in row[1:-1])
                  for name in re.findall(r"`([\w.-]+)`", row[1])}
    assert not candidates - documented


def test_headless_whole_library_refreshes_global_evidence(tmp_path):
    env = Env(tmp_path)
    try:
        inputs = {"styles/fog.md", "pricing.json", "chores.json"}
        for path in inputs:
            write(env.v1, path, "{}")
        env.rescan()
        plan = env.plan()
        assert inputs <= plan.review()["file_coverage"].keys()
        assert plan.review()["findings"] == env.manifest["findings"]
        plan.apply()
        assert not env.plan().preview()
        (env.v1 / "pricing.json").unlink()
        env.rescan()
        assert "pricing.json" not in env.plan().review()["file_coverage"]
    finally:
        env.store.close()


def test_partial_selection_cannot_drop_unknown_evidence(tmp_path, monkeypatch):
    from grimoire.import_v1 import _plan

    env = Env(tmp_path)
    try:
        env.plan().apply()
        catalog = Catalog(env.store, home=env.home, environ={})
        scan = catalog.refresh(env.v1, ARCHIVE)

        def damaged(fields):
            coverage = {**fields["file_coverage"], "unknown": {"uses": "invalid"}}
            return _report_of({**fields, "file_coverage": coverage})

        monkeypatch.setattr(_plan, "_report_of", damaged)
        with pytest.raises(ImportRefused, match="Review the whole library"):
            catalog.plan(ARCHIVE, scan["generation"], {"worlds": ["saltmarch"]}, handle=handle(), owner=OWNER)
        assert env.plan().preview()
    finally:
        env.store.close()


def test_losses_survive_approval_and_stay_scoped(tmp_path):
    env = Env(tmp_path)
    files = {"styles/fog.md", "pricing.json", "chores.json", "worlds/saltmarch/tags.md",
             "worlds/saltmarch/calendar.json", *(CAMPAIGN + "/" + name + ".json" for name in (
                 "plot", "climate", "weather", "scene_ideas", "continuity", "sheet_baselines", "rolls", "proposals"))}
    for path in files:
        write(env.v1, path, "{}")
    before = tree_digest(env.v1)
    try:
        catalog = Catalog(env.store, home=env.home, environ={})

        def plan(**selection):
            scan = catalog.refresh(env.v1, ARCHIVE)
            return catalog.plan(ARCHIVE, scan["generation"], selection, handle=handle(), owner=OWNER)

        world = plan(worlds=["saltmarch"]).review()["file_coverage"]
        assert files.intersection(world) == {p for p in files if p.startswith("worlds/")}
        full = plan(whole_library=True)
        review = full.review()
        assert review["provider_calls"] == 0
        for path in files:
            row = review["file_coverage"][path]
            assert row["sha256"] == hashlib.sha256((env.v1 / path).read_bytes()).hexdigest()
            if path.endswith(("/plot.json", "/scene_ideas.json", "/continuity.json", "/sheet_baselines.json",
                              "/climate.json", "/weather.json")):
                assert [u["status"] for u in row["uses"]] == ["planned", "planned", "pending"]
            else:
                assert len(row["uses"]) == 1 and row["uses"][0]["status"] == "pending"
        assert {s["family"] for s in review["mapping"]["instruction_sources"]} >= {"roll_witness", "proposal_witness"}
        full.apply()
        receipt = read_receipts(env.store, ARCHIVE)
        assert receipt.report["file_coverage"] == review["file_coverage"]
        assert _receipt_report_view(receipt.report)["transfer"] == _v1_review_view(review)["transfer"]
        repeat = plan(whole_library=True)
        assert not repeat.preview()
        assert tree_digest(env.v1) == before
        plot = CAMPAIGN + "/plot.json"
        write(env.v1, plot, "{")
        assert plan(worlds=["saltmarch"]).review()["file_coverage"][plot] == review["file_coverage"][plot]
        assert plan(whole_library=True).review()["file_coverage"][plot]["sha256"] == hashlib.sha256(b"{").hexdigest()
        (env.v1 / plot).unlink()
        assert plot not in plan(whole_library=True).review()["file_coverage"]
    finally:
        env.store.close()


@pytest.mark.parametrize("details", [
    {"findings": [{"severity": "info"}] * 1000 + [{"severity": "warning", "paths": ["plot.json"]}]},
    {"outcomes": {**{str(i): "write" for i in range(1000)}, "local": "kept"}},
    {"manifest_unresolved": [{"path": "plot.json"}]}, {"skipped": ["unresolved"]},
    {"flags": [{"code": "link_not_carried"}]},
    {"mapping": {"instruction_sources": [{"path": "rolls.json", "pending_consumers": ["campaign_state"]}]}},
    {"file_coverage": {"journal.json": {"sha256": "f" * 64,
                                        "uses": [{"operation": "undo_journal_change", "status": "pending"}]}}},
])
def test_partial_in_preview_and_saved_report_even_after_truncation(details):
    saved = _report_of({**details, "run_mapping": details.get("mapping", {})})
    preview = _v1_review_view(details)["transfer"]
    assert preview["partial"]
    assert _receipt_report_view(saved)["transfer"] == preview
    if "outcomes" in details:
        assert preview["exceptions"]["rows"] == [{"path": "local", "outcome": "kept"}]


def test_informational_rows_and_unreadable_receipts():
    prior = {"config.md": {"sha256": "e" * 64, "uses": [
        {"operation": "read_response_lengths", "status": "excluded", "reason": "response_length_no_opinion"}]}}
    assert _report_of({"file_coverage": prior})["file_coverage"] == prior
    mixed = _report_of({"file_coverage": {**prior, "unknown": {"sha256": None, "uses": [{}]}}})
    assert mixed["file_coverage"] == prior and "file_coverage" in mixed["unreadable"]
    assert not _v1_review_view({"flags": [{"code": "ids_derived"}], "findings": [{"severity": "info"}]})["transfer"]["partial"]
    saved = _report_of({"outcomes": 2, "findings": [42], "file_coverage": "bad"})
    assert {"outcomes", "findings", "file_coverage"} <= set(saved["unreadable"])
    assert _receipt_report_view(saved)["transfer"]["partial"]
