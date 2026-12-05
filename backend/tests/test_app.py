"""044's runnable app: the loopback HTTP server, the phone page, the model configuration and the CLI.

Loopback only; synthetic libraries from ``textapi_fixtures``; every model call is a scripted fake (or no
model at all).
"""

from __future__ import annotations

import base64
import http.client
import io
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

import pytest
from textapi_fixtures import DESKTOP, Device, desktop_library, pair_devices, phone_library, say, serving

from grimoire import progress
from grimoire.app import AppServer, ConfigError, build_runtime, parse_model_config
from grimoire.app.cli import _open_browser, main
from grimoire.app.server import MAX_BODY, PAGE, PAGE_POLICY, STATIC, TOKEN_HEADER
from grimoire.ledgers import AuthorityUnavailable
from grimoire.peersync import PeerServer

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR synthetic"
SRC = Path(__file__).resolve().parents[1] / "src"


@pytest.fixture
def library(tmp_path):
    desk, card_chat = desktop_library(tmp_path / "desk")
    return desk, str(card_chat)


class Running:
    """An AppServer over one device, served in a thread."""

    def __init__(self, device: Device) -> None:
        self.app = AppServer(device.api)
        self.thread = threading.Thread(target=self.app.serve_forever, daemon=True)
        self.thread.start()
        self.host, self.port = self.app.address

    def request(self, method: str, path: str, body: bytes | None = None, *, token: str | None = "",
                host: str | None = None, content_type: str | None = "application/json", headers=None):
        connection = http.client.HTTPConnection(self.host, self.port, timeout=30)
        sent = {"Host": host if host is not None else f"127.0.0.1:{self.port}"}
        if token is not None:
            sent[TOKEN_HEADER] = self.app.token if token == "" else token
        if content_type is not None and body is not None:
            sent["Content-Type"] = content_type
        sent.update(headers or {})
        connection.request(method, path, body=body, headers=sent)
        response = connection.getresponse()
        data = response.read()
        connection.close()
        return response, data

    def call(self, op: str, **args):
        response, data = self.request("POST", f"/api/{op}", json.dumps(args).encode("utf-8"))
        return response.status, json.loads(data)

    def close(self) -> None:
        self.app.close()
        self.thread.join(10)


@pytest.fixture
def running(library):
    desk, chat = library
    with Device(desk, [say("Over HTTP.")]) as device:
        server = Running(device)
        try:
            yield server, device, chat
        finally:
            server.close()


# -- the server ------------------------------------------------------------------------------------------

def test_the_page_is_served_with_a_policy_that_allows_only_itself(running):
    server, _device, _chat = running
    response, data = server.request("GET", "/", token=None)
    assert response.status == 200
    page = data.decode("utf-8")
    policy = response.getheader("Content-Security-Policy")
    assert policy == PAGE_POLICY
    assert "default-src 'none'" in policy and "connect-src 'self'" in policy and "frame-ancestors 'none'" in policy
    assert "unsafe-inline" not in policy and "unsafe-eval" not in policy
    assert response.getheader("Cache-Control") == "no-store"
    # nothing from another origin, and nothing that turns library text into markup, in the page or the code it runs
    served = [page]
    linked = set(re.findall(r"(?:src|href)=\"(/static/[^\"]+)\"", page))
    assert "/static/shell/shell.js" in linked
    modules = {"/static/" + path.relative_to(STATIC).as_posix() for path in STATIC.rglob("*")
               if path.suffix in (".js", ".css")}  # every module a page can import, not just the two it links
    for path in sorted(linked | modules):
        response, data = server.request("GET", path, token=None)
        assert response.status == 200
        if path.endswith(".png"):
            assert response.getheader("Content-Type") == "image/png"
        else:
            served.append(data.decode("utf-8"))
    for text in served:
        assert not re.search(r"(src|href)\s*=\s*\"(https?:)?//", text)
        for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
            assert sink not in text


def test_no_page_dispatches_a_plain_object_as_an_event():
    # a browser's dispatchEvent takes only an Event and throws on a plain object; the test DOM accepts both
    for path in sorted(STATIC.rglob("*.js")):
        assert not re.search(r"dispatchEvent\(\s*\{", path.read_text(encoding="utf-8")), path


