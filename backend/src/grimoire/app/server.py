"""The app's loopback HTTP server (044, 108): the text API and the adapters' ops as ``POST /api/<op>``, pictures
as ``GET /api/image``, the shell's page as ``GET /``, its modules and styles as ``GET /static/...`` and the page
registry as ``GET /shell/pages``.

It listens on a loopback address only. Every request must name that address in its ``Host`` header, which
stops a web page from reaching it by DNS rebinding. Every ``/api`` request must carry the serve's random token
in ``X-Grimoire-Token``. A custom header forces a CORS preflight, which is never answered, so no other origin's
page can drive the library. The page is served with a content security policy that allows only this server's own
scripts and styles (no inline code), the page's own address for requests, and ``blob:`` pictures. ``/static``
and ``/shell/pages`` are code and its manifest, not library data, so they need no token: a module cannot be
imported with a custom header.
"""

from __future__ import annotations

import hmac
import io
import json
import re
import secrets
import shutil
import socket
import sys
import tempfile
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from grimoire.ledgers import AuthorityUnavailable
from grimoire.peersync.wire import is_loopback
from grimoire.progress import command, current, phase
from grimoire.prompthistory import PromptHistory, history_session
from grimoire.textapi import ApiRefused, TextApi

from .adapter import Adapter
from .appapi import AppApi
from .launcher import Launcher
from .pages import CONTRACT, SLOTS, load_pages

#: The largest request body read: a 32 MiB picture is about 43 MiB as base64, plus its JSON.
MAX_BODY = 48 * 1024 * 1024
#: Maximum handler threads; one accepted connection may also wait in the accept loop.
MAX_CONNECTIONS = 8
#: Brief bursts wait for a handler; this interval precedes the existing request deadlines.
ADMISSION_TIMEOUT = 1.0
#: Sustained overload gets a best-effort fixed refusal, never an unbounded socket write.
OVERLOAD_WRITE_TIMEOUT = 0.1
_OVERLOAD_BODY = b"Server busy. Try again.\n"
_OVERLOAD_RESPONSE = (
    "HTTP/1.0 503 Service Unavailable\r\n"
    "Content-Type: text/plain; charset=utf-8\r\n"
    f"Content-Length: {len(_OVERLOAD_BODY)}\r\n"
    "Connection: close\r\nCache-Control: no-store\r\n"
    "X-Content-Type-Options: nosniff\r\n"
    "Content-Security-Policy: default-src 'none'; sandbox\r\n"
    "X-Frame-Options: DENY\r\n\r\n"
).encode("ascii") + _OVERLOAD_BODY
#: Seconds a connection may sit idle mid-request before it is dropped.
SOCKET_TIMEOUT = 30.0
#: Seconds a request may take to send its line and headers, however it trickles them; then it is dropped.
HEADER_DEADLINE = 10.0
#: A body gets this long, plus a second for each BODY_RATE bytes it declares, to arrive.
BODY_DEADLINE = 10.0
BODY_RATE = 1024 * 1024
TOKEN_HEADER = "X-Grimoire-Token"
STATIC = Path(__file__).with_name("static")
PAGE = STATIC / "index.html"
_PACKAGE = Path(__file__).parents[1]
_INTERNAL = b'{"error": "internal", "message": "the app failed; see its console"}'
#: What ``/static`` serves, by extension: modules, style sheets and a page's own icons and fonts. Anything else
#: there (a page's ``page.json``) is not served. A page needing another kind of file adds it here.
STATIC_TYPES = {".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
                ".svg": "image/svg+xml", ".png": "image/png", ".webp": "image/webp", ".woff2": "font/woff2"}
