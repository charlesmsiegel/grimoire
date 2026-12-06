"""Provider import reads only the selected frozen archive. All records here are synthetic."""

import os

import pytest

from grimoire.import_v1 import ImportRefused
from grimoire.import_v1.provider_connections import read_connections


def record(path, **fields):
    lines = [f"{k}: '{str(v).replace(chr(39), chr(39) * 2)}'" for k, v in fields.items()]
    path.write_text("\n".join(["---", *lines, "---", ""]), encoding="utf-8")


def identity(path):
    info = path.stat()
    return info.st_dev, info.st_ino


@pytest.fixture
def source(tmp_path):
    root = tmp_path / "source"
    (root / "llm_connections").mkdir(parents=True)
    return root


def read(source, key=None):
    return read_connections(source, identity(source) if key is None else key)


def named(source, source_id, kind, **fields):
    record(source / "llm_connections" / (source_id + ".md"), kind=kind, **fields)


def test_format_two_reads_role_models_and_preserves_distinct_unselected_connections(source):
    record(source / "config.md", inference_format="2", active_connection_id="inactive",
           role_primary_provider="router", role_primary_model="primary/model",
           role_fast_provider="router", role_fast_model="fast/model",
           role_decision_provider="router", role_decision_model="primary/model",
           role_primary_fallback_provider="router", role_primary_fallback_model="alternate",
           use_scene="model", use_scene_provider="router", use_scene_model="scene/model",
           use_absorb="fast", use_absorb_provider="inactive", use_absorb_model="ignored",
           use_fake="model", use_fake_provider="inactive", use_fake_model="ignored",
           role_embedding_provider="inactive", role_embedding_model="embed-only")
    named(source, "router", "openrouter", model="retired-model", name="Reader's choice",
          base_url="https://wrong.example", api_key="synthetic-router-secret")
    named(source, "inactive", "openrouter", model="ignored", name="Reader's choice")
    named(source, "local", "openai_compatible", base_url="http://localhost:1234/v1/", name="Anonymous")
    result = read(source)
    found = {c.source_id: c for c in result.connections}
    assert set(found) == {"router", "inactive", "local"} and not result.skipped
    assert found["router"].name == found["inactive"].name == "Reader's choice"
    assert found["router"].models[0] == "primary/model"
    assert set(found["router"].models) == {"primary/model", "fast/model", "alternate", "scene/model"}
    assert len(found["router"].models) == 4 and found["router"].primary
    assert found["router"].base_url == "https://openrouter.ai/api/v1"
    assert found["router"].key.reveal() == "synthetic-router-secret"
    assert not found["inactive"].models and not found["inactive"].primary
    assert found["local"].protocol == "openai_chat" and found["local"].key is None
    assert found["local"].base_url == "http://localhost:1234/v1"
    assert "synthetic-router-secret" not in repr(result)


@pytest.mark.parametrize(("base", "want"), [
    ("", "https://api.anthropic.com/v1"),
    ("https://proxy.example/prefix", "https://proxy.example/prefix/v1"),
    ("https://proxy.example/prefix/v1/", "https://proxy.example/prefix/v1"),
])
def test_native_anthropic_matches_v1_messages_base_and_legacy_model(source, base, want):
    record(source / "config.md", active_connection_id="anth")
    named(source, "anth", "anthropic", base_url=base, model="author-model", name="Custom")
    conn, = read(source).connections
    assert (conn.kind, conn.protocol, conn.base_url, conn.models, conn.primary) == (
        "anthropic", "anthropic_messages", want, ("author-model",), True)


def test_skips_unsupported_or_invalid_profiles_without_exposing_input_values(source):
    record(source / "config.md", inference_format="2", openrouter_key="secret-flat")
    (source / "llm_connections" / ".migrated").write_text("1", encoding="utf-8")
    named(source, "claude-account", "claude", name="Subscription", api_key="secret-for-other-label")
    named(source, "invalid", "openai_compatible", name="Bad endpoint", base_url="https://person:password@example.org")
    named(source, "secret-flat", "openrouter", name="secret-for-other-label")
    named(source, "elsewhere", "openai_compatible", name="Remote plain HTTP", base_url="http://remote.example")
    named(source, "empty", "openai_compatible", name="Missing address")
    result = read(source)
    assert not result.connections and len(result.skipped) == 5
    assert {"Subscription", "Bad endpoint", "Missing address"} <= {item["name"] for item in result.skipped}
    assert all(item["reason"] for item in result.skipped)
    for forbidden in ("secret-flat", "secret-for-other-label", "person:password"):
        assert forbidden not in repr(result)


def test_global_flat_key_survives_inactive_provider_and_never_revives_deleted_record(source):
    record(source / "config.md", provider="claude", model="saved/model", openrouter_key="synthetic-flat-key")
    reader = read(source)
    conn, = reader.connections
    assert conn.source_id == "openrouter" and conn.models == ("saved/model",)
    assert not conn.primary and conn.key.reveal() == "synthetic-flat-key"
    (source / "llm_connections" / ".migrated").write_text("1", encoding="utf-8")
    assert not read(source).connections


def test_named_profile_wins_over_old_flat_fields(source):
    record(source / "config.md", provider="openrouter", model="flat", openrouter_key="stale-flat-secret")
    named(source, "openrouter", "openrouter", name="My provider", model="named", api_key="current-secret")
    conn, = read(source).connections
    assert conn.name == "My provider" and conn.models == ("named",) and conn.key.reveal() == "current-secret"


