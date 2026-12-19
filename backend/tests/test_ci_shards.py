"""The CI shards together run every test file exactly once (docs/TESTING.md#ci-gate)."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import SHARDS, shard_of

TESTS = Path(__file__).parent
WORKFLOW = TESTS.parents[1] / ".github" / "workflows" / "ci.yml"
UBUNTU_MIGRATION = "(matrix.os == 'ubuntu-24.04' && matrix.shard == 'rest-late') && 45"
COMPAT_BUDGET = "${{ matrix.timeout || " + UBUNTU_MIGRATION + " || 30 }}"
WINDOWS_LATE = ("late-other", "late-v1-a-f", "late-v1-g-p", "late-v1-q-r", "late-v1-s-z")


def _collected(shard: str) -> set[str]:
    env = {**os.environ, "GRIMOIRE_TEST_SHARD": shard}
    out = subprocess.run([sys.executable, "-m", "pytest", str(TESTS), "--collect-only", "-q", "-p", "no:cacheprovider"],
                         capture_output=True, text=True, env=env, cwd=TESTS.parent, check=True).stdout
    return {path.replace("\\", "/") + separator + node for line in out.splitlines()
            for path, separator, node in [line.partition("::")] if separator}


def test_the_shards_partition_every_test_file():
    files = {path.name for path in TESTS.glob("test_*.py")}
    parts = {shard: {name for name in files if shard_of(name) == shard} for shard in SHARDS}
    assert all(parts.values()) and set().union(*parts.values()) == files
    assert sum(len(part) for part in parts.values()) == len(files)
    assert {"test_sync_faults.py", "test_import_v1_recovery.py"} <= parts["explorations"]
    assert {"test_store_recovery.py", "test_rebasestore_recovery.py"} <= parts["store-explorations"]
    assert parts["deletion-explorations"] == {"test_store_deletion_recovery.py"}
    assert {"test_sync_shards.py", "test_sync_ledger.py"} <= parts["sync"]
    assert {"test_peersync.py", "test_peersync_resolve.py", "test_peersync_ledger.py"} <= parts["peersync"]
    assert {"test_store_replica.py", "test_imagestore_scenarios.py", "test_store_delete.py"} <= parts["stores"]
    assert {"test_scene_runner.py", "test_scene_staging.py", "test_scene_turn_merge.py"} <= parts["scenes"]
    remaining = files - set().union(*(parts[shard] for shard in
                                      ("store-explorations", "deletion-explorations", "explorations",
                                       "sync", "peersync", "stores", "scenes")))
    old_app = {name for name in remaining if name.startswith("test_app") or "_page" in name}
    assert parts["app"] | parts["app-late"] == old_app
    assert parts["rest"] | parts["rest-late"] == remaining - old_app
    assert {"test_app_dictation.py", "test_app_listen.py"} <= parts["app"]
    assert {"test_app_play.py", "test_app_play_js.py", "test_app_play_story.py", "test_app_shelf.py",
            "test_app_shell.py", "test_campaign_page.py", "test_library_pages.py"} <= parts["app-late"]
    assert {"test_ci_shards.py", "test_import_v1_mapping.py"} <= parts["rest"]
    assert {"test_judgepanel.py", "test_providers_adapter.py", "test_speech_local.py"} <= parts["rest-late"]


@pytest.mark.parametrize(("name", "shard"), [
    ("test_app_plays.py", "app-late"),
    ("test_app_play.py", "app-late"),
    ("test_app_plan.py", "app"),
    ("test_app_play_store.py", "stores"),
    ("test_app_play_scene.py", "scenes"),
    ("test_app_play_faults.py", "explorations"),
    ("test_i.py", "rest"),
    ("test_j.py", "rest-late"),
    ("test_j_page.py", "app-late"),
    ("test_j_sync.py", "sync"),
])
def test_shard_boundaries_and_priority(name, shard):
    assert shard_of(name) == shard


def test_windows_parts_keep_priority_and_cover_the_original_files():
    from conftest import part_of

    for name in (path.name for path in TESTS.glob("test_*.py")):
        if shard_of(name) == "rest-late":
            assert part_of(name) in WINDOWS_LATE
        else:
            assert part_of(name) == shard_of(name)
    for letters, part in zip(("abcdef", "ghijklmnop", "qr", "stuvwxyz"), WINDOWS_LATE[1:], strict=True):
        for letter in letters:
            assert part_of(f"test_v1_{letter}.py") == part
    for name in ("test_voice.py", "test_v1_2.py", "test_v1.py"):
        assert part_of(name) == "late-other"
    for key, shard in (("sync", "sync"), ("scene", "scenes"), ("page", "app-late"),
                       ("store", "stores"), ("recovery", "explorations")):
        assert part_of(f"test_v1_{key}.py") == shard


@pytest.mark.skipif(bool(os.environ.get("GRIMOIRE_TEST_SHARD")), reason="checked by unsharded runs")
def test_windows_parts_match_the_full_late_collection():
    whole = _collected("rest-late")
    parts = [_collected(part) for part in WINDOWS_LATE]
    assert all(parts) and set().union(*parts) == whole
    assert sum(map(len, parts)) == len(whole)


@pytest.mark.skipif(bool(os.environ.get("GRIMOIRE_TEST_SHARD")),
                    reason="checked once, by the unsharded jobs")
def test_collection_under_each_shard_is_disjoint_and_complete():
    whole = _collected("")
    parts = [_collected(shard) for shard in SHARDS]
    assert all(parts) and set().union(*parts) == whole and sum(len(part) for part in parts) == len(whole)


@pytest.mark.skipif(bool(os.environ.get("GRIMOIRE_TEST_SHARD")), reason="checked once, by the unsharded runs")
def test_shards_joined_by_plus_run_together_and_a_wrong_name_is_refused():
    for first, second in [("peersync", "deletion-explorations"), ("app", "app-late"), ("rest", "rest-late")]:
        assert _collected(first + "+" + second) == _collected(first) | _collected(second)
    for wrong in ("peersync+nowhere", "peersync+peersync", "+", "rest-late+late-other",
                  "late-v1-q-r+rest-late", "late-v1-g-p+late-v1-g-p"):
        env = {**os.environ, "GRIMOIRE_TEST_SHARD": wrong}
        result = subprocess.run([sys.executable, "-m", "pytest", str(TESTS), "--collect-only", "-q", "-p", "no:cacheprovider"],
                                capture_output=True, text=True, env=env, cwd=TESTS.parent, check=False)
        assert result.returncode != 0 and "GRIMOIRE_TEST_SHARD" in result.stderr + result.stdout, wrong


def _compat_cells() -> list[tuple[str, str, str | None, int | None]]:
    """The compat matrix's cells, read structurally (no YAML dependency): the ``os`` x ``python`` x
    ``shard`` product, and one cell per ``include`` entry. Each entry must name an OS outside the
    product, so that GitHub adds it as a cell of its own rather than merging it into the product's."""
    text = WORKFLOW.read_text(encoding="utf-8")
    compat = text[text.index("\n  compat:"):]
    matrix = compat[compat.index("      matrix:\n"):compat.index("    steps:")]
    assert not re.search(r"""(?m)^[ \t]+['"]?exclude['"]?[ \t]*:""", matrix), "compat matrix excludes cells"
    product, _, include = matrix.partition("        include:\n")
    assert not re.search(r"""(?m)^[ \t]+['"]?timeout['"]?[ \t]*:""", product), "timeout is a compat matrix axis"
    dimensions = {key: [value.strip().strip('"') for value in values.split(",")]
                  for key, values in re.findall(r"\n        (os|python|shard): \[(.+?)\]", product)}
    cells = [(os_name, python, shard, None) for os_name in dimensions["os"] for python in dimensions["python"]
             for shard in dimensions.get("shard", [None])]
    for os_name, body in re.findall(r"^ {10}- os: (\S+)\n((?:^ {12}.+\n)*)", include, re.MULTILINE):
        assert os_name not in dimensions["os"], f"an include entry for {os_name} would merge into the product"
        python = re.search(r'python: "([\d.]+)"', body)
        shard = re.search(r"shard: (\S+)", body)
        timeout = re.search(r"""(?m)^ {12}['"]?timeout['"]?[ \t]*:[ \t]*(\S+)""", body)
        cells.append((os_name, python.group(1), shard.group(1) if shard else None,
                      int(timeout.group(1)) if timeout else None))
    return cells


