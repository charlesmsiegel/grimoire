"""Real review preparation keeps a working set independent of the total original bytes."""
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tracemalloc

import pytest

from grimoire.art_original import read_original
from grimoire.import_v1 import _plan, read_receipts
from grimoire.import_v1.catalog import Catalog
from grimoire.migrate_v1._fs import Snapshot
from grimoire.store import StaleWrite
from image_fixtures import handle
from import_fixtures import ARCHIVE, Env
from store_helpers import OWNER
from v1_fixture import BLUE, CAMPAIGN, write


def test_review_does_not_request_an_eager_transaction_copy_of_all_artwork(tmp_path, monkeypatch):
    from grimoire.store.library import Transaction

    env = Env(tmp_path)
    original = Transaction.preview

    def checked(tx):
        assert sum(path.startswith("assets/blobs/") for path in tx.staged()) < 2, "eager multi-blob preview"
        return original(tx)

    monkeypatch.setattr(Transaction, "preview", checked)
    try:
        plan = env.plan()
        exact = plan.preview()
        blobs = [path for path in exact if path.startswith("assets/blobs/")]
        expected = {path: hashlib.sha256(exact[path]).hexdigest() for path in blobs}
        spool = plan.prepare_review(lambda _: None)
        try:
            assert len(blobs) >= 2
            env.v1.rename(tmp_path / "offline")
            del plan
            assert all(exact[path] == spool[path] for path in blobs)
        finally:
            spool.close()
        assert {path: hashlib.sha256(exact[path]).hexdigest() for path in blobs} == expected
    finally:
        env.store.close()


def test_changed_capture_cannot_be_prepared_or_published(tmp_path):
    env = Env(tmp_path)
    try:
        plan = env.plan()
        held = next(iter(plan.desired.pictures.values())).data
        with held.backing.lock:
            held.backing.stream.seek(held.offset)
            held.backing.stream.write(b"!")
        env.v1.rename(tmp_path / "offline")
        with pytest.raises(StaleWrite):
            plan.prepare_review(lambda _: None)
        with pytest.raises(StaleWrite):
            plan.apply()
        assert read_receipts(env.store, ARCHIVE).run == 0
        assert not list((env.store.root / ".txn").glob("v1prep-*.data"))
    finally:
        env.store.close()


_SCALE_CHECK_COMPLETE = "Artwork review scale verified."


@pytest.mark.parametrize("entry", ["manifest", "catalog"])
def test_fixed_size_artwork_scales_through_private_review_and_offline_apply(tmp_path, entry):
    # Other tests can expand the process-wide Path interning table during this memory measurement.
    script = Path(__file__).resolve()
    tests = script.parent
    source = tests.parent / "src"
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(
        [str(tests), str(source), *filter(None, [os.environ.get("PYTHONPATH")])])}
    env.pop("PYTHONOPTIMIZE", None)
    try:
        worker = subprocess.run([sys.executable, str(script), str(tmp_path), entry], cwd=tmp_path, env=env,
                                capture_output=True, text=True, timeout=300)
    except subprocess.TimeoutExpired as error:
        pytest.fail(
            f"{entry}: artwork scale worker exceeded {error.timeout} seconds\n"
            f"{_output_tail(error.stdout, 3000)}\n{_output_tail(error.stderr, 6000)}",
            pytrace=False,
        )
    assert worker.returncode == 0 and worker.stdout.splitlines()[-1:] == [_SCALE_CHECK_COMPLETE], (
        f"{entry}: artwork scale worker exited with {worker.returncode}\n"
        f"{_output_tail(worker.stdout, 3000)}\n{_output_tail(worker.stderr, 6000)}"
    )


def _output_tail(output: bytes | str | None, count: int) -> str:
    if isinstance(output, bytes):
        output = output.decode(errors="replace")
    return (output or "")[-count:]


