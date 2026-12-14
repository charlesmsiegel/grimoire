"""Attach monotone replay closure to the canonical V2 history and campaign."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace

from grimoire.chats.schemas import replay_schema
from grimoire.core.identity import ChatRef, LegacyId, ScopeRef
from grimoire.play.historical_pages import history_record
from grimoire.store import RecordNotFound, StoreError
from grimoire.store.jsonfmt import etag, render, thaw
from grimoire.store.layout import address_parts, manifest_parts

from ._map import ImportRefused
from .chronicle_view import held
from .replay_archive import FAILURES, MARKER, address
from .replay_safety import (
    archive_records_replay, names_replay_target, outside_coordinate, reviewed_replay_selector, scope_approval_matches,
)


def protect_campaign(plan, campaign, coords, selected, *, scene="", binding=None, editions=(),
                     source_absent=False, observation=None):
    scope = ScopeRef(campaign.campaign_id)
    reviewed = {row.ref: row.legacy_id for row in campaign.scenes if row.ref in plan.scene_mapping}
    candidates = dict(reviewed)
    prefix = f"campaigns/{campaign.v1_id}/scenes/"
    previously_mapped = False
    for row in plan.receipts.mapping.get("scenes", ()):
        origin = LegacyId.parse(row["legacy_id"])
        ref = ChatRef.parse(row["chat"])
        if ref.campaign_id == campaign.campaign_id and origin.archive_id == plan.archive_id and origin.path.startswith(prefix):
            previously_mapped = True
            candidates.setdefault(ref, row["legacy_id"])
    path, scope_record, scope_expected = _record(plan, scope)
    if scope_record is None or held(plan.store, path):
        raise ImportRefused("Resolve the campaign's held revision before reviewing its V1 replay.", "replay_scope_conflict")
    marker = scope_record.extra.get(MARKER)
    attestation = plan.receipts.report.get("replay_scope_attestations", {}).get(str(scope))
    manifest = "/".join(manifest_parts(address(coords).source))
    written = plan.receipts.written
    archived = (plan.store.read_exact(manifest) is not None
                or archive_records_replay(plan.receipts.mapping, written, manifest, scope))
    if marker is not None or attestation is not None or archived:
        from ._receipts import reviewed_head

        try:
            _, receipt_paths = reviewed_head(plan.store, plan.archive_id, plan.owner)
        except (ValueError, OSError, StoreError) as error:
            raise ImportRefused("Restore the last reviewed import receipt before reviewing its V1 replay.",
                                "replay_scope_conflict") from error
        plan.replay_watch.update(receipt_paths)
        live = plan.store.read_exact(path)
        live_version = etag(live) if live is not None else None
        approved_version = written.get(path)
        # An older writer could archive Replay before any scenes were available to protect.
        legacy_empty = (marker is None and attestation is None and not previously_mapped
                        and live_version is not None and live_version == approved_version)
        if not legacy_empty and not scope_approval_matches(marker, live_version, attestation, approved_version):
            raise ImportRefused("Restore the campaign's last approved replay protection before reviewing it again.",
                                "replay_scope_conflict")
        plan.replay_watch[path] = live_version
    prior = thaw(marker) if marker is not None else {"archive": plan.archive_id, "campaign": campaign.v1_id, "chats": {}}
    if prior.get("archive") != plan.archive_id or prior.get("campaign") != campaign.v1_id:
        raise ImportRefused("The campaign's replay protection has a different source.", "replay_scope_conflict")
    updates = dict(prior["chats"])
    outside = dict(prior.get("outside", {})) if binding or source_absent else {}
    if source_absent and outside:
        try:
            selector_paths = reviewed_replay_selector(plan.store, coords, plan.owner, manifest, written)
        except FAILURES:
            selector_paths = None
        if selector_paths is None:
            outside.clear()
        else:
            plan.replay_watch.update(selector_paths)
    targets = dict(prior.get("reviewed_targets", {}))
    unresolved = prior.get("unresolved_observation", False)
    pending = list(prior.get("pending_observations", ()))
    if not source_absent and selected is None:
        if observation is None:
            unresolved = True
        elif observation not in pending:
            pending.append(observation)
    if binding and observation in pending:
        pending.remove(observation)
    if binding:
        edition = selected["edition"]
        target = {"chat": binding["chat"], "path": binding["scene_path"], "identity": binding["identity"],
                  "reported_path": f"{prefix}{scene}.md"}
        known = targets.get(edition, [])
        if target not in known:
            targets[edition] = [*known, target]
    all_targets_known = not unresolved and not pending and all(row["edition"] in targets for row in editions)
    affected = tuple(target for rows in targets.values() for target in rows)
    for chat, origin in candidates.items():
        location, stored, expected = _record(plan, chat)
        if stored is None:
            continue
        try:
            history = history_record(stored, chat)
        except ValueError:
            history = None
        marker = stored.payload.get("v1_import")
        source = history.source if history is not None else None
        qualified = (source is not None and source.archive_id == plan.archive_id and source.campaign == campaign.v1_id)
        legacy = isinstance(marker, Mapping) and marker.get("legacy_id") == origin
        if stored.owner != plan.owner or not (qualified or legacy):
            raise ImportRefused("A recovered chat has a different owner or V1 source.", "replay_chat_unverified")
        key = str(chat)
        outside_proof = outside_coordinate(source) if qualified and source.scene_id is not None else None
        previous = updates.get(key)
        if outside_proof is not None and (previous is None or previous["binding"] is None):
            if source_absent and outside.get(key) == outside_proof:
                continue
            if (binding and chat in reviewed and all_targets_known
                    and not any(names_replay_target(source, chat, target) for target in affected)
                    and not held(plan.store, location)):
                outside[key] = outside_proof
                plan.replay_watch[location] = expected
                continue
        outside.pop(key, None)
        if held(plan.store, location):
            raise ImportRefused("Resolve the chat's held revision before reviewing its V1 replay.", "replay_chat_conflict")
        approved = binding if binding and binding["chat"] == key and qualified else None
        old = stored.extra.get(MARKER, {})
        if selected is None and key in updates and old == updates[key]:
            continue
        if not approved and (source_absent or binding):
            plan._unresolve(origin, "replay_scene_unreviewed")
        witness = {"coordinates": coords, "selection": selected, "binding": approved,
                   "identity_schema": old.get("identity_schema", stored.schema)}
        updates[key] = witness
        if stored.extra.get(MARKER) != witness:
            updated = replace(stored, schema=replay_schema(stored.schema), extra={**stored.extra, MARKER: witness})
            _update(plan, location, origin, stored, updated, expected)
            plan.visibility_only.add(chat)
    closure = {**prior, "chats": updates, "outside": outside, "reviewed_targets": targets,
               "unresolved_observation": unresolved, "pending_observations": pending}
    plan.replay_scope_attestations[str(scope)] = etag(render(closure))
    if marker is None or closure != prior:
        extra = {**scope_record.extra, MARKER: closure}
        _update(plan, path, campaign.legacy_id, scope_record, replace(scope_record, extra=extra), scope_expected)


def _record(plan, ref):
    from ._plan import WRITE

    path = "/".join(address_parts(ref))
    target = plan.targets.get(path)
    if target is not None and target.outcome == WRITE:
        return path, target.envelope, plan.history_expected.get(path)
    try:
        stored = plan.store.read(ref)
    except RecordNotFound:
        return path, None, None
    return path, stored.record, stored.etag


def _update(plan, path, origin, old, updated, expected):
    from ._plan import WRITE, _Target

    plan.replay_watch[path] = expected
    target = plan.targets.get(path)
    if target is not None and target.outcome == WRITE:
        plan.puts[plan.puts.index(old)] = updated
        target.envelope = updated
    else:
        plan.history_expected[path] = expected
        target = _Target(path, "replay_protection", origin, WRITE, expected, updated)
        plan.targets[path] = target
        plan._put(target)