def test_a_request_for_another_host_is_refused_before_anything_is_read(running):
    server, device, chat = running
    before = device("open", chat=chat)
    for host in ("evil.example", "evil.example:%d" % server.port, "127.0.0.1:1", ""):
        response, data = server.request("POST", "/api/post", json.dumps({"chat": chat, "text": "x"}).encode(),
                                        host=host)
        assert response.status == 403 and json.loads(data)["error"] == "bad_host"
    assert device("open", chat=chat) == before


def test_the_api_needs_the_serves_token(running):
    server, device, chat = running
    before = device("open", chat=chat)
    for token in (None, "wrong", server.app.token[:-1]):
        response, data = server.request("POST", "/api/post", json.dumps({"chat": chat, "text": "x"}).encode(),
                                        token=token)
        assert response.status == 401 and json.loads(data)["error"] == "unauthorized"
        response, _ = server.request("GET", "/api/image?ref=x", token=token)
        assert response.status == 401
    assert device("open", chat=chat) == before


def test_ops_answer_json_with_their_refusal_status(running):
    server, _device, chat = running
    status, body = server.call("library")
    assert status == 200 and body["generation"] is True
    status, body = server.call("nope")
    assert (status, body["error"]) == (404, "unknown_op")
    status, body = server.call("open", chat="campaign:nowhere#chat/none")
    assert (status, body["error"]) == (404, "no_chat")
    status, body = server.call("post", chat=chat, text="Before I sit.")
    assert (status, body["error"]) == (409, "not_your_character")
    status, body = server.call("continue", chat=chat)
    assert status == 200 and body["state"]["seated"] is True
    server.call("post", chat=chat, text="Hello over HTTP.")
    status, body = server.call("generate", chat=chat)
    assert status == 200 and body["state"]["keepable"] == [1]
    assert "Traceback" not in json.dumps(body)


def test_progress_precedes_the_dispatch_lock_and_tracks_each_waiting_command(running, monkeypatch):
    server, device, chat = running
    monkeypatch.setattr(progress, "HEARTBEAT_SECONDS", 0.02)
    terminal = io.StringIO()
    monkeypatch.setattr(sys, "stderr", terminal)
    with ThreadPoolExecutor(max_workers=2) as clients:
        with device.api._lock:
            opened = clients.submit(server.call, "open", chat=chat)
            library = clients.submit(server.call, "library")
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                events = terminal.getvalue()
                if all(re.search(rf" {op} [^\n]+\] still running", events) for op in ("open", "library")):
                    break
                time.sleep(0.01)
            else:
                pytest.fail(f"both waiting requests should report before dispatch: {events}")
            assert "completed" not in events
        assert opened.result()[0] == library.result()[0] == 200
    events = terminal.getvalue()
    ids = set()
    for op in ("open", "library"):
        lines = re.findall(rf"^\[#(\d+) {op} \+\d+\.\d+s\] (.+)$", events, re.MULTILINE)
        ids.add(lines[0][0])
        assert {number for number, _message in lines} == {lines[0][0]}
        assert lines[0][1] == "received" and lines[-1][1] == "completed"
        assert all(message.startswith("still running") for _number, message in lines[1:-1])
    assert len(ids) == 2
    assert chat not in events and server.app.token not in events


def test_progress_for_an_unknown_or_refused_command_contains_only_safe_labels(running, capsys):
    server, _device, _chat = running
    status, answer = server.call("secret-route-id", text="secret-request-text")
    assert (status, answer["error"]) == (404, "unknown_op")
    unknown = capsys.readouterr().err
    assert "] received" in unknown and unknown.rstrip().endswith("] refused")
    assert "unknown" in unknown and "secret-" not in unknown
    assert server.call("open", chat="secret-record-id")[0] >= 400
    refused = capsys.readouterr().err
    assert " open " in refused and refused.rstrip().endswith("] refused") and "secret-" not in refused
    assert server.request("GET", "/shell/pages")[0].status == 200
    assert server.request("GET", "/api/image?ref=secret-image-id")[0].status == 400
    assert server.request("POST", "/api/library", b"{invalid")[0].status == 400
    assert server.request("POST", "/api/library", token="secret-token")[0].status == 401
    assert capsys.readouterr().err == ""


