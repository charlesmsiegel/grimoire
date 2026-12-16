"""V0.2.1 provider connections from an explicitly registered frozen archive.

This reader is separate from the story inventory, which always excludes the credential directory.
Only callers holding the private review can transfer a saved Secret to device storage.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote

from grimoire.migrate_v1 import decode_v1_text, parse_frontmatter
from grimoire.providers.config import ProviderEndpoint, RouteChoice, Secret

from ._map import ImportRefused
from ._provider_files import read_provider_files

_ROLES = ("primary", "fast", "decision")
# 0.2.1 store/routing.py, ROUTES. Embeddings have a separate role without a generative route.
_ROUTES = ("scene", "speaker", "turn_plan", "history_check", "epistemic", "history_plan",
           "investigation", "investigation_decide", "opener", "absorb", "dossier", "continuity",
           "summary", "scene_break", "tracker", "expression-selection", "suggestions", "voice",
           "voice_drift", "image", "tagline", "capsule", "scenario", "character_text")
_OPENROUTER = "https://openrouter.ai/api/v1"
_ANTHROPIC = "https://api.anthropic.com"


@dataclass(frozen=True, slots=True)
class Connection:
    source_id: str
    name: str
    kind: str
    protocol: str
    base_url: str
    models: tuple[str, ...]
    primary: bool
    key: Secret | None = field(repr=False)
    vision: str = "auto"


@dataclass(frozen=True, slots=True)
class ConnectionEvidence:
    fingerprint: str = field(repr=False)
    connections: tuple[Connection, ...]
    skipped: tuple[dict[str, str], ...]
    unqualified: frozenset[str] = field(default_factory=frozenset, repr=False)
    sensitive: frozenset[str] = field(default_factory=frozenset, repr=False)


def _metadata(data: bytes) -> dict[str, str]:
    return parse_frontmatter(decode_v1_text(data))[0]


def _seed_connections(cfg, named, selected, *, legacy):
    """V1 recovered the built-in connections until it finished writing the migration marker."""
    evidence = set(selected)
    if cfg.get("openrouter_key") or (legacy and cfg.get("model")):
        evidence.add("openrouter")
    if legacy and cfg.get("claude_model"):
        evidence.add("claude")
    if legacy:
        evidence.add(cfg.get("provider"))
    skipped, unqualified = [], set()
    for kind, label in (("openrouter", "OpenRouter"), ("claude", "Claude subscription")):
        if kind not in evidence:
            continue
        prior = named.get(kind)
        if prior is not None:
            if prior.get("kind") in ("openrouter", "claude", "anthropic", "openai_compatible"):
                continue
            skipped.append({"name": label, "reason": "Incomplete named record. Recovered the connection from V1 settings."})
            unqualified.add(kind)
        named[kind] = {"kind": kind, "name": label}
        if kind == "openrouter":
            named[kind].update(api_key=cfg.get("openrouter_key", ""), model=cfg.get("model", "") if legacy else "")
    return skipped, unqualified


def _selected_models(cfg):
    """The first selected model for a V1 Primary is always its primary-role model."""
    slots = [f"role_{role}" for role in _ROLES]
    slots.extend(f"role_{role}_fallback" for role in _ROLES)
    slots.extend(f"use_{route}" for route in _ROUTES if cfg.get(f"use_{route}") == "model")
    models = {}
    for slot in slots:
        provider, model = cfg.get(f"{slot}_provider"), cfg.get(f"{slot}_model")
        if provider and model and model not in models.setdefault(provider, []):
            models[provider].append(model)
    return models


def _endpoint(kind, base_url):
    if kind == "openrouter":
        return ProviderEndpoint("imported", _OPENROUTER)
    # Even an empty query or fragment consumes the protocol's appended path suffix.
    if any(mark in base_url for mark in ("?", "#", "\\")):
        raise ValueError("invalid endpoint")
    if kind == "anthropic":
        root = (base_url.strip().rstrip("/") or _ANTHROPIC).removesuffix("/v1")
        return ProviderEndpoint("imported", root + "/v1", protocol="anthropic_messages")
    return ProviderEndpoint("imported", base_url)


def _overlaps_key(values, keys):
    for value in values:
        decoded = unquote(value)
        if any(key in value or key in decoded for key in keys):
            return True
    return False


def _connection(source_id, meta, models, primary, keys, *, classify_ineligible=False):
    name = meta.get("name") or source_id
    kind, base = meta.get("kind", ""), meta.get("base_url", "")
    if len(name) > 256 or not name.isprintable() or _overlaps_key((name, source_id), keys):
        return None, {"name": "Unnamed connection", "reason": "The label or identifier cannot be shown safely."}
    if not kind:
        reason = "The V1 connection record is unreadable or incomplete."
    elif kind == "claude":
        reason = "The Claude subscription SDK is unsupported."
    elif kind not in ("openrouter", "anthropic", "openai_compatible"):
        reason = "The provider protocol is unsupported."
    else:
        try:
            no_compatible_url = classify_ineligible and kind == "openai_compatible" and not base.strip()
            endpoint = None if no_compatible_url else _endpoint(kind, base)
            normalized_url = endpoint.base_url if endpoint is not None else ""
            protocol = endpoint.protocol if endpoint is not None else "openai_chat"
            raw_key = meta.get("api_key", "")
            if len(normalized_url) > 2048 or len(raw_key) > 4096:
                raise ValueError
            secret = Secret(raw_key) if raw_key else None
            for model in models:
                if len(model) > 256:
                    raise ValueError
                RouteChoice("imported", model)
            if _overlaps_key((normalized_url, kind, protocol, *models), keys):
                raise ValueError
        except ValueError:
            reason = "The endpoint, model or saved credential is invalid or unsafe."
        else:
            return Connection(source_id, name, kind, protocol, normalized_url, tuple(models), primary, secret,
                              meta.get("vision") if meta.get("vision") in ("on", "off") else "auto"), None
    return None, {"name": name, "reason": reason}


def read_connections(source: Path, source_key: tuple) -> ConnectionEvidence:
    files, fingerprint = read_provider_files(source, source_key)
    return provider_connections(files, fingerprint)


def provider_connections(files, fingerprint, *, classify_ineligible=False) -> ConnectionEvidence:
    """A source-only route comparison can name a known unavailable attempt without importing it."""
    files = dict(files)
    config = files.pop("config.md", None)
    try:
        cfg = _metadata(config) if config is not None else {}
    except ValueError:
        cfg = {}
    if config is not None and not cfg:
        raise ImportRefused("The V1 settings record is unreadable or incomplete.", "provider_source")
    version = cfg.get("inference_format", "").strip()
    if version not in ("", "1", "2"):
        raise ImportRefused("This inference settings format is unsupported.", "provider_source")
    migrated = files.pop("llm_connections/.migrated", None) is not None
    records = {}
    for path, data in files.items():
        try:
            records[Path(path).stem] = _metadata(data)
        except ValueError:
            records[Path(path).stem] = {}
    keys = {value for value in (cfg.get("openrouter_key"), *(m.get("api_key") for m in records.values())) if value}
    legacy = version != "2"
    primary = cfg.get("active_connection_id" if legacy else "role_primary_provider", "")
    by_provider = {} if legacy else _selected_models(cfg)
    skipped, unqualified = [], set()
    if not migrated and cfg:
        skipped, unqualified = _seed_connections(cfg, records, {*by_provider, primary}, legacy=legacy)
        if legacy and not primary:
            primary = cfg.get("provider") or "openrouter"
    if legacy:
        by_provider = {source_id: [m["model"]] for source_id, m in records.items() if m.get("model")}
    connections = []
    for source_id, meta in sorted(records.items()):
        models = by_provider.get(source_id, ())
        conn, problem = _connection(source_id, meta, models, source_id == primary, keys,
                                    classify_ineligible=classify_ineligible)
        if problem is not None:
            skipped.append(problem)
            unqualified.add(source_id)
        else:
            connections.append(conn)
    return ConnectionEvidence(fingerprint, tuple(connections), tuple(skipped), frozenset(unqualified), frozenset(keys))
