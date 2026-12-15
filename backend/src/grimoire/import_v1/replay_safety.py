"""Shared fail-closed replay visibility for ordinary history and provider dispatch."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from grimoire.chats.schemas import replay_protected
from grimoire.core.identity import ScopeRef, SourceRef
from grimoire.history_original import read_original
from grimoire.recovered_history import page_set_gap, verified_page
from grimoire.scene_material import SourceFile, file_descriptors, read_file
from grimoire.store import RecordNotFound, StoredDefinition, StoredSource
from grimoire.store.envelope import parse_scope_record
from grimoire.store.jsonfmt import etag, parse_strict, render, thaw
from grimoire.store.layout import address_parts, manifest_parts

from ._replay_response_proof import SPLIT_GROUPS, WITNESS_NAMES
from .chronicle_view import held
from .history_knowledge import original_posts
from .replay_archive import FAILURES, GROUPED_ACCEPTANCE, MARKER, address, open_edition, open_index, verify_pages


@dataclass(frozen=True, slots=True)
class ReplayVisibility:
    accepted: int | None
    evidence: tuple
    qualified: bool = False
    projection_problem: str | None = None
    response_file: SourceRef | None = None

    def permits(self, ordinal):
        return self.accepted is None or type(ordinal) is int and 0 <= ordinal < self.accepted


_OPEN = ReplayVisibility(None, ())


def original_requires_director(store, current, history):
    return visibility(store, current, history).accepted is not None


def visibility(store, current, history=None):
    record = current.record
    chat = record.address
    witness = record.extra.get(MARKER)
    protected = replay_protected(record.schema) or witness is not None
    imported = history is not None or isinstance(record.payload.get("v1_import"), Mapping)
    if not protected and not imported:
        return _OPEN
    scope = ScopeRef(chat.campaign_id)
    try:
        if _held_closure(store, chat, scope, witness):
            return ReplayVisibility(0, ("held", current.etag))
        try:
            scope_record = store.read(scope)
        except RecordNotFound:
            return ReplayVisibility(0, (current.etag, "missing campaign scope"),
                                    projection_problem="replay_scope_unverified")
        scope_marker = scope_record.record.extra.get(MARKER)
        evidence = (current.etag, scope_record.etag)
        manifest, prior, attestation, approvals = _archive_replay_evidence(store, scope, record.owner, history)
        approved_scope = approvals.get("/".join(address_parts(scope)))
        if prior and (scope_record.record.owner != record.owner
                      or not scope_approval_matches(scope_marker, scope_record.etag, attestation, approved_scope)):
            return ReplayVisibility(0, (*evidence, manifest), projection_problem="replay_scope_unverified")
        other = scope_marker["chats"].get(str(chat)) if scope_marker is not None else None
        unmarked = not protected and other is None
        precaution = (replay_protected(record.schema) and isinstance(witness, Mapping)
                      and witness == other and witness.get("binding") is None)
        if unmarked or precaution:
            if (unmarked and not prior) or (prior and _outside_approved(store, scope, scope_record, history, manifest, approvals)):
                return _OPEN
            return ReplayVisibility(0, (*evidence, manifest), projection_problem="replay_scene_unreviewed")
        if (not isinstance(witness, Mapping) or not replay_protected(record.schema) or witness != other
                or scope_record.record.owner != record.owner or history is None):
            return ReplayVisibility(0, evidence)
        coords = thaw(witness["coordinates"])
        binding = thaw(witness["binding"])
        selected = thaw(witness["selection"])
        if (coords != {"archive": history.source.archive_id, "campaign": history.source.campaign, "scope": str(scope)}
                or not binding or not selected or binding["chat"] != str(chat)
                or binding["scene_sha256"] != history.source.sha256 or binding["scene_path"] != history.source.path
                or binding["identity"] != history.source.scene_id):
            return ReplayVisibility(0, evidence)
        ref = address(coords)
        if held(store, "/".join(manifest_parts(ref.source))):
            return ReplayVisibility(0, (*evidence, "held replay"))
        index, selected_manifest = open_index(store, coords, record.owner)
        if not index or index["current"] != selected or index["binding"] != binding:
            return ReplayVisibility(0, evidence)
        edition = open_edition(store, ref, selected, record.owner)
        verify_pages(store, ref, record.owner, edition)
        cut, mark = (edition["counts"][key] for key in ("cut", "mark"))
        proof = (selected_manifest.etag, selected["edition"], selected["approval"])
        if type(cut) is not int or type(mark) is not int or not 0 <= cut <= mark <= binding["landed"]:
            return ReplayVisibility(0, (*evidence, *proof))
        if mark > cut and index.get("boundary_evidence") != GROUPED_ACCEPTANCE:
            return ReplayVisibility(0, (*evidence, *proof), projection_problem="replay_acceptance_unverified")
        physical = _transcript_basis(store, history, record.owner, binding, mark)
        if physical is None:
            return ReplayVisibility(0, (*evidence, *proof), projection_problem="replay_transcript_unverified")
        responses = physical[-1]
        if "responses" not in binding and mark:
            # Earlier approved bindings never checked response selectors. Keep their ordinary
            # acceptance only for a prefix with no tagged response slots.
            original = read_original(store, chat, history.source, record.owner)
            if any(post.index < mark and any(key.startswith("response_") for key in post.response)
                   for post in original_posts(original)):
                return ReplayVisibility(0, (*evidence, *proof), projection_problem="replay_response_selection_unverified")
        if responses is None:
            return ReplayVisibility(0, (*evidence, *proof), projection_problem="replay_response_selection_unverified")
        problem = projection_problem(record)
        response_file = SourceRef.parse(binding["responses"]["pin"]) if responses and problem is None else None
        return ReplayVisibility(mark, (*evidence, *proof, physical), qualified=True,
                                projection_problem=problem, response_file=response_file)
    except RecordNotFound:
        return ReplayVisibility(0, ("missing replay proof", current.etag)) if protected else _OPEN
    except FAILURES:
        return ReplayVisibility(0, ("unverified", current.etag))


def _held_closure(store, chat, scope, witness):
    from grimoire.sync.turns import open_conflicts

    chat_path, scope_path = ("/".join(address_parts(ref)) for ref in (chat, scope))
    conflicts, complete = open_conflicts(store, scope_path, (scope_path,), additional_paths=(chat_path,), require_kept=True)
    if not complete:
        return True
    for path, versions in conflicts.items():
        if not versions and witness is not None:
            return True
        for data in versions:
            alternative, _ = parse_scope_record(parse_strict(data))
            marker = alternative.extra.get(MARKER)
            if path == chat_path:
                if replay_protected(alternative.schema) or witness is not None or marker is not None:
                    return True
            elif (marker["chats"].get(str(chat)) if marker is not None else None) != witness:
                return True
    return False


def projection_problem(record):
    if record.extra.get("response_state"):
        return "replay_response_selection_unverified"
    if record.extra.get("response_rules"):
        return "replay_rendering_rules_unverified"
    return None


def _transcript_basis(store, history, owner, binding, mark):
    from grimoire.peersync.pairing import pairing_ended
    from grimoire.sync.turns import open_conflicts
    from ._receipts import reviewed_head

    physical = store.chat_transcript(history.ref)
    if physical.problems or page_set_gap(history, physical.records) is not None:
        return None
    source = history.source
    try:
        receipt, receipt_proof = reviewed_head(store, source.archive_id, owner)
    except FAILURES:
        return None
    approved = receipt["written"]
    ordinal, witnesses = 0, []
    for address, entry in sorted(physical.records.items(), key=lambda item: item[0].seq):
        page = verified_page(history, owner, address, entry.record, ordinal)
        if page is not None:
            path = "/".join(address_parts(address))
            if approved.get(path) != entry.etag:
                return None
            ordinal += len(page.posts)
            witnesses.append((path, entry.etag))
    if witnesses:
        paths = tuple(path for path, _ in witnesses)
        conflicts, complete = open_conflicts(store, paths[0].rpartition("/")[0], paths, require_kept=True,
                                             ended=lambda peer: pairing_ended(store, peer))
        if conflicts or not complete:
            return None
    if ordinal != binding["landed"]:
        return None
    responses = _response_basis(store, history, owner, binding, mark, approved)
    return receipt_proof, tuple(witnesses), responses


def _response_basis(store, history, owner, binding, mark, approved):
    from grimoire.peersync.pairing import pairing_ended
    from grimoire.sync.turns import open_conflicts

    proof = binding.get("responses")
    if proof is None:
        return ()
    if not isinstance(proof, dict) or proof.get("format") != SPLIT_GROUPS:
        return None
    extra = proof.get("dependencies", {})
    if not isinstance(extra, dict) or extra.keys() - (WITNESS_NAMES.keys() - {"responses"}):
        return None
    splits, continuations = proof["splits"], proof["continuations"]
    if (not isinstance(splits, list) or any(not isinstance(pair, list) or len(pair) != 2 or
            any(type(index) is not int for index in pair) or not 0 <= pair[0] < pair[1] < mark or
            pair[1] - pair[0] not in (1, 2) for pair in splits)):
        return None
    if (not isinstance(continuations, list) or any(not isinstance(row, list) or len(row) != 2 or
            type(row[0]) is not int or not 0 <= row[0] < mark or
            row[1] is not None and (type(row[1]) is not int or row[1] < 0 or row[1] + 1 != row[0])
            for row in continuations)):
        return None
    ordinals = [index for left, right in splits for index in range(left, right + 1)]
    ordinals.extend(index for row in continuations for index in row if index is not None)
    has_roll = any(right - left == 2 for left, right in splits) or any(roll is not None for _, roll in continuations)
    if (len(set(ordinals)) != len(ordinals) or has_roll != ("roll_witness" in extra)
            or (has_roll or continuations) and "proposal_witness" not in extra):
        return None
    origin = history.source
    archive_id = f"import:{origin.archive_id}"
    archive = store.check_source(archive_id)
    if not isinstance(archive, StoredSource) or archive.manifest.owner != owner:
        return None
    dependencies = []
    for family, coordinate in sorted({"responses": proof, **extra}.items()):
        pinned = _witnessed_attachment(store, history, owner, approved, archive_id, family, coordinate)
        if pinned is None:
            return None
        dependencies.append(pinned)
    manifest = "/".join(manifest_parts(archive_id))
    conflicts, complete = open_conflicts(store, manifest, (manifest,),
                                         additional_paths=(path for _, _, witnesses in dependencies for path, _ in witnesses),
                                         ended=lambda peer: pairing_ended(store, peer), require_kept=True)
    if conflicts or not complete:
        return None
    for pin, _, _ in dependencies:
        read_file(store, pin, owner)
    return archive.etag, tuple(dependencies), tuple(map(tuple, splits)), tuple(map(tuple, continuations))


def _witnessed_attachment(store, history, owner, approved, archive, family, coordinate):
    pin = SourceRef.parse(coordinate["pin"])
    if pin.source != archive or pin.kind != "instruction-file":
        return None
    stored = store.check_definition(pin)
    if not isinstance(stored, StoredDefinition) or stored.envelope.owner != owner:
        return None
    origin = history.source
    source = SourceFile(**stored.envelope.payload["source"])
    scope = str(ScopeRef(history.ref.campaign_id))
    path = f"campaigns/{origin.campaign}/{WITNESS_NAMES[family]}"
    if (source.archive, source.scope, source.path, source.family, source.sha256, source.parent_sha256) != (
            origin.archive_id, scope, path, family, coordinate["sha256"], None):
        return None
    witnesses = [("/".join(address_parts(pin)), stored.etag)]
    witnesses.extend(("/".join(address_parts(SourceRef.parse(chunk["ref"]))), chunk["etag"])
                     for chunk in file_descriptors(pin, stored.envelope))
    if any(approved.get(path) != version for path, version in witnesses):
        return None
    return pin, source.sha256, tuple(witnesses)

def refusal(store, current, history=None):
    """Operations with no verified original-ordinal mapping must refuse a protected projection."""
    if visibility(store, current, history).accepted is not None:
        from grimoire.textapi.errors import ApiRefused

        raise ApiRefused("replay_review_required", "This operation needs a verified accepted V1 replay history.")


def refusal_frozen(store, current, history=None):
    """Shared originals and captured requests can contain a sibling scene's withheld material."""
    from grimoire.textapi.errors import ApiRefused

    refusal(store, current, history)
    try:
        if _campaign_sources_open(store, ScopeRef(current.record.address.campaign_id), current.record.owner, history):
            return
    except FAILURES:
        pass
    raise ApiRefused("replay_review_required", "The saved provider request may contain protected V1 replay material.")