def test_disconnect_after_dispatch_preserves_the_command_outcome(running, monkeypatch, capsys):
    from grimoire.app.server import _Handler

    def disconnected(*args):
        raise ConnectionResetError

    server, _device, _chat = running
    monkeypatch.setattr(_Handler, "_send", disconnected)
    for op, outcome in (("library", "completed"), ("open", "refused")):
        with pytest.raises(ConnectionError):
            server.call(op)
        assert capsys.readouterr().err.rstrip().endswith(f"] {outcome}")


@pytest.mark.parametrize("failure", ["internal", "encoding", "nesting", "authority", "image"])
def test_progress_preserves_failure_responses_and_reports_content_free_diagnostics(running, monkeypatch, capsys, failure):
    server, _device, _chat = running

    class TooDeep(dict):
        def items(self):
            raise RecursionError("secret-detail")

    def broken(*args):
        if failure == "authority":
            raise AuthorityUnavailable("secret-detail")
        if failure == "encoding":
            return {"secret-detail": "\udfff"}
        if failure == "nesting":
            return TooDeep(example=True)
        raise RuntimeError("secret-detail")

    if failure == "image":
        monkeypatch.setattr(server.app, "image", broken)
        response, raw = server.request("GET", "/api/image?ref=secret-path")
        status, answer = response.status, json.loads(raw)
    else:
        monkeypatch.setattr(server.app, "call", broken)
        status, answer = server.call("library")
    if failure == "authority":
        assert (status, answer["error"]) == (503, "authority_unavailable")
    else:
        assert (status, answer) == (500, {"error": "internal", "message": "the app failed; see its console"})
    events = capsys.readouterr().err
    assert all(value not in events for value in ("Traceback", "secret-", str(SRC), server.app.token))
    if failure != "authority":
        assert re.search(r"server\.py.*\d+", events)
    if failure == "image":
        assert "received" not in events
    else:
        assert events.rstrip().endswith("] failed")


def test_progress_reports_a_blocked_v1_inventory_even_when_http_succeeds(running, tmp_path, capsys):
    server, _device, _chat = running
    source = tmp_path / "private-source"
    (source / "worlds").mkdir(parents=True)
    (source / "config.md").write_text("---\ninference_format: 9\n---\n", encoding="utf-8")
    status, answer = server.call("imports.v1_scan", source=str(source), archive_id="private-archive")
    assert status == 200 and answer["status"] == "blocked"
    events = capsys.readouterr().err
    assert " imports.v1_scan " in events and events.rstrip().endswith("] blocked")
    assert "private-" not in events


@pytest.mark.parametrize(("headers", "body", "status", "reason"), [
    ({"Content-Type": "text/plain"}, b"{}", 415, "unsupported_media"),
    ({"Content-Type": "application/json"}, b"[1]", 400, "invalid_field"),
    ({"Content-Type": "application/json"}, b"{not json", 400, "invalid_field"),
    ({"Content-Type": "application/json"}, b"\xff\xfe", 400, "invalid_field"),
])
def test_a_malformed_body_is_refused(running, headers, body, status, reason):
    server, _device, _chat = running
    response, data = server.request("POST", "/api/library", body, content_type=None, headers=headers)
    assert (response.status, json.loads(data)["error"]) == (status, reason)


def _raw(server: Running, head: bytes, body: bytes = b"") -> tuple[int, bytes]:
    with socket.create_connection((server.host, server.port), timeout=30) as raw:
        raw.sendall(head + body)
        reply = b""
        while chunk := raw.recv(65536):
            reply += chunk
    status = int(reply.split(b" ", 2)[1])
    return status, reply.split(b"\r\n\r\n", 1)[1]