#: One segment of a ``/static`` path: no dot files, no ``..``, nothing a file system could read two ways.
_SEGMENT = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,127}")
COMMON_HEADERS = (("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
                  ("Referrer-Policy", "no-referrer"), ("X-Frame-Options", "DENY"),
                  ("Cross-Origin-Resource-Policy", "same-origin"))


#: The shell page's policy: only this server's own modules, style sheets, icons and fonts, no inline code (108).
#: Library pictures arrive as ``blob:`` URLs (``ctx.picture``), never by address; so does read-aloud audio (067).
PAGE_POLICY = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob:; media-src blob:; "
               "font-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
#: A module's or style sheet's own policy, should it ever be opened as a document.
STATIC_POLICY = "default-src 'none'; sandbox"


def static_file(static: Path, path: str) -> tuple[Path, str] | None:
    """The file ``/static/<path>`` names, and its type, or ``None``. Every segment must be a plain name, the
    extension one ``STATIC_TYPES`` serves, and the file a regular file inside ``static`` once links are resolved;
    the file a link resolves to must pass the same checks, so an ``alias.js`` naming a manifest or a dot file
    serves nothing."""
    if _servable(path.split("/")) is None:
        return None
    root = static.resolve()
    try:
        resolved = root.joinpath(*path.split("/")).resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if not resolved.is_relative_to(root) or not resolved.is_file():
        return None
    kind = _servable(list(resolved.relative_to(root).parts))
    if kind is None:
        return None
    return resolved, kind


def _servable(segments: list[str]) -> str | None:
    """The type of the file these path segments name, or ``None`` when some segment is not a plain name or the
    extension is not one ``STATIC_TYPES`` serves."""
    if not segments or not all(_SEGMENT.fullmatch(part) and ".." not in part for part in segments):
        return None
    return STATIC_TYPES.get(Path(segments[-1]).suffix)


def _report_failure(error: BaseException) -> None:
    """Only identify the deepest frame belonging to an installed Grimoire module."""
    message = "an op failed"
    for frame, line in traceback.walk_tb(error.__traceback__):
        code = frame.f_code
        source = Path(code.co_filename)
        if source.is_relative_to(_PACKAGE) and code.co_filename == frame.f_globals.get("__file__"):
            message = f"an op failed at {source.name}:{line} in {code.co_name}"
    if current() is not None:
        phase(message)
    elif sys.stderr is not None:
        try:
            print(f"grimoire app: {message}", file=sys.stderr, flush=True)
        except (OSError, ValueError):
            pass


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False

    def __init__(self, address, handler, app: AppServer) -> None:  # type: ignore[no-untyped-def]
        self.app = app
        self.slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        super().__init__(address, handler)

    def process_request(self, request, client_address) -> None:  # type: ignore[no-untyped-def]
        # Backpressure stays in the single accept loop: no extra queue or waiting threads.
        if not self.slots.acquire(timeout=ADMISSION_TIMEOUT):
            try:
                request.settimeout(OVERLOAD_WRITE_TIMEOUT)
                request.sendall(_OVERLOAD_RESPONSE)
            except OSError:  # a disconnected or non-reading peer still cannot retain this socket
                pass
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address) -> None:  # type: ignore[no-untyped-def]
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


    def handle_error(self, request, client_address) -> None:  # type: ignore[no-untyped-def]
        error = sys.exception()
        if error is not None and not isinstance(error, OSError):  # a dropped or expired connection is ordinary
            _report_failure(error)


class _DeadlineReader(io.RawIOBase):
    """The socket as a raw file whose every read waits no longer than the request's deadline.

    The deadline is kept by the reading thread itself. A timer that shuts the socket down from another thread
    frees the client, but on Windows it leaves the blocked read, and so the connection's slot, held until the
    socket's own timeout."""

    def __init__(self, connection: socket.socket) -> None:
        super().__init__()
        self._connection = connection
        self.until: float | None = None

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:  # type: ignore[no-untyped-def,override]
        wait = SOCKET_TIMEOUT
        if self.until is not None:
            wait = min(wait, self.until - time.monotonic())
            if wait <= 0:
                raise TimeoutError("the request's deadline passed")
        self._connection.settimeout(wait)
        return self._connection.recv_into(buffer)


class _V6Server(_Server):
    address_family = socket.AF_INET6