def outside_coordinate(source):
    return {"path": source.path, "identity": source.scene_id, "sha256": source.sha256}


def names_replay_target(source, chat, target):
    return (str(chat) == target.get("chat") or source.scene_id == target["identity"]
            or source.path in (target["path"], target.get("reported_path")))


def _outside_approved(store, scope, scope_record, history, manifest, approvals):
    from .replay_archive import coordinates

    if history is None or history.source.scene_id is None:
        return False
    marker = scope_record.record.extra[MARKER]
    origin = history.source
    if ((marker["archive"], marker["campaign"]) != (origin.archive_id, origin.campaign)
            or marker.get("outside", {}).get(str(history.ref)) != outside_coordinate(origin)
            or marker.get("unresolved_observation", False) or marker.get("pending_observations")
            or held(store, "/".join(address_parts(scope)))):
        return False
    if any(names_replay_target(origin, history.ref, target)
           for targets in marker.get("reviewed_targets", {}).values() for target in targets):
        return False
    coords = coordinates(origin.archive_id, scope, origin.campaign)
    return reviewed_replay_selector(store, coords, scope_record.record.owner, manifest, approvals) is not None


def reviewed_replay_selector(store, coords, owner, manifest, approvals):
    if held(store, manifest):
        return None
    index, selected = open_index(store, coords, owner)
    if index is None or approvals.get(manifest) != selected.etag:
        return None
    ref = address(coords).at(selected.manifest.heads["index/current"])
    path = "/".join(address_parts(ref))
    raw = store.read_exact(path)
    if raw is None or approvals.get(path) != etag(raw):
        return None
    return (manifest, selected.etag), (path, approvals[path])