def test_the_workflow_runs_every_shard_on_every_sharded_os():
    """Every OS and Python runs each shard exactly once, and the compat job passes the shard on."""
    cells = _compat_cells()
    assert len(cells) + len(SHARDS) + 1 == 53  # Compatibility, domain and voice.
    assert len(cells) == len({cell[:3] for cell in cells})
    runs: dict[tuple[str, str], list[str]] = {}
    jobs: dict[tuple[str, str], list[str]] = {}
    for os_name, python, shard, _ in cells:
        assert shard is not None, f"{os_name} py{python} runs the whole suite in one job"
        runs.setdefault((os_name, python), []).extend(shard.split("+"))
        jobs.setdefault((os_name, python), []).append(shard)
    windows = ("windows-latest", "3.11")
    windows_shards = (set(SHARDS) - {"rest-late"}) | set(WINDOWS_LATE)
    for key, shards in runs.items():
        assert sorted(shards) == sorted(windows_shards if key == windows else SHARDS), (key, shards)
    individual = {("ubuntu-24.04", "3.12"), ("ubuntu-24.04", "3.13"), ("windows-latest", "3.11")}
    mac = ("macos-latest", "3.11")
    assert set(jobs) == individual | {mac}
    for cell in individual:
        assert sorted(jobs[cell]) == sorted(windows_shards if cell == windows else SHARDS)
    assert set(jobs[mac]) == {"store-explorations+deletion-explorations+explorations+sync+peersync",
                             "stores+scenes+app+app-late", "rest", "rest-late"}
    text = WORKFLOW.read_text(encoding="utf-8")
    compat = text[text.index("\n  compat:"):]
    step = compat[compat.index("run: python -m pytest"):]
    assert re.match(r"run: python -m pytest backend/tests -q\n\s+env:\n\s+GRIMOIRE_TEST_SHARD: \$\{\{ matrix.shard \}\}", step)


