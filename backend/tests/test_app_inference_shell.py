"""112's Models and costs page and ops as the app serves them: through 108's shell and adapter seam, and from
``serve --model FILE`` as a process.

Synthetic libraries from ``textapi_fixtures``; the model is a loopback server from ``provider_servers``.
"""

from __future__ import annotations

import http.client
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from provider_servers import base_url, sse_lines, sse_server, stream
from store_helpers import OWNER
from textapi_fixtures import V1_CHAT, Device, desktop_library

from grimoire.app.adapters import providers
from grimoire.app.appapi import AppApi
from grimoire.app.cli import main
from grimoire.app.pages import load_pages
from grimoire.app.server import STATIC, TOKEN_HEADER
from grimoire.textapi import ApiRefused

SRC = Path(__file__).resolve().parent.parent / "src"
USAGE = {"prompt_tokens": 120, "completion_tokens": 9}
CHAT = str(V1_CHAT)


@pytest.fixture
def desk(tmp_path):
    folder, _card_chat = desktop_library(tmp_path / "desk")
    return folder


@pytest.fixture
def model():
    with sse_server(stream(sse_lines(deltas=("The tide keeps its own ledger.",), usage=USAGE))) as server:
        yield server


def _settings(server) -> dict:
    return {"provider_id": "local", "base_url": base_url(server), "model": "model-a", "director": 1}


def test_the_page_is_in_the_settings_slot_and_every_op_it_needs_is_served(desk):
    page = next(page for page in load_pages(STATIC) if page.id == "providers")
    assert (page.route, page.slot, page.owner) == ("providers", "settings", "112")
    with Device(desk, runtime=False) as device:
        app = AppApi(device.api)
        assert page.to_json(app.ops)["missing"] == []
        assert {f"providers.{op}" for op in providers.OPS} <= set(app.call("library")["ops"])


def test_a_model_saved_through_the_shell_plays_the_next_turn_and_the_library_says_so(desk, model, tmp_path):
    with Device(desk, runtime=False) as device:
        providers.configure(device.api, tmp_path / "model.json", environ={})
        app = AppApi(device.api)
        assert app.call("library")["generation"] is False
        shown = app.call("providers.models")
        assert shown["generation"]["problem"]["code"] == "not_configured" and shown["file"]["configured"]
        with pytest.raises(ApiRefused) as refused:  # a refusal reaches the client as a core op's would
            app.call("providers.save_models", {"settings": {**_settings(model), "attempts": 9}, "expected": None})
        assert refused.value.reason == "invalid_settings"
        app.call("providers.save_models", {"settings": _settings(model), "expected": shown["etag"]})
        assert app.call("library")["generation"] is True
        device("continue", chat=CHAT)
        device("post", chat=CHAT, text="Who keeps the ledger?")
        device("generate", chat=CHAT)
        calls = [call for turn in app.call("providers.usage", {"chat": CHAT})["turns"] for call in turn["calls"]]
        assert calls and all(call["attempts"][0]["measurement"] == "provider_reported" for call in calls)


def test_a_library_nobody_configured_keeps_the_runtime_it_was_built_with(desk):
    with Device(desk) as device:  # a scripted runtime, given by whoever built the text API
        before = device.api.runtime
        shown = AppApi(device.api).call("providers.models")
        assert device.api.runtime is before and shown["generation"]["available"]
        assert shown["file"] == {"configured": False, "exists": False} and shown["settings"] is None
        with pytest.raises(ValueError, match="already configured"):
            providers.configure(device.api, None)