def test_format_two_can_seed_the_flat_key_but_uses_only_role_models(source):
    record(source / "config.md", inference_format="2", openrouter_key="synthetic-flat-router-key",
           active_connection_id="claude", model="retired", role_primary_provider="openrouter",
           role_primary_model="selected/model")
    conn, = read(source).connections
    assert conn.source_id == "openrouter" and conn.primary and conn.models == ("selected/model",)
    assert conn.key.reveal() == "synthetic-flat-router-key"
    (source / "llm_connections" / ".migrated").write_text("1", encoding="utf-8")
    assert not read(source).connections


@pytest.mark.parametrize("current", [False, True])
@pytest.mark.parametrize("empty", [False, True])
def test_unmigrated_placeholder_recovers_flat_connection_and_reports_it(source, current, empty):
    fields = {"inference_format": "2", "role_primary_provider": "openrouter",
              "role_primary_model": "current-choice"} if current else {"model": "legacy-choice"}
    record(source / "config.md", openrouter_key="synthetic-recovered", **fields)
    if empty:
        (source / "llm_connections" / "openrouter.md").write_bytes(b"")
    else:
        named(source, "openrouter", "unknown-kind")
    result = read(source)
    conn, = result.connections
    assert conn.key.reveal() == "synthetic-recovered" and conn.primary
    assert conn.models == (("current-choice",) if current else ("legacy-choice",))
    assert len(result.skipped) == 1
    (source / "llm_connections" / ".migrated").write_text("1")
    assert not read(source).connections


def test_unmigrated_legacy_primary_alone_keeps_model_less_provider(source):
    record(source / "config.md", active_connection_id="openrouter")
    conn, = read(source).connections
    assert conn.primary and conn.kind == "openrouter" and conn.models == () and conn.key is None


@pytest.mark.parametrize("base", ["https://gateway.example/v1?", "https://gateway.example/v1#",
                                  "https://gateway.example\\api/v1"])
def test_custom_base_must_leave_the_completion_suffix_in_the_path(source, base):
    named(source, "gateway", "openai_compatible", name="Gateway", base_url=base)
    evidence = read(source)
    assert not evidence.connections
    assert [row["name"] for row in evidence.skipped] == ["Gateway"]


def test_keys_encoded_in_public_url_are_withheld(source):
    named(source, "one", "openrouter", api_key="synthetic%secret")
    named(source, "gateway", "openai_compatible", base_url="https://gateway.example/synthetic%25secret/v1")
    evidence = read(source)
    assert [conn.source_id for conn in evidence.connections] == ["one"]
    assert evidence.skipped and "synthetic" not in repr(evidence)


def test_interrupted_provider_edit_must_be_reviewed_again(source, monkeypatch):
    from grimoire.import_v1 import _provider_files

    named(source, "one", "openrouter", model="reviewed-model")
    real = _provider_files._capture

    def capture(path, key):
        snapshot = real(path, key)
        named(source, "one", "openrouter", model="changed-after-reading")
        return snapshot

    monkeypatch.setattr(_provider_files, "_capture", capture)
    with pytest.raises(ImportRefused) as error:
        read(source)
    assert error.value.reason == "provider_source_changed"


def test_unrelated_content_never_affects_provider_review_but_key_edits_do(source):
    named(source, "a", "openrouter", api_key="first-synthetic-key")
    first = read(source).fingerprint
    (source / "worlds").mkdir()
    (source / "worlds" / "synthetic-story.md").write_bytes(b"unrelated")
    (source / "llm_connections" / "a.models.json").write_bytes(b"cache")
    assert read(source).fingerprint == first
    named(source, "a", "openrouter", api_key="second-synthetic-key")
    assert read(source).fingerprint != first


def test_wrong_registered_source_is_refused(source):
    with pytest.raises(ImportRefused):
        read(source, (0, 0))


@pytest.mark.parametrize("kind", ["symlink", "hardlink"])
def test_linked_connection_cannot_read_an_external_record(source, tmp_path, kind):
    outside = tmp_path / "outside.md"
    record(outside, kind="openrouter", api_key="external-key")
    try:
        if kind == "symlink":
            (source / "llm_connections" / "a.md").symlink_to(outside)
        else:
            os.link(outside, source / "llm_connections" / "a.md")
    except OSError:
        pytest.skip(f"{kind} creation unavailable")
    with pytest.raises(ImportRefused) as error:
        read(source)
    assert "external-key" not in str(error.value)


def test_case_alias_or_newer_format_never_becomes_an_empty_legacy_import(source):
    (source / "llm_connections").rename(source / "LLM_Connections")
    with pytest.raises(ImportRefused):
        read(source)
    (source / "LLM_Connections").rename(source / "llm_connections")
    record(source / "config.md", inference_format="3", openrouter_key="future-key")
    with pytest.raises(ImportRefused):
        read(source)


def test_refuses_oversized_input_before_interpreting_any_profile(source):
    (source / "llm_connections" / "big.md").write_bytes(b"x" * (4 * 1024 * 1024))
    with pytest.raises(ImportRefused):
        read(source)


@pytest.mark.parametrize("relative", ["llm_connections", "llm_connections/one.md", "llm_connections/.migrated",
                                      "config.md", "worlds"])
def test_same_filesystem_mount_is_refused_only_on_a_provider_input(source, tmp_path, monkeypatch, relative):
    from pathlib import Path

    from test_library_paths import fake_mounts

    named(source, "one", "openrouter", model="synthetic-model")
    record(source / "config.md", active_connection_id="one")
    (source / "llm_connections" / ".migrated").write_bytes(b"1")
    (source / "worlds").mkdir()
    top = Path(source.anchor)
    fake_mounts(tmp_path, monkeypatch, ("8:1", top, top), ("8:1", tmp_path / "outside", source / relative))
    if relative == "worlds":
        assert [c.source_id for c in read(source).connections] == ["one"]
    else:
        with pytest.raises(ImportRefused) as error:
            read(source)
        assert error.value.reason == "provider_source"
