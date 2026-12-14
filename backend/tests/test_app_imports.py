"""Sprint 110 in the app: the review API as the ``imports.*`` adapter ops (108's seam) and the Import page.

Over AppApi, as the app server calls it: a change set reviewed in one request is approved in the next, a refusal
keeps the review API's own reason and folds its details into the message, and the page's manifest needs only
ops the app serves. Every fixture is synthetic; no model is called.
"""

from __future__ import annotations

import base64
import errno
import json
import os
import shutil
import subprocess
import threading
from contextlib import closing
from pathlib import Path

import pytest
from card_fixtures import V3, card
from changeset_fixtures import move_the_guild, seed_world
from grimoire.app import AppServer
from grimoire.app.adapters.imports import OPS, review_api
from grimoire.app.appapi import AppApi
from grimoire.app.pages import load_pages
from grimoire.app.server import STATIC
from grimoire.changesets import encode as encode_changeset
from grimoire.changesetstore import ChangeSetLibrary
from grimoire.migrate_v1._fs import Snapshot
from grimoire.store import LibraryStore
from grimoire.textapi import ApiRefused
from png_fixtures import png, png_card
from import_fixtures import ARCHIVE, build_two_npc_library
from review_fixtures import secured
from store_helpers import owner_handle
from test_app import Running
from test_reviewapi import files_of
from textapi_fixtures import Device
from v1_fixture import MARA

JS = Path(__file__).with_name("js")


@pytest.fixture
def app(tmp_path):
    folder = secured(tmp_path / "lib", seed_world)
    with Device(folder) as device:
        yield AppApi(device.api), device, folder


def _document(device) -> dict:
    # drafted with the plain owner handle: a draft writes nothing, it is only the document a person pastes
    return encode_changeset(move_the_guild(ChangeSetLibrary(device.api.store, owner_handle())))


def test_every_review_op_is_an_imports_op_the_library_lists(app):
    api, _device, _folder = app
    listed = api.call("library", {})["ops"]
    assert {f"imports.{op}" for op in OPS} <= set(listed)
    found = api.call("imports.capabilities", {})
    assert set(found["ops"]) == {f"imports.{op}" for op in OPS}
    assert found["unavailable"] and all(row["blocked_by"] for row in found["unavailable"])


def test_a_change_set_reviewed_in_one_request_is_approved_in_the_next(app):
    api, device, folder = app
    before = files_of(folder)
    proposal = api.call("imports.changeset_review", {"changeset": _document(device)})
    assert proposal["kind"] == "changeset" and proposal["writes"] > 0 and files_of(folder) == before
    assert review_api(api.context) is review_api(api.context)  # one review API per open library
    applied = api.call("imports.proposal_apply", {"proposal": proposal["proposal"], "digest": proposal["digest"]})
    assert applied["state"] == "applied"
    after = files_of(folder)
    for row in proposal["files"]:
        assert row["path"] in after


def test_a_refusal_keeps_its_reason_and_says_its_details(app):
    api, device, _folder = app
    proposal = api.call("imports.changeset_review", {"changeset": _document(device)})
    with pytest.raises(ApiRefused) as refused:
        api.call("imports.proposal_apply", {"proposal": proposal["proposal"], "digest": "sha256:" + "0" * 64})
    assert refused.value.reason == "stale_approval" and refused.value.status == 409
    with pytest.raises(ApiRefused) as refused:
        api.call("imports.card_preview", {"card": "UEsDBHJlc3Q="})  # a CHARX (zip) container
    assert refused.value.reason == "unsupported_format" and refused.value.status == 400
    assert "charx" in str(refused.value)
    with pytest.raises(ApiRefused) as refused:
        api.call("imports.proposal_get", {"proposal": "p-nowhere"})
    assert refused.value.reason == "no_proposal" and refused.value.status == 404


def test_the_import_page_is_registered_on_its_reserved_route_with_every_op_it_needs(app):
    api, _device, _folder = app
    [page] = [page for page in load_pages(STATIC) if page.id == "import"]
    assert page.route == "import" and page.owner == "110"
    shown = page.to_json(api.ops)
    assert not shown.get("missing")


