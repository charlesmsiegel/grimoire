"""Reviewed native selection of one imported sampling preset per play scope or library."""

from dataclasses import replace
from hashlib import sha256

from grimoire.core.identity import ScopeRef, SourceRef, validate_segment
from grimoire.history_original import OriginalUnavailable
from grimoire.store import InvalidEnvelope, RecordNotFound, SourceManifest
from grimoire.store.envelope import source_document
from grimoire.store.jsonfmt import etag, render
from grimoire.store.layout import address_parts, manifest_parts
from grimoire.store.replica import parse_exact

from .chronicle_records import _token, revision
from .chronicle_view import _document
from .scene_sampler_records import LIBRARY
from .scene_sampler_view import FAILURES, catalog, check_edit, exact_paths

SOURCE = "sampler:scene"
KIND = "choice"
SCHEMA = "grimoire.v2-scene-sampling-choice/1"
SOURCE_KIND = "source-proof"
SOURCE_SCHEMA = "grimoire.v1-scene-sampling-proof/1"
SOURCE_ELIGIBILITY = "v1-scene-attempts/1"


def _identity(campaign):
    return "library" if campaign is None else "c-" + _token(sha256(campaign.encode("utf-8")).digest())


def _check_choice(data, campaign):
    if data.get("campaign") != campaign:
        raise OriginalUnavailable("The preset choice belongs to a different scope.")
    mode = data.get("mode")
    if mode in ("inherit", "clear") and data.keys() == {"campaign", "mode"}:
        return
    scope = str(ScopeRef(campaign)) if campaign is not None else LIBRARY
    fields = {"campaign", "mode", "archive", "scope", "preset", "edition"}
    if (mode != "preset" or not fields <= data.keys() or data.keys() - (fields | {"edit"})
            or data["scope"] not in (LIBRARY, scope)
            or not all(isinstance(data[name], str) for name in ("archive", "preset", "edition"))
            or data.get("edit") is not None and not isinstance(data["edit"], str)):
        raise OriginalUnavailable("The stored sampling choice uses an unsupported format.")
    validate_segment(data["archive"], "archive")


def _scoped_manifest(store, owner, key):
    parts = manifest_parts(SOURCE)
    path = "/".join(parts)
    try:
        source = store.read_source(SOURCE)
    except RecordNotFound:
        exact_paths(store, (path,))
        return None
    if source.manifest.owner != owner or source.manifest.extra.get("scene_sampling") is not True:
        raise OriginalUnavailable("The sampling choices belong to a different library.")

    def projection(manifest):
        heads = {key: manifest.heads[key]} if key in manifest.heads else {}
        return render(source_document(replace(manifest, heads=heads), None))

    expected = projection(source.manifest)

    def agreed_head(candidate_path, raw):
        if candidate_path != path:
            return False
        try:
            kept = parse_exact(parts, raw)
        except InvalidEnvelope:
            return False
        return isinstance(kept, SourceManifest) and projection(kept) == expected

    exact_paths(store, (path,), accept_kept=agreed_head)
    return source


def _open(store, owner, campaign):
    ref = SourceRef(SOURCE, KIND, _identity(campaign))
    key = f"{KIND}/{ref.entity_id}"
    source = _scoped_manifest(store, owner, key)
    version = source.manifest.heads.get(key) if source is not None else None
    if version is None:
        return ref, source, None, None
    pin = ref.at(version)
    exact_paths(store, ("/".join(address_parts(pin)),))
    data = _document(store, pin, SCHEMA, owner)
    _check_choice(data, campaign)
    return ref, source, pin, data


def _preset(store, owner, selection, campaign):
    archive = selection["archive"]
    rows = catalog(store, owner, archive, campaign=campaign if selection["scope"] != LIBRARY else None)
    for row in rows:
        if (row["scope"], row["id"]) == (selection["scope"], selection["preset"]):
            if row.get("edit_unavailable"):
                break
            pinned = (row if row["revision"] == selection["edition"] else
                      next((version for version in row["editions"] if version["revision"] == selection["edition"]), None))
            if pinned is None or pinned["disposition"] not in ("available", "known_empty"):
                break
            selected_edit = selection.get("edit")
            if selected_edit is not None:
                current_edit = pinned.get("edit")
                if current_edit is None:
                    break
                if current_edit != selected_edit:
                    reviewed = check_edit(store, owner, archive, selection["scope"], selection["preset"],
                                          SourceRef.parse(selected_edit))
                    if reviewed["base"] != pinned["revision"]:
                        break
            return pinned
    raise OriginalUnavailable("This sampling selection needs a new review.")


def view(store, owner, campaign):
    with store.read_pass():
        _, _, pin, choice = _open(store, owner, campaign)
        return {"revision": str(pin) if pin is not None else None, "choice": choice}


