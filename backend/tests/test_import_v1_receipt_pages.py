"""Lossless paging and native pins for the synthetic 026 archive."""

import base64
import json
import shutil
from dataclasses import replace

import pytest

from grimoire.core.identity import LegacyId, SourceRef
from grimoire.import_v1 import ImportRefused, Selection, _receipts, legacy_map, read_receipt_payload, read_receipts
from grimoire.security import Approval, Authorizer, Grant, Permission, ResourcePath, payload_digest
from grimoire.store import InvalidEnvelope, RecordEnvelope, StaleWrite
from grimoire.store.envelope import record_document
from grimoire.store.jsonfmt import MAX_FILE_BYTES, JsonError, etag, parse_segments, parse_strict, render
from grimoire.store.layout import address_parts, manifest_parts
from grimoire.store.replica import pinned_by

from import_fixtures import ARCHIVE, CAMPAIGN_ID, REALM, SALTMARCH, Env
from store_helpers import OWNER
from v1_fixture import tree_digest


@pytest.fixture
def env(tmp_path):
    environment = Env(tmp_path)
    yield environment
    environment.store.close()
    assert tree_digest(environment.v1) == environment.v1_before


def test_production_limit_approves_and_reopens_a_large_logical_receipt(env):
    skipped = frozenset(f"fixture/worlds/realm/characters/{i:06}-" + "x" * 72 for i in range(90_000))
    selection = Selection({"realm": REALM}, skip=skipped)
    before = env.v2()
    authority = Authorizer([OWNER])
    for grant in ("sources", "assets"):
        authority.add_grant(Grant(grant, "app:import", frozenset({Permission.APPLY}), ResourcePath.parse(grant), OWNER))
    plan = env.plan(selection, grant=authority.handle_for("app:import", trusted=False))
    assert env.v2() == before
    staged = plan.preview()
    assert all(len(data) <= MAX_FILE_BYTES for data in staged.values())
    approvals = {}
    for i, (path, data) in enumerate(staged.items()):
        approvals[path] = f"a{i}"
        authority.register_approval(Approval(approvals[path], "app:import", Permission.APPLY,
                                             ResourcePath.parse(path), payload_digest(data), OWNER))
    result = plan.apply(approvals)
    assert set(result.etags) == set(staged)
    payload = read_receipt_payload(env.store, result.receipt)
    assert len(json.dumps(payload, separators=(",", ":")).encode()) > MAX_FILE_BYTES
    assert payload["archive_id"] == ARCHIVE and payload["selection"] == selection.describe()
    assert {key: payload[key] for key in result.review} == result.review


def test_a_marked_archive_with_a_missing_head_refuses_a_disjoint_world(env):
    result = env.plan(Selection({"saltmarch": SALTMARCH})).apply()
    env.store.root.joinpath(*address_parts(result.receipt)).unlink()
    before = env.v2()
    with pytest.raises(ImportRefused, match="receipt"):
        env.plan(Selection({"realm": REALM}))
    assert env.v2() == before


def _path(env, ref):
    return env.store.root.joinpath(*address_parts(ref))


def _write_document(path, document):
    path.write_bytes(render(document))


