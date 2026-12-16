"""Owner view of imported sampler editions and their independent exact bytes."""

from collections.abc import Mapping
from dataclasses import replace
from hashlib import sha256

from grimoire.core.identity import ScopeRef, SourceRef
from grimoire.history_original import OriginalUnavailable, _load
from grimoire.migrate_v1._sampling import CLEAR, FAMILY
from grimoire.peersync.pairing import pairing_ended
from grimoire.scene_material import FILE_SCHEMA, SourceFile, file_descriptors, file_page, read_file
from grimoire.store import RecordNotFound, SourceManifest, StoreError
from grimoire.store.jsonfmt import etag, render, thaw
from grimoire.store.layout import address_parts, manifest_parts
from grimoire.sync.turns import open_conflicts

from ._map import MARKER
from ._receipts import reviewed_head
from .chronicle_records import _token, custody, revision
from .chronicle_view import _document, _scope
from .scene_sampler_records import LIBRARY, SCHEMA, SELECTION_SCHEMA, _temperature_valid


FAILURES = (KeyError, OSError, StoreError, TypeError, ValueError)
EDIT_SCHEMA = "grimoire.v2-sampler-preset-edit/1"


def local_source(archive, scope):
    key = _token(sha256(render({"archive": archive, "scope": scope})).digest())
    return f"sampler:edits:{key}"


def _state(store, owner, archive, scope):
    source = local_source(archive, scope)
    path = "/".join(manifest_parts(source))
    exact_paths(store, (path,))
    try:
        stored = store.read_source(source)
    except RecordNotFound:
        return None
    fields = stored.manifest.extra.get("sampler_edits")
    if stored.manifest.owner != owner or fields != {"archive": archive, "scope": scope}:
        raise OriginalUnavailable("Sampler edits belong to another library or scope.")
    return stored


def _edit_record(archive, scope, identity):
    key = _token(sha256(identity.encode("utf-8")).digest())
    return SourceRef(local_source(archive, scope), "edit", f"s-{key}")


def check_edit(store, owner, archive, scope, identity, pin):
    if not pin.pinned or pin.unpinned() != _edit_record(archive, scope, identity):
        raise OriginalUnavailable("The sampling correction belongs to a different preset.")
    exact_paths(store, ("/".join(address_parts(pin)),))
    data = _document(store, pin, EDIT_SCHEMA, owner)
    if data["identity"] != identity or not isinstance(data["base"], str):
        raise OriginalUnavailable("The original sampling preset for this correction is unavailable.")
    fields = data["fields"]
    if (set(data) - {"base", "identity", "fields", "temperature"} or not isinstance(fields, Mapping)
            or set(fields) != {"name", "notes"} or not all(isinstance(value, str) for value in fields.values())):
        raise OriginalUnavailable("The stored sampling preset correction uses an unsupported format.")
    temperature = data.get("temperature")
    if "temperature" in data and temperature != {"mode": "clear"} and (
            not isinstance(temperature, Mapping) or set(temperature) != {"mode", "value"}
            or temperature["mode"] != "value" or not _temperature_valid(temperature["value"])):
        raise OriginalUnavailable("The stored sampling temperature needs a reviewed correction.")
    return data


def _local_edit(store, owner, archive, scope, identity, state, versions):
    if state is None:
        return None
    ref = _edit_record(archive, scope, identity)
    version = state.manifest.heads.get(f"{ref.kind}/{ref.entity_id}")
    if version is None:
        return None
    pin = ref.at(version)
    data = check_edit(store, owner, archive, scope, identity, pin)
    source = next((row for row in versions if row["revision"] == data["base"]), None)
    if source is None or source["source"] is None:
        raise OriginalUnavailable("The original sampling preset for this correction is unavailable.")
    return {**source, "current": {**source["source"], **data["fields"]},
            "native_temperature": data.get("temperature"), "edit": str(pin)}