def test_the_workflow_applies_only_the_bounded_compat_timeout_overrides():
    text = WORKFLOW.read_text(encoding="utf-8")
    domain_at, voice_at, compat_at = (text.index(f"\n  {name}:") for name in ("domain", "voice", "compat"))
    domain_timeout = "\n    timeout-minutes: ${{ (matrix.shard == 'rest' || matrix.shard == 'rest-late') && 60 || 30 }}\n"
    assert domain_timeout in text[domain_at:voice_at], "unexpected domain timeout overrides"
    assert "\n    timeout-minutes: 20\n" in text[voice_at:compat_at]
    assert f"\n    timeout-minutes: {COMPAT_BUDGET}\n" in text[compat_at:], "compat does not apply the cell timeout"
    overrides = {(os_name, python, shard): timeout for os_name, python, shard, timeout in _compat_cells()
                 if timeout is not None}
    assert overrides == {("macos-latest", "3.11", "stores+scenes+app+app-late"): 45,
                         ("windows-latest", "3.11", "explorations"): 45,
                         ("windows-latest", "3.11", "app"): 45,
                         ("windows-latest", "3.11", "scenes"): 45,
                         ("windows-latest", "3.11", "app-late"): 45,
                         ("windows-latest", "3.11", "rest"): 45,
                         **{("windows-latest", "3.11", part): 90
                            for part in WINDOWS_LATE}}, "unexpected compat timeout overrides"


def test_windows_parts_cannot_be_lost_repeated_replaced_or_retimed(tmp_path, monkeypatch):
    original = WORKFLOW.read_text(encoding="utf-8")
    cell = '          - os: windows-latest\n            python: "3.11"\n            shard: late-v1-g-p\n            timeout: 90\n'
    assert original.count(cell) == 1
    modified = tmp_path / "ci.yml"
    monkeypatch.setattr(sys.modules[__name__], "WORKFLOW", modified)
    for replacement in ("", cell * 2, cell.replace("late-v1-g-p", "rest-late")):
        modified.write_text(original.replace(cell, replacement), encoding="utf-8")
        with pytest.raises(AssertionError):
            test_the_workflow_runs_every_shard_on_every_sharded_os()
    modified.write_text(original.replace(cell, cell.replace("90", "100")), encoding="utf-8")
    with pytest.raises(AssertionError, match="unexpected compat timeout overrides"):
        test_the_workflow_applies_only_the_bounded_compat_timeout_overrides()