def scope_approval_matches(marker, live_version, attestation, approved_version):
    if marker is None:
        return False
    if attestation is not None:
        return etag(render(thaw(marker))) == attestation
    return live_version is not None and live_version == approved_version


def archive_records_replay(mapping, written, manifest, scope):
    from ._instruction_sources import REPLAY

    return manifest in written or any(
        row["family"] == REPLAY and row["scope"] == str(scope)
        for row in mapping.get("instruction_sources", ()))


def _archive_replay_evidence(store, scope, owner, history):
    from ._receipts import reviewed_head
    from .chronicle_view import _scope
    from .replay_archive import coordinates

    source = history.source if history is not None else None
    origin = (source.archive_id, source.campaign) if source is not None else _scope(store, owner, scope)
    if origin is None:
        return None, False, None, {}
    archive, campaign = origin
    replay = address(coordinates(archive, scope, campaign))
    manifest = "/".join(manifest_parts(replay.source))
    observed = store.read_exact(manifest) is not None or held(store, manifest)
    # An approved receipt can still identify the Replay when its live selector was removed.
    try:
        receipt, _ = reviewed_head(store, archive, owner)
    except RecordNotFound:
        # With an imported origin and no receipt, absence of Replay cannot be established.
        return manifest, True, None, {}
    attestation = receipt.get("replay_scope_attestations", {}).get(str(scope))
    archived = (observed or attestation is not None
                or archive_records_replay(receipt["mapping"], receipt["written"], manifest, scope))
    return manifest, archived, attestation, receipt["written"]


