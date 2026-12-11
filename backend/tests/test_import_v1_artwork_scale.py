"""Real review preparation keeps a working set independent of the total original bytes."""
import hashlib
import tracemalloc

import pytest

from grimoire.art_original import read_original
from grimoire.import_v1 import read_receipts
from grimoire.import_v1.catalog import Catalog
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


@pytest.mark.parametrize("entry", ["manifest", "catalog"])
def test_fixed_size_artwork_scales_through_private_review_and_offline_apply(tmp_path, entry):
    size = 512 * 1024

    def measure(count):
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
        tracemalloc.start()
        try:
            plan = (env.plan() if entry == "manifest" else catalog.plan(
                ARCHIVE, generation, {"campaigns": [CAMPAIGN.split("/")[-1]]}, handle=handle(), owner=OWNER))
            spool = plan.prepare_review(lambda _: None)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        try:
            env.v1.rename(root / "offline")
            plan.apply()
            rows = {r["path"]: r for r in read_receipts(env.store, ARCHIVE).mapping["art_originals"]}
            for path, digest in originals.items():
                row = rows[path]
                assert row["status"] == ("image" if "/shown" in path else "opaque")
                recovered = read_original(env.store, row["pin"], row["scope"], OWNER)
                assert hashlib.sha256(recovered).hexdigest() == digest
            return peak
        finally:
            spool.close()
            env.store.close()

    small, large = measure(1), measure(9)
    # Sixteen additional half-MiB originals, but only descriptors and receipt rows may accumulate.
    assert large - small < 4 * 1024 * 1024, (small, large)
