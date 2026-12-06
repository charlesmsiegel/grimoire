"""Reviewed device-provider imports over the same operations the app serves."""
import json

import pytest

from grimoire.app.adapters import providers
from grimoire.app.appapi import AppApi
from grimoire.app.config import ConfigError, parse_model_config
from grimoire.textapi import ApiRefused
from import_fixtures import ARCHIVE, build_two_npc_library
from provider_servers import base_url, messages_lines, sse_lines, sse_server, stream
from review_fixtures import secured
from textapi_fixtures import Device
from v1_fixture import frontmatter, write


class MemoryVault(dict):
    def put(self, slot, value):
        self[slot] = value


def test_review_switch_and_restart(tmp_path, monkeypatch):
    home = tmp_path / "account"
    home.mkdir()
    for key in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(key, str(home))
    archive = build_two_npc_library(tmp_path / "v1")
    folder = secured(tmp_path / "library")
    path = tmp_path / "device" / "model.json"
    vault = MemoryVault()
    with (sse_server(stream(sse_lines())) as chat, sse_server(stream(messages_lines())) as messages):
        for name, kind, url in (("one", "openai_compatible", base_url(chat)),
                                ("two", "anthropic", base_url(messages))):
            write(archive, f"llm_connections/{name}.md", frontmatter([
                ("kind", kind), ("name", name), ("base_url", url), ("api_key", f"synthetic-key-{name}"),
                ("model", f"model-{name}"),
            ]))
        with Device(folder, runtime=False) as device:
            providers.configure(device.api, path, vault=vault, environ={})
            app = AppApi(device.api)
            active = app.call("providers.save_models", {"expected": None, "settings": {
                "provider_id": "original", "base_url": base_url(chat), "model": "old", "price_prompt": "2",
                "attempts": 2, "fallbacks": ["other"], "director": 0, "authoring": 1}})
            inventory = app.call("imports.v1_catalog_refresh", {"source": str(archive), "archive_id": ARCHIVE})
            args = {"archive_id": ARCHIVE, "generation": inventory["generation"], "include_keys": True}
            preview = app.call("imports.v1_providers_preview", args)
            assert sorted(r["name"] for r in preview["connections"]) == ["one", "two"]
            assert "synthetic-key" not in json.dumps(preview)
            assert not vault and not chat.requests and not messages.requests
            assert app.call("imports.v1_providers_apply", {"review_id": preview["review_id"]})["added"] == 2
            state = app.call("providers.models")
            assert active["etag"] == state["etag"]
            ids = {p["name"]: p["id"] for p in state["profiles"]}
            state = app.call("providers.activate_profile", {"id": ids["one"], "model": "chosen-on-device",
                                                           "expected": state["etag"]})
            assert state["settings"]["profile_id"] == ids["one"]
            assert state["settings"]["authoring"] == 1 and state["settings"]["director"] == 0
            assert state["settings"]["fallbacks"] == [] and state["settings"]["price_prompt"] is None
            assert not chat.requests and not messages.requests
            app.call("providers.test_call", {"expected": state["etag"]})
            route, headers, _body = chat.requests[0]
            assert route == "/v1/chat/completions" and headers["Authorization"] == "Bearer synthetic-key-one"
            assert not messages.requests
            saved = path.read_bytes()
            with pytest.raises(ApiRefused):
                app.call("providers.save_models", {"expected": state["etag"], "settings": {
                    **state["settings"], "base_url": base_url(messages)}})
            assert path.read_bytes() == saved
        archive.rename(tmp_path / "offline")
        with Device(folder, runtime=False) as device:
            providers.configure(device.api, path, vault=vault, environ={})
            app = AppApi(device.api)
            state = app.call("providers.models")
            assert state["generation"]["available"] and state["settings"]["profile_id"] == ids["one"]
            args = {"id": ids["two"], "model": "model-two", "expected": state["etag"]}
            keyslot = next(k for k, v in vault.items() if v == "synthetic-key-two")
            del vault[keyslot]
            with pytest.raises(ApiRefused):
                app.call("providers.activate_profile", args)
            assert path.read_bytes() == saved and app.call("providers.models")["generation"]["available"]
            vault[keyslot] = "synthetic-key-two"
            second = app.call("providers.activate_profile", args)
            assert next(p for p in second["profiles"] if p["id"] == ids["one"])["last_model"] == "chosen-on-device"
            app.call("providers.test_call", {"expected": second["etag"]})
            route, headers, _body = messages.requests[0]
            assert route == "/v1/messages" and headers["x-api-key"] == "synthetic-key-two"
            assert len(chat.requests) == 1
            with pytest.raises(ConfigError):
                parse_model_config(json.loads(path.read_text()))
            assert all(b"synthetic-key-" not in f.read_bytes() for f in path.parent.iterdir() if f.is_file())


def test_provider_approval_refuses_changed_inputs_and_handles(tmp_path, monkeypatch):
    home = tmp_path / "account"
    home.mkdir()
    for key in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(key, str(home))
    archive = build_two_npc_library(tmp_path / "source")
    rel = "llm_connections/local.md"
    first = frontmatter([("kind", "openai_compatible"), ("name", "draft"), ("base_url", "http://localhost:8081/v1")])
    write(archive, rel, first)
    with Device(secured(tmp_path / "library"), runtime=False) as device:
        vault = MemoryVault()
        settings_folder = tmp_path / "device"
        settings_folder.mkdir()
        providers.configure(device.api, settings_folder / "settings.json", vault=vault)
        app = AppApi(device.api)
        inventory = app.call("imports.v1_catalog_refresh", {"source": str(archive), "archive_id": ARCHIVE})
        args = {"archive_id": ARCHIVE, "generation": inventory["generation"], "include_keys": False}
        review = app.call("imports.v1_providers_preview", args)["review_id"]
        write(archive, rel, first.replace("8081", "9091"))
        with pytest.raises(ApiRefused):
            app.call("imports.v1_providers_apply", {"review_id": review})
        assert app.call("providers.models")["profiles"] == [] and not vault
        next_review = app.call("imports.v1_providers_preview", args)["review_id"]
        with pytest.raises(ApiRefused):
            app.call("imports.v1_providers_apply", {"review_id": review})
        settings_folder.rename(tmp_path / "original-device")
        settings_folder.mkdir()
        with pytest.raises(ApiRefused, match="destination"):
            app.call("imports.v1_providers_apply", {"review_id": next_review})
        assert not list(settings_folder.iterdir()) and not vault
        next_review = app.call("imports.v1_providers_preview", args)["review_id"]
        app.call("imports.v1_providers_apply", {"review_id": next_review})
        assert app.call("providers.models")["profiles"][0]["base_url"].endswith("9091/v1")
