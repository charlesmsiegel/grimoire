"""The terminal observes an operation without owning its lifetime or result."""

import io
import threading

import pytest

from grimoire import progress


class Console(io.StringIO):
    def __init__(self):
        super().__init__()
        self.flushed = []
        self.updated = threading.Event()

    def flush(self):
        self.flushed.append(self.getvalue().splitlines()[-1])
        if "still running" in self.flushed[-1] and "17 entries" in self.flushed[-1]:
            self.updated.set()


def test_live_progress_is_flushed_and_counts_are_sampled(monkeypatch):
    console = Console()
    monkeypatch.setattr(progress.sys, "stderr", console)
    monkeypatch.setattr(progress, "HEARTBEAT_SECONDS", 0.025)
    with progress.command("scan"):
        assert console.flushed[-1].endswith("received")
        progress.phase("Reading V1 inventory")
        for entries in range(18):
            progress.count(entries, "entries")
        assert console.updated.wait(3)
        progress.phase("Scan ready", 17, "entries")
    assert any("still running" in line and "Reading V1 inventory (17 entries)" in line for line in console.flushed)
    assert console.flushed[-1].endswith("completed")
    assert len({line.split()[0] for line in console.flushed}) == 1
    assert all("+" in line and "s]" in line for line in console.flushed)
    milestones = [line.partition("] ")[2] for line in console.flushed if "still running" not in line]
    assert milestones == ["received", "Reading V1 inventory", "Scan ready (17 entries)", "completed"]
    progress.phase("Outside command")
    assert progress.current() is None
    assert console.getvalue().splitlines() == console.flushed


def test_concurrent_operations_own_their_ids_and_outcomes(monkeypatch):
    console = Console()
    monkeypatch.setattr(progress.sys, "stderr", console)
    with progress.command("first") as outer:
        def second():
            with progress.command("second") as inner:
                inner.outcome = "refused"
        worker = threading.Thread(target=second)
        worker.start()
        worker.join(3)
        assert progress.current() is outer
    first = [line for line in console.flushed if " first " in line]
    second = [line for line in console.flushed if " second " in line]
    assert first[-1].endswith("completed") and second[-1].endswith("refused")
    assert first[0].split()[0] != second[0].split()[0]


@pytest.mark.parametrize(("failure", "outcome"), [(ValueError, "failed"), (KeyboardInterrupt, "interrupted")])
def test_exceptions_end_the_activity_once_without_logging_exception_text(failure, outcome, capsys):
    with pytest.raises(failure):
        with progress.command("scan"):
            raise failure("private diagnostic")
    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 2 and lines[-1].endswith(outcome)
    assert all("private" not in line for line in lines)
    assert progress.current() is None


def test_one_entry_and_one_staged_path_read_naturally(capsys):
    with progress.command("scan"):
        progress.phase("Scanning", 1, "entries")
        progress.phase("Committing", 1, "staged paths")
    lines = capsys.readouterr().err.splitlines()
    assert lines[1].endswith("Scanning (1 entry)")
    assert lines[2].endswith("Committing (1 staged path)")


def test_broken_or_absent_terminal_does_not_change_work(monkeypatch, capsys):
    class Broken(io.StringIO):
        def flush(self):
            raise BrokenPipeError()

    closed = io.StringIO()
    closed.close()
    for stream in (Broken(), closed, None):
        with monkeypatch.context() as scoped:
            scoped.setattr(progress.sys, "stderr", stream)
            with progress.command("scan"):
                progress.phase("Reading")
    assert capsys.readouterr().out == ""
