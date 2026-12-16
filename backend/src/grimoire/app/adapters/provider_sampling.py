"""Model settings operations for the approved portable sampler catalog."""

from base64 import b64encode
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from secrets import token_urlsafe

from grimoire.app.config import temperature_route
from grimoire.app.provider_profiles import imported_profile_id
from grimoire.core.identity import ScopeRef, validate_segment
from grimoire.import_v1 import scene_sampler_choices, scene_sampler_view
from grimoire.import_v1.catalog import origin
from grimoire.import_v1.scene_sampler_records import _temperature_valid
from grimoire.import_v1.scene_sampler_sources import selection_digest, source_attempts, temperature_effect
from grimoire.library import LibraryPathError
from grimoire.migrate_v1 import migration_roots
from grimoire.store import StaleWrite
from grimoire.textapi import ApiRefused


def _scope(ctx, args):
    if ctx.api.player != ctx.owner:
        raise ApiRefused("not_authorized", "The library owner reviews imported sampling presets.")
    archive, campaign = args.get("archive_id"), args.get("campaign")
    try:
        validate_segment(archive, "archive")
        if campaign is not None:
            validate_segment(campaign, "campaign")
    except (TypeError, ValueError) as error:
        raise ApiRefused("invalid_field", "Choose a reviewed sampler archive and scope.") from error
    return archive, campaign


def _catalog(ctx, args):
    archive, campaign = _scope(ctx, args)
    try:
        presets = scene_sampler_view.catalog(ctx.store, ctx.owner, archive, campaign=campaign)
        try:
            selection = scene_sampler_view.scene_opinion(ctx.store, ctx.owner, archive, campaign) if campaign else None
        except scene_sampler_view.FAILURES:
            selection = {"status": "selection_unavailable", "origin": None, "preset": None}
        try:
            choice = scene_sampler_choices.view(ctx.store, ctx.owner, campaign)
        except scene_sampler_view.FAILURES:
            choice = None
        effective = _effective(ctx, campaign) if campaign is not None else []
        return {"presets": presets, "selection": selection, "native_choice": choice, "effective_temperatures": effective}
    except scene_sampler_view.FAILURES as error:
        raise ApiRefused("sampler_catalog_unavailable", "The approved sampler catalog could not be verified.") from error


def _original(ctx, args):
    archive, campaign = _scope(ctx, args)
    path, digest, page, scope = args.get("path"), args.get("sha256"), args.get("page", 1), args.get("scope")
    if (not isinstance(path, str) or not isinstance(digest, str) or type(page) is not int or page < 1
            or scope is not None and not isinstance(scope, str)):
        raise ApiRefused("invalid_field", "Choose an approved original sampler file and page.")
    try:
        data, pages, size = scene_sampler_view.original(ctx.store, ctx.owner, archive, path, digest, page,
                                                        campaign=campaign, scope=scope)
        return {"page": page, "pages": pages, "size": size, "sha256": digest, "data": b64encode(data).decode("ascii")}
    except scene_sampler_view.FAILURES as error:
        raise ApiRefused("sampler_original_unavailable", "The exact sampler original could not be verified.") from error


def _archives(ctx, args):
    if ctx.api.player != ctx.owner:
        raise ApiRefused("not_authorized", "The library owner reviews imported sampling presets.")
    return {"archives": scene_sampler_view.archives(ctx.store, ctx.owner)}


def _review(ctx, kind, edition, fresh):
    from .imports import review_api

    with ctx.store.lock:
        try:
            tx, token, changed = fresh()
            answer = {"change": changed, "files": sorted(tx.preview())}
        except ApiRefused:
            raise
        except scene_sampler_view.FAILURES as error:
            raise ApiRefused("sampler_preset_changed", "This sampling change could not be verified at the selected edition.") from error

        def checked():
            try:
                latest, current, _ = fresh()
                if current == token:
                    return latest
            except (ApiRefused, *scene_sampler_view.FAILURES):
                pass
            raise StaleWrite([(edition, "The approved sampling change is stale.")])

        def preview():
            with ctx.store.lock:
                return checked().preview()

        def apply():
            with ctx.store.lock:
                checked().commit(ctx.handle)
                return answer

        return {**answer, "proposal": review_api(ctx)._propose(kind, preview, apply, answer)}


