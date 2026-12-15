"""Review source attempts without copying provider routes into the library."""

import json
import re
from dataclasses import dataclass, replace
from hashlib import sha256

from grimoire.migrate_v1 import decode_v1_text, parse_frontmatter
from grimoire.migrate_v1._sampling import ROLE_NAMES
from grimoire.store.jsonfmt import render

from ._map import ImportRefused
from ._provider_files import read_provider_files
from .provider_connections import Connection, _overlaps_key, provider_connections


@dataclass(frozen=True)
class _UnqualifiedProfile:
    source_id: str


@dataclass(frozen=True)
class Attempt:
    connection: Connection | _UnqualifiedProfile
    model: str
    preset: str
    discovery: dict | None = None
    blocked: str | None = None


def _read_header(files, witness):
    path = witness["path"]
    raw = files.get(path)
    if witness["status"] == "absent" and raw is None:
        return {}
    if witness["status"] != "verified" or raw is None or sha256(raw).hexdigest() != witness["sha256"]:
        raise ImportRefused("The V1 scene settings differ from the library approval. Review the import again.", "source_changed")
    return parse_frontmatter(decode_v1_text(raw))[0]


def _attempt(view, stem, connections):
    connection = connections.get(view.get(stem + "_provider"))
    if connection is None:
        return None
    return Attempt(connection, view.get(stem + "_model", ""), view.get(stem + "_preset", "").strip())


def _role(role, settings, connections, *, fallback=False):
    for inherited in reversed(ROLE_NAMES[:ROLE_NAMES.index(role) + 1]):
        stem = f"role_{inherited}" + ("_fallback" if fallback else "")
        for fields in settings:
            match = _attempt(fields, stem, connections)
            if match is not None:
                return match
    return None


def _pin(fields, connections):
    return _attempt(fields, "use_scene", connections) if fields.get("use_scene") == "model" else None


def choose(campaign, glob, connections):
    """The released format-2 scene route walk after native configuration is verified."""
    settings = (campaign, glob)
    local = campaign.get("use_scene")
    global_use = glob.get("use_scene")
    role = "primary"
    if local in ROLE_NAMES:
        role = local
        primary = _role(role, settings, connections)
    elif (local_pin := _pin(campaign, connections)) is not None:
        primary = local_pin
    else:
        used = global_use if global_use in ROLE_NAMES else "primary"
        local_role = _attempt(campaign, f"role_{used}", connections)
        if local_role is not None:
            role = used
            primary = local_role
        elif (global_pin := _pin(glob, connections)) is not None:
            primary = global_pin
        else:
            role = used
            primary = _role(role, settings, connections)
    fallback = _role(role, settings, connections, fallback=True)
    if primary is None or fallback is None or primary.connection.source_id == fallback.connection.source_id:
        fallback = None
    return primary, fallback


def _route_attempts(files, selection):
    glob = _read_header(files, selection["global"])
    campaign = _read_header(files, selection["campaign"])
    if any(fields and (fields.get("inference_format", "").strip() != "2" or fields.get("inference_retired") != "1")
           for fields in (glob, campaign)):
        raise ImportRefused("This V1 scene has an unverified legacy model overlay.", "sampler_source_overlay_pending")
    named = {key: val for key, val in files.items()
             if key in ("config.md", "llm_connections/.migrated") or key.startswith("llm_connections/") and key.endswith(".md")}
    evidence = provider_connections(named, "", classify_ineligible=True)
    connections = {row.source_id: row for row in evidence.connections}
    unavailable = {*evidence.unqualified,
                   *(source_id for source_id in connections if f"llm_connections/{source_id}.md" not in named)}
    connections.update((source_id, _UnqualifiedProfile(source_id)) for source_id in unavailable)
    attempts = choose(campaign, glob, connections)
    if any(row is not None and isinstance(row.connection, _UnqualifiedProfile) for row in attempts):
        raise ImportRefused("A selected V1 source profile could not be qualified.", "sampler_source_profile_pending")
    return attempts, evidence, glob, campaign


def source_attempts(root, source_key, selection):
    def model_profiles(files):
        attempts, _, _, _ = _route_attempts(files, selection)
        return {attempt.connection.source_id for attempt in attempts if attempt is not None}

    files, fingerprint = read_provider_files(root, source_key, campaign=selection["source_campaign"],
                                             models_for=model_profiles)
    attempts, evidence, glob, campaign = _route_attempts(files, selection)
    secrets = {*evidence.sensitive, glob.get("openrouter_key", ""), campaign.get("openrouter_key", "")}
    secrets.discard("")
    if any(row is not None and _overlaps_key((row.model, row.preset), secrets) for row in attempts):
        raise ImportRefused("This source model or preset identifier cannot be projected safely.", "sampler_source_profile_pending")
    primary, fallback = (_qualified_attempt(files, row) for row in attempts)
    if primary is not None and primary.blocked and fallback is not None:
        fallback = replace(fallback, blocked=primary.blocked)
    return (primary, fallback), fingerprint