def test_a_body_with_no_length_or_too_large_a_length_is_never_read(running):
    server, _device, _chat = running
    host = f"Host: 127.0.0.1:{server.port}\r\n{TOKEN_HEADER}: {server.app.token}\r\n".encode()
    status, _ = _raw(server, b"POST /api/library HTTP/1.1\r\n" + host +
                     b"Content-Type: application/json\r\nTransfer-Encoding: chunked\r\n\r\n", b"2\r\n{}\r\n0\r\n\r\n")
    assert status == 411
    status, _ = _raw(server, b"POST /api/library HTTP/1.1\r\n" + host +
                     b"Content-Type: application/json\r\nContent-Length: %d\r\n\r\n" % (MAX_BODY + 1))
    assert status == 413
    status, _ = _raw(server, b"POST /api/library HTTP/1.1\r\n" + host + b"Content-Type: application/json\r\n\r\n")
    assert status == 411


def test_a_picture_added_over_http_is_read_back_byte_for_byte(running):
    server, device, chat = running
    scene = device("open", chat=chat)
    (mara,) = [member["actor"] for member in scene["cast"] if member["name"] == "Mara Vell"]
    status, scene = server.call("add_art", chat=chat, actor=mara, media=base64.b64encode(PNG).decode())
    assert status == 200
    (avatar,) = [slot for member in scene["cast"] if member["actor"] == mara for slot in member["art"]["slots"]
                 if slot["slot"] == "avatar"]
    response, data = server.request("GET", "/api/image?ref=" + avatar["image"].replace("#", "%23"))
    assert response.status == 200 and data == PNG
    assert response.getheader("Content-Type") == "image/png"
    assert "sandbox" in response.getheader("Content-Security-Policy")
    response, data = server.request("GET", "/api/image?ref=nonsense")
    assert response.status == 400


def test_the_server_serves_loopback_only(library):
    desk, _chat = library
    with Device(desk) as device:
        for host in ("0.0.0.0", "192.168.1.5", "localhost"):
            with pytest.raises(ValueError):
                AppServer(device.api, host=host)


def test_a_server_never_started_closes(library):
    desk, _chat = library
    with Device(desk) as device:
        AppServer(device.api).close()


# -- the model configuration -----------------------------------------------------------------------------

@pytest.mark.parametrize("raw", [
    [], {}, {"provider_id": "p", "base_url": "https://x.example/v1"},
    {"provider_id": "p", "base_url": "http://x.example/v1", "model": "m"},
    {"provider_id": "p", "base_url": "https://u:p@x.example/v1", "model": "m"},
    {"provider_id": "p", "base_url": "https://x.example/v1", "model": "m", "key": "sk-in-the-file"},
    {"provider_id": "p", "base_url": "https://x.example/v1", "model": "m", "max_output_tokens": 0},
    {"provider_id": "p", "base_url": "https://x.example/v1", "model": "m", "max_tokens_field": "tokens"},
    {"provider_id": "p", "base_url": "https://x.example/v1", "model": "m", "key_env": ""},
])
def test_a_model_configuration_that_cannot_be_used_is_refused(raw):
    with pytest.raises(ConfigError):
        parse_model_config(raw)


def test_a_key_variable_that_is_not_set_is_refused_at_start():
    config = parse_model_config({"provider_id": "p", "base_url": "https://x.example/v1", "model": "m",
                                 "key_env": "GRIMOIRE_TEST_UNSET_KEY"})
    with pytest.raises(ConfigError):
        build_runtime(config, "human:owner", environ={})
    runtime, policy = build_runtime(config, "human:owner", environ={"GRIMOIRE_TEST_UNSET_KEY": "sk-test"})
    assert runtime is not None and policy is not None
    local = parse_model_config({"provider_id": "local", "base_url": "http://127.0.0.1:11434/v1", "model": "m"})
    assert build_runtime(local, "human:owner", environ={})[0] is not None


# -- the CLI ---------------------------------------------------------------------------------------------

def test_cli_progress_preserves_stdout_and_exit_codes(tmp_path, capsys):
    folder = tmp_path / "private-library"
    assert main(["init", str(folder), "--device", "private-device"]) == 0
    success = capsys.readouterr()
    assert str(folder) in success.out and "private-device" in success.out
    assert " init " in success.err and success.err.rstrip().endswith("] completed")
    assert "private-" not in success.err
    assert main(["pair", str(folder), "--peer", "private-peer", "--key", "private-key"]) == 2
    refusal = capsys.readouterr()
    assert refusal.out == "" and "--key must be" in refusal.err
    assert " pair " in refusal.err and refusal.err.rstrip().endswith("] refused")
    assert "private-" not in refusal.err