def archives(store, owner):
    with store.read_pass():
        view = store.load()
        rows = []
        for source in view.sources.values():
            marker = source.manifest.extra.get(MARKER, {})
            if not isinstance(marker, Mapping):
                continue
            archive = marker.get("archive_id")
            if source.manifest.owner != owner or not marker.get("receipts") or not isinstance(archive, str):
                continue
            try:
                receipt, _ = reviewed_head(store, archive, owner)
            except FAILURES:
                continue
            scopes = {row["scope"] for row in receipt["mapping"].get("instruction_sources", ()) if row["family"] == FAMILY}
            scopes.update(row["scope"] for row in receipt["mapping"].get("scene_sampling", ()))
            if scopes:
                mapped = {row["campaign_id"] for row in receipt["mapping"].get("campaigns", ())}
                campaigns = [scope.campaign_id for scope in view.scopes if scope.campaign_id in mapped]
                rows.append({"archive_id": archive, "library": LIBRARY in scopes, "campaigns": sorted(campaigns)})
        return sorted(rows, key=lambda row: row["archive_id"])


def _locations(store, owner, archive, campaign):
    scopes = {LIBRARY}
    if campaign is not None:
        scope = ScopeRef(campaign)
        exact_paths(store, ("/".join(address_parts(scope)),))
        origin = _scope(store, owner, scope)
        if origin is None or origin[0] != archive:
            raise OriginalUnavailable("The campaign is outside this sampler archive.")
        scopes.add(str(scope))
    receipt, _ = reviewed_head(store, archive, owner)
    rows = receipt["mapping"].get("instruction_sources", ())
    return [row for row in rows if row["family"] == FAMILY and row["scope"] in scopes]


def _file(archive, row):
    file = SourceFile(archive, **{key: row[key] for key in ("scope", "path", "family", "sha256", "size")})
    if str(file.pin) != row["ref"]:
        raise OriginalUnavailable("The sampler original differs from its import approval.")
    return file


def exact_paths(store, paths, *, accept_kept=None):
    anchor, *related = paths
    found, complete = open_conflicts(store, anchor, (anchor,), additional_paths=related, require_kept=True,
                                    ended=lambda peer: pairing_ended(store, peer), accept_kept=accept_kept)
    if found or not complete:
        raise OriginalUnavailable("A reviewed sampler record is held for device review.")


def catalog(store, owner, archive, campaign=None):
    with store.read_pass():
        groups = {}
        for row in _locations(store, owner, archive, campaign):
            original = _file(archive, row)
            pin = SourceRef.parse(row["native_sampler_preset"])
            path = "/".join(address_parts(pin))
            identity = original.path.rsplit("/", 1)[-1][:-5]
            try:
                exact_paths(store, (path,))
                record = _document(store, pin, SCHEMA, owner)
                if (record.get("archive"), record.get("scope"), record.get("id"), record.get("original")) != (
                        archive, original.scope, identity, custody(original)):
                    raise OriginalUnavailable("This sampler belongs to another reviewed source.")
            except FAILURES:
                record = {"id": identity, "source": None, "scope": original.scope, "original": custody(original),
                          "disposition": "native_preset_unavailable"}
            groups.setdefault((original.scope, identity), []).append({**record, "revision": str(pin)})
        shown = []
        states = {}
        for (scope, identity), versions in sorted(groups.items()):
            latest = versions[-1]
            try:
                if scope not in states:
                    states[scope] = _state(store, owner, archive, scope)
                local = _local_edit(store, owner, archive, scope, identity, states[scope], versions)
            except FAILURES:
                local = {**latest, "edit_unavailable": True}
            shown.append({**(local or latest), "editions": versions})
        return shown


