"""Device provider registry and credential transactions, using synthetic accounts only."""
from dataclasses import dataclass, replace
from types import SimpleNamespace
import json
import os
import shutil

import pytest

from grimoire.app.config import ConfigError
from grimoire.app.inference import SettingsFile
from grimoire.providers.config import ProviderEndpoint, Secret
from grimoire.textapi import ApiRefused


class MemoryVault:
    def __init__(self):
        self.slots = {}
        self.fail_at = None
        self.locked = False

    def get(self, slot):
        if self.locked:
            raise RuntimeError("private-vault-backend-detail")
        return self.slots.get(slot)

    def put(self, slot, value):
        if len(self.slots) == self.fail_at:
            raise RuntimeError("private-vault-backend-detail")
        assert slot not in self.slots, "an import overwrote a saved key"
        self.slots[slot] = value


@dataclass
class Connection:
    source_id: str
    key: Secret | None
    kind: str = "openai_compatible"
    base_url: str = "https://example.invalid/custom/v1"
    protocol: str = "openai_chat"
    name: str = "Fixture"
    models: tuple = ("model-a",)
    primary: bool = False


def config(row, **changes):
    endpoint = ProviderEndpoint(row["id"], row["base_url"], protocol=row["protocol"], needs_key=row["auth"] != "none")
    return SimpleNamespace(endpoint=replace(endpoint, **changes), profile_id=row["id"], key_env=None)


def store_at(tmp_path, vault):
    from grimoire.app.provider_profiles import ProfileStore
    return ProfileStore(SettingsFile(tmp_path / "settings.json", protected=tmp_path / "library"), vault=vault)


def apply(store, rows, root, *, keys=True, origin="first", expected=None):
    return store.import_connections(origin, rows, keys, expected, root)


def test_distinct_profiles_resume_interrupted_vault_publication_without_plaintext(tmp_path):
    vault = MemoryVault()
    store = store_at(tmp_path, vault)
    source = tmp_path / "archive"
    source.mkdir()
    a = Connection("a", Secret("fixture-key-for-a"))
    b = Connection("b", Secret("fixture-key-for-b"))
    vault.fail_at = 1
    with pytest.raises(ApiRefused) as failed:
        apply(store, [a, b], source)
    assert "private-vault-backend-detail" not in str(failed.value)
    assert store.snapshot() == ({}, None)
    vault.fail_at = None
    apply(store, [a, b], source)
    profiles, etag = store.snapshot()
    assert len(profiles) == 2
    assert {p["auth"] for p in profiles.values()} == {"device"}
    assert {store.credentials(config(p), {}).api_key(p["id"]).reveal() for p in profiles.values()} == {
        "fixture-key-for-a", "fixture-key-for-b"}
    assert apply(store, [a, b], source, expected=etag) == {"added": 0, "existing": 2, "keys_saved": 0}
    assert store.snapshot()[1] == etag
    assert "archive" not in json.dumps(profiles)
    for path in tmp_path.rglob("*"):
        if path.is_file():
            assert b"fixture-key-" not in path.read_bytes()


def test_conflicts_before_staging_new_keys_and_stale_revision(tmp_path):
    vault = MemoryVault()
    store = store_at(tmp_path, vault)
    source = tmp_path / "archive"
    source.mkdir()
    a = Connection("a", Secret("fixture-old"))
    apply(store, [a], source)
    saved, etag = store.snapshot()
    b = Connection("b", Secret("fixture-new"))
    for conflict in (replace(a, key=Secret("fixture-rotated")), replace(a, models=("edited",))):
        with pytest.raises(ApiRefused):
            apply(store, [b, conflict], source, expected=etag)
        assert list(vault.slots.values()) == ["fixture-old"]
    with pytest.raises(ApiRefused):
        apply(store, [b], source, expected=None)
    assert store.snapshot() == (saved, etag)
    apply(store, [a], source, origin="second", expected=etag)
    assert len(store.snapshot()[0]) == 2


def test_omitted_keys_can_be_upgraded_and_missing_vault_never_uses_env(tmp_path):
    vault = MemoryVault()
    store = store_at(tmp_path, vault)
    source = tmp_path / "archive"
    source.mkdir()
    row = Connection("r", Secret("fixture-vault"), kind="openrouter", base_url="https://openrouter.ai/api/v1")
    vault.locked = True
    apply(store, [row], source, keys=False)
    profiles, etag = store.snapshot()
    p, = profiles.values()
    assert p["auth"] == "missing"
    env = {"OPENROUTER_API_KEY": "fixture-environment"}
    with pytest.raises(ConfigError):
        store.credentials(config(p), env)
    with pytest.raises(ApiRefused):
        apply(store, [row], source, expected=etag)
    vault.locked = False
    apply(store, [row], source, expected=etag)
    p, = store.snapshot()[0].values()
    assert p["auth"] == "device"
    for change in ({"base_url":"https://openrouter.ai/other"}, {"protocol":"anthropic_messages"}, {"needs_key":False}):
        with pytest.raises(ConfigError):
            store.credentials(config(p, **change), env)
    second_vault = MemoryVault()
    with pytest.raises(ConfigError):
        store_at(tmp_path, second_vault).credentials(config(p), env)
    dest2 = tmp_path / "other"
    dest2.mkdir()
    other = store_at(dest2, vault)
    apply(other, [replace(row, key=Secret("fixture-device-two"))], source)
    assert store.credentials(config(p), env).api_key(p["id"]).reveal() == "fixture-vault"


