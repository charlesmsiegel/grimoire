"""A V1 import apply survives every crash, I/O error and recovery crash (Sprint 026).

The first apply of the base V1 fixture writes one world's definitions, the campaign scope, its actors, the scene's chat,
the pictures and the receipt as one store transaction. Under the 006 fault harness, recovery
always yields either the empty library or the completed import, with no residue, recovering
again changes nothing, and the V1 source is never touched. The manifest is reviewed once,
against the harness's fixed root, so every run plans from the same reviewed file.
"""

from __future__ import annotations

import functools
import json
import tempfile
from pathlib import Path
from uuid import UUID

import pytest

from grimoire.import_v1 import Selection, plan_import
from grimoire.store import LibraryStore, ProcessLocker, paged_journal
from grimoire.testing import (
    CrashScenario, Invariant, Target, atomic_outcome, completes_after, explore_crashes, idempotent_recovery, no_residue,
)
from grimoire.testing.fileops import snapshot

from image_fixtures import handle
from import_fixtures import CAMPAIGN_ID, CLOCK, SALTMARCH, reviewed_manifest
from store_helpers import EXHAUSTIVE_RECOVERY, FAIL_RECOVERY, OWNER, drop_empty_dirs, explore_mode
from v1_fixture import build_library, tree_digest

LIB, V1 = "lib", "v1"
JOURNAL = Target("replace", target="lib/.txn/journal.json")
RESIDUE = no_residue("lib/.txn/*.new", "lib/.txn/journal.json")
#: One world and its campaign: snapshots and fault points scale with the tree, and Realm adds no new path.
SELECTION = Selection({"saltmarch": SALTMARCH}, {"the-drowned-ledger": CAMPAIGN_ID})


@functools.cache
def _template() -> tuple[tuple[str, bytes | None], ...]:
    """The empty destination, restored to identical bytes for each fault."""
    with tempfile.TemporaryDirectory() as folder:
        LibraryStore.create(Path(folder) / LIB).close()
        return tuple(snapshot(folder).items())


def _setup(ops, root):
    for key, data in _template():
        if data is None:
            ops.make_dirs(root / key)
        else:
            ops.write_bytes(root / key, data)


def scenario(home: Path):
    locker = ProcessLocker()
    # Receipts bind the physical V1 root. Replaying one import requires the same source even
    # when the fault harness wipes and restores the destination between crash points.
    source = build_library(home.parent / V1)
    before = tree_digest(source)

    @functools.cache
    def reviewed(root):
        return json.dumps(reviewed_manifest(source, root / LIB, home))

    def source_unchanged(outcome):
        return None if tree_digest(source) == before else "the frozen V1 tree changed"

    def apply(ops, root):
        manifest = json.loads(reviewed(root))
        with LibraryStore.open(root / LIB, ops=ops, locker=locker) as store:
            plan_import(store, source, manifest, handle=handle(), owner=OWNER, selection=SELECTION,
                        clock=lambda: CLOCK, home=home, environ={}).apply()

    def recover(ops, root):
        LibraryStore.open(root / LIB, ops=ops, locker=locker).close()

    return CrashScenario(
        name="v1 import apply", setup=_setup, action=apply, recover=recover,
        invariants=(atomic_outcome(), idempotent_recovery(), RESIDUE, completes_after(JOURNAL),
                    Invariant("unchanged V1 source", source_unchanged)),
        normalize=drop_empty_dirs)


#: ``crashes-before``, ``crashes-after`` and ``fails`` split ``errors`` (crash and I/O-error plans) in three
#: disjoint parts so none nears the 120 s watchdog on Windows (one crash pass took longer there);
#: recovery crashes run only with GRIMOIRE_EXHAUSTIVE_RECOVERY=1.
MODES = {
    "crashes-before": {**explore_mode("crashes"), "select": lambda op: {"before"}},
    "crashes-after": {**explore_mode("crashes"), "select": lambda op: {"after", "torn"}},
    "fails": {"errors": True, "select": lambda op: {"fail"}},
    "recovery-crashes": explore_mode("recovery-crashes"),
    FAIL_RECOVERY: explore_mode(FAIL_RECOVERY),
}


@pytest.fixture(autouse=True)
def same_publication_on_every_fault_replay(monkeypatch):
    # Replays compare journal names and bytes up to the selected fault point.
    monkeypatch.setattr(paged_journal, "uuid4", lambda: UUID(int=1))


def test_a_paged_import_recovers_after_journal_and_page_publication(tmp_path, monkeypatch):
    from grimoire.import_v1 import _receipts
    monkeypatch.setattr(_receipts, "_RECEIPT_BYTES", 8000)
    home = tmp_path / "home"
    home.mkdir()
    first_page = Target("replace", target="*/receipt-page/run-1-page-1/r1.json")

    def select(op):
        if JOURNAL.matches(op):
            return {"before", "after"}
        return {"after"} if first_page.matches(op) else set()

    report = explore_crashes(scenario(home), tmp_path / "work", select=select)
    report.assert_ok()
    assert any(first_page.matches(op) for op in report.runs[0].action_trace)
    assert report.points_explored >= 3


@pytest.mark.parametrize("mode", [
    "crashes-before", "crashes-after", "fails", *(pytest.param(mode, marks=EXHAUSTIVE_RECOVERY) for mode in ("recovery-crashes", FAIL_RECOVERY)),
])
def test_an_import_apply_survives_every_crash_error_and_recovery_crash(tmp_path, mode):
    home = tmp_path / "home"
    home.mkdir()
    report = explore_crashes(scenario(home), tmp_path / "work", **MODES[mode])
    report.assert_ok()
    assert report.points_explored > 20
    if mode in ("recovery-crashes", FAIL_RECOVERY):
        assert any(run.recover_trace for run in report.runs[1:])
