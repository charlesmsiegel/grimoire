"""Bind reviewed history knowledge after the ordinary V1 chat plan has settled."""
from collections import Counter
from collections.abc import Mapping
from dataclasses import replace
from hashlib import sha256

from grimoire.chats.schemas import base_schema, knowledge_schema, protected_schema
from grimoire.core.identity import ChatRef, LegacyId, ScopeRef, SourceRef
from grimoire.scene_material import read_file
from grimoire.store import RecordNotFound, StoreError
from grimoire.store.layout import address_parts

from ._map import ImportRefused
from .history_knowledge import POLICY, denial_address, original_posts, read_entries


def protect_campaign(plan, mapper, campaign):
    from grimoire.play.historical_pages import history_record

    path = f"campaigns/{campaign.v1_id}/knowledge.json"
    observed = [entry for name, entry in mapper.entries.items() if name.casefold() == path.casefold()]
    if not observed:
        plan.knowledge_sources.append({"path": path, "state": "verified_absence", "entries": {}})
        return  # Removing a source file cannot lift previously approved protections.
    legacy = mapper.legacy(path)
    receipt_pin, pending, ledger = _binding(plan, mapper, campaign, path, observed)
    if pending:
        plan._unresolve(legacy, pending)
    if pending == "knowledge_path_ambiguous":
        filenames = sorted(row["path"] for row in observed)
        for row in plan.instruction_mapping:
            if row["path"] in filenames and row["family"] == "history_knowledge":
                row["ambiguous_paths"] = filenames
    edition = next((row for row in plan.instruction_mapping if row["ref"] == receipt_pin), {})
    plan.knowledge_sources.append({"path": path, "state": pending or "reviewed",
                                   "entries": edition.get("pending_entries", {}),
                                   "alternates": [row["path"] for row in observed if row["path"] != path]})
    binding = {"archive": plan.archive_id, "campaign": campaign.v1_id, "file": receipt_pin, "pending": pending}
    scope_path = f"campaigns/{campaign.v1_id}/scenes/"
    scenes = {scene.ref: scene.legacy_id for scene in campaign.scenes if scene.ref in plan.scene_mapping}
    for row in plan.receipts.mapping.get("scenes", ()):
        ref = ChatRef.parse(row["chat"])
        key = LegacyId.parse(row["legacy_id"])
        if ref.campaign_id == campaign.campaign_id and key.archive_id == plan.archive_id and key.path.startswith(scope_path):
            scenes.setdefault(ref, row["legacy_id"])
    for chat, origin in scenes.items():
        _protect_chat(plan, mapper, campaign, chat, origin, binding, ledger, history_record)


def _binding(plan, mapper, campaign, path, observed):
    if len(observed) != 1 or observed[0]["path"] != path:
        return None, "knowledge_path_ambiguous", None
    editions = [item for item in plan.instruction_mapping
            if item["scope"] == str(ScopeRef(campaign.campaign_id)) and item["path"] == path
            and item["family"] == "history_knowledge"]
    if len(editions) != 1:
        return _retained_binding(plan, campaign, path, observed[0])
    edition, = editions
    raw = mapper.read(path)
    ledger = read_entries(raw)
    if not ledger.intact:
        edition["pending_entries"] = ledger.invalid
        return edition["ref"], "knowledge_source_incomplete", None
    pending_entries = _pending_entries(plan, campaign, ledger)
    if pending_entries:
        edition["pending_entries"] = pending_entries
        plan.desired.not_imported.append({"legacy_id": mapper.legacy(path), "family": "campaign_knowledge",
                                          "reason": "knowledge_statements_pending", "entries": pending_entries})
    return edition["ref"], None, ledger


def _retained_binding(plan, campaign, path, observed):
    scope = str(ScopeRef(campaign.campaign_id))
    prior = [row for row in plan.receipts.mapping.get("instruction_sources", ())
             if row["family"] == "history_knowledge" and row["scope"] == scope and row["path"] == path]
    if not prior or prior[-1]["sha256"] != observed.get("sha256"):
        return None, "knowledge_source_unavailable", None
    pin = prior[-1]["ref"]
    try:
        ledger = read_entries(read_file(plan.store, SourceRef.parse(pin), plan.owner))
    except (ValueError, StoreError, OSError):
        return None, "knowledge_source_unavailable", None
    return (pin, None, ledger) if ledger.intact else (pin, "knowledge_source_incomplete", None)