def test_keyless_connections_only_use_their_exact_first_party_env_or_explicit_anonymous_route(tmp_path):
    store = store_at(tmp_path, MemoryVault())
    source = tmp_path / "archive"
    source.mkdir()
    anthropic = Connection("native", None, kind="anthropic", base_url="https://api.anthropic.com/v1",
                           protocol="anthropic_messages")
    custom = replace(anthropic, source_id="custom", base_url="https://gateway.invalid/v1")
    local = Connection("anonymous", None, base_url="http://localhost:1234/v1")
    apply(store, [anthropic, custom, local], source)
    env = {"ANTHROPIC_API_KEY": "fixture-anthropic"}
    by_url = {row["base_url"]:row for row in store.snapshot()[0].values()}
    row = by_url[anthropic.base_url]
    assert store.credentials(config(row), env).api_key(row["id"]).reveal() == "fixture-anthropic"
    row = by_url[custom.base_url]
    with pytest.raises(ConfigError):
        store.credentials(config(row), env)
    row = by_url[local.base_url]
    assert store.credentials(config(row), env).api_key(row["id"]) is None


def test_linked_lock_or_settings_inside_backup_refused_before_writing(tmp_path):
    source = tmp_path / "backup"
    source.mkdir()
    store = store_at(source / "new", MemoryVault())
    with pytest.raises(ApiRefused):
        apply(store, [Connection("none", None)], source)
    assert list(source.iterdir()) == []
    private = tmp_path / "device"
    private.mkdir()
    archive_file = source / "report"
    archive_file.write_bytes(b"untouched")
    os.link(archive_file, private / "settings.json.lock")
    store = store_at(private, MemoryVault())
    with pytest.raises(ApiRefused):
        apply(store, [Connection("none", None)], source)
    assert [p.name for p in private.iterdir()] == ["settings.json.lock"]
    assert archive_file.read_bytes() == b"untouched"


def test_stored_protected_roots_checked_on_offline_activation(tmp_path):
    source = tmp_path / "backup"
    source.mkdir()
    device = tmp_path / "device"
    device.mkdir()
    store = store_at(device, MemoryVault())
    apply(store, [Connection("none", None)], source)
    row, = store.snapshot()[0].values()
    source.rmdir()
    assert store.credentials(config(row), {}).api_key(row["id"]) is None
    shutil.copytree(device, source)
    moved = store_at(source, MemoryVault())
    with pytest.raises(ApiRefused):
        moved.check_paths()


def test_settings_cannot_be_activated_inside_a_renamed_frozen_backup(tmp_path):
    source = tmp_path / "frozen"
    source.mkdir()
    store = store_at(tmp_path, MemoryVault())
    apply(store, [Connection("name", None)], source)
    relocated = tmp_path / "renamed"
    source.rename(relocated)
    registry, = tmp_path.glob("*.json")
    shutil.copyfile(registry, relocated / registry.name)
    with pytest.raises(ApiRefused):
        store_at(relocated, MemoryVault()).check_paths()


def test_activation_does_not_probe_a_disconnected_archive_volume(tmp_path, monkeypatch):
    source = tmp_path / "unmounted"
    source.mkdir()
    store = store_at(tmp_path, MemoryVault())
    apply(store, [Connection("name", None)], source)
    row, = store.snapshot()[0].values()
    source.rmdir()
    from grimoire.library import paths
    original = paths._realpath

    def disconnected(path):
        if path == source:
            raise AssertionError("the disconnected archive was consulted")
        return original(path)

    monkeypatch.setattr(paths, "_realpath", disconnected)
    assert store.credentials(config(row), {}).api_key(row["id"]) is None


def test_tampered_profile_registry_fails_closed(tmp_path):
    store = store_at(tmp_path, MemoryVault())
    source = tmp_path / "archive"
    source.mkdir()
    apply(store, [Connection("none", None)], source)
    registry, = tmp_path.glob("*.json")
    registry.write_text(registry.read_text().replace('"openai_compatible"', '"unsupported"'))
    with pytest.raises(ApiRefused):
        store.snapshot()


def test_private_backup_location_is_not_copied_into_plaintext_settings(tmp_path):
    store = store_at(tmp_path, MemoryVault())
    source = tmp_path / "private-fixture-backup-folder"
    source.mkdir()
    apply(store, [Connection("one", Secret(source.name))], source)
    registry, = tmp_path.glob("*.json")
    assert source.name.encode() not in registry.read_bytes()