def _campaign_sources_open(store, scope, owner, history):
    from grimoire.peersync.pairing import pairing_ended
    from grimoire.sync.turns import open_conflicts

    def marked(record):
        return replay_protected(record.schema) or record.extra.get(MARKER) is not None

    live = store.read(scope).record
    if live.owner != owner or marked(live):
        return False
    location = "/".join(address_parts(scope))
    folder = location.rpartition("/")[0] + "/chats"
    chats = store.campaign_chats(scope.campaign_id)
    if chats.problems or any(marked(entry.record) for entry in chats.records.values()):
        return False
    replay_manifest, prior, _, _ = _archive_replay_evidence(store, scope, owner, history)
    if prior:
        return False
    dependencies = (location,) if replay_manifest is None else (location, replay_manifest)
    paths = ("/".join(address_parts(chat)) for chat in chats.records)
    conflict, complete = open_conflicts(store, folder, paths, additional_paths=dependencies,
                                         ended=lambda peer: pairing_ended(store, peer), require_kept=True)
    return (complete and replay_manifest not in conflict
            and not any(marked(parse_scope_record(parse_strict(data))[0])
                        for versions in conflict.values() for data in versions))


def dispatch_basis(store, chat):
    from grimoire.play.historical_pages import history_record

    try:
        current = store.read(chat)
        history = history_record(current.record, chat)
        if (history is not None or current.record.extra.get(MARKER) is not None
                or isinstance(current.record.payload.get("v1_import"), Mapping)):
            return visibility(store, current, history)
    except FAILURES:
        return ReplayVisibility(0, ("unverified",))
    return None