def _validate_temperature(ctx, value):
    from .providers import table

    if not isinstance(value, dict) or value.get("mode") not in ("inherit", "clear", "value"):
        raise ApiRefused("invalid_temperature", "Choose inherit, clear, or a supported numeric temperature.")
    if value["mode"] != "value":
        if set(value) != {"mode"}:
            raise ApiRefused("invalid_temperature", "Only a numeric override has a temperature value.")
        return None
    if set(value) != {"mode", "value"} or not _temperature_valid(value["value"]):
        raise ApiRefused("invalid_temperature", "Temperature must be a number between 0 and 5.")
    state = table(ctx.api).call("sampler_capabilities")
    models = state["models"]
    bounds = models[0]["limits"] if models else None
    if bounds is None:
        raise ApiRefused("temperature_model_unverified", "Approve the primary model's temperature range on this device.")
    if not bounds[0] <= value["value"] <= bounds[1]:
        raise ApiRefused("temperature_out_of_range", "The temperature is outside the primary model's approved range.")
    return state["expected"]


def _edit(ctx, args):
    archive, campaign = _scope(ctx, args)
    scope, preset, edition, edit = (args.get(key) for key in ("scope", "preset", "edition", "edit"))
    changes = args.get("changes")
    limits = {"name": 500, "notes": 8000}
    if (not all(isinstance(value, str) for value in (scope, preset, edition))
            or edit is not None and not isinstance(edit, str)
            or not isinstance(changes, dict) or not changes
            or any(key not in limits or not isinstance(value, str) or len(value) > limits[key]
                   or key == "name" and not value.strip() for key, value in changes.items() if key != "temperature")):
        raise ApiRefused("invalid_field", "Choose an approved preset and its new name, notes, or temperature.")
    selection = {"scope": scope, "preset": preset, "edition": edition, "edit": edit}

    def fresh():
        model = _validate_temperature(ctx, changes["temperature"]) if "temperature" in changes else None
        tx, token, changed = scene_sampler_view.correction(ctx.store, ctx.owner, archive, campaign, selection, changes)
        return tx, (token, model), changed

    return _review(ctx, "sampler_preset_edit", edition, fresh)


def _choose(ctx, args):
    archive, campaign = _scope(ctx, args)
    expected, mode = args.get("expected"), args.get("mode")
    if expected is not None and not isinstance(expected, str) or mode not in ("inherit", "clear", "preset"):
        raise ApiRefused("invalid_field", "Choose an approved preset or how the scope inherits sampling.")
    choice = {"mode": mode}
    if mode == "preset":
        scope, preset, edition, edit = (args.get(key) for key in ("scope", "preset", "edition", "edit"))
        if not all(isinstance(value, str) for value in (scope, preset, edition)) or edit is not None and not isinstance(edit, str):
            raise ApiRefused("invalid_field", "Choose a preset edition at an approved scope.")
        choice.update(archive=archive, scope=scope, preset=preset, edition=edition, edit=edit)

    def fresh():
        tx, token = scene_sampler_choices.plan(ctx.store, ctx.owner, campaign, expected, choice)
        return tx, token, choice

    return _review(ctx, "sampler_scope_choice", campaign or "library", fresh)


def _read_v1_attempts(ctx, catalog, inference, archive, generation, data, receipt, registry):
    if generation is None:
        generation = catalog.open(archive)["generation"]
    bound = catalog.check_current(archive, generation)
    raw = Path(bound["source"])
    try:
        source, destination = migration_roots(raw, ctx.store.root, home=catalog.home, environ=catalog.environ)
        if source != raw or destination != ctx.store.root:
            raise ApiRefused("source_changed", "The registered V1 sampling source moved.")
        inference.profiles.check_paths(source)
    except LibraryPathError as error:
        raise ApiRefused("provider_source", "Reconnect the registered V1 provider source.") from error
    key = tuple(bound["source_key"])
    attempts, source_rev = source_attempts(source, key, data)
    with ctx.store.read_pass():
        status, route_origin, _, route_preset = scene_sampler_view.route_opinion(ctx.store, ctx.owner, data, receipt)
        if status == "source_unavailable":
            raise ApiRefused("sampler_selection_unavailable", "The V1 preset choices need an updated review.")
        presets = []
        for attempt in attempts:
            preset = None
            if attempt is not None and not attempt.blocked:
                preset = route_preset
                if not route_origin and attempt.preset:
                    preset = scene_sampler_view._reviewed_lookup(
                        ctx.store, ctx.owner, archive, data["scope"], receipt, data, attempt.preset)
            presets.append(preset)
    source_origin = (archive, origin(source, key))
    explained, profile_ids = [], {}
    for index, attempt in enumerate(attempts):
        if attempt is None:
            continue
        connection = attempt.connection
        profile = imported_profile_id(source_origin, connection.source_id)
        preset = presets[index]
        primary = attempts[0].connection
        same_destination = (connection.protocol, connection.base_url) == (primary.protocol, primary.base_url)
        explained.append({
            "index": index, "model": attempt.model, "protocol": connection.protocol,
            "preset": attempt.preset, "effect": attempt.blocked or temperature_effect(attempt, preset),
            "same_destination": same_destination,
            "preset_sha256": preset["original"]["sha256"] if preset is not None else None,
        })
        known = registry.get(profile)
        if known and (known["protocol"], known["base_url"]) == (connection.protocol, connection.base_url):
            config_endpoint = inference.config.endpoint
            if (config_endpoint.protocol, config_endpoint.base_url) == (connection.protocol, connection.base_url):
                profile_ids[index] = profile
    return generation, explained, profile_ids, source_rev