def _pending_entries(plan, campaign, ledger):
    scenes = {}
    for scene in campaign.scenes:
        if scene.ref in plan.scene_mapping:
            scenes.setdefault(scene.history.source.scene_id, []).append(scene)
    selectors = {}
    pending = {}
    for key, row in ledger.entries.items():
        subject, audience = row["subject"], row["audience"]
        named_grant = row["status"] in ("knows", "suspects") and audience.startswith("characters:") and subject["kind"] == "posts"
        eligible = scenes.get(subject["scene"], ())
        if not named_grant and (row["status"] != "unaware" or audience.startswith("groups:")):
            reason = "knowledge_audience_consumers_pending"
        elif len(eligible) != 1 or eligible[0].history.status != "complete":
            reason = "knowledge_scene_unverified"
        else:
            scene, = eligible
            if scene.ref not in selectors:
                posts = original_posts(scene.original)
                selectors[scene.ref] = (
                    {actor.ref.replace("/", ":", 1) for actor in scene.history.appearances
                     if actor.availability == "available" and (actor.member or actor.role == "npc")},
                    Counter(denial_address(post) for post in posts),
                    {denial_address(post): sha256(post.content.encode("utf-8")).hexdigest()[:16] for post in posts
                     if post.post_id and not post.excluded and not post.response.get("legacy_unkeyed")
                     and not post.response.get("response_id")},
                )
            actors, addresses, fingerprints = selectors[scene.ref]
            if audience != "*" and audience not in actors:
                reason = "knowledge_actor_unverified"
            elif subject["kind"] == "posts" and any(addresses[post["key"], post["part"]] != 1 for post in subject["posts"]):
                reason = "knowledge_post_unverified"
            elif named_grant and any(post["variant"] or fingerprints.get((post["key"], post["part"])) != post["digest"]
                                     for post in subject["posts"]):
                reason = "knowledge_post_projection_unverified"
            else:
                continue
        pending[key] = reason
    return pending


def _protect_chat(plan, mapper, campaign, chat, origin, binding, ledger, history_record):
    from ._plan import WRITE, _Target

    path = "/".join(address_parts(chat))
    target = plan.targets.get(path)
    if target is not None and target.outcome == WRITE:
        record, expected = target.envelope, None
    else:
        try:
            current = plan.store.read(chat)
        except RecordNotFound:
            return  # A V2 deletion stays deleted.
        record, expected = current.record, current.etag
    history = history_record(record, chat)
    if (history is None or record.owner != plan.owner or history.source.archive_id != plan.archive_id
            or history.source.campaign != campaign.v1_id):
        raise ImportRefused("An existing scene cannot be safely bound to its V1 visibility policy.",
                            "knowledge_scene_unverified")
    # A saved V1 request can include excerpts from another scene in this campaign.
    if ledger is not None and not ledger.entries and POLICY not in record.extra:
        return
    previous = record.extra.get(POLICY)
    schema = previous.get("identity_schema", record.schema) if isinstance(previous, Mapping) else record.schema
    if base_schema(schema) != base_schema(record.schema):
        record_base = base_schema(record.schema)
        schema = protected_schema(record_base) if schema != base_schema(schema) else record_base
    binding = {**binding, "identity_schema": schema}
    if previous == binding:
        return
    if mapper.skipped(origin):
        raise ImportRefused("Include the previously imported scene to apply its new V1 visibility policy.",
                            "knowledge_scene_declined")
    revised = replace(record, schema=knowledge_schema(record.schema), extra={**record.extra, POLICY: binding})
    if expected is None:
        plan.puts[plan.puts.index(record)] = revised
        target.envelope = revised
    else:
        plan.history_expected[path] = expected
        plan.visibility_only.add(chat)
        target = _Target(path, "chat", origin, WRITE, expected, revised)
        plan.targets[path] = target
        plan._put(target)