def test_one_more_byte_selects_lossless_pages_and_exposes_native_pins(env, monkeypatch):
    baseline = env.plan(Selection({"realm": REALM})).apply()
    root = env.store.read(baseline.receipt).envelope
    pinned = "world:realm/character/test@r3"
    other = "world:realm/character/other"
    payload = read_receipt_payload(env.store, root.address)
    payload["losses"] = [{"text": '☃🎲"\\\n' * 1800}, {pinned: [3, 1, 2]},
                         {"source": other, "resolved_revision": "r7"}]
    receipt = replace(root, payload=payload)
    data = render(record_document(receipt, None))
    monkeypatch.setattr(_receipts, "_RECEIPT_BYTES", len(data))
    assert _receipts.receipt_records(receipt) == (receipt,)
    monkeypatch.setattr(_receipts, "_RECEIPT_BYTES", len(data) - 1)
    assert len(_receipts.receipt_records(receipt)) > 1
    monkeypatch.setattr(_receipts, "_RECEIPT_BYTES", 4000)
    *pages, index = _receipts.receipt_records(receipt)
    assert len(pages) > 3
    expected = pinned_by(address_parts(root.address), data)
    assert {SourceRef.parse(pinned), SourceRef.parse(other).at("r7")} <= expected
    discovered = set()
    for page in pages:
        chunk = render(record_document(page, None))
        assert len(chunk) <= 4000
        discovered.update(pinned_by(address_parts(page.address), chunk))
        target = _path(env, page.address)
        target.parent.mkdir(parents=True)
        target.write_bytes(chunk)
    assert discovered == expected
    index_bytes = render(record_document(index, None))
    assert pinned_by(address_parts(index.address), index_bytes) == {page.address for page in pages}
    _path(env, index.address).write_bytes(index_bytes)
    assert read_receipt_payload(env.store, index.address) == payload
    with pytest.raises(InvalidEnvelope, match="surrogate"):
        _receipts.receipt_records(replace(root, payload={**payload, "bad": "\udfff"}))


@pytest.mark.parametrize("bad", [b'{"a":1,"a":2}', b'{"a":"\xff"}', b'{"a":NaN}',
                                 b'{"x":' + b'[' * 101 + b'0' + b']' * 101 + b'}'])
def test_segmented_json_obeys_strict_native_syntax(bad):
    with pytest.raises(JsonError):
        parse_segments((bad[:4], bad[4:]))
    raw = '{"text":"🎲"}'.encode()
    assert parse_segments((raw[:10], raw[10:]))["text"] == "🎲"
    with pytest.raises(JsonError, match="larger"):
        parse_strict(b" " * (MAX_FILE_BYTES + 1))


def test_mixed_history_keeps_every_pinned_run_and_cumulative_state(env, monkeypatch):
    one = env.plan(Selection({"realm": REALM})).apply().receipt
    one_bytes = _path(env, one).read_bytes()
    first = read_receipt_payload(env.store, one)
    salt = Selection({"saltmarch": SALTMARCH})
    original = env.plan(salt)
    path = "/".join(address_parts(original.receipt))
    # With no previous realm bookkeeping this receipt would fit.
    old = original.preview()[path]
    monkeypatch.setattr(_receipts, "_RECEIPT_BYTES", len(old) - 1)
    second = env.plan(salt).apply().receipt
    assert _path(env, second).read_bytes() != old
    assert env.store.read(second).envelope.extra["schema"] == _receipts.INDEX_SCHEMA
    assert read_receipt_payload(env.store, second) == json.loads(old)["payload"]

    campaign = Selection({"saltmarch": SALTMARCH}, {"the-drowned-ledger": CAMPAIGN_ID})
    monkeypatch.setattr(_receipts, "_RECEIPT_BYTES", 8000)
    third = env.plan(campaign).apply().receipt
    assert env.store.read(third).envelope.extra["schema"] == _receipts.INDEX_SCHEMA
    history = [read_receipt_payload(env.store, ref) for ref in (one, second, third)]
    assert history[0] == first and _path(env, one).read_bytes() == one_bytes
    assert history[1] == json.loads(old)["payload"]
    for run, (receipt, selection) in enumerate(zip(history, (Selection({"realm": REALM}), salt, campaign)), 1):
        assert receipt["run"] == run and receipt["selection"] == selection.describe()
        assert legacy_map(receipt).resolve(LegacyId(ARCHIVE, "worlds/realm/characters/mara/default.json"))
        if run > 1:
            prior = history[run - 2]
            for key in ("written", "desired"):
                assert prior[key].items() <= receipt[key].items()
        for key in ("losses", "not_imported", "unresolved", "flags", "manifest_unresolved", "skipped"):
            assert isinstance(receipt[key], list)
    actor = env.store.root / "campaigns" / CAMPAIGN_ID / "instances" / "character" / "seraphine.json"
    edited = json.loads(actor.read_bytes())
    edited["payload"]["local_name"] = "Reviewed edit"
    _write_document(actor, edited)
    deleted = env.store.root / "campaigns" / CAMPAIGN_ID / "placements" / "character" / "mara" / "gallery_1.json"
    deleted.unlink()
    before = env.v2()
    repeated = env.plan(campaign)
    assert not repeated.preview() and not repeated.apply().etags and env.v2() == before
    assert {"kept", "removed"} <= set(repeated.review()["outcomes"].values())