def test_cli_progress_reports_interruption_and_stays_quiet_while_serve_is_idle(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(progress, "HEARTBEAT_SECONDS", 0.01)

    def interrupt_when_idle(server):
        startup = capsys.readouterr()
        assert "open " + server.url in startup.out and " serve " in startup.err
        assert server.token not in startup.err
        time.sleep(0.06)
        assert capsys.readouterr().err == ""
        raise KeyboardInterrupt

    monkeypatch.setattr(AppServer, "serve_forever", interrupt_when_idle)
    assert main(["serve", str(tmp_path / "private-library"), "--setup", "--port", "0"]) == 0
    assert capsys.readouterr().err.rstrip().endswith("] interrupted")


def test_init_and_pair_make_two_libraries_that_sync(tmp_path, capsys):
    desk, phone = tmp_path / "desk", tmp_path / "phone"
    assert main(["init", str(desk), "--device", "desktop"]) == 0
    assert main(["init", str(phone), "--device", "phone"]) == 0
    assert main(["init", str(phone), "--device", "phone"]) == 2  # never over an existing library
    capsys.readouterr()
    assert main(["pair", str(desk), "--peer", "phone"]) == 0
    key = re.search(r"--key ([0-9a-f]+)", capsys.readouterr().out).group(1)
    assert main(["pair", str(phone), "--peer", "desktop", "--key", key]) == 0
    assert main(["pair", str(phone), "--peer", "desktop", "--key", "zz"]) == 2
    with Device(desk) as desktop, serving(desktop) as server, Device(phone, peers={DESKTOP: server.address}) as mobile:
        assert mobile("sync", peer=DESKTOP)["status"] == "synced"


def test_serve_refuses_peers_without_a_device_name_and_a_locked_library(tmp_path, capsys):
    bare = phone_library(tmp_path / "bare")  # created and secured, but never named
    assert main(["serve", str(bare), "--peer", "desktop=127.0.0.1:9"]) == 2
    assert "device name" in capsys.readouterr().err
    assert main(["serve", str(bare), "--host", "0.0.0.0"]) == 2
    with Device(bare):
        assert main(["pair", str(bare), "--peer", "desktop"]) == 2
        assert "another process" in capsys.readouterr().err


@pytest.mark.parametrize("existing_library", [False, True])
def test_open_browser_receives_the_bound_session_address(tmp_path, monkeypatch, existing_library):
    folder = tmp_path / "library"
    if existing_library:
        assert main(["init", str(folder), "--device", "desktop"]) == 0
    opened = Future()
    serving = threading.Event()

    def browser(url):
        # A browser may wait for a response before its open call returns.
        if serving.wait(5):
            opened.set_result(url)
        return True

    def serve_until_opened(server):
        serving.set()
        assert opened.result(timeout=5) == server.url

    monkeypatch.setattr(webbrowser, "open", browser)
    monkeypatch.setattr(AppServer, "serve_forever", serve_until_opened)
    assert main(["serve", str(folder), "--setup", "--port", "0", "--open-browser"]) == 0


def test_unavailable_browser_points_to_the_printed_address(monkeypatch, capsys):
    def unavailable(url):
        raise webbrowser.Error("no browser installed")

    monkeypatch.setattr(webbrowser, "open", unavailable)
    _open_browser("http://127.0.0.1/")
    assert "address printed above" in capsys.readouterr().err


def test_serve_runs_as_a_process_and_answers_one_round_trip(tmp_path):
    folder = tmp_path / "lib"
    assert main(["init", str(folder), "--device", "phone"]) == 0
    environment = dict(os.environ, PYTHONPATH=os.pathsep.join([str(SRC), os.environ.get("PYTHONPATH", "")]))
    process = subprocess.Popen([sys.executable, "-m", "grimoire.app", "serve", str(folder), "--port", "0"],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=environment)
    try:
        line = process.stdout.readline()
        match = re.match(r"open http://127\.0\.0\.1:(\d+)/#token=(\S+)", line)
        assert match, (line, process.stderr.read() if process.poll() is not None else "")
        port, token = int(match.group(1)), match.group(2)
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        connection.request("POST", "/api/library", body=b"{}", headers={
            "Host": f"127.0.0.1:{port}", TOKEN_HEADER: token, "Content-Type": "application/json"})
        response = connection.getresponse()
        body = json.loads(response.read())
        assert response.status == 200 and body["device"] == "phone" and body["generation"] is False
    finally:
        process.terminate()
        process.wait(30)


# -- two apps over HTTP ----------------------------------------------------------------------------------

def test_a_post_on_the_phones_app_resumes_on_the_desktops_app(tmp_path):
    desk, card_chat = desktop_library(tmp_path / "desk")
    phone = phone_library(tmp_path / "phone")
    pair_devices(desk, phone)
    chat = str(card_chat)
    with Device(desk) as desktop:
        peer_server = PeerServer(desktop.table.store, desktop.table.authority)
        threading.Thread(target=peer_server.serve_forever, daemon=True).start()
        desk_app = Running(desktop)
        try:
            with Device(phone, [say("Answered on the phone.")], peers={DESKTOP: peer_server.address}) as mobile:
                phone_app = Running(mobile)
                try:
                    assert phone_app.call("sync", peer=DESKTOP)[1]["status"] == "synced"
                    phone_app.call("continue", chat=chat)
                    phone_app.call("post", chat=chat, text="Typed on the phone.")
                    _status, offered = phone_app.call("generate", chat=chat)
                    status, scene = phone_app.call("keep", chat=chat, take=1, turn=offered["state"]["open_turn"])
                    assert status == 200
                    turns = [turn["turn"] for turn in scene["turns"]]
                    assert phone_app.call("sync", peer=DESKTOP)[1]["status"] == "synced"
                finally:
                    phone_app.close()
            status, scene = desk_app.call("open", chat=chat)
            assert status == 200 and [turn["turn"] for turn in scene["turns"]] == turns
            assert scene["turns"][-1]["kept"]["lines"][0]["text"] == "Answered on the phone."
        finally:
            desk_app.close()
            peer_server.close()


def test_the_page_and_its_shell_are_packaged_beside_the_server():
    assert PAGE.is_file() and (STATIC / "shell" / "shell.js").is_file()


def test_identify_names_an_existing_library_once(tmp_path, capsys):
    bare = phone_library(tmp_path / "bare")
    assert main(["identify", str(bare), "--device", "laptop"]) == 0
    with Device(bare) as device:
        assert device("library")["device"] == "laptop"
    assert main(["identify", str(bare), "--device", "other"]) == 2


# -- review: what a local app could otherwise do --------------------------------------------------------

def test_an_absolute_form_request_target_never_skips_the_token(running):
    server, device, chat = running
    before = device("open", chat=chat)
    host = f"Host: 127.0.0.1:{server.port}\r\n".encode()
    for target in (b"http://127.0.0.1:%d/api/continue" % server.port, b"//x/api/continue", b"api/continue"):
        status, data = _raw(server, b"POST " + target + b" HTTP/1.0\r\n" + host +
                            b"Content-Type: application/json\r\nContent-Length: %d\r\n\r\n" % len(json.dumps({"chat": chat})),
                            json.dumps({"chat": chat}).encode())
        # (http.server itself folds a leading // into one /, which then routes nowhere: 404)
        assert (status, json.loads(data)["error"]) in ((400, "invalid_field"), (404, "not_found")), target
    status, _ = _raw(server, b"GET http://127.0.0.1:%d/api/image?ref=x HTTP/1.0\r\n" % server.port + host + b"\r\n")
    assert status == 400
    assert device("open", chat=chat) == before


def test_a_length_that_is_not_ascii_digits_and_a_deeply_nested_body_are_answered(running):
    server, _device, _chat = running
    head = f"POST /api/library HTTP/1.0\r\nHost: 127.0.0.1:{server.port}\r\n{TOKEN_HEADER}: {server.app.token}\r\n"
    status, _ = _raw(server, head.encode() + "Content-Type: application/json\r\nContent-Length: ²\r\n\r\n"
                     .encode("latin-1"))
    assert status == 411
    nested = b"[" * 200000
    status, data = _raw(server, head.encode() + b"Content-Type: application/json\r\nContent-Length: %d\r\n\r\n"
                        % len(nested), nested)
    assert status == 400 and json.loads(data)["error"] == "invalid_field"


def _hold_every_slot_until_the_deadline(server, server_module, opening: bytes) -> None:
    """Fill every slot with a connection that sends ``opening`` and then stalls; each must be dropped at its
    deadline, and its slot freed well before the socket's own timeout (on Windows a read blocked in another
    thread outlives a shutdown, so the deadline must be kept by the reading thread)."""
    slow = [socket.create_connection((server.host, server.port), timeout=10)
            for _ in range(server_module.MAX_CONNECTIONS)]
    try:
        for connection in slow:
            connection.sendall(opening)
        time.sleep(1.5)
        for connection in slow:  # the server dropped every one at its deadline
            assert connection.recv(1) == b""
        # a slot is released when the handler thread ends, a moment after the client sees the close
        give_up = time.monotonic() + 5  # far short of SOCKET_TIMEOUT
        while True:
            try:
                response, _ = server.request("GET", "/", token=None)
                break
            except (http.client.RemoteDisconnected, ConnectionError):
                if time.monotonic() > give_up:
                    raise
                time.sleep(0.05)
        assert response.status == 200
    finally:
        for connection in slow:
            connection.close()


def test_a_request_trickled_a_byte_at_a_time_is_dropped_at_its_deadline(running, monkeypatch):
    import grimoire.app.server as server_module

    monkeypatch.setattr(server_module, "HEADER_DEADLINE", 0.5)
    server, _device, _chat = running
    _hold_every_slot_until_the_deadline(server, server_module, b"G")  # never finishes its request line


def test_a_body_that_never_arrives_is_dropped_at_its_deadline(running, monkeypatch):
    import grimoire.app.server as server_module

    monkeypatch.setattr(server_module, "BODY_DEADLINE", 0.5)
    server, _device, _chat = running
    head = (f"POST /api/library HTTP/1.0\r\nHost: 127.0.0.1:{server.port}\r\n{TOKEN_HEADER}: {server.app.token}\r\n"
            "Content-Type: application/json\r\nContent-Length: 100\r\n\r\n{")
    _hold_every_slot_until_the_deadline(server, server_module, head.encode())


def test_init_refuses_a_bad_owner_or_device_before_writing_anything(tmp_path, capsys):
    for args in (["--device", "phone", "--owner", "bob"], ["--device", ""], ["--device", "a/b"]):
        folder = tmp_path / "lib"
        assert main(["init", str(folder), *args]) == 2
        assert not folder.exists() or not any(folder.iterdir())
    assert main(["init", str(tmp_path / "lib"), "--device", "phone"]) == 0  # and it can be run again


def test_serve_on_a_port_in_use_or_out_of_range_says_so(tmp_path, capsys):
    folder = tmp_path / "lib"
    assert main(["init", str(folder), "--device", "phone"]) == 0
    capsys.readouterr()
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]
        assert main(["serve", str(folder), "--port", str(port)]) == 2
        assert "cannot listen" in capsys.readouterr().err
        assert main(["serve", str(folder), "--port", "0", "--sync-port", str(port)]) == 2
        assert "cannot listen" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        main(["serve", str(folder), "--port", "99999"])
    with Device(folder):  # the refused serves released the library
        pass


def test_pairing_prints_the_command_for_the_other_device(tmp_path, capsys):
    desk = tmp_path / "desk"
    assert main(["init", str(desk), "--device", "desktop"]) == 0
    capsys.readouterr()
    assert main(["pair", str(desk), "--peer", "phone"]) == 0
    assert re.search(r"pair --peer desktop --key [0-9a-f]+", capsys.readouterr().out)


def test_a_key_pasted_as_its_variable_is_refused_without_being_shown():
    with pytest.raises(ConfigError) as caught:
        parse_model_config({"provider_id": "p", "base_url": "https://x.example/v1", "model": "m",
                            "key_env": "sk-or-v1-0123456789abcdef"})
    assert "sk-or" not in str(caught.value)