def test_the_domain_job_runs_every_shard_once():
    """The domain job (Ubuntu, Python 3.11) runs each shard exactly once and passes the shard on."""
    text = WORKFLOW.read_text(encoding="utf-8")
    domain = text[text.index("\n  domain:"):text.index("\n  compat:")]
    matrix = domain[domain.index("      matrix:\n"):domain.index("    steps:")]
    assert not re.search(r"""(?m)^[ \t]+['"]?(include|exclude)['"]?[ \t]*:""", matrix), "domain matrix overrides cells"
    shards = re.search(r"\n        shard: \[(.+?)\]", matrix)
    assert shards, "the domain job is not sharded"
    listed = [value.strip() for value in shards.group(1).split(",")]
    assert len(listed) == len(set(listed)) and sorted(listed) == sorted(SHARDS)
    step = domain[domain.index("run: python -m pytest"):]
    assert re.match(r"run: python -m pytest backend/tests -q\n\s+env:\n\s+GRIMOIRE_TEST_SHARD: \$\{\{ matrix.shard \}\}", step)


@pytest.mark.parametrize(("job", "excluded", "validate", "message"), [
    ("domain", '        exclude:\n          - shard: app-late\n',
     test_the_domain_job_runs_every_shard_once, "domain matrix overrides cells"),
    ("compat", '        "exclude":\n          - os: ubuntu-24.04\n            python: "3.12"\n            shard: app-late\n',
     test_the_workflow_runs_every_shard_on_every_sharded_os, "compat matrix excludes cells"),
])
def test_the_workflow_validation_refuses_excluded_cells(job, excluded, validate, message, tmp_path, monkeypatch):
    text = WORKFLOW.read_text(encoding="utf-8")
    matrix = text.index("\n        shard: [", text.index(f"\n  {job}:"))
    following_line = text.index("\n", matrix + 1) + 1
    modified = tmp_path / "ci.yml"
    modified.write_text(text[:following_line] + excluded + text[following_line:], encoding="utf-8")
    monkeypatch.setattr(sys.modules[__name__], "WORKFLOW", modified)
    with pytest.raises(AssertionError, match=message):
        validate()


def test_the_workflow_validation_rejects_unused_and_misplaced_timeouts(tmp_path, monkeypatch):
    text = WORKFLOW.read_text(encoding="utf-8")
    modified = tmp_path / "ci.yml"
    monkeypatch.setattr(sys.modules[__name__], "WORKFLOW", modified)
    for changed in ("30", "${{ matrix.timeout || 30 }}",
                    COMPAT_BUDGET.replace("matrix.os == 'ubuntu-24.04' && ", ""),
                    COMPAT_BUDGET.replace("rest-late", "app"),
                    "${{ " + UBUNTU_MIGRATION + " || matrix.timeout || 30 }}"):
        modified.write_text(text.replace(COMPAT_BUDGET, changed), encoding="utf-8")
        with pytest.raises(AssertionError, match="compat does not apply the cell timeout"):
            test_the_workflow_applies_only_the_bounded_compat_timeout_overrides()
    moved = text.replace("shard: app-late\n            timeout: 45\n", "shard: app-late\n")
    moved = moved.replace("shard: peersync\n", "shard: peersync\n            timeout: 45\n")
    modified.write_text(moved, encoding="utf-8")
    with pytest.raises(AssertionError, match="unexpected compat timeout overrides"):
        test_the_workflow_applies_only_the_bounded_compat_timeout_overrides()

    domain_condition = "(matrix.shard == 'rest' || matrix.shard == 'rest-late') && 60"
    for replacement in ("matrix.shard == 'rest' && 60", domain_condition.replace("rest-late", "scenes")):
        modified.write_text(text.replace(domain_condition, replacement, 1), encoding="utf-8")
        with pytest.raises(AssertionError, match="unexpected domain timeout overrides"):
            test_the_workflow_applies_only_the_bounded_compat_timeout_overrides()
