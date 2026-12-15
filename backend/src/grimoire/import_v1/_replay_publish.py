"""Admit reviewed replay editions before applying the destination transcript boundary."""
from __future__ import annotations

from dataclasses import replace

from grimoire.core.identity import ScopeRef
from grimoire.store import SourceManifest
from grimoire.store.jsonfmt import etag, is_etag
from grimoire.store.layout import address_parts, manifest_parts

from ._instruction_sources import REPLAY, partial_campaign, replay_candidates
from ._map import ImportRefused
from ._replay_binding import bind, counters_continue, queue_position
from ._replay_protect import protect_campaign
from .chronicle_records import revision
from .chronicle_view import held
from .replay_safety import archive_records_replay
from .replay_archive import (
    FAILURES, GROUPED_ACCEPTANCE, INDEX, MARKER, address, coordinates, edition_records, open_edition, open_index, queue_digest, read_replay,
)


def publish_replay(plan, mapper, campaign):
    scope = ScopeRef(campaign.campaign_id)
    coords = coordinates(plan.archive_id, scope, campaign.v1_id)
    ref = address(coords)
    path = "/".join(manifest_parts(ref.source))
    legacy = mapper.legacy(f"campaigns/{campaign.v1_id}/replay.json")
    observed = replay_candidates(mapper.entries, campaign.v1_id)
    partial = partial_campaign(mapper, campaign.v1_id) or mapper.skipped(legacy)
    if not observed:
        if (str(scope) in plan.receipts.report.get("replay_scope_attestations", {})
                or archive_records_replay(plan.receipts.mapping, plan.receipts.written, path, scope)
                or plan.store.read_exact(path) is not None):
            protect_campaign(plan, campaign, coords, None, source_absent=True)
        return
    observation = None
    if len(observed) == 1:
        seen = mapper.entries[observed[0]]
        digest = seen.get("sha256")
        if seen.get("kind") == "file" and is_etag(f"sha256:{digest}"):
            observation = {"path": observed[0], "sha256": digest}
    rows = {row["ref"]: row for row in plan.instruction_mapping
            if row["scope"] == str(scope) and row["family"] == REPLAY}
    files = [(source, data) for source, data, _ in plan.desired.instruction_files if str(source.pin) in rows]
    if partial or len(files) != 1:
        plan._unresolve(legacy, "replay_review_incomplete" if partial else "replay_input_unavailable")
        protect_campaign(plan, campaign, coords, None, observation=observation)
        return
    source, raw = files[0]
    observation = {"path": source.path, "sha256": source.sha256}
    with plan.store.read_pass():
        if held(plan.store, path):
            plan._unresolve(legacy, "replay_conflict")
            protect_campaign(plan, campaign, coords, None, observation=observation)
            return
        try:
            summary, counts, problems, messages = read_replay(raw)
            previous, opened = open_index(plan.store, coords, plan.owner)
            if opened is None and path in plan.receipts.written:
                raise ValueError("The prior replay selector is missing.")
            edition, proof, pages = edition_records(ref, source, plan.owner, summary, counts, problems, messages)
            picked = {"edition": str(edition.address), "approval": str(proof.address)}
            editions = list(previous["editions"]) if previous else []
            if picked not in editions:
                editions.append(picked)
            boundaries, queues = _previous_boundaries(plan, ref, previous, opened)
            queue = queue_digest(counts, messages)
            position = queue_position(summary, counts, messages)
            old_position = queues.get(queue)
            scene_positions = dict(old_position.get("scenes", {})) if old_position is not None else {}
            observed_queue = queue is not None and (bool(old_position and old_position.get("observed_scene"))
                                                     or any(row["queue"] == queue for row in boundaries.values()))
            # Once a candidate has been observed, its lifetime supplies the prior boundary.
            # Independent tagged sibling scenes can have identical saved backlog messages.
            disputed = (old_position is not None and not observed_queue
                        and (position is None or not counters_continue(old_position, position, messages)))
            progress = {"disputed": disputed, "scenes": scene_positions}
            binding, problem, observed_scenes = bind(plan, mapper, campaign, source, summary, counts, messages,
                                                     previous["binding"] if previous else None,
                                                     boundaries, queue, progress)
            for observed_scene in observed_scenes:
                key = observed_scene["identity"]
                latest = boundaries.get(key)
                if (key in scene_positions and latest is not None and latest["queue"] != queue
                        and counts["mark"] <= latest["mark"]):
                    continue
                # Keep the latest waiting boundary even when the observed scene remains unassigned.
                boundaries[key] = {"queue": queue, **position, "landed": observed_scene["landed"]}
                if queue is not None:
                    scene_positions[key] = {**position, "scene_sha256": observed_scene["scene_sha256"]}
            if queue is not None and position is not None and not disputed:
                queues[queue] = {**position, "observed_scene": observed_queue or bool(observed_scenes),
                                 "scenes": scene_positions}
            body = {"coordinates": coords, "current": picked, "editions": editions, "binding": binding,
                    "boundary_evidence": GROUPED_ACCEPTANCE, "boundaries": boundaries, "queue_positions": queues}
            index = revision(ref, INDEX, plan.owner, body)
            if not _stage(plan, legacy, index, (edition, proof, *pages), coords, opened):
                picked = None
                binding = None
            else:
                row = rows[str(source.pin)]
                row.update(native_replay=picked["edition"], replay_binding=binding)
                if binding is None:
                    if problem != "replay_binding_required":
                        row["replay_projection_problem"] = problem
                    plan._unresolve(legacy, problem)
                if binding:
                    from grimoire.core.identity import ChatRef
                    from ._replay_protect import _record
                    from .replay_safety import projection_problem

                    _, record, _ = _record(plan, ChatRef.parse(binding["chat"]))
                    reason = projection_problem(record) if record else "replay_scene_unavailable"
                    if reason:
                        row["replay_projection_problem"] = reason
                        plan._unresolve(legacy, reason)
                    plan.replay_bound.add(campaign.v1_id)
            protect_campaign(plan, campaign, coords, picked, scene=summary["scene"], binding=binding,
                             editions=editions, observation=observation)
        except ImportRefused:
            raise
        except FAILURES as error:
            plan._unresolve(legacy, "replay_archive_unavailable", type(error).__name__)
            protect_campaign(plan, campaign, coords, None, observation=observation)


