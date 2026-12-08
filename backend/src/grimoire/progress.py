"""Ephemeral terminal activity. V1 catalog changes can include bounded, escaped source-relative filenames."""

from __future__ import annotations

import itertools
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

HEARTBEAT_SECONDS = 5.0
_ids = itertools.count(1)
_console = threading.Lock()
_current: ContextVar[Activity | None] = ContextVar("grimoire_activity", default=None)


class Activity:
    """One outstanding command and the information visible while its caller is busy."""

    def __init__(self, label: str) -> None:
        self.label = label
        self.number = next(_ids)
        self.started = time.monotonic()
        self.outcome = "completed"
        self._stream = sys.stderr
        self._stop = threading.Event()
        self._phase = "awaiting result"
        self._count: tuple[int, str] | None = None

    def _write(self, message: str) -> None:
        # Caller holds the console lock for a whole line, including its flush.
        if self._stream is None:
            return
        elapsed = time.monotonic() - self.started
        try:
            self._stream.write(f"[#{self.number} {self.label} +{elapsed:.1f}s] {message}\n")
            self._stream.flush()
        except (OSError, ValueError):  # broken pipe or closed stream
            self._stream = None
            self._stop.set()

    def _detail(self) -> str:
        if self._count is None:
            return self._phase
        value, unit = self._count
        if value == 1:
            unit = "entry" if unit == "entries" else unit.removesuffix("s")
        return f"{self._phase} ({value} {unit})"

    def _heartbeat(self) -> None:
        while not self._stop.wait(HEARTBEAT_SECONDS):
            with _console:
                if not self._stop.is_set():
                    self._write(f"still running - {self._detail()}")

    def stop_heartbeat(self) -> None:
        """A listening server is idle until its next command, which has its own activity."""
        with _console:
            self._stop.set()


def current() -> Activity | None:
    return _current.get()


def phase(label: str, count: int | None = None, unit: str = "") -> None:
    """Report a milestone, replacing the previous phase and its count."""
    activity = current()
    if activity is not None:
        with _console:
            activity._phase = label
            activity._count = None if count is None else (count, unit)
            activity._write(activity._detail())


def count(value: int, unit: str) -> None:
    """Publish the latest observed count for the next heartbeat without printing per item."""
    activity = current()
    if activity is not None:
        with _console:
            activity._count = (value, unit)


@contextmanager
def command(label: str) -> Iterator[Activity]:
    activity = Activity(label)
    token = _current.set(activity)
    try:
        with _console:
            activity._write("received")
        if activity._stream is not None:
            # The server already bounds concurrent handlers. Waiting in a separate thread
            # keeps a blocked dispatch or a single slow read visible without polling it.
            try:
                threading.Thread(target=activity._heartbeat, daemon=True).start()
            except RuntimeError:  # no thread available for this optional status update
                pass
        yield activity
    except KeyboardInterrupt:
        activity.outcome = "interrupted"
        raise
    except BaseException:
        activity.outcome = "failed"
        raise
    finally:
        _current.reset(token)
        with _console:
            activity._stop.set()
            activity._write(activity.outcome)