def test_a_rewound_head_cannot_reuse_a_run_with_orphaned_pages(env, monkeypatch):
    shutil.copytree(env.v1 / "worlds" / "realm", env.v1 / "worlds" / "third")
    env.rescan()
    one = env.plan(Selection({"realm": REALM})).apply().receipt
    manifest = env.store.root.joinpath(*manifest_parts(one.source))
    first = manifest.read_bytes()
    with monkeypatch.context() as forcing:
        forcing.setattr(_receipts, "_RECEIPT_BYTES", 8000)
        second = env.plan(Selection({"saltmarch": SALTMARCH})).apply().receipt
    _path(env, second).unlink()
    manifest.write_bytes(first)
    before = env.v2()
    with pytest.raises(ImportRefused):
        env.plan(Selection({"third": "world:third"}))
    assert env.v2() == before


def test_an_imported_portrayal_still_identifies_its_archive_without_the_markers(env):
    written = env.plan(Selection({"realm": REALM})).apply().etags
    shutil.rmtree(env.store.root / "sources" / "import")
    manifest = env.store.root.joinpath(*manifest_parts(REALM))
    fields = json.loads(manifest.read_bytes())
    fields.pop("v1_import")
    _write_document(manifest, fields)
    before = env.v2()
    with pytest.raises(ImportRefused) as lost:
        env.plan(Selection({"saltmarch": SALTMARCH}))
    assert lost.value.reason == "receipt_missing" and env.v2() == before
    record = next(path for path in manifest.parent.rglob("*.json") if "/records/" in path.as_posix())
    document = json.loads(record.read_bytes())
    legacy_id = document["payload"]["v1"]["legacy_id"]
    document["payload"]["description"] = legacy_id
    document["payload"]["v1"]["legacy_id"] = legacy_id.replace("v1:fixture:", "v1:another:")
    _write_document(record, document)
    for path in written:
        if "/images/" in path or "/placements/" in path:
            (env.store.root / path).unlink()
    assert env.plan(Selection({"saltmarch": SALTMARCH})).preview()


@pytest.mark.parametrize("folder", ["chats", "transcripts", "images", "placements"])
def test_a_surviving_import_record_refuses_an_apparent_first_run(env, folder):
    first = env.plan(Selection({"saltmarch": SALTMARCH}, {"the-drowned-ledger": CAMPAIGN_ID})).apply()
    survivor = next(path for path in first.etags if f"/{folder}/" in path)
    for path in first.etags:
        if path != survivor:
            (env.store.root / path).unlink()
    disjoint = Selection({"realm": REALM})
    before = env.v2()
    with pytest.raises(ImportRefused) as lost:
        env.plan(disjoint)
    assert lost.value.reason == "receipt_missing" and env.v2() == before

    # The same payload in an unrelated schema or from a different archive is not this import.
    path = env.store.root / survivor
    document = json.loads(path.read_bytes())
    schema = document["schema"]
    document["schema"] = "unrelated/0"
    _write_document(path, document)
    assert env.plan(disjoint).preview()
    document["schema"] = schema
    path.write_text(json.dumps(document).replace("v1:fixture:", "v1:other:"), encoding="utf-8")
    assert env.plan(disjoint).preview()


