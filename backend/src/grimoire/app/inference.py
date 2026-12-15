"""The app's inference settings, usage and diagnostics (112): what the settings and costs screens call.

``InferenceApi`` is trusted application code beside 044's ``TextApi``, acting for the library's owner. It owns
only the app's model configuration file (outside the library: it names the key's environment variable, never the
key) and what the table's runner is given from it: 027's runtime and 004's policy. Every other answer is read
from records other services own, and nothing in the library is written:

- ``models`` and ``check_models`` read the configuration and check a draft of it; nothing is sent to a provider.
- ``save_models`` writes the configuration at the revision the client read, and gives the runner the runtime
  and policy built from it, so the next turn plays by it.
- ``usage`` reads one chat's turn files through 035's ``SceneRunner.open``: every planned call of every take
  and labelling, with each attempt 013 booked (outcome, measurement, route, tokens), and nothing a call said.
- ``diagnostics`` reads 048's traces of this process's runner calls, held in memory and never persisted.
- ``test_call`` sends one small request to the saved model when the person asks, the way a turn's reply is
  sent (``grimoire.app.testcall``). It belongs to no chat, so the library is neither read nor written.

No price ships (013): a cost is an estimate from the prices the person saved with the model, worked out now
from the booked token counts (``grimoire.app.pricing``), and ``unpriced`` (unknown, never free) until both the
prompt and the reply price are set. See docs/INFERENCE_UI.md.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from dataclasses import replace

from grimoire.core.identity import ChatRef, InstanceRef
from grimoire.core import DIRECTOR
from grimoire.library import LibraryPathError, check_report_destination, check_write_destination
from grimoire.core.inference import InferencePolicy, InferenceStage, UsageTotals
from grimoire.core.inference.usage import TOKEN_FIELDS
from grimoire.providers.config import ProviderEndpoint, route_label
from grimoire.play.preview import DraftRefused, preview_context
from grimoire.scene import SceneRefused
from grimoire.store import LibraryLocked, LockUnavailable, OsLocker, StoreError
from grimoire.store.jsonfmt import etag, is_etag
from grimoire.textapi.continuity import configure_extractor
from grimoire.textapi import MAX_POST_CHARS, ApiRefused
from grimoire.tracing import TraceLog, call_costs

from .config import (
    DEVICE_KEYS,
    MAX_ATTEMPTS,
    MAX_FALLBACKS,
    MAX_DECISION_CALLS,
    MAX_OUTPUT_TOKENS,
    MAX_PLANNING_CALLS,
    PRICE_KEYS,
    ConfigError,
    ModelConfig,
    ProviderAccess,
    build_access,
    config_json,
    environment_credentials,
    parse_model_config,
    policy_for,
    runtime_for,
    temperature_range,
    temperature_route,
)
from .agendas import simple_agenda, simple_view
from .provider_profiles import ProfileStore
from .pricing import cost_view, price_table
from .testcall import TEST_CALL_SECONDS, send_test_call

#: What a key variable the app itself may name looks like. A configuration saved from the app names the
#: variable a key is read from; were any name allowed, whoever holds the serve's token could send any of the
#: app's environment (a cloud credential, say) to an endpoint of their choosing. A file the owner wrote by hand
#: keeps whatever name it gives: saving it again unchanged is allowed.
APP_KEY_ENV = re.compile(r"[A-Z][A-Z0-9_]{0,119}_API_KEY")
#: Key variables whose names say whose key they hold. From the app, each is sent only to that provider's own
#: hosts (or a subdomain of one) or to an endpoint on this machine (a local proxy, say), so the token cannot be
#: used to point a well-known key at a server of the holder's choosing. A file the owner wrote by hand is kept,
#: as for any other name, for the endpoint it was written for.
OWNED_KEYS: dict[str, tuple[str, ...]] = {
    "ANTHROPIC_API_KEY": ("api.anthropic.com",),
    "CEREBRAS_API_KEY": ("api.cerebras.ai",),
    "COHERE_API_KEY": ("api.cohere.com", "api.cohere.ai"),
    "DEEPSEEK_API_KEY": ("api.deepseek.com",),
    "FIREWORKS_API_KEY": ("api.fireworks.ai",),
    "GEMINI_API_KEY": ("generativelanguage.googleapis.com",),
    "GOOGLE_API_KEY": ("generativelanguage.googleapis.com",),
    "GROQ_API_KEY": ("api.groq.com",),
    "MISTRAL_API_KEY": ("api.mistral.ai",),
    "OPENAI_API_KEY": ("api.openai.com",),
    "OPENROUTER_API_KEY": ("openrouter.ai",),
    "PERPLEXITY_API_KEY": ("api.perplexity.ai",),
    "TOGETHER_API_KEY": ("api.together.xyz", "api.together.ai"),
    "XAI_API_KEY": ("api.x.ai",),
}
#: The most bytes of configuration read: a real one is a few hundred.
MAX_CONFIG_BYTES = 64 * 1024
#: Turns a usage answer lists at most; its totals still cover every turn.
MAX_TURNS = 1000
DEFAULT_TURNS = 200
#: Traces of runner calls kept in memory for ``diagnostics``.
KEEP_TRACES = 64
#: Seconds a save waits for another writer of the same settings file before it is refused ``busy``.
LOCK_WAIT = 2.0
_LOCKER = OsLocker()

#: The optional stages, and why the app plays none but the director's reply yet. A stage is shown as it is:
#: the app never offers a switch that would change nothing.
_NOT_WIRED = {
    InferenceStage.LABELLING: "campaign labelling is configured separately through --campaign-config and used at the campaign hub",
    InferenceStage.EPISTEMIC_INFERENCE: "no V2 service infers perception with a model yet",
    InferenceStage.RECALL: "memory recall is deterministic in V2; no model-assisted recall exists yet",
    InferenceStage.GRAPH_LOOKUP: "graph traversal is deterministic in V2; no model-assisted lookup exists yet",
}
#: The runner's refusals of an actor that is not a present, voiced director NPC (``SceneRunner._speakers``).
_NOT_AN_NPC = frozenset({"not_present", "not_an_npc", "not_on_stage"})
#: Features of the settings screen that have no V2 service behind them, with the reason the screen shows.
UNAVAILABLE = (
    ("director_model", "027's runtime calls one list of models for every call, so the director uses the NPC models"),
    ("other_endpoints", "each call uses the active connection; fallbacks are other models on that endpoint"),
    ("fallback_prices", "the prices are the configured model's; an attempt a fallback model answered is left "
                        "out of the cost, which is then a lower bound"),
    ("session_budget", "004 caps calls per turn only; session budgets are a later milestone"),
    ("prompt_history", "long-term prompt retention and history screens are pending. The prompt_history API can "
                       "inspect opt-in captures from this running session."),
    ("presets", "no provider presets exist in V2; name the endpoint and model"),
)


class SettingsFile:
    """The model configuration file, written whole and atomically, at the revision the client read.

    ``path`` is ``None`` when no settings destination is available: settings are then read-only. The file need not
    exist yet: the app starts without a model, and the first save creates it."""

    def __init__(self, path: Path | None, *, protected: Path | None = None) -> None:
        self.path = None if path is None else Path(path)
        self.protected = protected
        self._lock = threading.Lock()

    @property
    def writable(self) -> bool:
        return self.path is not None

    def read(self) -> tuple[bytes | None, str | None]:
        """(the file's bytes, their etag); ``(None, None)`` when it does not exist (or none is configured)."""
        if self.path is None:
            return None, None
        self._destination()
        try:
            with open(self.path, "rb") as handle:
                data = handle.read(MAX_CONFIG_BYTES + 1)
        except FileNotFoundError:
            return None, None
        return data, etag(data)

    @contextmanager
    def read_revision(self) -> Iterator[str | None]:
        """Keep an app settings revision stable for an already prepared request's write."""
        if self.path is None:
            yield None
            return
        with self._locked_file():
            yield self.read()[1]

    @contextmanager
    def _locked_file(self) -> Iterator[None]:
        with self._lock:
            self._destination()
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self._destination()
                held = self._hold()
            except OSError as error:
                raise ApiRefused("settings_unwritable", f"the settings file cannot be locked ({error.strerror})") from None
            try:
                yield
            finally:
                _LOCKER.release(held)

    def write(self, config: ModelConfig, expected: str | None) -> str:
        """Replace the file with ``config`` if it is still at ``expected`` (``None``: it must not exist yet).
        Returns the new etag. Refused ``changed`` when it moved on: nothing is written."""
        if self.path is None:
            raise ApiRefused("read_only", "this app was served without a settings file (serve --model FILE)")
        data = (json.dumps(config_json(config), indent=2, sort_keys=True) + "\n").encode("utf-8")
        if len(data) > MAX_CONFIG_BYTES:
            raise ApiRefused("settings_too_large", "the configuration file is too large")
        with self._locked_file():
            self._check(expected)
            try:
                handle, temporary = tempfile.mkstemp(prefix=".model-", suffix=".tmp", dir=self.path.parent)
                try:
                    with os.fdopen(handle, "wb") as out:
                        out.write(data)
                        out.flush()
                        os.fsync(out.fileno())
                    self._check(expected)  # a hand edit while the new file was written wins: refused, not lost
                    self._destination()
                    os.replace(temporary, self.path)
                except BaseException:
                    try:
                        os.unlink(temporary)
                    except OSError:
                        pass
                    raise
            except OSError as error:
                raise ApiRefused("settings_unwritable", f"the settings file cannot be written ({error.strerror})") from None
        return etag(data)

    def _destination(self) -> None:
        if self.path is None:
            return
        try:
            if self.protected is not None:
                resolved = self.path.resolve()
                if resolved.is_relative_to(self.protected.resolve()):
                    raise LibraryPathError("settings belong outside the library")
            if self.path.parent.exists():
                check_report_destination(self.path, overwrite=True)
            else:
                # No parent exists yet: check the final path, not its ancestor (a safe
                # sibling of V1 is allowed). Validate as a file again after mkdir.
                check_write_destination(self.path)
        except (LibraryPathError, OSError, RuntimeError):
            raise ApiRefused("settings_path", "choose an accessible settings file outside V1 and the V2 library") from None

    def _check(self, expected: str | None) -> None:
        try:
            _current, found = self.read()
        except OSError as error:
            raise ApiRefused("settings_unreadable", f"the settings file cannot be read ({error.strerror})") from None
        if found != expected:
            raise ApiRefused("changed", "the settings changed since they were read; nothing was written")

    def _hold(self) -> object:
        """The OS lock on the file's ``.lock`` beside it: one writer at a time, across processes and instances
        (another serve, another tab's app, a test). Waits briefly, then refuses ``busy``: nothing is written."""
        lock = self.path.with_name(self.path.name + ".lock")
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        os.close(os.open(lock, flags, 0o600))
        deadline = time.monotonic() + LOCK_WAIT
        while True:
            try:
                return _LOCKER.acquire(lock)
            except LockUnavailable as error:
                raise ApiRefused("settings_unwritable", f"the settings file cannot be locked ({error})") from None
            except LibraryLocked:
                if time.monotonic() >= deadline:
                    raise ApiRefused("busy", "another save of these settings is under way; nothing was written") \
                        from None
                time.sleep(0.05)


def _problem(code: str, message: str) -> dict:
    return {"code": code, "message": message}


def _config_message(error: ConfigError) -> str:
    """A configuration error as the screen may show it. Unknown keys are not echoed: a key pasted as one would be."""
    text = str(error)
    if text.startswith("unknown keys"):
        return "the configuration has keys this app does not know"
    return text


def parse_settings(data: bytes) -> ModelConfig:
    """A settings file's bytes as the configuration they hold; ``ConfigError`` when they hold none."""
    if len(data) > MAX_CONFIG_BYTES:
        raise ConfigError("the configuration file is too large")
    try:
        raw = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise ConfigError("the configuration file is not a JSON object") from None
    return parse_model_config(raw, device_settings=True)


def settings_usable(path: Path | None, owner: str, *, protected: Path | None = None,
                    environ: Mapping[str, str] | None = None) -> bool:
    """Whether the settings file at ``path`` configures a model that can play now (its key variable set):
    what the first-run page shows before any library is open. Reads only."""
    if path is None:
        return False
    try:
        settings = SettingsFile(path, protected=protected)
        data, _etag = settings.read()
        if data is None:
            return False
        config = parse_settings(data)
        env = os.environ if environ is None else environ
        credentials = ProfileStore(settings).credentials(config, env) if config.profile_id else None
        build_access(config, owner, environ=env, credentials=credentials)
    except (OSError, ConfigError, ApiRefused):
        return False
    return True


class InferenceApi:
    """The settings, usage and diagnostics ops over one served ``TextApi``.

    ``settings`` is the app's ``SettingsFile``; ``owner`` the library owner the runtime's provider grant is
    made by; ``lock`` (default: the text API's own) serializes these ops with the text API's, so a save never
    swaps the runner's runtime in the middle of a turn. A runtime
    is built from the file at once (``environ`` and ``transport`` as 044's ``build_runtime`` takes them) and
    given to ``text_api``'s runner; a file that cannot be used leaves the app without a model, with the reason
    ``models`` shows. ``traces`` holds the runner's 048 traces when it has no tracer of its own.
    ``test_seconds`` is how long a test call may take before it is cancelled."""

    def __init__(self, text_api, settings: SettingsFile, *, owner: str, lock=None,  # type: ignore[no-untyped-def]
                 environ: Mapping[str, str] | None = None, transport=None, keep: int = KEEP_TRACES,
                 test_seconds: float = TEST_CALL_SECONDS, vault=None) -> None:
        self.text_api = text_api
        self.settings = settings
        self.profiles = ProfileStore(settings, vault=vault)
        self.owner = owner
        self.environ = os.environ if environ is None else environ
        self.transport = transport
        self._lock = lock if lock is not None else text_api.lock  # one lock with the text API's ops: never mid-turn
        self.traces: TraceLog | None = None
        self.keep = keep
        self.test_seconds = test_seconds
        self._access: ProviderAccess | None = None  # what sends the configuration's calls: a turn's and a test's
        runner = text_api.runner
        if runner.tracer is None:  # 048's hook: timed in memory only, never written
            self.traces = TraceLog(keep)
            runner.tracer = self.traces.record
        self.config: ModelConfig | None = None
        self.problem: dict | None = None
        self._loaded: str | None = None  # the etag of the file the configuration was read from
        self._ops: dict[str, Callable[[Mapping[str, object]], dict]] = {
            "models": self._models, "check_models": self._check, "save_models": self._save,
            "activate_profile": self._activate_profile,
            "sampler_capabilities": self._sampler_capabilities, "sampler_capability_save": self._sampler_capability_save,
            "usage": self._usage, "diagnostics": self._diagnostics, "test_call": self._test_call,
            "context": self._context, "save_agenda": self._save_agenda, "preview_context": self._preview,
        }
        with self._lock:
            self._load()

    @property
    def ops(self) -> tuple[str, ...]:
        return tuple(sorted(self._ops))

    def call(self, op: str, args: Mapping[str, object] | None = None) -> dict:
        handler = self._ops.get(op) if isinstance(op, str) else None
        if handler is None:
            raise ApiRefused("unknown_op", f"no op {op!r}")
        if args is None:
            args = {}
        if not isinstance(args, Mapping):
            raise ApiRefused("invalid_field", "the arguments must be a JSON object")
        with self._lock:
            return handler(args)

    # -- the configuration -------------------------------------------------------------------------------
    def _parse(self, data: bytes) -> ModelConfig:
        return parse_settings(data)

    def _load(self) -> None:
        """Read the file and give the runner what it configures; a file that cannot be used leaves no model."""
        if self.settings.path is None:  # read-only: whatever runtime the text API was built with stays
            self.config = None
            self.problem = None if self.text_api.runtime is not None else _problem(
                "not_configured", "no settings file: generation is off, everything else works")
            return
        self._loaded = None
        try:
            data, self._loaded = self.settings.read()
        except ApiRefused as error:
            self._apply(None, _problem(error.reason, str(error)))
            return
        except OSError as error:
            self._apply(None, _problem("settings_unreadable", f"the settings file cannot be read ({error.strerror})"))
            return
        if data is None:
            self._apply(None, _problem("not_configured", "no model is configured yet: generation is off"))
            return
        try:
            config = self._parse(data)
            self._composed_agendas(config)
        except ConfigError as error:
            self._apply(None, _problem("settings_invalid", _config_message(error)))
            return
        self._build(config)

    def _composed_agendas(self, config: ModelConfig):
        startup = self.text_api.startup_agendas
        owners = {agenda.actor for agenda in startup}
        if any(agenda.actor in owners for agenda in config.agendas):
            raise ConfigError("agendas overlap campaign startup policies; edit the startup file and restart")
        return (*startup, *config.agendas)

    def credentials(self, config: ModelConfig):
        if config.profile_id:
            return self.profiles.credentials(config, self.environ)
        return environment_credentials(config, self.environ)

    def _access_for(self, config: ModelConfig) -> ProviderAccess:
        return build_access(config, self.owner, transport=self.transport, credentials=self.credentials(config))

    def _build(self, config: ModelConfig, access: ProviderAccess | None = None) -> None:
        self.text_api.runner.set_agendas(self._composed_agendas(config))
        try:
            if access is None:
                access = self._access_for(config)
        except (ConfigError, ApiRefused) as error:
            self.config = config
            self._give(None, None)
            self.problem = _problem("key_missing", str(error))
            return
        self.config, self.problem = config, None
        self._give(runtime_for(access, config), policy_for(config))
        self._access = access

    def _apply(self, config: ModelConfig | None, problem: dict | None) -> None:
        self.config, self.problem = config, problem
        self.text_api.runner.set_agendas(self.text_api.startup_agendas)
        self._give(None, None)

    def _give(self, runtime, policy) -> None:  # type: ignore[no-untyped-def]
        """The runner plays its next call by these (the text API's calls hold the same lock)."""
        self._access = None
        runner = self.text_api.runner
        runner.runtime = runtime
        runner.scene_sampling = self._scene_sampling if runtime is not None else None
        configure_extractor(self.text_api, getattr(runtime, "continuity_extractor", None))
        runner.policy = policy if policy is not None else InferencePolicy()
        self.text_api.runtime = runtime

    def _scene_sampling(self, campaign):
        from .scene_sampling import options

        return options(self.settings, self.profiles, self.config, self._loaded, self.text_api.store, self.owner, campaign)

    def _settings_view(self, config: ModelConfig | None) -> dict | None:
        if config is None:
            return None
        view = config_json(config)
        view.pop("profile_models", None)
        view.pop("temperature_capabilities", None)
        view.pop("sampling_sources", None)
        view.setdefault("key_env", None)
        view.setdefault("critique", 0)
        view.setdefault("planning", 0)
        view.setdefault("preparation", 0)
        view.setdefault("authoring", 0)
        for name in PRICE_KEYS:
            view.setdefault(name, None)
        view["key_set"] = None if config.key_env is None else bool(self.environ.get(config.key_env))
        if config.profile_id and config.endpoint.needs_key:
            view["key_set"] = self._access is not None
        return view

    def _stages(self, config: ModelConfig | None) -> list[dict]:
        stages = [{"stage": InferenceStage.NPC_GENERATION.value, "kind": "baseline", "enabled": config is not None,
                   "cap": None, "available": True,
                   "note": "one call per speaking NPC: the baseline, never switched off"}]
        director = 0 if config is None else config.director_calls
        stages.append({"stage": InferenceStage.DIRECTOR_GENERATION.value, "kind": "optional",
                       "enabled": director > 0, "cap": min(director, 1) if director else None, "available": True,
                       "note": "one director or narrator reply when asked for, at most one per turn"})
        critique = 0 if config is None else config.critique_calls
        stages.append({"stage": InferenceStage.CRITIQUE.value, "kind": "optional",
                       "enabled": critique > 0, "cap": critique or None, "available": True,
                       "note": "one independent prose extraction per take; findings never change canon"})
        decisions = 0 if config is None else config.decision_calls
        stages.append({"stage": "decision", "kind": "optional", "enabled": decisions > 0,
                       "cap": decisions, "available": self.text_api.runner.decisions is not None,
                       "note": "optional bounded choices for NPCs with authored tactics; recorded once per turn"})
        planning = 0 if config is None else config.planning_calls
        stages.append({"stage": InferenceStage.PLANNING.value, "kind": "optional", "enabled": planning > 0,
                       "cap": planning or None, "available": True,
                       "note": "one short presentation suggestion before a speaking NPC's reply, capped per take; "
                               "it never chooses actions, is never stored, and is skipped for an NPC with a "
                               "decided choice"})
        preparation = 0 if config is None else config.preparation_calls
        stages.append({"stage": "scene_preparation", "kind": "optional", "enabled": preparation > 0,
                       "cap": 1 if preparation else None, "available": True,
                       "note": "one planning call on Prep, sent only when the director approves its estimate for "
                               "one prepared scene; the proposal is never saved"})
        authoring = 0 if config is None else config.authoring_calls
        stages.append({"stage": "world_authoring", "kind": "optional", "enabled": authoring > 0,
                       "cap": 1 if authoring else None, "available": True,
                       "note": "one planning call on Authoring, sent only when the library owner approves its "
                               "estimate for one suggestion of world records; nothing is stored until accepted"})
        for stage, reason in _NOT_WIRED.items():
            stages.append({"stage": stage.value, "kind": "optional", "enabled": False, "cap": None,
                           "available": False, "note": reason})
        return stages

    def _models(self, args: Mapping[str, object]) -> dict:
        try:
            _data, found = self.settings.read()
        except (OSError, ApiRefused):
            found = None
        if found != self._loaded:  # edited (or removed) by hand since it was read: the file is what holds
            self._load()
            found = self._loaded
        config = self.config
        routes = [] if config is None else [route_label(config.endpoint, model) for model in config.models]
        try:
            profiles, _revision = self.profiles.snapshot()
            profiles_problem = None
        except ApiRefused as error:
            profiles, profiles_problem = {}, str(error)
        choices = dict(config.profile_models) if config else {}
        return {
            "settings": self._settings_view(config), "etag": found,
            "profiles": [row | {"last_model": choices.get(pid)} for pid, row in profiles.items()],
            "profiles_problem": profiles_problem,
            "file": {"configured": self.settings.writable, "exists": found is not None},
            "generation": {"available": self.text_api.runtime is not None, "problem": self.problem, "routes": routes,
                           "local": None if config is None else config.endpoint.loopback_literal},
            "stages": self._stages(config),
            "limits": None if config is None else {
                "attempts_per_call": config.attempts, "max_output_tokens": config.max_output_tokens,
                "director_calls_per_turn": min(config.director_calls, 1),
                "critique_calls_per_take": config.critique_calls, "decision_calls_per_turn": config.decision_calls,
                "planning_calls_per_take": config.planning_calls,
                "preparation_calls_per_scene": config.preparation_calls,
                "authoring_calls_per_suggestion": config.authoring_calls},
            "prices": self._prices_view(config), "test_call": self._test_view(config),
            "unavailable": [{"feature": feature, "reason": reason} for feature, reason in UNAVAILABLE],
            "bounds": {"fallbacks": MAX_FALLBACKS, "attempts": MAX_ATTEMPTS, "max_output_tokens": MAX_OUTPUT_TOKENS,
                       "decisions": MAX_DECISION_CALLS, "planning": MAX_PLANNING_CALLS},
        }

    def _prices_view(self, config: ModelConfig | None) -> dict:
        """Whether a cost can be shown (both prices set), and the route the prices are for."""
        priced = config is not None and config.priced
        return {"set": priced, "route": route_label(config.endpoint, config.model) if priced else None}

    def _test_blocked(self, config: ModelConfig | None) -> tuple[str, str] | None:
        """Why no test call can be sent now (a refusal's reason and message), or ``None``."""
        if config is None and self.text_api.runtime is not None:
            return "no_model", "the app was started with this model: nothing here configures it, so nothing here tests it"
        if config is None or self._access is None:
            message = self.problem["message"] if self.problem else "no model is set up"
            return "no_model", f"no model answers yet ({message}): there is nothing to test"
        if config.key_env in OWNED_KEYS and not _owned_by(config.endpoint, OWNED_KEYS[config.key_env]):
            # a file written by hand keeps its endpoint for turns; a test call is never the way to try one out
            hosts = " or ".join(OWNED_KEYS[config.key_env])
            return "key_destination", (f"{config.key_env} is sent by a test call only to {hosts} or to this machine: "
                                       "nothing was sent")
        return None

    def _test_view(self, config: ModelConfig | None) -> dict:
        blocked = self._test_blocked(config)
        return {"available": blocked is None, "reason": None if blocked is None else blocked[1],
                "seconds": self.test_seconds}

    def _test_call(self, args: Mapping[str, object]) -> dict:
        """Send one test call to the saved model (``expected``: the ``etag`` ``models`` gave, so what is tested
        is what the screen showed). One request, which a hosted provider may bill; booked and traced like a
        turn's call, in no chat."""
        if "expected" not in args:
            raise ApiRefused("invalid_field", "expected is the etag models gave (null: no settings file)")
        shown = self._models({})  # a file edited by hand since it was read is read again first
        if args["expected"] != shown["etag"]:
            raise ApiRefused("changed", "the settings changed since they were read; nothing was sent")
        config = self.config
        blocked = self._test_blocked(config)
        if blocked is not None:
            raise ApiRefused(*blocked)
        runner = self.text_api.runner
        return send_test_call(config, self._access, tracer=runner.tracer, clock=runner.clock,  # type: ignore[arg-type]
                              prices=price_table(config), seconds=self.test_seconds)

    def _draft(self, args: Mapping[str, object]) -> tuple[ModelConfig | None, list[dict]]:
        """The draft ``settings`` of ``args`` as a configuration, or the problems that stop it."""
        draft = args.get("settings")
        if not isinstance(draft, dict):
            return None, [{"field": "settings", "message": "settings must be a JSON object"}]
        raw = {key: value for key, value in draft.items() if key != "key_set"}
        for optional in ("key_env", *PRICE_KEYS):  # an empty field is a setting left out
            if raw.get(optional) in (None, ""):
                raw.pop(optional, None)
        unknown = set(raw) - DEVICE_KEYS
        if unknown or "profile_models" in raw:
            return None, [{"field": "settings", "message": "the settings have fields this app does not know"}]
        key_env = raw.get("key_env")
        # a hand-written name that does not look like a provider key is kept only for the endpoint it was
        # written for: the app never sends it anywhere the owner did not name by hand
        kept = (self.config is not None and key_env == self.config.key_env
                and raw.get("base_url") == self.config.endpoint.base_url)
        if isinstance(key_env, str) and not kept and not APP_KEY_ENV.fullmatch(key_env):
            # never echoed: a key pasted here by mistake must not come back to the screen
            return None, [{"field": "key_env", "message": "name the key's environment variable, in capitals, "
                                                          "ending _API_KEY (such as OPENROUTER_API_KEY)"}]
        try:
            config = parse_model_config(raw, device_settings=True)
            if config.profile_id:
                if (self.config is None or self.config.profile_id != config.profile_id
                        or config.endpoint.base_url != self.config.endpoint.base_url
                        or config.endpoint.protocol != self.config.endpoint.protocol
                        or config.endpoint.needs_key != self.config.endpoint.needs_key):
                    raise ConfigError("choose the saved provider to activate its connection")
            elif self.config and self.config.profile_id == config.endpoint.provider_id:
                raise ConfigError("keep the saved profile attached or choose another provider ID")
            self._composed_agendas(config)
        except ConfigError as error:
            message = _config_message(error)
            field = next((key for key in sorted(DEVICE_KEYS) if message.startswith(key)), "settings")
            return None, [{"field": field, "message": message}]
        if not kept and config.key_env in OWNED_KEYS and not _owned_by(config.endpoint, OWNED_KEYS[config.key_env]):
            # the name is one of the table's own, never something pasted, so it may be shown
            hosts = " or ".join(OWNED_KEYS[config.key_env])
            return None, [{"field": "key_env", "message": f"{config.key_env} is sent only to {hosts} or to this "
                                                          "machine: name another variable for this endpoint"}]
        return config, []

    def _check(self, args: Mapping[str, object]) -> dict:
        """Check a draft without saving it or sending anything: what a save would make of it."""
        config, problems = self._draft(args)
        result = {"ok": config is not None, "problems": problems, "sent": False, "routes": [], "local": None,
                  "key_set": None}
        if config is not None:
            result["routes"] = [route_label(config.endpoint, model) for model in config.models]
            result["local"] = config.endpoint.loopback_literal
            result["key_set"] = None if config.key_env is None else bool(self.environ.get(config.key_env))
            if config.profile_id:
                try:
                    self.credentials(config)
                except (ConfigError, ApiRefused) as error:
                    result.update(ok=False, key_set=False, problems=[{"field": "settings", "message": str(error)}])
                    return result
                result["key_set"] = True if config.endpoint.needs_key else None
            if result["key_set"] is False:
                result["problems"] = [{"field": "key_env", "message": f"{config.key_env} is not set where the app "
                                                                      "runs: saved settings would generate nothing"}]
        return result

    def _save(self, args: Mapping[str, object]) -> dict:
        """Write the draft at the revision read (``expected``: ``models``' ``etag``, ``null`` for no file yet) and
        play the next turn by it."""
        if "expected" not in args:
            raise ApiRefused("invalid_field", "expected is the etag models gave (null: no settings file yet)")
        expected = args["expected"]
        if expected is not None and not (isinstance(expected, str) and is_etag(expected)):
            raise ApiRefused("invalid_field", "expected must be the etag models gave, or null")
        config, problems = self._draft(args)
        if config is None:
            raise ApiRefused("invalid_settings", problems[0]["message"])
        capabilities = self.config.temperature_capabilities if self.config is not None else ()
        sources = self.config.sampling_sources if self.config is not None else ()
        self._save_config(replace(config, temperature_capabilities=capabilities, sampling_sources=sources), expected)
        return self._models({})

    def _save_config(self, config: ModelConfig, expected: str | None) -> None:
        access = None
        choices = dict(self.config.profile_models) if self.config else {}
        if config.profile_id:
            self.profiles.check_paths()
            try:
                access = self._access_for(config)
            except ConfigError as error:
                raise ApiRefused("profile_unavailable", str(error)) from None
            choices[config.profile_id] = config.model
        routes = {index: temperature_route(config, model) for index, model in enumerate(config.models)}
        retained = tuple(row for row in config.temperature_capabilities if row[0] in routes.values())
        sources = tuple((key, proof) for key, proof in config.sampling_sources
                        if all(routes.get(row.get("index")) == row["route"] for row in proof["routes"]))
        config = replace(config, profile_models=tuple(sorted(choices.items())), temperature_capabilities=retained,
                         sampling_sources=sources)
        self._loaded = self.settings.write(config, expected)
        self._build(config, access)

    def _sampler_capabilities(self, args):
        shown = self._models({})
        config = self.config
        bounds = {key: [low, high] for key, low, high in config.temperature_capabilities} if config else {}
        models = [] if config is None else [{"model": model, "limits": bounds.get(temperature_route(config, model))}
                                             for model in config.models]
        return {"expected": shown["etag"], "writable": self.settings.writable and config is not None, "models": models}

    def _sampler_capability_save(self, args):
        if self.text_api.player != self.owner:
            raise ApiRefused("not_authorized", "The library owner reviews the temperature range for this device.")
        shown = self._sampler_capabilities({})
        config = self.config
        if config is None or args.get("model") not in config.models:
            raise ApiRefused("unknown_model", "Choose a configured model on this device.")
        if "expected" not in args or args["expected"] != shown["expected"]:
            raise ApiRefused("changed", "The model settings changed. Review the temperature range again.")
        bounds = args.get("limits")
        key = temperature_route(config, args["model"])
        retained = tuple(row for row in config.temperature_capabilities if row[0] != key)
        if bounds is not None:
            if not isinstance(bounds, list) or len(bounds) != 2:
                raise ApiRefused("invalid_temperature_range", "Enter the minimum and maximum supported temperatures.")
            try:
                retained += ((key, *temperature_range(*bounds)),)
            except ConfigError as error:
                raise ApiRefused("invalid_temperature_range", str(error)) from error
        self._save_config(replace(config, temperature_capabilities=tuple(sorted(retained))), shown["expected"])
        return self._sampler_capabilities({})

    def _activate_profile(self, args: Mapping[str, object]) -> dict:
        """Resolve the saved route on this device before replacing the currently usable settings."""
        if set(args) != {"id", "model", "expected"} or not isinstance(args["id"], str):
            raise ApiRefused("invalid_field", "choose a saved provider, a model and the current settings revision")
        shown = self._models({})
        if args["expected"] != shown["etag"]:
            raise ApiRefused("changed", "the model settings changed. Reload before switching providers")
        profiles, _revision = self.profiles.snapshot()
        profile = profiles.get(args["id"])
        if profile is None:
            raise ApiRefused("profile_missing", "this device has no such saved provider")
        # Preserve the owner's call budgets and authored policies across routes.
        raw = config_json(self.config) if self.config else {"director": 0}
        for key in ("key_env", "fallbacks", "max_tokens_field", *PRICE_KEYS):
            raw.pop(key, None)
        raw.update(provider_id=profile["id"], profile_id=profile["id"], base_url=profile["base_url"],
                   vision=profile.get("vision", "auto"),
                   protocol=profile["protocol"], profile_requires_key=profile["auth"] != "none", model=args["model"])
        try:
            config = parse_model_config(raw, device_settings=True)
            self._composed_agendas(config)
        except ConfigError as error:
            raise ApiRefused("invalid_settings", _config_message(error)) from None
        self._save_config(config, shown["etag"])
        return self._models({})

    # -- current context and authored tactics --------------------------------------------------------------
    def _selected(self, args: Mapping[str, object]):
        try:
            chat = ChatRef.parse(args.get("chat"))
            actor = InstanceRef.parse(args["actor"]) if args.get("actor") is not None else None
        except (ValueError, TypeError, AttributeError):
            raise ApiRefused("invalid_field", "choose a valid chat and NPC") from None
        try:
            scene = self.text_api.runner.open(chat)
        except Exception as error:
            # Context errors can contain actor/source ids; this boundary returns no private diagnostics.
            if isinstance(error, (SceneRefused, StoreError, ValueError)):
                raise ApiRefused("context_unavailable", "this chat's current context cannot be read") from None
            raise
        actors = [a for a in scene.on_stage if scene.controller(a) == DIRECTOR]
        if actor is not None and actor not in actors:
            raise ApiRefused("not_npc", "choose a director-controlled NPC present in this chat")
        return chat, actor, scene, actors

    def _context(self, args: Mapping[str, object]) -> dict:
        shown = self._models({})
        chat, actor, scene, actors = self._selected(args)
        result = {"chat": str(chat), "current": True, "routes": shown["generation"]["routes"],
                  "actors": [{"actor": str(a), "name": scene.names.get(a, a.instance_id)} for a in actors],
                  "context": None, "agenda": None, "etag": shown["etag"],
                  "writable": shown["file"]["configured"] and self.config is not None}
        if actor is not None:
            try:
                result["context"] = self.text_api.runner.inspect_context(chat, actor)
            except (ValueError, StoreError, SceneRefused):
                raise ApiRefused("context_unavailable", "this NPC's current context cannot be safely built") from None
            agenda = next((a for a in self.config.agendas if a.actor == actor), None) if self.config else None
            startup = next((a for a in self.text_api.startup_agendas if a.actor == actor), None)
            result["agenda"] = ({"editable": False, "source": "campaign_startup",
                "reason": "This policy comes from campaign startup configuration; edit that file and restart to change it."}
                if startup is not None else simple_view(agenda))
        return result

    def _preview(self, args: Mapping[str, object]) -> dict:
        """085: the selected NPC's likely context if the owner's player character posted ``draft`` now. Nothing is
        posted, kept, written or sent; a draft ``post`` would refuse is refused with ``post``'s own reason.
        ``mode`` is the composer's typed intent (``play.post``'s own ``auto``/``speech``/``action``), read as post
        reads it; left out, ``auto``."""
        from grimoire.app.adapters.play import POST_MODES  # here, not at the top: that package imports this one

        draft = args.get("draft")
        if type(draft) is not str or not draft.strip():
            raise ApiRefused("no_content", "write a draft to preview")
        if len(draft) > MAX_POST_CHARS:
            raise ApiRefused("invalid_field", f"a draft is at most {MAX_POST_CHARS} characters")
        mode = args.get("mode")
        if mode is None:
            mode = "auto"
        if type(mode) is not str or mode not in POST_MODES:
            raise ApiRefused("invalid_field", f"mode must be one of {', '.join(POST_MODES)}")
        try:  # not ``_selected``: opening a chat may write pending 020 knowledge, and a preview writes nothing
            chat = ChatRef.parse(args.get("chat"))
            actor = InstanceRef.parse(args.get("actor"))
        except (ValueError, TypeError, AttributeError):
            raise ApiRefused("invalid_field", "choose a valid chat and NPC") from None
        try:
            preview = preview_context(self.text_api.runner, chat, self.text_api.player_handle, actor, draft,
                                      mode=mode)
        except DraftRefused as refused:  # post's own player-facing reason: the draft, never the NPC's context
            raise ApiRefused(refused.reason, str(refused)) from None
        except SceneRefused as refused:
            if refused.reason in _NOT_AN_NPC:
                raise ApiRefused("not_npc", "choose a director-controlled NPC present in this chat") from None
            raise ApiRefused("context_unavailable", "this NPC's context cannot be safely built") from None
        except (ValueError, StoreError):
            raise ApiRefused("context_unavailable", "this NPC's context cannot be safely built") from None
        return {"chat": str(chat), "sent": False, "written": False, **preview}

    def _save_agenda(self, args: Mapping[str, object]) -> dict:
        shown = self._models({})
        if "expected" not in args or args["expected"] != shown["etag"]:
            raise ApiRefused("changed", "the settings changed; reload before saving tactics")
        chat, actor, _scene, _actors = self._selected(args)
        if actor is None:
            raise ApiRefused("invalid_field", "choose an NPC for these tactics")
        if any(a.actor == actor for a in self.text_api.startup_agendas):
            raise ApiRefused("startup_agenda", "edit the campaign startup file and restart to change this policy")
        if self.config is None:
            raise ApiRefused("not_configured", "save model settings before configuring tactics")
        existing = next((a for a in self.config.agendas if a.actor == actor), None)
        if not simple_view(existing)["editable"]:
            raise ApiRefused("advanced_agenda", "this policy needs its authored conditions and limits; edit its settings file")
        agendas = tuple(a for a in self.config.agendas if a.actor != actor)
        remove = args.get("remove", False)
        if type(remove) is not bool:
            raise ApiRefused("invalid_field", "remove must be true or false")
        if not remove:
            try:
                made = simple_agenda(actor, args.get("aim"), args.get("actions"))
            except ValueError as error:
                raise ApiRefused("invalid_agenda", str(error)) from None
            agendas = (*agendas, made)
        if len(agendas) > 64:
            raise ApiRefused("invalid_agenda", "at most 64 NPC policies may be configured")
        config = replace(self.config, agendas=agendas)
        self._save_config(config, args["expected"])
        return self._models({})

    # -- usage ---------------------------------------------------------------------------------------------
    def _usage(self, args: Mapping[str, object]) -> dict:
        text = args.get("chat")
        if not isinstance(text, str):
            raise ApiRefused("invalid_field", "chat must be a str")
        try:
            chat = ChatRef.parse(text)
        except (ValueError, TypeError):
            raise ApiRefused("invalid_field", "chat is not a valid reference") from None
        limit = args.get("limit", DEFAULT_TURNS)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_TURNS:
            raise ApiRefused("invalid_field", f"limit must be 1 to {MAX_TURNS}")
        skip = args.get("skip", 0)  # the newest turns left out, so earlier ones can be listed
        if isinstance(skip, bool) or not isinstance(skip, int) or skip < 0:
            raise ApiRefused("invalid_field", "skip must be a whole number of turns, 0 or more")
        try:
            scene = self.text_api.runner.open(chat)
        except SceneRefused as error:
            raise ApiRefused(getattr(error, "reason", None) or "refused", str(error)) from None
        except StoreError as error:  # nothing was written: reading only
            raise ApiRefused(type(error).__name__, str(error)) from None
        names = {actor.instance_id: name for actor, name in scene.names.items()}
        prices = price_table(self.config)
        stored = [(item, False) for item in scene.turns.turns] + [(item, True) for item in scene.turns.set_aside]
        stored.sort(key=lambda pair: (pair[0].record.number, pair[1]))
        turns, everything, by_stage, unmetered, unsent = [], [], {}, {}, {}
        for item, set_aside in stored:
            record = item.record
            entries = []
            for take in record.takes:
                for call in take.calls:
                    entries.append(_call_view(call, names, prices, take=take.take, state=take.state))
                if take.declined:
                    entries.append({"take": take.take, "state": take.state, "declined": list(take.declined)})
            for label in record.labels:
                for call in label.calls:
                    entries.append(_call_view(call, names, prices, label=label.label, state=label.state))
            for entry in entries:
                attempts = entry.get("_attempts", ())
                if "stage" in entry:
                    everything.extend(attempts)
                    by_stage.setdefault(entry["stage"], []).extend(attempts)
                    unmetered[entry["stage"]] = unmetered.get(entry["stage"], 0) + (not attempts)
                    unsent[entry["stage"]] = unsent.get(entry["stage"], 0) + (
                        not attempts and entry["status"] == "not_issued")
            turns.append({"turn": record.turn_id, "number": record.number, "set_aside": set_aside,
                          "calls": [{key: value for key, value in entry.items() if key != "_attempts"}
                                    for entry in entries]})
        problems = [{"code": code, "detail": detail} for code, detail in scene.problems]
        end = max(len(turns) - skip, 0)
        window = turns[max(end - limit, 0):end]
        return {
            "chat": str(chat), "turns": window, "skip": skip, "listed": len(window), "of": len(turns),
            "total": _totals(everything, sum(unmetered.values()), sum(unsent.values()), prices),
            "by_stage": [{"stage": stage, **_totals(attempts, unmetered[stage], unsent[stage], prices)}
                         for stage, attempts in sorted(by_stage.items())],
            "complete": scene.turns.complete, "problems": problems, "prices": self._prices_view(self.config),
        }

    # -- diagnostics ---------------------------------------------------------------------------------------
    def _diagnostics(self, args: Mapping[str, object]) -> dict:
        if self.traces is None:
            return {"available": False, "reason": "the runner's traces go to another sink", "traces": []}
        traces = []
        prices = price_table(self.config)
        for trace in reversed(self.traces.traces):
            costs = call_costs(trace)
            traces.append({
                "operation": trace.operation, "status": trace.status, "seconds": round(trace.seconds, 6),
                "spans": [{"operation": item.operation, "count": item.count, "seconds": round(item.seconds, 6),
                           "self_seconds": round(item.self_seconds, 6)} for item in trace.breakdown()],
                "calls": [{"stage": role.stage, "actor": role.actor_id, "calls": role.calls,
                           "attempts": role.attempts, "retries": role.retries, "failed": role.failed,
                           "lost": role.lost, "latency": role.latency, "provider_seconds": role.provider_seconds,
                           "first_byte_seconds": role.first_byte_seconds, "usage": _usage_totals(role.usage),
                           **_role_cost(trace, role, prices)}
                          for role in costs.roles],
            })
        return {"available": True, "kept": self.keep, "traces": traces}


def _tokens(usage) -> dict:  # type: ignore[no-untyped-def]
    return {name: getattr(usage, name) for name in TOKEN_FIELDS}


def _role_cost(trace, role, prices) -> dict:  # type: ignore[no-untyped-def]
    """One trace role's cost at the prices set now. A lost call (sent, nothing booked) makes it a floor."""
    samples = [sample for sample in trace.calls if (sample.stage, sample.actor_id) == (role.stage, role.actor_id)]
    return cost_view([sample.attempt for sample in samples if not sample.lost], prices, unknown_calls=role.lost)


def _call_view(call, names: Mapping[str, str], prices, *, state: str, take: int | None = None,  # type: ignore[no-untyped-def]
               label: int | None = None) -> dict:
    kind = "baseline" if call.stage is InferenceStage.NPC_GENERATION else "optional"
    return {
        "take": take, "label": label, "state": state, "phase": call.phase, "stage": call.stage.value, "kind": kind,
        "actor": call.actor_id, "name": None if call.actor_id is None else names.get(call.actor_id),
        "status": call.status, "reason": call.reason,
        "attempts": [{"attempt": attempt.attempt, "outcome": attempt.outcome, "measurement": attempt.measurement.value,
                      "route": attempt.route, "tokens": _tokens(attempt.usage),
                      **cost_view([attempt], prices)} for attempt in call.attempts],
        "_attempts": call.attempts,
    }


def _usage_totals(totals: UsageTotals) -> dict:
    return {"attempts": totals.attempts, "sums": dict(totals.sums), "unreported": dict(totals.unreported),
            "lower_bound": {name: totals.unreported[name] > 0 for name in TOKEN_FIELDS},
            "measurements": sorted(m.value for m in totals.measurements)}


def _totals(attempts, unmetered: int, unsent: int, prices=None) -> dict:  # type: ignore[no-untyped-def]
    """Every attempt summed as 004 sums them: an unreported count is counted, never taken as zero. A planned
    call with no attempt booked is unmetered (004); ``not_issued`` of them were never sent, and what the rest used
    is unknown, not free. The cost is an estimate at ``prices``, unknown without them, and a floor beside a call
    whose use is unknown."""
    view = _usage_totals(UsageTotals.of(attempts))
    view["unmetered_calls"] = unmetered
    view["not_issued_calls"] = unsent
    if unmetered > unsent:  # a call issued with no attempt booked used something unknown: every sum is a floor
        view["lower_bound"] = {name: True for name in TOKEN_FIELDS}
    view.update(cost_view(attempts, prices, unknown_calls=max(unmetered - unsent, 0)))
    return view


def _owned_by(endpoint: ProviderEndpoint, hosts: tuple[str, ...]) -> bool:
    """Whether ``endpoint`` is one of ``hosts`` (or a subdomain of one), or on this machine."""
    if endpoint.loopback_literal:
        return True
    host = endpoint.host.lower().rstrip(".")
    return any(host == owned or host.endswith("." + owned) for owned in hosts)


__all__ = ["APP_KEY_ENV", "OWNED_KEYS", "UNAVAILABLE", "InferenceApi", "SettingsFile", "parse_settings",
           "settings_usable"]