def _qualified_attempt(files, attempt):
    if attempt is None:
        return None
    connection = attempt.connection
    if (connection.kind in ("openrouter", "anthropic") and connection.key is None
            or connection.kind == "openai_compatible" and not connection.base_url):
        return replace(attempt, blocked="temperature_source_ineligible")
    path = "llm_connections/" + connection.source_id
    revision = parse_frontmatter(decode_v1_text(files[path + ".md"]))[0].get("rev", "")
    try:
        discovery = _discovery(files, path, attempt.model, revision)
        allowed = _source_generation(files, path, attempt.model, revision, discovery)
    except (ValueError, RecursionError):
        return replace(attempt, blocked="temperature_unverified")
    return replace(attempt, discovery=discovery, blocked=None if allowed else "temperature_source_ineligible")


def _private_json(files, path):
    raw = files.get(path)
    if raw is None:
        return {}
    content = json.loads(raw.decode("utf-8"))
    if not isinstance(content, dict):
        raise ValueError("The V1 model evidence is not an object.")
    return content


def _discovery(files, path, model, revision):
    cache = _private_json(files, path + ".models.json")
    if not cache or cache.get("rev") != revision:
        return None
    rows = cache.get("models")
    if not isinstance(rows, list):
        raise ValueError("The V1 model catalog is malformed.")
    return next((row for row in rows if isinstance(row, dict) and row.get("id") == model), None)


def _source_generation(files, path, model, profile_revision, discovery):
    facts = _private_json(files, path + ".facts.json").get(model, {})
    if not isinstance(facts, dict):
        raise ValueError("The V1 model facts are malformed.")
    overrides = facts.get("overrides", {})
    if not isinstance(overrides, dict) or "generate" in overrides and overrides["generate"] not in ("yes", "no"):
        raise ValueError("The V1 generation override is malformed.")
    outputs = discovery.get("outputs") if discovery is not None and "outputs" in discovery else None
    if discovery is not None and "outputs" in discovery and (
            not isinstance(outputs, list) or any(not isinstance(output, str) for output in outputs)):
        raise ValueError("The V1 model outputs are malformed.")
    verified = facts.get("verified", {})
    if not isinstance(verified, dict):
        raise ValueError("The V1 model probe evidence is malformed.")
    if verified.get("rev") == profile_revision:
        capabilities = verified.get("caps", {})
        if not isinstance(capabilities, dict):
            raise ValueError("The V1 probed capabilities are malformed.")
        if "generate" in capabilities:
            probe = capabilities["generate"]
            if not isinstance(probe, dict) or type(probe.get("ok")) is not bool:
                raise ValueError("The V1 generation probe is malformed.")
            if probe["ok"]:
                return True
    generation = overrides.get("generate")
    if generation is not None:
        return generation == "yes"
    return outputs is None or "text" in outputs


def _claude_version(model):
    name = model.lower().partition("claude-")
    result = []
    for token in re.split(r"[^a-z0-9]+", name[-1] if name[1] else ""):
        if re.fullmatch(r"[0-9]{8}", token):
            break
        if re.fullmatch(r"[0-9]{1,2}", token):
            result.append(int(token))
            if len(result) == 2:
                break
        elif result:
            break
    return tuple((result + [0])[:2]) if result else None


def temperature_effect(attempt, preset):
    """Which approved source attempts can take this preset's temperature."""
    kind = attempt.connection.kind
    if kind == "openai_compatible":
        return "temperature_verified"
    discovery = attempt.discovery
    if kind == "openrouter":
        values = discovery.get("params") if discovery else None
        if not isinstance(values, list):
            return "temperature_unverified"
        return "temperature_verified" if "temperature" in values else "temperature_suppressed"

    version = _claude_version(attempt.model)
    if kind != "anthropic" or version is None:
        return "temperature_unverified"
    if version >= (4, 7):
        return "temperature_suppressed"
    params = preset.get("source", {}).get("params", {}) if preset is not None else {}
    effort = params.get("reasoning_effort")
    if effort not in ("low", "medium", "high"):
        return "temperature_verified"
    features = discovery.get("features") if discovery else None
    if not isinstance(features, dict):
        return "temperature_unverified"
    if features.get("adaptive_thinking") is True:
        levels = features.get("effort")
        return "temperature_verified" if isinstance(levels, list) and effort not in levels else "temperature_suppressed"
    if features.get("enabled_thinking") is True:
        cap = params.get("max_tokens")
        cap = int(cap) if type(cap) in (int, float) and 1 <= cap <= 200000 and cap == int(cap) else 16000
        limit = features.get("max_tokens")
        if type(limit) is int and limit > 0:
            cap = min(cap, limit)
        return "temperature_suppressed" if cap > 1024 else "temperature_verified"
    if features.get("adaptive_thinking") is False and features.get("enabled_thinking") is False:
        return "temperature_verified"
    return "temperature_unverified"


def selection_digest(selection):
    return sha256(render(selection)).hexdigest()