def test_warm_current_receipt_and_approval_do_not_open_historical_pages(env, monkeypatch):
    monkeypatch.setattr(_receipts, "_RECEIPT_BYTES", 4000)
    first = env.plan(Selection({"saltmarch": SALTMARCH})).apply()
    env.plan(Selection({"realm": REALM})).apply()
    old = {path for path in first.etags if "/receipt-page/" in path}
    assert old
    next_plan = env.plan(Selection({"saltmarch": SALTMARCH}, {"the-drowned-ledger": CAMPAIGN_ID}))
    access = env.store._access
    read = access.read
    opened = []

    def counted(parts):
        if "/".join(parts) in old:
            opened.append("/".join(parts))
        return read(parts)

    monkeypatch.setattr(access, "read", counted)
    assert read_receipts(env.store, ARCHIVE).run == 2
    assert opened == []
    next_plan.apply()
    assert opened == []


@pytest.mark.parametrize("damage", ["missing", "bytes", "schema", "run", "order", "ref", "count", "duplicate",
                                    "bad_base64", "pins", "index_archive", "logical_duplicate"])
def test_corrupt_receipt_pages_refuse_without_writes(env, monkeypatch, damage):
    monkeypatch.setattr(_receipts, "_RECEIPT_BYTES", 6500)
    ref = env.plan(Selection({"saltmarch": SALTMARCH})).apply().receipt
    root = _path(env, ref)
    index = json.loads(root.read_bytes())
    fields = index["payload"]
    desc = fields["pages"][0]
    if damage == "pins":
        desc = fields["pages"][-1]
    page = _path(env, SourceRef.parse(desc["ref"]))
    contents = json.loads(page.read_bytes())
    if damage == "missing":
        page.unlink()
    elif damage == "bytes":
        page.write_bytes(page.read_bytes() + b"\n")
    elif damage == "order":
        fields["pages"].reverse()
    elif damage == "ref":
        desc["ref"] = "world:wrong/receipt-page/other@r1"
    elif damage == "count":
        fields["page_count"] = True
    elif damage == "duplicate":
        fields["pages"][1] = desc
    elif damage == "index_archive":
        fields["archive_id"] = "other"
    else:
        if damage == "schema":
            contents["schema"] = "unexpected"
        elif damage == "run":
            contents["payload"]["run"] = True
        elif damage == "pins":
            contents["payload"]["pins"] = ["world:wrong/character/someone@r1"]
        elif damage == "logical_duplicate":
            raw = base64.b64decode(contents["payload"]["data"])
            prefix = b'{"run":1,'
            fields["byte_length"] += len(prefix) - 1
            contents["payload"]["data"] = base64.b64encode(prefix + raw[1:]).decode()
        else:
            contents["payload"]["data"] = "!"
        _write_document(page, contents)
        desc["etag"] = etag(page.read_bytes())
    _write_document(root, index)
    before = env.v2()
    with pytest.raises(ImportRefused):
        env.plan(Selection({"realm": REALM}))
    assert env.v2() == before


@pytest.mark.parametrize("damage", ["missing", "changed", "new_page"])
def test_approval_rechecks_pages_under_the_store_lock(env, monkeypatch, damage):
    monkeypatch.setattr(_receipts, "_RECEIPT_BYTES", 6500)
    first = env.plan(Selection({"saltmarch": SALTMARCH})).apply()
    disjoint = Selection({"realm": REALM})
    staged = env.plan(disjoint)
    if damage == "new_page":
        path, data = next((p, b) for p, b in staged.preview().items() if "/receipt-page/" in p)
        page = env.store.root / path
        page.parent.mkdir(parents=True)
        page.write_bytes(data)
    else:
        page = env.store.root / next(p for p in first.etags if "/receipt-page/" in p)
        if damage == "missing":
            page.unlink()
        else:
            page.write_bytes(page.read_bytes() + b"\n")
    before = env.v2()
    with pytest.raises((ImportRefused, StaleWrite)):
        staged.apply()
    with pytest.raises(ImportRefused):
        env.plan(disjoint)
    assert env.v2() == before