def _selections(store, owner, archive, campaign, *, earlier=False):
    scope = ScopeRef(campaign)
    path = "/".join(address_parts(scope))
    current = store.read(scope)
    source = _scope(store, owner, scope)
    if source is None or source[0] != archive:
        raise OriginalUnavailable("The campaign is outside this sampler archive.")
    receipt, proof = reviewed_head(store, archive, owner)
    rows = [row for row in receipt["mapping"].get("scene_sampling", ()) if row["scope"] == str(scope)]
    if not rows:
        yield None, receipt, proof
        return
    if len(rows) != 1:
        raise OriginalUnavailable("There is more than one approved sampling selection for this campaign.")
    row, = rows
    retained = reversed(row.get("editions", ())) if earlier else ()
    for ref in dict.fromkeys((row["ref"], *retained)):
        try:
            pin = SourceRef.parse(ref)
            revision = "/".join(address_parts(pin))
            exact_paths(store, (path, revision))
            data = _document(store, pin, SELECTION_SCHEMA, owner)
            if (data["archive"], data["scope"], data["source_campaign"]) != (archive, str(scope), source[1]):
                raise OriginalUnavailable("The sampling review belongs to a different campaign.")
            revision_etag = etag(store.read_exact(revision))
        except FAILURES:
            if not earlier:
                raise
            continue
        yield data, receipt, (*proof, (path, current.etag), (revision, revision_etag))


def _selection(store, owner, archive, campaign):
    return next(_selections(store, owner, archive, campaign))


def _reviewed_lookup(store, owner, archive, scope, receipt, data, identity):
    row = data["lookups"].get(identity)
    if row is None or row["status"] not in ("admitted", "absent"):
        raise OriginalUnavailable("The selected sampler has no verified source lookup.")
    if row["status"] == "absent":
        return None
    pin = SourceRef.parse(row["edition"])
    source = next((item for item in receipt["mapping"].get("instruction_sources", ())
                   if item.get("native_sampler_preset") == str(pin) and item["scope"] in (LIBRARY, scope)
                   and item["family"] == FAMILY and item["path"] == row["physical"]), None)
    if source is None:
        raise OriginalUnavailable("The selected sampler is outside the reviewed files.")
    original = _file(archive, source)
    exact_paths(store, ("/".join(address_parts(pin)),))
    preset = {**_document(store, pin, SCHEMA, owner), "revision": str(pin)}
    if preset["original"] != custody(original) or (preset["archive"], preset["scope"]) != (archive, original.scope):
        raise OriginalUnavailable("The selected sampler differs from its approval.")
    if preset["disposition"] not in ("available", "known_empty"):
        raise OriginalUnavailable("The source sampler has unresolved fields.")
    state = _state(store, owner, archive, original.scope)
    if state is not None:
        identity = preset["id"]
        edit = _edit_record(archive, original.scope, identity)
        if f"{edit.kind}/{edit.entity_id}" in state.manifest.heads:
            campaign = None if original.scope == LIBRARY else ScopeRef.parse(original.scope).campaign_id
            local = next((row for row in catalog(store, owner, archive, campaign=campaign)
                          if (row["scope"], row["id"]) == (original.scope, identity)), None)
            if local is None or local.get("edit_unavailable") or not local.get("edit"):
                raise OriginalUnavailable("The approved sampling preset correction is unavailable.")
            return {**preset, "native_temperature": local.get("native_temperature"), "edit": local["edit"]}
    return preset


def route_opinion(store, owner, data, receipt):
    for origin in ("campaign", "global"):
        selection = data[origin]
        coordinates = selection["coordinates"]
        if selection["status"] not in ("verified", "absent") or coordinates.get("format") not in (None, "", "1", "2"):
            return "source_unavailable", origin, None, None
        identity = coordinates.get("scene", "")
        if identity is None:
            return "invalid_scene_selection", origin, None, None
        if identity == CLEAR:
            return "cleared", origin, None, None
        if identity:
            if data["lookups"].get(identity, {}).get("status") == "declined":
                return "source_declined", origin, identity, None
            try:
                preset = _reviewed_lookup(store, owner, data["archive"], data["scope"], receipt, data, identity)
            except FAILURES:
                return "source_unavailable", origin, identity, None
            if preset is not None:
                return preset["temperature_status"], origin, identity, preset
    return "connection_selection_pending", None, None, None