def test_serve_starts_without_a_model_when_its_settings_file_is_missing_and_serves_the_page(tmp_path):
    folder, settings = tmp_path / "lib", tmp_path / "settings" / "model.json"
    assert main(["init", str(folder), "--device", "phone", "--owner", OWNER]) == 0
    environment = dict(os.environ, PYTHONPATH=os.pathsep.join([str(SRC), os.environ.get("PYTHONPATH", "")]))
    process = subprocess.Popen([sys.executable, "-m", "grimoire.app", "serve", str(folder), "--owner", OWNER,
                                "--port", "0", "--model", str(settings)],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=environment)
    try:
        line = process.stdout.readline()
        match = re.match(r"open http://127\.0\.0\.1:(\d+)/#token=(\S+)", line)
        assert match, (line, process.stderr.read() if process.poll() is not None else "")
        port, token = int(match.group(1)), match.group(2)

        def ask(method: str, path: str, body: bytes | None = None, *, with_token: bool = True):
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
            headers = {"Host": f"127.0.0.1:{port}", "Content-Type": "application/json"}
            if with_token:
                headers[TOKEN_HEADER] = token
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            return response.status, response.read()

        status, data = ask("POST", "/api/providers.models", b"{}")
        shown = json.loads(data)
        assert status == 200 and shown["file"] == {"configured": True, "exists": False}
        assert shown["generation"]["problem"]["code"] == "not_configured"
        status, data = ask("GET", "/shell/pages", with_token=False)
        page = next(page for page in json.loads(data)["pages"] if page["id"] == "providers")
        assert page["missing"] == [] and page["unavailable"] is None
        status, _data = ask("GET", "/static/pages/providers/page.js", with_token=False)
        assert status == 200
        status, _data = ask("GET", "/static/pages/providers/page.json", with_token=False)
        assert status == 404  # a manifest is not served
        assert ask("POST", "/api/providers.models", b"{}", with_token=False)[0] == 401
        assert not settings.exists()  # nothing is written until a save
    finally:
        process.terminate()
        process.wait(30)


def test_the_first_run_flag_says_whether_the_settings_file_would_give_a_model(desk, model, tmp_path):
    path = tmp_path / "model.json"
    assert providers.usable(None, OWNER) is False and providers.usable(path, OWNER) is False  # none, missing
    path.write_text("{", encoding="utf-8")
    assert providers.usable(path, OWNER) is False  # unusable
    path.unlink()
    with Device(desk, runtime=False) as device:
        settings = providers.configure(device.api, path, environ={})
        etag = settings.call("models")["etag"]
        settings.call("save_models", {"settings": {**_settings(model), "key_env": "LOCAL_API_KEY"}, "expected": etag})
    assert providers.usable(path, OWNER, environ={}) is False  # saved, but its key variable is not set
    assert providers.usable(path, OWNER, environ={"LOCAL_API_KEY": "sk-synthetic-value"}) is True


@pytest.fixture
def serving(tmp_path, monkeypatch):
    from grimoire.app.server import AppServer

    home = tmp_path / "account"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("GRIMOIRE_V2_HOME", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(home / "local"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "xdg"))
    monkeypatch.chdir(tmp_path)

    def launch(inspect, *args):
        monkeypatch.setattr(AppServer, "serve_forever", lambda app: inspect(app.call))
        assert main(["serve", "--port", "0", *args]) == 0

    return launch


DRAFT = {"provider_id": "local", "model": "device-model", "base_url": "http://127.0.0.1:9/v1"}


def test_ordinary_serve_saves_only_on_request_and_reuses_the_standard_file(serving, tmp_path):
    home = tmp_path / "account"
    library = home / ".grimoire-v2"
    if sys.platform == "win32":
        config_dir = home / "local"
    elif sys.platform == "darwin":
        config_dir = home / "Library" / "Application Support" / "GrimoireV2"
    else:
        config_dir = home / "xdg" / "grimoire-v2"
    file = config_dir / "GrimoireV2-model.json"

    def setup(call):
        assert call("setup.status", {})["generation"] is False
        call("setup.create", {"path": str(library), "device": "desktop"})
        shown = call("providers.models", {})
        assert shown["file"] == {"configured": True, "exists": False}
        assert call("providers.check_models", {"settings": DRAFT})["sent"] is False
        assert not config_dir.exists()
        assert call("providers.save_models", {"settings": DRAFT, "expected": shown["etag"]})["generation"]["available"]
        assert json.loads(file.read_bytes())["model"] == "device-model"

    serving(setup)

    def reopened(call):
        assert call("setup.status", {})["generation"]
        assert call("providers.models", {})["settings"]["model"] == "device-model"

    serving(reopened)
    # Opening a different external settings file takes priority, and writes go only to that file.
    file_before = file.read_bytes()

    def override(call):
        assert call("providers.models", {})["settings"] is None
        call("providers.save_models", {"settings": {**DRAFT, "model": "override"}, "expected": None})
        assert json.loads((tmp_path / "explicit.json").read_bytes())["model"] == "override"

    serving(override, "--model", "explicit.json")
    assert file.read_bytes() == file_before