def _previous_boundaries(plan, ref, previous, opened):
    if previous is None:
        return {}, {}
    selector = ref.at(opened.manifest.heads["index/current"])
    path = "/".join(address_parts(selector))
    data = plan.store.read_exact(path)
    expected = plan.receipts.written.get(path)
    manifest = "/".join(manifest_parts(ref.source))
    if data is None or etag(data) != expected or plan.receipts.written.get(manifest) != opened.etag:
        raise ValueError("The previous replay boundary has no reviewed selector.")
    plan.replay_watch[path] = expected
    if previous.get("boundary_evidence") != GROUPED_ACCEPTANCE:
        return {}, {}
    return dict(previous["boundaries"]), dict(previous["queue_positions"])


def _stage(plan, legacy, index, definitions, coords, opened):
    from ._plan import PRESENT, WRITE

    heads = dict(opened.manifest.heads) if opened else {}
    for record in (index, *definitions):
        pin = record.address
        heads[f"{pin.kind}/{pin.entity_id}"] = pin.revision
    manifest = (replace(opened.manifest, heads=heads) if opened else
                SourceManifest(index.address.source, plan.owner, heads=heads, extra={MARKER: coords}))
    path = "/".join(manifest_parts(manifest.source))
    current = opened.etag if opened else None
    targets = []
    for record in (*definitions, index, manifest):
        location = path if record is manifest else "/".join(address_parts(record.address))
        if record is not manifest and held(plan.store, location):
            plan._unresolve(legacy, "replay_conflict", location)
            return False
        data = plan._rendered(location, "replay_record", legacy, record)
        if data is None:
            return False
        target = plan._decide(location, "replay_record", legacy, data, record, etag(data),
                              changed=(lambda _: (WRITE, "")) if record is manifest else None)
        if target.outcome not in (PRESENT, WRITE) or (record is not manifest and target.etag != etag(data)):
            plan._unresolve(legacy, "replay_destination_unavailable", location)
            return False
        targets.append(target)
    for target in targets[:-1]:
        plan.replay_watch[target.path] = target.etag if target.outcome == PRESENT else None
        plan._put(target)
    plan._put(targets[-1])
    if targets[-1].outcome == WRITE:
        plan.source_expected[path] = current
    plan.replay_watch[path] = current
    return True
