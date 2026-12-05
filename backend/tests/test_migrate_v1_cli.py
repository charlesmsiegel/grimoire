"""``python -m grimoire.migrate_v1 scan``: exit codes, report publication and refusals."""

import json
import os
import stat
import sys
from io import StringIO
from threading import Event

import pytest

from grimoire.migrate_v1 import Options, open_verified, scan
from grimoire.migrate_v1 import __main__ as cli
from v1_fixture import build_library, tree_digest


@pytest.fixture
def home(tmp_path):
    h = tmp_path / "h"
    h.mkdir()
    return h


@pytest.fixture
def library(tmp_path):
    return build_library(tmp_path / "v1")


def main(home, *args):
    return cli.main(["scan", *args], environ={}, home=home)


def scan_args(library, tmp_path, *extra):
    return ["--source", str(library), "--archive-id", "fixture", "--destination", str(tmp_path / "v2"), *extra]


def test_a_dry_run_prints_a_summary_and_writes_nothing(library, home, tmp_path, capsys):
    before = sorted(p.name for p in tmp_path.iterdir())
    assert main(home, *scan_args(library, tmp_path)) == 0
    assert "status: ready_for_review" in capsys.readouterr().out
    assert sorted(p.name for p in tmp_path.iterdir()) == before


def test_the_report_is_written_privately_beside_the_source(library, home, tmp_path):
    report = tmp_path / "inventory.json"
    assert main(home, *scan_args(library, tmp_path, "--report", str(report))) == 0
    manifest = json.loads(report.read_text(encoding="ascii"))
    assert manifest["status"] == "ready_for_review"
    if os.name == "posix":
        assert stat.S_IMODE(report.stat().st_mode) == 0o600
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]


def test_an_existing_report_needs_overwrite(library, home, tmp_path):
    report = tmp_path / "inventory.json"
    report.write_text("keep", encoding="utf-8")
    assert main(home, *scan_args(library, tmp_path, "--report", str(report))) == 2
    assert report.read_text(encoding="utf-8") == "keep"
    assert main(home, *scan_args(library, tmp_path, "--report", str(report), "--overwrite")) == 0
    assert json.loads(report.read_text(encoding="ascii"))["archive_id"] == "fixture"


@pytest.mark.parametrize("where", ["source", "destination", "directory"])
def test_f6_refused_report_locations(library, home, tmp_path, where):
    (tmp_path / "v2").mkdir()
    report = {"source": library / "r.json", "destination": tmp_path / "v2" / "r.json",
              "directory": tmp_path}[where]
    before = tree_digest(library)
    assert main(home, *scan_args(library, tmp_path, "--report", str(report), "--overwrite")) == 2
    assert tree_digest(library) == before
    assert list((tmp_path / "v2").iterdir()) == []


def test_f6_a_report_inside_the_default_v1_home_is_refused(library, home, tmp_path):
    (home / ".grimoire" / "worlds").mkdir(parents=True)
    report = home / ".grimoire" / "report.json"
    assert main(home, *scan_args(library, tmp_path, "--report", str(report))) == 2
    assert not report.exists()


def test_f5_the_source_is_required_and_must_be_distinct(library, home, tmp_path, capsys):
    with pytest.raises(SystemExit) as error:
        main(home, "--archive-id", "fixture")
    assert error.value.code == 2
    assert main(home, "--source", str(library), "--archive-id", "fixture", "--destination", str(library)) == 3
    assert main(home, "--source", str(library), "--archive-id", "fixture",
                "--destination", str(library / "worlds" / "v2")) == 3
    (home / ".grimoire" / "worlds").mkdir(parents=True)
    assert main(home, "--source", str(library), "--archive-id", "fixture",
                "--destination", str(home / ".grimoire")) == 3
    assert not (library / "worlds" / "v2").exists()


@pytest.mark.parametrize("archive", ["Upper", "", "a b", "v1:x"])
def test_the_archive_id_follows_the_identity_grammar(library, home, tmp_path, archive):
    args = ["--source", str(library), "--archive-id", archive, "--destination", str(tmp_path / "v2")]
    assert main(home, *args) == 2


def test_f8_not_a_library(home, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    assert main(home, "--source", str(other), "--archive-id", "x", "--destination", str(tmp_path / "v2")) == 2


def test_a_blocked_inventory_exits_4_and_still_writes_its_report(library, home, tmp_path, capsys):
    (library / "config.md").write_text("---\ninference_format: 9\n---\n", encoding="utf-8")
    report = tmp_path / "inventory.json"
    assert main(home, *scan_args(library, tmp_path, "--report", str(report))) == 4
    assert json.loads(report.read_text(encoding="ascii"))["status"] == "blocked"
    assert capsys.readouterr().err.rstrip().endswith("] blocked")


def test_f7_a_live_source_exits_5_without_a_report(library, home, tmp_path, monkeypatch, capsys):
    from grimoire.migrate_v1 import _fs
    original = _fs.Snapshot.verify_unchanged

    def edit_then_verify(self):
        (library / "worlds" / "saltmarch" / "world.md").write_text("---\nname: Live\n---\n", encoding="utf-8")
        original(self)
    monkeypatch.setattr(_fs.Snapshot, "verify_unchanged", edit_then_verify)
    report = tmp_path / "inventory.json"
    assert main(home, *scan_args(library, tmp_path, "--report", str(report))) == 5
    assert not report.exists()
    err = capsys.readouterr().err
    assert "the source changed during the scan" in err
    assert err.rstrip().endswith("] refused")


@pytest.mark.parametrize("overwrite", [False, True])
def test_a_failed_publication_leaves_no_partial_report(library, home, tmp_path, monkeypatch, overwrite):
    def broken(*args, **kwargs):
        raise OSError(28, "No space left on device")
    for name in ("replace", "link", "rename"):
        monkeypatch.setattr(os, name, broken)
    report = tmp_path / "inventory.json"
    extra = ["--overwrite"] if overwrite else []
    assert main(home, *scan_args(library, tmp_path, "--report", str(report), *extra)) == 2
    assert not report.exists()
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]