def test_choosing_another_library_in_setup_uses_its_own_settings_on_restart(serving, tmp_path, monkeypatch):
    custom = tmp_path / "another"

    def choose(call):
        call("setup.create", {"path": str(custom), "device": "desktop"})
        assert call("providers.models", {})["file"]["configured"]
        call("providers.save_models", {"settings": DRAFT, "expected": None})

    serving(choose)

    def configured(call):
        assert call("providers.models", {})["settings"]["model"] == "device-model"

    serving(configured, "another")
    monkeypatch.setenv("GRIMOIRE_V2_HOME", str(custom))
    serving(configured)
    monkeypatch.delenv("GRIMOIRE_V2_HOME")

    def other(call):
        assert call("setup.status", {})["generation"] is False
        call("setup.create", {"path": str(tmp_path / "account" / ".grimoire-v2"), "device": "desktop"})
        assert call("providers.models", {})["settings"] is None

    serving(other)


@pytest.mark.parametrize("platform,variable,base,fallback", [
    ("win32", "LOCALAPPDATA", (), ("AppData", "Local")),
    ("darwin", "XDG_CONFIG_HOME", None, ("Library", "Application Support", "GrimoireV2")),
    ("linux", "XDG_CONFIG_HOME", ("grimoire-v2",), (".config", "grimoire-v2")),
])
def test_ordinary_model_paths_use_the_account_settings_area(tmp_path, platform, variable, base, fallback):
    from grimoire.app.model_path import default_model_file

    home = tmp_path / "account"
    standard = home / ".grimoire-v2"
    filename = "GrimoireV2-model.json"
    config = tmp_path / "config"
    for value in ("", "relative-dir", str(config)):
        actual = default_model_file(standard, platform=platform, home=home, environ={variable: value})
        directory = config.joinpath(*base) if value == str(config) and base is not None else home.joinpath(*fallback)
        assert actual == directory / filename
    assert not home.exists() and not config.exists()


def test_first_run_readiness_refuses_a_settings_file_in_the_suggested_library(tmp_path):
    library = tmp_path / "protected"
    library.mkdir()
    file = library / "model.json"
    file.write_text(json.dumps(DRAFT), encoding="utf-8")
    assert not providers.usable(file, OWNER, protected=library, environ={})


def test_unavailable_account_settings_leave_the_destination_unset(tmp_path, monkeypatch):
    from grimoire.app.model_path import default_model_file

    def unknown_home():
        raise RuntimeError("cannot determine home")

    monkeypatch.setattr(Path, "home", staticmethod(unknown_home))
    assert default_model_file(tmp_path / "library", platform="linux", environ={}) is None

@pytest.mark.parametrize("protect", ["active_library", "v1"])
def test_ordinary_settings_refuse_protected_destinations(serving, tmp_path, monkeypatch, protect):
    home = tmp_path / "account"
    base = home / ("Library" if sys.platform == "darwin" else "xdg" if sys.platform != "win32" else "local")
    library = base if protect == "active_library" else home / ".grimoire-v2"
    if protect == "v1":
        monkeypatch.setenv("GRIMOIRE_HOME", str(base))

    def refused(call):
        call("setup.create", {"path": str(library), "device": "desktop"})
        assert call("providers.models", {})["generation"]["problem"]["code"] == "settings_path"
        with pytest.raises(ApiRefused) as error:
            call("providers.save_models", {"settings": DRAFT, "expected": None})
        assert error.value.reason == "settings_path"
        assert not list(base.rglob("GrimoireV2-model*"))

    serving(refused)


def test_an_unresolvable_settings_path_keeps_the_library_usable(serving, tmp_path, monkeypatch):
    library = tmp_path / "account" / ".grimoire-v2"
    resolve = Path.resolve

    def resolve_with_loop(path, *args, **kwargs):
        if path.name == "GrimoireV2-model.json":
            # Python 3.11/3.12 report a symlink loop this way, including non-strict resolve().
            raise RuntimeError("symlink loop")
        return resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve_with_loop)

    def first_run(call):
        assert call("setup.status", {})["generation"] is False
        call("setup.create", {"path": str(library), "device": "desktop"})
        assert call("providers.models", {})["generation"]["problem"]["code"] == "settings_path"
        with pytest.raises(ApiRefused) as error:
            call("providers.save_models", {"settings": DRAFT, "expected": None})
        assert error.value.reason == "settings_path"

    serving(first_run)