def _retained_source_review(ctx, archive, campaign):
    store, owner = ctx.store, ctx.owner
    controls, _, preset = scene_sampler_choices.active(store, owner, campaign)
    for data, receipt, proof in scene_sampler_view._selections(store, owner, archive, campaign, earlier=preset is not None):
        if data is None:
            raise ApiRefused("sampler_selection_unavailable", "Import and review the campaign's V1 selection first.")
        digest = selection_digest(data)
        portable, source_rev = scene_sampler_choices.source_proof(
            store, owner, archive, data["scope"], digest, skip_unavailable=preset is not None)
        if portable is None:
            continue
        attempts = portable["attempts"]
        if preset is not None:
            status, origin, _, routed = scene_sampler_view.route_opinion(store, owner, data, receipt)
            if status == "source_unavailable":
                continue
            attempts = [row for row in attempts if scene_sampler_view.attempt_uses_edition(
                store, owner, data, receipt, origin, routed, row["preset"], preset["revision"])]
        if attempts:
            profile_ids = {row["index"]: "v1-" + sha256(f"{digest}/{row['index']}".encode()).hexdigest()[:32]
                           for row in attempts}
            binding = scene_sampler_choices.source_binding(archive, data["scope"], digest, portable["attempts"])
            return data["scope"], digest, (*controls, *proof), source_rev, attempts, profile_ids, binding
    raise ApiRefused("sampler_source_proof_unavailable", "Review source sampling on a device connected to the V1 archive.")


def _source_review(ctx, archive, campaign, generation, saved_source):
    from .imports import review_api
    from .providers import table

    inference = table(ctx.api)
    view = inference.call("models")
    config = inference.config
    if config is None or not inference.settings.writable:
        raise ApiRefused("no_model", "Save a configured model before reviewing its V1 sampling.")
    profiles, registry = inference.profiles.snapshot()
    if saved_source:
        with ctx.store.read_pass():
            scope, digest, proof, source_rev, explained, profile_ids, binding = _retained_source_review(ctx, archive, campaign)
    else:
        with ctx.store.read_pass():
            data, receipt, proof = scene_sampler_view._selection(ctx.store, ctx.owner, archive, campaign)
        if data is None:
            raise ApiRefused("sampler_selection_unavailable", "Import and review the campaign's V1 selection first.")
        scope, digest = data["scope"], selection_digest(data)
        generation, explained, profile_ids, source_rev = _read_v1_attempts(
            ctx, review_api(ctx).catalog, inference, archive, generation, data, receipt, profiles)
        binding = scene_sampler_choices.source_binding(archive, scope, digest, explained)
    choices, findings = [], []
    for attempt in explained:
        index, model = attempt["index"], attempt["model"]
        info = {"role": "primary" if index == 0 else "fallback", "model": model}
        if (index not in profile_ids or index >= len(config.models) or config.models[index] != model
                or config.endpoint.protocol != attempt["protocol"] or not attempt["same_destination"]):
            status = (attempt["effect"] if attempt["effect"] == "temperature_source_ineligible"
                      else "provider_mapping_pending")
            findings.append({**info, "status": status})
            continue
        choices.append({"index": index, "route": temperature_route(config, model), "source": profile_ids[index],
                        **{name: attempt[name] for name in ("preset", "effect", "preset_sha256")}})
        findings.append({**info, "status": attempt["effect"]})
    saved = {"registry": registry, "routes": choices, "proof": binding}
    return inference, generation, (proof, source_rev, view["etag"], scope, digest, explained, saved), findings