def test_counts_summary_names_nothing(library, home, tmp_path, capsys):
    assert main(home, *scan_args(library, tmp_path, "--summary", "counts")) == 0
    out = capsys.readouterr().out
    assert "saltmarch" not in out and str(tmp_path) not in out


def test_scan_progress_lists_the_work_once_per_pass_without_exposing_the_library(home, tmp_path, capsys):
    library = tmp_path / "private-archive"
    (library / "worlds").mkdir(parents=True)
    for number in range(64):
        (library / f"synthetic-secret-{number}.txt").write_bytes(b"synthetic-secret-body")
    report = tmp_path / "report.json"
    assert main(home, *scan_args(library, tmp_path, "--summary", "counts", "--report", str(report))) == 0
    out, err = capsys.readouterr()
    assert "ready_for_review" in out and "[#" not in out
    assert len(json.loads(report.read_bytes())["entries"]) == 65
    events = [line.partition("] ")[2] for line in err.splitlines() if "still running" not in line]
    assert events == [
        "received",
        "reading and hashing V1 snapshot (0 entries)",
        "reading and hashing V1 snapshot (65 entries)",
        "reading V1 records, campaigns and scenes",
        "reading V1 media",
        "resolving V1 identities",
        "verifying V1 snapshot (0 entries)",
        "verifying V1 snapshot (65 entries)",
        "writing V1 inventory report",
        "preparing V1 inventory summary",
        "completed",
    ]
    assert all(private not in err for private in ("synthetic-secret", "private-archive", "fixture", str(tmp_path)))


def test_slow_walk_heartbeats_show_entries_processed_in_both_passes(home, tmp_path, monkeypatch):
    from grimoire import progress

    library = tmp_path / "v1"
    (library / "worlds").mkdir(parents=True)
    (library / "a.txt").write_bytes(b"a")
    (library / "b.txt").write_bytes(b"b")
    samples = {"reading and hashing V1 snapshot": Event(), "verifying V1 snapshot": Event()}
    passes = iter(samples.values())

    class Terminal(StringIO):
        def write(self, text):
            written = super().write(text)
            if "still running" in text and "(2 entries)" in text:
                for label, observed in samples.items():
                    if label in text:
                        observed.set()
            return written

    def hold_walk(path, operation):
        if (path, operation) == ("worlds", "stat"):
            assert next(passes).wait(timeout=2), "waiting for a heartbeat after the first two entries"

    terminal = Terminal()
    monkeypatch.setattr(sys, "stderr", terminal)
    monkeypatch.setattr(progress, "HEARTBEAT_SECONDS", 0.025)
    with progress.command("scan"):
        scan(library, archive_id="fixture", destination=tmp_path / "v2", home=home,
             _options=Options(fail=hold_walk))


def test_direct_scan_and_verified_source_are_silent(library, home, tmp_path, capsys):
    destination = tmp_path / "v2"
    manifest = scan(library, archive_id="fixture", destination=destination, home=home).manifest
    with open_verified(library, manifest, destination=destination, home=home):
        pass
    assert capsys.readouterr() == ("", "")


def test_a_report_created_at_the_last_moment_is_not_replaced(library, home, tmp_path, monkeypatch):
    from grimoire.migrate_v1 import _report
    report = tmp_path / "inventory.json"
    real_link = os.link

    def racing_link(*args, **kwargs):
        report.write_text("someone else's", encoding="utf-8")
        return real_link(*args, **kwargs)
    monkeypatch.setattr(_report.os, "link", racing_link)
    if os.name == "nt":
        pytest.skip("Windows publishes with a rename that already refuses an existing name")
    assert main(home, *scan_args(library, tmp_path, "--report", str(report))) == 2
    assert report.read_text(encoding="utf-8") == "someone else's"
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]


def test_a_report_that_appears_during_the_scan_is_not_replaced(library, home, tmp_path, monkeypatch):
    from grimoire.migrate_v1 import _report
    report = tmp_path / "inventory.json"
    original = _report.write_report

    def racing(target, data, parent, *, overwrite):
        report.write_text("someone else's", encoding="utf-8")
        original(target, data, parent, overwrite=overwrite)
    monkeypatch.setattr(cli, "write_report", racing)
    monkeypatch.setattr(cli, "check_report_destination", lambda *a, **k: report)
    assert main(home, *scan_args(library, tmp_path, "--report", str(report))) == 2
    assert report.read_text(encoding="utf-8") == "someone else's"


def test_a_relative_report_path_is_taken_from_the_working_directory(library, home, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert main(home, *scan_args(library, tmp_path, "--report", "inventory.json")) == 0
    assert (tmp_path / "inventory.json").exists()
