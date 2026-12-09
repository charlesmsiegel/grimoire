"""Growing a previously imported world must not load its source manifest per flat file."""
from time import monotonic

from grimoire.import_v1 import Selection
from grimoire.store import LibraryStore
from grimoire.store import loader
from import_fixtures import Env


def test_thousand_authored_files_share_source_lookup(tmp_path, monkeypatch, record_property):
    env = Env(tmp_path)
    selection = Selection({"saltmarch": "world:saltmarch"})
    env.plan(selection).apply()
    root = env.v1 / "worlds/saltmarch/items"
    root.mkdir(exist_ok=True)
    paths = {f"worlds/saltmarch/items/token-{i:04}.md" for i in range(1000)}
    for path in paths:
        (env.v1 / path).write_text("A brass counter.\n", encoding="utf-8")
    env.rescan()
    counts = {"source_reads": 0, "manifest_checks": 0, "occupancy_scans": 0}
    for target, method, name in ((loader, "read_source", "source_reads"),
                                 (LibraryStore, "_manifest_unchanged", "manifest_checks"),
                                 (LibraryStore, "source_entities", "occupancy_scans")):
        original = getattr(target, method)

        def counted(instance, source_id, *args, original=original, name=name, **kwargs):
            if source_id == "world:saltmarch":
                counts[name] += 1
                assert counts[name] < 32, f"world source lookups grew with record count: {name}"
            return original(instance, source_id, *args, **kwargs)
        monkeypatch.setattr(target, method, counted)

    start = monotonic()
    proposal = env.plan(selection)
    review = proposal.review()
    found = {row["legacy_id"].split(":", 2)[2] for row in review["mapping"]["records"]}
    assert found.intersection(paths) == paths
    assert counts["occupancy_scans"] == 1
    record_property("lookup_counts", str(counts))
    record_property("elapsed_seconds", round(monotonic() - start, 2))
    env.store.close()