class _Handler(BaseHTTPRequestHandler):
    server: _Server
    protocol_version = "HTTP/1.0"
    timeout = SOCKET_TIMEOUT
    server_version = "grimoire"
    sys_version = ""

    # -- deadlines -----------------------------------------------------------------------------------------
    def setup(self) -> None:
        super().setup()
        self.rfile.close()  # read through the deadline instead of the plain socket file
        self._reader = _DeadlineReader(self.connection)
        self.rfile = io.BufferedReader(self._reader)
        self._deadline(HEADER_DEADLINE)

    def _deadline(self, seconds: float | None) -> None:
        """Drop the connection unless what it is sending arrives within ``seconds`` (``None``: stop the clock).
        A per-recv timeout alone lets a client hold a slot forever by trickling a byte at a time."""
        self._reader.until = None if seconds is None else time.monotonic() + seconds
        if seconds is None:
            self.connection.settimeout(SOCKET_TIMEOUT)

    # -- responses ---------------------------------------------------------------------------------------
    def _send(self, status: int, body: bytes, content_type: str, extra: tuple[tuple[str, str], ...] = ()) -> None:
        self._send_headers(status, len(body), content_type, extra)
        if self.command != "HEAD":
            self.wfile.write(body)

    def _send_headers(self, status: int, size: int, content_type: str, extra: tuple[tuple[str, str], ...]) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(size))
        for name, value in COMMON_HEADERS + extra:
            self.send_header(name, value)
        self.end_headers()

    def _json(self, status: int, value: object) -> None:
        self._json_bytes(status, json.dumps(value, ensure_ascii=False).encode("utf-8"))

    def _json_bytes(self, status: int, encoded: bytes) -> None:
        self._send(status, encoded, "application/json; charset=utf-8",
                   (("Content-Security-Policy", "default-src 'none'; sandbox"),))

    def _error(self, status: int, reason: str, message: str = "") -> None:
        self._json(status, {"error": reason, "message": message or reason})

    def log_message(self, format: str, *args) -> None:  # type: ignore[no-untyped-def]  # noqa: A002
        return  # a request line can carry a picture ref; nothing is written to the console per request

    # -- checks ------------------------------------------------------------------------------------------
    def _host_ok(self) -> bool:
        return self.headers.get("Host", "") in self.server.app.hosts

    def _token_ok(self) -> bool:
        given = self.headers.get(TOKEN_HEADER, "")
        return hmac.compare_digest(given.encode("utf-8"), self.server.app.token.encode("utf-8"))

    def _guard(self) -> bool:
        """Host first, then the token: a refused request is answered before anything is read or done. The
        request target must be a plain path: an absolute-form target (``http://host/api/...``) would route as
        its path while dodging a check on the raw string."""
        if not self._host_ok():
            self._error(403, "bad_host", "this server answers only its own loopback address")
            return False
        if not self.path.startswith("/") or self.path.startswith("//"):
            self._error(400, "invalid_field", "the request target must be a path")
            return False
        if urlsplit(self.path).path.startswith("/api") and not self._token_ok():
            self._error(401, "unauthorized", "the token is missing or wrong")
            return False
        return True

    # -- routes ------------------------------------------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802
        self._deadline(None)  # the headers are in; a GET has no body
        if not self._guard():
            return
        parts = urlsplit(self.path)
        app = self.server.app
        if parts.path == "/":
            self._send(200, app.page, "text/html; charset=utf-8", (("Content-Security-Policy", PAGE_POLICY),))
        elif parts.path.startswith("/static/"):
            found = static_file(app.static, unquote(parts.path[len("/static/"):]))
            if found is None or parts.query:
                self._error(404, "not_found", "no such file")
                return
            try:
                data = found[0].read_bytes()
            except OSError:
                self._error(404, "not_found", "no such file")
                return
            self._send(200, data, found[1], (("Content-Security-Policy", STATIC_POLICY),))
        elif parts.path == "/shell/pages":
            self._json(200, app.registry)
        elif parts.path == "/api/art-original":
            args = parse_qs(parts.query)
            if set(args) != {"ref", "scope"} or any(len(values) != 1 for values in args.values()):
                self._error(400, "invalid_field", "An original reference and scope are required once.")
                return
            with tempfile.TemporaryFile() as original:
                try:
                    size = app.art_original(args["ref"][0], args["scope"][0], original)
                except ApiRefused as error:
                    self._json(error.status, error.to_json())
                    return
                except Exception as error:
                    _report_failure(error)
                    self._json_bytes(500, _INTERNAL)
                    return
                self._send_headers(200, size, "application/octet-stream", (
                    ("Content-Disposition", 'attachment; filename="art-original.bin"'),
                    ("Content-Security-Policy", "default-src 'none'; sandbox"),
                ))
                if self.command != "HEAD":
                    original.seek(0)
                    shutil.copyfileobj(original, self.wfile, length=64 * 1024)
        elif parts.path == "/api/image":
            refs = parse_qs(parts.query).get("ref", [])
            if len(refs) != 1:
                self._error(400, "invalid_field", "ref is required, once")
                return
            try:
                media_type, data = self.server.app.image(refs[0])
            except ApiRefused as error:
                self._json(error.status, error.to_json())
                return
            except Exception as error:  # noqa: BLE001 -- a bug: logged here, never shown to the client
                _report_failure(error)
                self._json_bytes(500, _INTERNAL)
                return
            if not media_type.startswith("image/"):
                media_type = "application/octet-stream"
            self._send(200, data, media_type, (("Content-Security-Policy", "default-src 'none'; sandbox"),))
        else:
            self._error(404, "not_found", "no such page")

    do_HEAD = do_GET  # noqa: N815

    def do_POST(self) -> None:  # noqa: N802
        self._deadline(None)
        if not self._guard():
            return
        parts = urlsplit(self.path)
        if not parts.path.startswith("/api/") or parts.query:
            self._error(404, "not_found", "no such page")
            return
        op = parts.path[len("/api/"):]
        if self.headers.get("Transfer-Encoding") is not None:
            self._error(411, "length_required", "send the body with a Content-Length")
            return
        length = self.headers.get("Content-Length")
        if length is None or not length.isascii() or not length.isdigit():
            self._error(411, "length_required", "send the body with a Content-Length")
            return
        if int(length) > MAX_BODY:
            self._error(413, "too_large", f"a request is at most {MAX_BODY} bytes")
            return
        content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            self._error(415, "unsupported_media", "the body must be application/json")
            return
        self._deadline(BODY_DEADLINE + int(length) / BODY_RATE)
        try:
            body = self.rfile.read(int(length))
        except TimeoutError:  # the deadline passed: drop the connection, as for headers
            self.close_connection = True
            return
        self._deadline(None)  # read: an op may take as long as it takes (a model's answer)
        if len(body) != int(length):
            self._error(400, "invalid_field", "the body ended early")
            return
        try:
            args = json.loads(body.decode("utf-8")) if body else {}
        except (UnicodeDecodeError, ValueError, RecursionError):
            self._error(400, "invalid_field", "the body must be a JSON object")
            return
        if not isinstance(args, dict):
            self._error(400, "invalid_field", "the body must be a JSON object")
            return
        with command(op if op in self.server.app.app_api.ops else "unknown") as activity:
            try:
                status, result, activity.outcome = self._dispatch(op, args)
                encoded = json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf-8")
            except Exception as error:  # noqa: BLE001 -- dispatch or response encoding failed
                activity.outcome = "failed"
                _report_failure(error)
                status, encoded = 500, _INTERNAL
        # A client disconnect after dispatch cannot change the command's outcome.
        self._json_bytes(status, encoded)

    def _dispatch(self, op: str, args: dict) -> tuple[int, dict, str]:
        try:
            result = self.server.app.call(op, args)
        except ApiRefused as error:
            return error.status, error.to_json(), "refused"
        except AuthorityUnavailable as error:
            return 503, {"error": "authority_unavailable",
                         "message": f"the library's authority stopped; restart the app ({error})"}, "failed"
        if op == "imports.v1_scan" and result.get("status") == "blocked":
            return 200, result, "blocked"
        return 200, result, "completed"


