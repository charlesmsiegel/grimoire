from hashlib import sha256
from types import SimpleNamespace

from grimoire.core.identity import SourceRef
from grimoire.import_v1 import _authored_records
from grimoire.play.runner import SceneRunner
from grimoire.import_v1 import Selection, authored_scope
from grimoire.store import LibraryStore
from import_fixtures import Env


def test_destination_path_refusal_preserves_fitting_siblings(tmp_path):
    # Keep the native destination at least 120 path units from the filesystem root.
    deep = tmp_path / ("d" * max(1, 120 - len(str(tmp_path)) - len("/v2/")))
    deep.mkdir()
    env = Env(deep)
    selection = Selection({"saltmarch": "world:saltmarch", "realm": "world:realm"})
    path = "worlds/realm/items/counter.md"
    target = env.v1 / path
    target.parent.mkdir(exist_ok=True)
    target.write_text("A counter.", encoding="utf-8")
    env.rescan()
    guard = env.store._access.guard
    original = guard.limits
    # Model a bounded destination subtree while keeping the receipt/journal namespace writable.
    from grimoire.store.layout import address_parts
    desired = env.plan(selection).review()["mapping"]["records"]
    row = next(r for r in desired if r["legacy_id"].endswith(path))
    pin = SourceRef.parse(row["ref"])
    assert len(pin.entity_id) <= 32
    env.plan(Selection({"realm": "world:realm"}, skip=frozenset({row["legacy_id"]}))).apply()
    def limits(directory):
        if "realm" in directory.parts:
            return len(str(env.store.root.joinpath(*address_parts(pin)))) - 1, 255
        return original(directory)
    guard.limits = limits
    plan = env.plan(selection)
    review = plan.apply().review
    assert any(r["legacy_id"] == row["legacy_id"] and r["reason"] == "destination_path_limit"
               for r in review["unresolved"])
    assert row not in review["mapping"]["records"]
    assert any(r["legacy_id"].endswith("/the-salt-pact.md") for r in review["mapping"]["records"])
    env.store.close()


def test_existing_long_pins_and_cross_kind_digest_collision(tmp_path, monkeypatch):
    env = Env(tmp_path)
    selection = Selection({"saltmarch": "world:saltmarch"})
    with monkeypatch.context() as patch:
        patch.setattr(_authored_records, "record_id", lambda path: "v1-" + sha256(path.encode()).hexdigest())
        first = env.plan(selection).apply().review
    assert env.plan(selection).review()["mapping"]["records"] == first["mapping"]["records"]
    paths = ("worlds/saltmarch/items/chalk.md", "worlds/saltmarch/locations/cliff.md")
    for path in paths:
        target = env.v1 / path
        target.parent.mkdir(exist_ok=True)
        target.write_text("Body.", encoding="utf-8")
    env.rescan()
    original = _authored_records.record_id
    monkeypatch.setattr(_authored_records, "record_id", lambda p: "v1-identical" if p in paths else original(p))
    review = env.plan(selection).review()
    assert {r["legacy_id"].split(":", 2)[2] for r in review["unresolved"] if r["reason"] == "record_id_collision"} == set(paths)
    assert review["mapping"]["records"] == first["mapping"]["records"]
    env.store.close()


def test_bulk_authored_evidence_reads_each_archive_once(tmp_path, monkeypatch):
    env = Env(tmp_path)
    paths = [f"worlds/saltmarch/lore/token-{i}.md" for i in range(16)]
    for path in paths:
        (env.v1 / path).write_text("---\nkeys: token\n---\nA brass token.\n", encoding="utf-8")
    env.rescan()
    review = env.plan().apply().review
    refs = [SourceRef.parse(row["ref"]) for row in review["mapping"]["records"]
            if row["legacy_id"].split(":", 2)[2] in paths]
    view = env.store.load()
    counts = {"receipts": 0, "world_manifest": 0}
    read, check = authored_scope.read_receipts, LibraryStore._manifest_unchanged
    def receipts(*args):
        counts["receipts"] += 1
        return read(*args)
    def source(store, name, *args):
        counts["world_manifest"] += int(name == "world:saltmarch")
        return check(store, name, *args)
    monkeypatch.setattr(authored_scope, "read_receipts", receipts)
    monkeypatch.setattr(LibraryStore, "_manifest_unchanged", source)
    snapshot = SimpleNamespace(sources=lambda: [SimpleNamespace(resolved=ref) for ref in refs])
    context = SimpleNamespace(authored_lore=None, view=view, captured=SimpleNamespace(snapshot=snapshot),
                              scene=SimpleNamespace(chat=SimpleNamespace(campaign_id=None)))
    runner = SimpleNamespace(store=env.store)
    for _ in range(3):  # three speakers reading the same captured play context
        allowed = SceneRunner._authored_evidence(runner, context)
        assert len(refs) == 16 and all(allowed(ref) for ref in refs)
    assert counts["receipts"] == 1 and counts["world_manifest"] <= 3
    context.authored_lore = None  # a fresh context must revalidate the evidence
    assert all(SceneRunner._authored_evidence(runner, context)(ref) for ref in refs)
    assert counts["receipts"] == 2
    env.store.close()