def attempt_preset(store, owner, data, receipt, origin, routed, name):
    if origin or not name:
        return routed
    return _reviewed_lookup(store, owner, data["archive"], data["scope"], receipt, data, name)


def attempt_uses_edition(store, owner, data, receipt, origin, routed, name, edition):
    try:
        preset = attempt_preset(store, owner, data, receipt, origin, routed, name)
    except FAILURES:
        return False
    return preset is not None and preset["revision"] == edition


def scene_opinion(store, owner, archive, campaign):
    """Inspect the released route's preference before device-local model applicability."""
    with store.read_pass():
        data, receipt, _ = _selection(store, owner, archive, campaign)
        status, origin, identity, _ = ("no_review", None, None, None) if data is None else route_opinion(store, owner, data, receipt)
        return {"status": status, "origin": origin, "preset": identity}


def correction(store, owner, archive, campaign, selected, changes):
    rows = catalog(store, owner, archive, campaign)
    ref = selected["edition"]
    row = next((entry for entry in rows if entry["revision"] == ref and entry["scope"] == selected["scope"]
                and entry["id"] == selected["preset"] and entry.get("edit") == selected.get("edit")), None)
    if row is None or row["source"] is None or row.get("edit_unavailable") or row["disposition"] == "source_ambiguous":
        raise OriginalUnavailable("The reviewed sampler preset changed or is unavailable.")
    scope, identity = row["scope"], row["id"]
    state = _state(store, owner, archive, scope)
    source = _edit_record(archive, scope, identity)
    manifest = state.manifest if state is not None else SourceManifest(source.source, owner, "Sampling preset edits",
                    extra={"sampler_edits": {"archive": archive, "scope": scope}})
    current = row.get("current", row["source"])
    fields = {key: changes.get(key, current[key]) for key in ("name", "notes")}
    payload = {"base": row["revision"], "identity": identity, "fields": fields}
    temperature = changes.get("temperature", row.get("native_temperature"))
    if temperature is not None and temperature["mode"] != "inherit":
        payload["temperature"] = temperature
    changed = revision(source, EDIT_SCHEMA, owner, payload)
    manifest = replace(manifest, heads={**manifest.heads, f"{source.kind}/{source.entity_id}": changed.address.revision})
    tx = store.transaction()
    if store.read_exact("/".join(address_parts(changed.address))) is None:
        tx.put(changed, None)
    tx.put(manifest, None if state is None else state.etag)
    _, proof = reviewed_head(store, archive, owner)
    fingerprint = sha256(render({"proof": proof, "selector": state.etag if state else None, "edit": str(changed.address),
                                 "before": thaw(row.get("current", row["source"]))})).hexdigest()
    return tx, fingerprint, {**current, **fields, "temperature_override": payload.get("temperature")}


def original(store, owner, archive, path, digest, page, campaign=None, *, scope=None):
    with store.read_pass():
        matches = [row for row in _locations(store, owner, archive, campaign)
                   if (row["path"], row["sha256"]) == (path, digest) and (scope is None or row["scope"] == scope)]
        if len(matches) != 1:
            raise OriginalUnavailable("The sampler original has no unique approval at this scope.")
        file = _file(archive, matches[0])
        record = _load(store, file.pin, owner, FILE_SCHEMA)
        paths = ["/".join(address_parts(file.pin))]
        paths.extend("/".join(address_parts(SourceRef.parse(chunk["ref"])))
                     for chunk in file_descriptors(file.pin, record.envelope))
        exact_paths(store, paths)
        read_file(store, file.pin, owner)
        data, pages = file_page(store, file.pin, owner, page)
        return data, pages, file.size