def plan(store, owner, campaign, expected, choice):
    with store.read_pass():
        if campaign is not None:
            scope = ScopeRef(campaign)
            stored = store.read(scope)
            exact_paths(store, ("/".join(address_parts(scope)),))
            if stored.record.owner != owner:
                raise OriginalUnavailable("The campaign belongs to a different library.")
        exact_paths(store, ("/".join(manifest_parts(SOURCE)),))
        ref, state, prior, _ = _open(store, owner, campaign)
        if (str(prior) if prior is not None else None) != expected:
            raise OriginalUnavailable("The sampling choice changed after review.")
        _check_choice({"campaign": campaign, **choice}, campaign)
        if choice["mode"] == "preset":
            row = _preset(store, owner, choice, campaign)
            if row.get("edit") != choice.get("edit"):
                raise OriginalUnavailable("The preset changed after review.")
        manifest = state.manifest if state is not None else SourceManifest(
            SOURCE, owner, "Scene sampling choices", extra={"scene_sampling": True})
        pin = revision(ref, SCHEMA, owner, {"campaign": campaign, **choice})
        new = replace(manifest, heads={**manifest.heads, f"{KIND}/{ref.entity_id}": pin.address.revision})
        tx = store.transaction()
        if store.read_exact("/".join(address_parts(pin.address))) is None:
            tx.put(pin, None)
        tx.put(new, state.etag if state is not None else None)
        return tx, state.etag if state is not None else None


def active(store, owner, campaign, *, library_default=True):
    """Return the exact choice and native edit that can affect this campaign's request."""
    with store.read_pass():
        ref = ScopeRef(campaign)
        current = store.read(ref)
        exact_paths(store, ("/".join(address_parts(ref)),))
        if current.record.owner != owner:
            raise OriginalUnavailable("The campaign belongs to a different library.")
        controls = [(str(ref), current.etag)]
        for scope in ((campaign, None) if library_default else (campaign,)):
            _, _, pin, choice = _open(store, owner, scope)
            controls.append((scope, str(pin) if pin is not None else None))
            if choice is None or choice["mode"] == "inherit":
                continue
            if choice["mode"] == "clear":
                return tuple(controls), choice, None
            selected = _preset(store, owner, choice, campaign)
            controls.append((selected["revision"], selected.get("edit")))
            return tuple(controls), choice, selected
        return tuple(controls), None, None


def _source_pin(archive, scope, digest):
    key = _token(sha256(render({"archive": archive, "scope": scope, "selection": digest})).digest())
    return SourceRef(SOURCE, SOURCE_KIND, f"s-{key}")


def source_proof(store, owner, archive, scope, digest, *, skip_unavailable=False):
    with store.read_pass():
        source = _source_pin(archive, scope, digest)
        key = f"{SOURCE_KIND}/{source.entity_id}"
        found = _scoped_manifest(store, owner, key)
        version = found.manifest.heads.get(key) if found is not None else None
        if version is None:
            return None, ()
        pin = source.at(version)
        address = "/".join(address_parts(pin))
        try:
            exact_paths(store, (address,))
            data = _document(store, pin, SOURCE_SCHEMA, owner)
        except FAILURES:
            if skip_unavailable:
                return None, ()
            raise
        if (data["archive"], data["scope"], data["selection"]) != (archive, scope, digest):
            raise OriginalUnavailable("The source model proof belongs to a different sampling selection.")
        if data.get("eligibility") != SOURCE_ELIGIBILITY:
            return None, ()
        return data, (address, etag(store.read_exact(address)))


def _source_payload(archive, scope, digest, evidence):
    return {"archive": archive, "scope": scope, "selection": digest,
            "eligibility": SOURCE_ELIGIBILITY, "attempts": evidence}


def source_binding(archive, scope, digest, evidence):
    return sha256(render(_source_payload(archive, scope, digest, evidence))).hexdigest()


def save_source_proof(store, owner, handle, archive, scope, digest, evidence):
    with store.lock:
        exact_paths(store, ("/".join(manifest_parts(SOURCE)),))
        retained, _ = source_proof(store, owner, archive, scope, digest)
        payload = _source_payload(archive, scope, digest, evidence)
        if payload == retained:
            return
        try:
            existing = store.read_source(SOURCE)
        except RecordNotFound:
            existing = None
        source = existing.manifest if existing is not None else SourceManifest(
            SOURCE, owner, "Scene sampling choices", extra={"scene_sampling": True})
        row = revision(_source_pin(archive, scope, digest), SOURCE_SCHEMA, owner, payload)
        heads = {**source.heads, f"{SOURCE_KIND}/{row.address.entity_id}": row.address.revision}
        tx = store.transaction()
        if store.read_exact("/".join(address_parts(row.address))) is None:
            tx.put(row, None)
        tx.put(replace(source, heads=heads), existing.etag if existing is not None else None)
        tx.commit(handle)