def _verify_artwork_review_scale(tmp_path, entry, monkeypatch):
    size = 512 * 1024
    readings = None

    def record(label):
        if readings is not None:
            readings.append((label, *tracemalloc.get_traced_memory()))

    def observe(method, label, *, end_previous=None, include_return=True):
        before, after = f"{label} before", f"{label} after"

        def measured(*args, **kwargs):
            if end_previous is not None:
                record(end_previous)
            record(before)
            result = method(*args, **kwargs)
            if include_return:
                record(after)
            return result

        return measured

    def report(case, peak, points):
        first = next(i for i, (_, _, cumulative) in enumerate(points) if cumulative == peak)
        start = points[first - 1][0] if first else "trace start"
        unchanged = [label for label, _, cumulative in points[first + 1:] if cumulative == peak]
        return [f"{case}: peak first observed between {start} and {points[first][0]}",
                f"  later checkpoints at same peak: {', '.join(unchanged) or 'none'}",
                *(f"  {label}: {live} live, {cumulative} cumulative peak bytes" for label, live, cumulative in points)]

    monkeypatch.setattr(_plan, "map_verified", observe(_plan.map_verified, "mapping and ordinary planning",
                                                      end_previous="initial source verification after", include_return=False))
    monkeypatch.setattr(_plan.ImportPlan, "plan_art_originals",
                        observe(_plan.ImportPlan.plan_art_originals, "native artwork original staging",
                                end_previous="mapping and ordinary planning after"))
    monkeypatch.setattr(_plan.ImportPlan, "finish", observe(_plan.ImportPlan.finish, "receipt and plan finalization"))
    monkeypatch.setattr(Snapshot, "verify_unchanged", observe(Snapshot.verify_unchanged, "final source rewalk"))
    monkeypatch.setattr(_plan.ImportPlan, "prepare_review", observe(_plan.ImportPlan.prepare_review, "private review preparation"))

    def allocation_growth(small, large):
        growth = sorted(((size - small.get(site, 0), site) for site, size in large.items()
                         if size > small.get(site, 0)), reverse=True)
        lines = ["Largest retained allocation increases at the end of private review:"]
        for difference, (filename, line) in growth[:12]:
            name = "<runtime>" if filename.startswith("<") else Path(filename).name
            site = filename, line
            lines.append(f"  {name}:{line}: {small.get(site, 0)} to {large[site]} bytes (+{difference})")
        return lines

    def measure(count):
        nonlocal readings
        root = tmp_path / str(count)
        root.mkdir()
        env = Env(root)
        originals = {}
        for index in range(count):
            for label, header in (("shown", BLUE), ("opaque", b"unrecognized")):
                path = f"{CAMPAIGN}/assets/images/{label}{index}.png"
                data = header + bytes([index + 1]) * size
                write(env.v1, path, data)
                originals[path] = hashlib.sha256(data).hexdigest()
        env.rescan()
        if entry == "catalog":
            catalog = Catalog(env.store, home=env.home, environ={})
            generation = catalog.refresh(env.v1, ARCHIVE)["generation"]
        points = readings = []
        tracemalloc.start()
        try:
            record("initial source verification before")
            plan = (env.plan() if entry == "manifest" else catalog.plan(
                ARCHIVE, generation, {"campaigns": [CAMPAIGN.split("/")[-1]]}, handle=handle(), owner=OWNER))
            spool = plan.prepare_review(lambda _: None)
            current, peak = tracemalloc.get_traced_memory()
            points.append(("trace end", current, peak))
            # Collect diagnostic locations after saving the original measurement.
            snapshot = tracemalloc.take_snapshot()
        finally:
            tracemalloc.stop()
            readings = None
        allocations = {(entry.traceback[0].filename, entry.traceback[0].lineno): entry.size
                       for entry in snapshot.statistics("lineno")}
        del snapshot
        try:
            env.v1.rename(root / "offline")
            plan.apply()
            rows = {r["path"]: r for r in read_receipts(env.store, ARCHIVE).mapping["art_originals"]}
            for path, digest in originals.items():
                row = rows[path]
                assert row["status"] == ("image" if "/shown" in path else "opaque")
                recovered = read_original(env.store, row["pin"], row["scope"], OWNER)
                assert hashlib.sha256(recovered).hexdigest() == digest
            return peak, points, allocations
        finally:
            spool.close()
            env.store.close()

    small, small_points, small_allocations = measure(1)
    large, large_points, large_allocations = measure(9)
    # Sixteen additional half-MiB originals, but only descriptors and receipt rows may accumulate.
    if large - small >= 4 * 1024 * 1024:
        pytest.fail("\n".join([f"{entry}: artwork peak grew by {large - small} bytes (bound < 4 MiB)",
                               *report("one pair", small, small_points), *report("nine pairs", large, large_points),
                               *allocation_growth(small_allocations, large_allocations)]),
                    pytrace=False)


if __name__ == "__main__":
    with pytest.MonkeyPatch.context() as monkeypatch:
        _verify_artwork_review_scale(Path(sys.argv[1]), sys.argv[2], monkeypatch)
    print(_SCALE_CHECK_COMPLETE)