@pytest.fixture
def import_request(tmp_path, capsys):
    with Device(secured(tmp_path / "lib")) as device, closing(Running(device)) as server:
        def call(op, *, status=200, **args):
            actual, body = server.call("imports." + op, **args)
            assert actual == status, body.get("error")
            return body, capsys.readouterr().err

        yield call


def test_catalog_refresh_logs_the_changed_filename_and_reason(import_request, tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    source = tmp_path / "private-source-root"
    (source / "worlds").mkdir(parents=True)
    record = source / "config.md"
    record.write_text("before", encoding="utf-8")
    verify = Snapshot.verify_unchanged

    def change_then_verify(snapshot):
        record.write_text("private changed contents", encoding="utf-8")
        verify(snapshot)

    args = {"source": str(source), "archive_id": "private-archive"}
    with monkeypatch.context() as patch:
        patch.setattr(Snapshot, "verify_unchanged", change_then_verify)
        body, console = import_request("v1_catalog_refresh", status=409, **args)
    assert body["error"] == "source_changed" and "config.md" not in body["message"]
    evidence, = (line for line in console.splitlines() if "source_changed" in line)
    assert all(value in evidence for value in ("imports.v1_catalog_refresh", "verification", "1 differing entry",
                                              "config.md", "content", "size"))
    assert console.rstrip().endswith("] refused") and len({line.split()[0] for line in console.splitlines()}) == 1
    assert "private" not in console and str(tmp_path) not in console
    _, console = import_request("v1_catalog_refresh", **args)
    assert "config.md" not in console and "source_changed" not in console


def test_catalog_refresh_reports_a_binding_change_without_guessing_a_file(import_request, tmp_path, monkeypatch):
    from grimoire.import_v1 import catalog

    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    source = tmp_path / "private-root"
    (source / "worlds").mkdir(parents=True)
    original_identity = catalog.identity
    source_reads = 0

    def changed_identity(path):
        nonlocal source_reads
        device, inode = original_identity(path)
        if path == source:
            source_reads += 1
            if source_reads > 1:
                return device, inode + 1
        return device, inode

    monkeypatch.setattr(catalog, "identity", changed_identity)
    body, console = import_request("v1_catalog_refresh", status=409, source=str(source), archive_id="private-archive")
    assert body["error"] == "source_changed"
    assert "source_changed" in console and "catalog" in console and "binding" in console
    assert "private" not in console and console.rstrip().endswith("] refused")


def test_catalog_preview_reports_bounded_saved_inventory_differences(import_request, tmp_path, monkeypatch):
    from hashlib import sha256

    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    source = build_two_npc_library(tmp_path / "private-preview-root")
    removed = source / "a-remove.md"
    removed.write_text("old", encoding="utf-8")
    record = source / "worlds" / "saltmarch" / "world.md"
    inventory, _ = import_request("v1_catalog_refresh", source=str(source), archive_id="private-preview-archive")
    args = {"archive_id": "private-preview-archive", "generation": inventory["generation"],
            "selection": {"whole_library": True}}
    removed.unlink()
    hostile = "b-escaped-" + "\u202e" * 35 + ".md"
    (source / hostile).write_text("new", encoding="utf-8")
    before = sha256(record.read_bytes()).hexdigest()
    record.write_bytes(record.read_bytes() + b"\nprivate-preview-content\n")

    body, console = import_request("v1_catalog_preview", status=409, **args)
    assert body == {"error": "source_changed",
                    "message": "The selected V1 evidence changed. Refresh the inventory and preview again."}
    evidence, = (line for line in console.splitlines() if "source_changed" in line)
    assert "Preview inventory comparison" in evidence and "3 differing entries" in evidence
    assert "'a-remove.md' (removed)" in evidence
    assert "b-escaped-\\u202e" in evidence and " ... " in evidence and "(added)" in evidence
    assert "'worlds/saltmarch/world.md' (size, content)" in evidence
    assert all(value not in console for value in (str(source), args["archive_id"], args["generation"],
                                                   "private-preview-content", before, "\u202e"))
    for number in range(10):
        (source / f"e-{number:02}.md").write_text("new", encoding="utf-8")
    _, console = import_request("v1_catalog_preview", status=409, **args)
    evidence, = (line for line in console.splitlines() if "source_changed" in line)
    assert "13 differing entries" in evidence and "5 more" in evidence
    assert all(f"'e-{number:02}.md' (added)" in evidence for number in range(6))
    assert "'e-06.md'" not in evidence and "world.md" not in evidence
    assert console.rstrip().endswith("] refused") and len({line.split()[0] for line in console.splitlines()}) == 1


@pytest.mark.parametrize("moment", ["take", "read", "verify"])
def test_catalog_preview_keeps_scanner_race_details_in_the_console(import_request, tmp_path, monkeypatch, moment):
    from grimoire.migrate_v1 import SourceChanged

    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    source = build_two_npc_library(tmp_path / "private-preview-root")
    inventory, _ = import_request("v1_catalog_refresh", source=str(source), archive_id=ARCHIVE)

    def changing(*args, **kwargs):
        raise SourceChanged.during_read("worlds/realm/world.md", "file identity changed")

    replaces = {"take": classmethod(changing), "read": changing, "verify": changing}
    method = moment if moment != "verify" else "verify_unchanged"
    monkeypatch.setattr(Snapshot, method, replaces[moment])
    body, console = import_request("v1_catalog_preview", status=409, archive_id=ARCHIVE,
                                   generation=inventory["generation"], selection={"whole_library": True})
    assert body["error"] == "source_changed" and "world.md" not in body["message"]
    assert "source_changed - V1 Preview" in console and "worlds/realm/world.md" in console
    assert "file identity changed" in console and console.rstrip().endswith("] refused")


@pytest.mark.parametrize(("condition", "reason", "detail"), [
    ("early_root", "archive_source_conflict", "registered source root identity changed"),
    ("opened_root", "source_changed", "0 differing entries; source root identity changed"),
    ("blocked", "source_changed", "source interpretation became blocked"),
    ("group", "source_changed", "selected campaign group identity changed"),
])
def test_catalog_preview_reports_root_and_interpretation_without_guessing_filenames(
        import_request, tmp_path, monkeypatch, condition, reason, detail):
    from grimoire.import_v1 import catalog
    from import_fixtures import CAMPAIGN_ID

    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    source = build_two_npc_library(tmp_path / "private-preview-root")
    inventory, _ = import_request("v1_catalog_refresh", source=str(source), archive_id=ARCHIVE)
    if condition == "early_root":
        identity = catalog.identity

        def moved(path):
            device, inode = identity(path)
            return (device, inode + 1) if path == source else (device, inode)

        monkeypatch.setattr(catalog, "identity", moved)
    elif condition == "opened_root":
        take = Snapshot.take

        def moved_snapshot(cls, *args, **kwargs):
            snapshot = take(*args, **kwargs)
            device, inode = snapshot._root_identity
            snapshot._root_identity = device, inode + 1
            return snapshot

        monkeypatch.setattr(Snapshot, "take", classmethod(moved_snapshot))
    else:
        interpret = catalog._interpret

        def changed(ctx):
            result = interpret(ctx)
            if condition == "blocked":
                result["status"] = "blocked"
            else:
                result["campaigns"][0]["group_identity"] = "changed-group"
            return result

        monkeypatch.setattr(catalog, "_interpret", changed)
    body, console = import_request("v1_catalog_preview", status=409, archive_id=ARCHIVE,
                                   generation=inventory["generation"], selection={"campaigns": [CAMPAIGN_ID]})
    assert body["error"] == reason and detail not in body["message"]
    assert reason + " - V1 Preview" in console and detail in console and console.rstrip().endswith("] refused")
    assert all(value not in console for value in (str(source), CAMPAIGN_ID, "world.md", "campaign.md"))


def test_catalog_preview_scoped_verification_leaves_unselected_edits_out_of_the_console(
        import_request, tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    source = build_two_npc_library(tmp_path / "private-preview-root")
    inventory, _ = import_request("v1_catalog_refresh", source=str(source), archive_id=ARCHIVE)
    record = source / "worlds" / "saltmarch" / "world.md"
    record.write_bytes(record.read_bytes() + b"\nother scope changed\n")
    body, console = import_request("v1_catalog_preview", archive_id=ARCHIVE, generation=inventory["generation"],
                                   selection={"worlds": ["realm"]})
    assert body["writes"] > 0 and "source_changed" not in console and "world.md" not in console


def test_v1_terminal_progress_reports_only_the_paths_actually_committed(import_request, tmp_path):
    source = build_two_npc_library(tmp_path / "private-source")
    scan, scan_log = import_request("v1_scan", source=str(source), archive_id=ARCHIVE)
    assert scan["status"] == "ready_for_review"
    assert "Preparing V1 inventory for review" in scan_log
    proposal, preview_log = import_request("v1_preview", scan=scan["scan"])
    staged = proposal["writes"]
    assert staged > 0
    phases = ["verifying reviewed V1 snapshot", "Mapping verified V1 records", "Planning V1 sources",
              "Planning V1 definitions", "Planning V1 campaigns", "Planning V1 images", "Staging V1 paths for review",
              f"V1 paths staged for review ({staged} paths)", "Preparing V1 proposal for review"]
    positions = [preview_log.index(phase) for phase in phases]
    assert positions == sorted(positions)
    assert "Committing V1 transaction" not in preview_log

    # A second preview before the first lands becomes stale at the destination check.
    stale, _ = import_request("v1_preview", scan=scan["scan"])
    approval = {"proposal": proposal["proposal"], "digest": proposal["digest"]}
    wrong, wrong_log = import_request("proposal_apply", status=409, proposal=approval["proposal"], digest="wrong")
    assert wrong["error"] == "stale_approval"
    assert "Checking approved V1 bytes" in wrong_log and "Rechecking V1 destination" not in wrong_log
    applied, apply_log = import_request("proposal_apply", **approval)
    result = applied["result"]["written"]
    written = len(result) if isinstance(result, list) else result
    with LibraryStore.open(tmp_path / "lib", writable=False) as reopened:
        settlement = reopened.import_outcome(proposal["proposal"])
    assert written == staged == settlement["written"]
    committed = f"V1 transaction committed ({written} paths)"
    assert apply_log.index("Checking approved V1 bytes") < apply_log.index("Rechecking V1 destination")
    committing = f"Committing V1 transaction ({staged} staged paths)"
    assert apply_log.index("Rechecking V1 destination") < apply_log.index(committing) < apply_log.index(committed)
    assert sum(line.endswith("] " + committed) for line in apply_log.splitlines()) == 1
    for phase in ("Staging approved V1 import", "Publishing approved V1 import"):
        assert f"{phase} ({written} total paths)" in apply_log
        assert f"{phase} ({written} processed paths)" in apply_log

    refused, stale_log = import_request("proposal_apply", status=409, proposal=stale["proposal"], digest=stale["digest"])
    assert refused["error"] == "stale" and "Rechecking V1 destination" in stale_log
    assert "Committing V1 transaction" not in stale_log + wrong_log
    assert "V1 transaction committed" not in stale_log + wrong_log

    repeat, repeat_log = import_request("v1_preview", scan=scan["scan"])
    assert repeat["writes"] == 0 and "V1 paths staged for review (0 paths)" in repeat_log
    assert repeat["state"] == "unchanged" and repeat["proposal"] is None
    assert "No V1 changes to apply (0 paths)" in repeat_log
    assert all(phase not in repeat_log for phase in ("Rechecking V1 destination", "Committing V1 transaction",
                                                    "V1 transaction committed"))
    log = scan_log + preview_log + wrong_log + apply_log + stale_log + repeat_log
    for private in (str(source), ARCHIVE, "saltmarch", scan["scan"], approval["proposal"], approval["digest"]):
        assert private not in log


def test_card_approval_never_announces_v1_progress(import_request):
    data = base64.b64encode(json.dumps(V3).encode()).decode()
    proposal, _ = import_request("card_preview", card=data)
    applied, log = import_request("proposal_apply", proposal=proposal["proposal"], digest=proposal["digest"], kind="v1")
    assert applied["kind"] == "card" and applied["state"] == "applied"
    assert "imports.proposal_apply" in log and "V1" not in log


@pytest.mark.skipif(shutil.which("node") is None, reason="Node is not installed")
def test_the_import_page_reviews_approves_and_writes_a_change_set_end_to_end(app, tmp_path):
    _api, device, folder = app
    document = tmp_path / "changeset.json"
    document.write_text(json.dumps(_document(device)), encoding="utf-8")
    before = files_of(folder)
    server = AppServer(device.api)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.address
        result = subprocess.run([shutil.which("node"), "--test", "--test-reporter=tap", str(JS / "import.e2e.mjs")],
                                capture_output=True, text=True, timeout=180, check=False,
                                env={**os.environ, "GRIMOIRE_APP": f"http://{host}:{port}", "GRIMOIRE_TOKEN": server.token,
                                     "GRIMOIRE_CHANGESET": str(document)})
    finally:
        server.close()
        thread.join(10)
    assert result.returncode == 0, result.stdout[-6000:] + result.stderr[-3000:]
    assert "# pass 1" in result.stdout
    assert files_of(folder) != before  # the page's approval wrote into the library


@pytest.mark.skipif(shutil.which("node") is None, reason="Node is not installed")
def test_the_import_page_lists_a_folder_of_cards_and_approves_them_in_one_review(app, tmp_path):
    api, device, folder = app
    mara = json.dumps(V3).encode("utf-8")
    held = api.call("imports.card_preview", {"card": base64.b64encode(mara).decode("ascii"), "origin": "mara.json"})
    api.call("imports.proposal_apply", {"proposal": held["proposal"], "digest": held["digest"]})
    cards = tmp_path / "cards"
    cards.mkdir()
    (cards / "mara.png").write_bytes(png_card(mara))                       # the card the library holds, with its picture
    (cards / "ilse.png").write_bytes(png_card(card(name="Ilse Dorn", character_book=None), shade=30))
    (cards / "tobin.json").write_text(json.dumps(card(name="Tobin Marsh")), encoding="utf-8")
    (cards / "picture.png").write_bytes(png())
    # a card elsewhere of the same name as one in the batch: a name is reported, never an identity
    other = api.call("imports.card_preview", {"card": base64.b64encode(json.dumps(card(
        name="Tobin Marsh", description="Another Tobin, already in the library.")).encode("utf-8")).decode("ascii"),
        "target": "card:another-tobin"})
    api.call("imports.proposal_apply", {"proposal": other["proposal"], "digest": other["digest"]})
    before = files_of(folder)
    server = AppServer(device.api)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.address
        result = subprocess.run([shutil.which("node"), "--test", "--test-reporter=tap", str(JS / "import_batch.e2e.mjs")],
                                capture_output=True, text=True, timeout=240, check=False,
                                env={**os.environ, "GRIMOIRE_APP": f"http://{host}:{port}", "GRIMOIRE_TOKEN": server.token,
                                     "GRIMOIRE_BATCH": str(cards)})
    finally:
        server.close()
        thread.join(10)
    assert result.returncode == 0, result.stdout[-6000:] + result.stderr[-3000:]
    assert "# pass 1" in result.stdout
    after = files_of(folder)
    written = {path for path in after if before.get(path) != after[path]}
    # the one approval wrote both cards of the first review: the new card, and the picture onto the card already here
    assert any(path.startswith("sources/card/ilse-dorn/_source/records/character/") for path in written)
    assert "sources/card/mara-vell/_source/placements/character/mara-vell/avatar.json" in written
    assert sum(path.startswith("assets/blobs/") for path in written) == 2
    # the stale second review wrote nothing: the only Tobin card besides the seeded one is the one imported beside it
    assert {path.split("/")[2] for path in after if path.startswith("sources/card/") and "tobin" in path} == \
        {"another-tobin", "tobin-marsh"}


@pytest.mark.skipif(shutil.which("node") is None, reason="Node is not installed")
def test_the_import_page_finds_a_card_and_says_every_review_state(app, tmp_path):
    _api, device, folder = app
    card = tmp_path / "mara.json"
    card.write_text(json.dumps(V3), encoding="utf-8")
    (tmp_path / "mara.png").write_bytes(png_card(V3))
    (tmp_path / "picture.png").write_bytes(png())
    before = files_of(folder)
    server = AppServer(device.api)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.address
        result = subprocess.run([shutil.which("node"), "--test", "--test-reporter=tap", str(JS / "import_card.e2e.mjs")],
                                capture_output=True, text=True, timeout=180, check=False,
                                env={**os.environ, "GRIMOIRE_APP": f"http://{host}:{port}", "GRIMOIRE_TOKEN": server.token,
                                     "GRIMOIRE_CARD": str(card), "GRIMOIRE_CARD_PNG": str(tmp_path / "mara.png"),
                                     "GRIMOIRE_PNG": str(tmp_path / "picture.png")})
    finally:
        server.close()
        thread.join(10)
    assert result.returncode == 0, result.stdout[-6000:] + result.stderr[-3000:]
    assert "# pass 1" in result.stdout
    # the page wrote nothing itself: only the approval made beside it (the stale case) reached the library
    written = set(files_of(folder)) - set(before)
    cards = {path for path in written if path.startswith("sources/card")}
    assert cards and all(path == "sources/card" or path.startswith("sources/card/mara-vell") for path in cards)


@pytest.mark.skipif(shutil.which("node") is None, reason="Node is not installed")
@pytest.mark.parametrize(("disk_full_at", "unverified_expressions"), [
    ("", False), ("before", False), ("after", False), ("", True),
], ids=["ordinary", "disk-full-before", "disk-full-after", "unverified-expressions"])
def test_the_import_page_keeps_a_v1_runs_report_after_the_write(tmp_path, monkeypatch, disk_full_at,
                                                              unverified_expressions):
    private = tmp_path / "profile"
    private.mkdir()
    monkeypatch.setenv("HOME", str(private))
    monkeypatch.setenv("USERPROFILE", str(private))
    from grimoire.reviewapi import api as review
    monkeypatch.setattr(review, "V1_FILES_PER_PAGE", 3)
    v1 = build_two_npc_library(tmp_path / "v1")
    (v1 / "worlds/saltmarch/characters/seraphine/voice_anchor.md").write_text("Synthetic voice note.", encoding="utf8")
    if unverified_expressions:
        manifest = v1 / MARA / "assets/older/expressions/manifest.json"
        data = json.loads(manifest.read_bytes())
        manifest.write_text(json.dumps({**data, "content_digest": "0" * 64}), encoding="utf8")
    folder = secured(tmp_path / "lib")
    with Device(folder) as device:
        if disk_full_at:
            ops = device.table.store._access.ops
            replace = ops.replace

            def full(src, dst):
                before = Path(dst).name == "journal.json" and b"grimoire.journal/2" in Path(src).read_bytes()
                after = Path(src).name.startswith("rec") and Path(dst).is_relative_to(folder / "sources")
                if (before and disk_full_at == "before") or (after and disk_full_at == "after"):
                    raise OSError(errno.ENOSPC, "synthetic full device")
                replace(src, dst)

            monkeypatch.setattr(ops, "replace", full)
        server = AppServer(device.api)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            host, port = server.address
            result = subprocess.run([shutil.which("node"), "--test", "--test-reporter=tap", str(JS / "import_v1.e2e.mjs")],
                                    capture_output=True, text=True, timeout=180, check=False,
                                    env={**os.environ, "GRIMOIRE_APP": f"http://{host}:{port}", "GRIMOIRE_TOKEN": server.token,
                                         "GRIMOIRE_V1": str(v1), "GRIMOIRE_ARCHIVE": ARCHIVE,
                                         "GRIMOIRE_DISK_FULL": disk_full_at,
                                         "GRIMOIRE_UNVERIFIED_EXPRESSIONS": "1" if unverified_expressions else ""})
        finally:
            server.close()
            thread.join(10)
    assert result.returncode == 0, result.stdout[-6000:] + result.stderr[-3000:]
    assert "# pass 1" in result.stdout