def _unused_build(store, authority):  # type: ignore[no-untyped-def]
    """A launcher over a library already open never builds another (``setup.create`` answers ``library_open``)."""
    raise AssertionError("a launcher with a library open builds no other")


class AppServer:
    """Serve ``api`` on a loopback ``host``: one open library's ``TextApi``, or a ``Launcher`` that serves
    first-run setup and then the library it opens. ``token`` (default: 32 random bytes, drawn per serve) is what
    every ``/api`` request must carry. Calls reach ``api`` one at a time (``TextApi`` serializes them, adapter
    ops included). ``adapters`` (default: the app's own, ``grimoire.app.adapters``) and ``static`` (default: the
    packaged shell and pages) are what tests replace; a launcher brings its own adapters. A bad page manifest
    stops the server before it listens (``PageManifestError``)."""

    def __init__(self, api: TextApi | Launcher, *, host: str = "127.0.0.1", port: int = 0, token: str | None = None,
                 adapters: tuple[Adapter, ...] | None = None, static: Path = STATIC) -> None:
        if not is_loopback(host):
            raise ValueError("the app serves loopback addresses only")
        self.api = api
        self.app_api: Launcher
        if isinstance(api, Launcher):
            if adapters is not None:
                raise ValueError("a launcher brings its own adapters: pass them to the Launcher")
            self.app_api = api
        else:
            # One open library is served as a launcher that opened it already, so the setup ops (and the setup
            # page that needs them) are there whichever way the serve started.
            self.app_api = Launcher(owner=api.owner, build=_unused_build, opened=(None, AppApi(api, adapters)))
        self.static = static
        self.pages = load_pages(static)
        self.token = token if token is not None else secrets.token_urlsafe(32)
        self._prompt_history = PromptHistory()
        self.page = (static / "index.html").read_bytes()
        self.policy = PAGE_POLICY
        server_class = _V6Server if ":" in host else _Server
        self._server = server_class((host, port), _Handler, self)
        bound_host, bound_port = self._server.server_address[:2]
        names = [f"[{bound_host}]" if ":" in bound_host else bound_host]
        if bound_host in ("127.0.0.1", "::1"):
            names.append("localhost")
        self.hosts = frozenset(f"{name}:{bound_port}" for name in names)
        self._state = threading.Lock()
        self._serving = self._closed = False

    @property
    def registry(self) -> dict:
        """What ``GET /shell/pages`` answers: every page, with the ops it lacks *now* (a launcher gains the
        library's ops once one is open), and every op the app serves."""
        ops = self.app_api.ops
        return {"contract": CONTRACT, "slots": list(SLOTS), "ops": list(ops),
                "pages": [page.to_json(ops) for page in self.pages]}

    @property
    def address(self) -> tuple[str, int]:
        host, port = self._server.server_address[:2]
        return host, port

    @property
    def url(self) -> str:
        host, port = self.address
        shown = f"[{host}]" if ":" in host else host
        return f"http://{shown}:{port}/#token={self.token}"

    def call(self, op: str, args: dict) -> dict:
        with history_session(self._prompt_history, dispatcher=self.app_api):
            return self.app_api.call(op, args)

    def art_original(self, ref: str, scope: str, sink=None) -> bytes | int:
        return self.app_api.art_original(ref, scope, sink)

    def image(self, ref: str) -> tuple[str, bytes]:
        return self.app_api.image(ref)

    def serve_forever(self) -> None:
        with self._state:
            if self._closed:
                return
            self._serving = True
        try:
            self._server.serve_forever(poll_interval=0.2)
        finally:
            with self._state:
                self._serving = False

    def close(self) -> None:
        """Stop serving (from another thread) and release the port; a server never started just closes."""
        self._prompt_history.close()
        with self._state:
            self._closed = True
            serving = self._serving
        if serving:
            self._server.shutdown()
        self._server.server_close()


__all__ = ["BODY_DEADLINE", "HEADER_DEADLINE", "MAX_BODY", "MAX_CONNECTIONS", "PAGE_POLICY", "STATIC", "TOKEN_HEADER",
           "AppServer", "static_file"]
