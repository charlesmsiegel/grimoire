from hashlib import sha256

from grimoire.core.identity import SourceRef
from grimoire.sourceapi import SourceApi
from grimoire.store import LibraryStore, RecordEnvelope
from store_helpers import OWNER, authorizer
from grimoire.import_v1 import Selection
from grimoire.import_v1 import _authored_records
from import_fixtures import Env
from image_fixtures import handle


def test_authored_file_oracle_survives_offline_reopen(tmp_path):
    env = Env(tmp_path)
    expected = {}
    for family, kind in (("locations", "location"), ("items", "item"), ("groups", "organization"),
                         ("creatures", "creature"), ("lore", "lorebook"), ("greetings", "scenario")):
        path = f"worlds/saltmarch/{family}/North_Bank.md"
        raw = (b"---\r\nname: North Bank\r\nsecrecy: gm-only\r\nextra: chalk\r\n---\r\n"
               b"Original chalk.\r\n") if family != "creatures" else b"Body only.\r\n"
        target = env.v1 / path
        target.parent.mkdir(exist_ok=True)
        target.write_bytes(raw)
        expected[path] = kind, raw
    env.rescan()
    review = env.plan().apply().review
    rows = {r["legacy_id"].split(":", 2)[2]: SourceRef.parse(r["ref"]) for r in review["mapping"]["records"]}
    assert set(expected) <= set(rows)
    assert not set(rows.values()).intersection(SourceRef.parse(r["ref"]) for r in review["mapping"]["definitions"])
    assert not env.plan().preview()
    root = env.store.root
    env.store.close()
    env.v1.rename(tmp_path / "offline")
    with LibraryStore.open(root) as store:
        api = SourceApi(store, authorizer("sources", "campaigns"), owner=OWNER)
        for path, (kind, raw) in expected.items():
            ref = rows[path]
            assert ref.kind == kind and ref.source == "world:saltmarch" and ref.pinned
            payload = store.check_definition(ref).envelope.payload
            detail = api.call("sources.read", {"ref": str(ref)})
            assert detail["head"] == ref.revision and detail["composition_error"] is None
            field = {"scenario": "openings", "lorebook": "entries"}.get(kind, "description")
            assert detail["payload"][field]
            record = payload["v1_record"]
            assert (record["path"], record["sha256"], record["text"]) == (
                path, sha256(raw).hexdigest(), raw.decode())
            if kind != "creature":
                assert record["frontmatter"]["extra"] == "chalk"
            if kind == "lorebook":
                assert not payload["entries"]
                assert "Original chalk." in payload["v1_access"]["authored_entries"][0]["content"]
            elif kind == "scenario":
                assert not payload["openings"]
                assert "Original chalk." in payload["v1_access"]["authored_openings"][0]["text"]
            elif kind != "creature":
                assert not payload.get("description")
                assert "Original chalk." in payload["v1_access"]["authored_description"]



def test_upgrade_keeps_actor_pins_and_refuses_foreign_cross_kind_and_skips(tmp_path, monkeypatch):
    env = Env(tmp_path)
    selection = Selection({"saltmarch": "custom:coast"})
    with monkeypatch.context() as patch:
        patch.setattr(_authored_records, "map_records", lambda mapper: None)
        before = env.plan(selection).apply().review["mapping"]["definitions"]
    previous = {row["ref"]: env.store.read(SourceRef.parse(row["ref"])).etag for row in before}
    migrated = env.plan(selection).review()["mapping"]["records"]
    claimed, declined = migrated[:2]
    ref = SourceRef.parse(claimed["ref"])
    foreign = SourceRef(ref.source, "foreign", ref.entity_id).at("r1")
    change = env.store.transaction()
    change.put(RecordEnvelope(foreign, {"detail": "Foreign"}), None)
    change.commit(handle())
    reviewed = env.plan(Selection(selection.worlds, skip=frozenset({declined["legacy_id"]}))).apply().review
    assert claimed["legacy_id"] in {r["legacy_id"] for r in reviewed["unresolved"]}
    assert declined["legacy_id"] in reviewed["skipped"]
    assert not {claimed["legacy_id"], declined["legacy_id"]}.intersection(
        r["legacy_id"] for r in reviewed["mapping"]["records"])
    assert all(SourceRef.parse(r["ref"]).source == "custom:coast" for r in reviewed["mapping"]["records"])
    assert all(env.store.read(SourceRef.parse(ref)).etag == digest for ref, digest in previous.items())
    env.store.close()


def test_invalid_and_oversize_files_leave_readable_siblings(tmp_path):
    env = Env(tmp_path)
    root = env.v1 / "worlds/saltmarch/lore"
    (root / "broken.md").write_bytes(b"\xff")
    (root / "huge.md").write_bytes(b"x" * (5 * 1024 * 1024))
    env.rescan()
    review = env.plan().apply().review
    reasons = {r["legacy_id"].split("/")[-1]: r["reason"] for r in review["unresolved"] if r.get("legacy_id")}
    assert reasons["broken.md"] == "not_utf8"
    assert reasons["huge.md"] == "too_large"
    assert any(r["legacy_id"].endswith("/the-salt-pact.md") for r in review["mapping"]["records"])
    env.store.close()
