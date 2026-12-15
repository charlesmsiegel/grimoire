"""Apply a verified scene temperature through the already configured provider routes."""

from contextlib import contextmanager

from grimoire.core.identity import ScopeRef
from grimoire.import_v1.scene_sampler_choices import active, source_binding, source_proof
from grimoire.import_v1.scene_sampler_sources import selection_digest
from grimoire.import_v1.scene_sampler_view import FAILURES, _scope, _selection, _selections, attempt_preset, route_opinion
from grimoire.providers import RouteChoice
from grimoire.textapi import ApiRefused

from .config import temperature_route


def _source_temperatures(profiles, config, store, owner, campaign, preset):
    source = _scope(store, owner, ScopeRef(campaign))
    if source is None:
        return (), {}
    archive, _ = source
    _, registry = profiles.snapshot()
    approvals = dict(config.sampling_sources)
    for selection, receipt, proof in _selections(store, owner, archive, campaign, earlier=preset is not None):
        if selection is None:
            break
        digest = selection_digest(selection)
        approved = approvals.get(digest)
        if approved is None or registry != approved["registry"]:
            continue
        result = _approved_temperatures(config, store, owner, selection, receipt, proof, digest, approved, preset)
        if result is not None:
            return result
    return (), {}


def _approved_temperatures(config, store, owner, selection, receipt, proof, digest, approved, preset):
    portable, source_files = source_proof(store, owner, selection["archive"], selection["scope"], digest,
                                         skip_unavailable=preset is not None)
    if portable is None or approved.get("proof") != source_binding(
            selection["archive"], selection["scope"], digest, portable["attempts"]):
        return None
    proof = (*proof, *source_files)
    status, origin, _, routed = route_opinion(store, owner, selection, receipt)
    if status in ("source_unavailable", "source_declined", "invalid_scene_selection") or status == "cleared" and preset is None:
        return (proof, {}) if preset is None else None
    temperatures = {}
    attempts = {attempt["index"]: attempt for attempt in portable["attempts"]}
    for row in approved["routes"]:
        index = row.get("index")
        attempt = attempts.get(index)
        if (attempt is None or index >= len(config.models) or config.models[index] != attempt["model"]
                or not attempt["same_destination"] or attempt["protocol"] != config.endpoint.protocol
                or row["route"] != temperature_route(config, attempt["model"])
                or any(attempt[field] != row[field] for field in ("preset", "effect", "preset_sha256"))):
            continue
        try:
            chosen = attempt_preset(store, owner, selection, receipt, origin, routed, row["preset"])
        except FAILURES:
            continue
        if preset is not None:
            if chosen is None or chosen["revision"] != preset["revision"]:
                continue
            chosen = preset
        native = chosen.get("native_temperature") if chosen is not None else None
        if native is not None:
            proof = (*proof, chosen["edit"])
            temperatures[row["route"]] = ({"status": "verified", "value": native["value"],
                                            "archive": chosen["archive"], "scope": chosen["scope"], "original": chosen["original"]}
                                           if native["mode"] == "value" else {"status": "cleared"})
        elif row["effect"] != "temperature_verified":
            temperatures[row["route"]] = {"status": row["effect"]}
        elif (chosen is not None and chosen["temperature_status"] == "verification_pending"
                and chosen["original"]["sha256"] == row["preset_sha256"]):
            temperatures[row["route"]] = {"status": "verified", "value": chosen["source"]["params"]["temperature"],
                                           "archive": chosen["archive"], "scope": chosen["scope"], "original": chosen["original"]}
    return (proof, temperatures) if preset is None or temperatures else None


def _effective_choice(store, owner, campaign):
    """Resolve campaign choices before opening any lower-priority library choice."""
    proof, choice, preset = active(store, owner, campaign, library_default=False)
    if choice is not None:
        return proof, choice, preset, False, False

    status, origin, exact, routed, data = None, None, (), None, None
    source = _scope(store, owner, ScopeRef(campaign))
    if source is not None:
        data, receipt, exact = _selection(store, owner, source[0], campaign)
        if data is not None:
            status, origin, _, routed = route_opinion(store, owner, data, receipt)
    if origin != "campaign":
        proof, choice, preset = active(store, owner, campaign)
    if data is not None:
        proof = (*proof, *exact)
    if choice is None and routed is not None and routed.get("native_temperature") is not None:
        preset = routed
        proof = (*proof, preset["edit"])
    return proof, choice, preset, origin == "campaign" and status == "cleared", data is not None


def _active(profiles, config, store, owner, campaign):
    try:
        proof, choice, preset, restored_clear, reviewed_source = _effective_choice(store, owner, campaign)
        participates = reviewed_source or choice is not None or preset is not None
        temperature = preset.get("native_temperature") if preset is not None else None
        if (restored_clear or (choice is not None and choice["mode"] == "clear")
                or (temperature is not None and temperature["mode"] == "clear")):
            return proof, {}, [{"model": model, "status": "cleared"} for model in config.models], True
        bounds = {key: (lower, upper) for key, lower, upper in config.temperature_capabilities}
        portable = {}
        if temperature is None:
            if not config.sampling_sources or not participates:
                return proof, {}, [], participates
            source_proof, portable = _source_temperatures(profiles, config, store, owner, campaign, preset)
            proof = (*proof, *source_proof)
        routes, shown = {}, []
        for model in config.models:
            key = temperature_route(config, model)
            limits = bounds.get(key)
            candidate = portable.get(key, {"status": "source_mapping_pending"}) if temperature is None else {
                "status": "verified", "value": temperature["value"], "archive": preset["archive"],
                "scope": preset["scope"], "original": preset["original"]}
            if "value" in candidate:
                value = candidate["value"]
                if limits is None:
                    candidate = {**candidate, "status": "temperature_model_unverified"}
                elif not limits[0] <= value <= limits[1]:
                    candidate = {**candidate, "status": "temperature_out_of_range"}
                else:
                    routes[RouteChoice(config.endpoint.provider_id, model)] = value
            shown.append({"model": model, **candidate})
        return proof, routes, shown, True
    except (ApiRefused, *FAILURES):
        return None


def options(settings, profiles, config, loaded, store, owner, campaign):
    if config is None:
        return None
    with store.read_pass():
        decision = _active(profiles, config, store, owner, campaign)

    @contextmanager
    def verify():
        with store.read_pass():
            if _active(profiles, config, store, owner, campaign) != decision:
                raise ApiRefused("sampler_changed", "Scene sampling changed after request preparation. Review it again.")
            if decision is not None and not decision[3]:
                yield
                return
            with settings.read_revision() as current:
                if current != loaded:
                    raise ApiRefused("sampler_changed", "Model settings changed after scene sampling was prepared.")
                yield

    return decision[1] if decision is not None else {}, verify


def inspect(settings, profiles, config, loaded, store, owner, campaign):
    if config is None:
        return []
    with store.read_pass():
        try:
            if settings.read()[1] != loaded:
                return []
        except (ApiRefused, *FAILURES):
            return []
        decision = _active(profiles, config, store, owner, campaign)
    return decision[2] if decision is not None else []