def _checked_source_review(ctx, archive, campaign, generation, saved_source):
    from grimoire.import_v1 import ImportRefused

    try:
        return _source_review(ctx, archive, campaign, generation, saved_source)
    except (ApiRefused, ImportRefused) as error:
        raise ApiRefused(error.reason, str(error)) from error
    except scene_sampler_view.FAILURES as error:
        raise ApiRefused("sampler_selection_unavailable", "The V1 scene selection could not be verified.") from error


def _source_preview(ctx, args):
    archive, campaign = _scope(ctx, args)
    if campaign is None:
        raise ApiRefused("invalid_field", "Choose an imported campaign's scene route.")
    saved_source = args.get("saved_source", False)
    if type(saved_source) is not bool:
        raise ApiRefused("invalid_field", "Choose the V1 source or its saved model proof.")
    inference, generation, proof, findings = _checked_source_review(ctx, archive, campaign, None, saved_source)
    token = token_urlsafe(24)
    inference.sampler_source_review = token, archive, campaign, generation, proof, saved_source
    return {"review": token, "attempts": findings, "approvable": bool(proof[-1]["routes"]) or not saved_source and bool(proof[-2])}


def _source_apply(ctx, args):
    from .providers import table

    archive, campaign = _scope(ctx, args)
    inference = table(ctx.api)
    review = getattr(inference, "sampler_source_review", None)
    if review is None or review[:3] != (args.get("review"), archive, campaign):
        raise ApiRefused("stale_approval", "Preview the V1 source mapping again.")
    _, _, proof, findings = _checked_source_review(ctx, archive, campaign, review[3], review[5])
    if proof != review[4]:
        raise ApiRefused("source_changed", "The model or source proof changed during review.")
    _, _, expected, scope, key, explained, saved = proof
    if not review[5] and explained:
        scene_sampler_choices.save_source_proof(ctx.store, ctx.owner, ctx.handle, archive, scope, key, explained)
    config = inference.config
    entries = dict(config.sampling_sources)
    if saved["routes"]:
        entries[key] = saved
    else:
        entries.pop(key, None)
    if len(entries) > 128:
        raise ApiRefused("settings_too_large", "This device already has 128 approved scene sampling mappings.")
    if entries != dict(config.sampling_sources):
        inference._save_config(replace(config, sampling_sources=tuple(sorted(entries.items()))), expected)
    inference.sampler_source_review = None
    return {"attempts": findings, "mapped": bool(saved["routes"])}


def _effective(ctx, campaign):
    from grimoire.app.scene_sampling import inspect
    from .providers import table

    inference = table(ctx.api)
    return inspect(inference.settings, inference.profiles, inference.config, inference._loaded,
                   ctx.store, ctx.owner, campaign)


def annotate_coverage(ctx, args, result):
    """Add exact device applicability to the portable transfer receipt's file report."""
    if ctx.api.player != ctx.owner or args.get("proposal") is not None:
        return result
    sample_uses = [(file, use) for file in result["rows"] for use in file["uses"]
                   if use["operation"] == "apply_scene_temperature" and "scope" in use]
    if not sample_uses:
        return result
    archive = args["archive_id"]
    library_campaigns = ()
    if any(use["scope"] == scene_sampler_view.LIBRARY for _, use in sample_uses):
        # The owner can apply a native library default to a campaign created entirely in V2.
        library_campaigns = sorted(scope.campaign_id for scope, metadata in ctx.store.load().scopes.items()
                                   if metadata.record.owner == ctx.owner)
    readings = {}
    for file, use in sample_uses:
        scope = use["scope"]
        campaigns = library_campaigns if scope == scene_sampler_view.LIBRARY else [ScopeRef.parse(scope).campaign_id]
        outcomes = []
        for campaign in campaigns:
            if campaign not in readings:
                readings[campaign] = _effective(ctx, campaign)
            for item in readings[campaign]:
                original = item.get("original", {})
                if (item.get("archive"), item.get("scope"), original.get("path"), original.get("sha256")) == (
                        archive, scope, file["path"], file["sha256"]):
                    outcomes.append({"campaign": campaign, "model": item["model"], "status": item["status"]})
        if outcomes:
            use["device_models"] = outcomes
            if any(row["status"] == "verified" for row in outcomes):
                use.update(status="supported", reason=None)
    return result


OPS = {"sampler_archives": _archives, "sampler_presets": _catalog, "sampler_preset_original": _original,
       "sampler_preset_plan": _edit, "sampler_choice_plan": _choose,
       "sampler_source_preview": _source_preview, "sampler_source_apply": _source_apply}
