"""Per-file migration evidence checked against the destination's actual readers."""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping

from grimoire.core.identity import ChatRef, InstanceRef, LegacyId, SourceRef
from grimoire.history_original import read_original
from grimoire.migrate_v1._layout import CAMPAIGN_EVENTS, effective_file_spelling
from grimoire.recovered_history import page_set_gap, verified_page
from grimoire.store import StoreError, StoredDefinition
from grimoire.textapi.errors import ApiRefused
from grimoire.textapi.recovered import find_history, has_response_projection, selected_rows


def _play_state(parts, selected):
    """``(campaign, appearance ref)`` when this is a selected campaign actor's V1 play state."""
    if parts[0] != "campaigns" or parts[-1] != "state.md" or parts[1] not in selected:
        return None
    if (len(parts) == 5 and parts[2] == "characters") or (len(parts) == 6 and parts[2] == "pcs" and parts[4] == "play"):
        return parts[1], "/".join(parts[2:4])
    return None


def _state_uses(path, state, legacy, sidecars, actors, changed):
    row = sidecars.get(legacy)
    if row is None:
        reason = "source_changed" if changed else "unmapped_play_state"
        return [{"operation": operation, "status": "pending", "reason": reason}
                for operation in ("read_play_state", "read_original")]
    located = {"legacy_id": legacy, "ref": row["ref"]}
    actor = actors.get((f"campaigns/{state[0]}/appearances.json", state[1]))
    if row["status"] != "available":
        native = {"operation": "read_play_state", "status": "pending", "reason": "sidecar_" + row["status"]}
    elif actor is None:
        native = {"operation": "read_play_state", "status": "pending", "reason": "actor_unmapped"}
    else:
        native = {"operation": "read_play_state", "status": "planned", "actor": actor, **located}
    return [native, {"operation": "read_original", "status": "planned", **located}]


def _group_uses(legacy, sidecars, changed):
    from .group_state import PENDING_OPERATIONS

    row = sidecars.get(legacy)
    located = {"legacy_id": legacy, "ref": row["ref"]} if row else {}
    if row and row.get("group"):
        native = {"status": "planned", "campaign": row["campaign"], "group": row["group"], **located}
    else:
        reason = row["reason"] if row else "source_changed" if changed else "unmapped_group_state"
        native = {"status": "pending", "reason": reason}
    original = {"status": "planned", **located} if located else native
    uses = [{"operation": "read_group_state", **native}, {"operation": "edit_group_state", **native},
            {"operation": "read_original", **original}]
    for operation in PENDING_OPERATIONS:
        uses.append({"operation": operation, "status": "pending", "reason": "group_state_consumer_pending"})
    return uses


def _relationship_uses(legacy, family, source):
    from .relationship_records import STANDING

    located = {"legacy_id": legacy, "scope": source["scope"], "family": family} if source else {}
    status = {"status": "planned", **located} if source else {
        "status": "pending", "reason": "relationship_source_unavailable"}
    native = status if source and source.get("native_projection") else {
        "status": "pending", "reason": "relationship_projection_unavailable"}
    operations = ["read_relationship_standing", "edit_relationship_standing"] if family == STANDING else [
        "read_relationship_history"]
    return [
        *({"operation": op, **native} for op in operations),
        {"operation": "read_relationship_original", **status},
        *({"operation": op, "status": "pending", "reason": "relationship_consumer_pending"} for op in
          ("use_relationships_in_play", "review_relationship_changes", "undo_relationship_changes")),
    ]


def _sampling_uses(legacy, editions, selections):
    uses = []
    for edition in editions:
        location = {"legacy_id": legacy, "scope": edition["scope"], "ref": edition["native_sampler_preset"]}
        status = edition["sampler_disposition"]
        diagnostics = edition.get("sampler_diagnostics", {})
        scopes = [{"operation": "review_sampler_scene_scope", "status": "planned", **location,
                   "campaign_scope": selection["scope"], "selection": selection["ref"], "requested_preset": name}
                  for selection in selections for name, lookup in selection.get("lookups", {}).items()
                  if lookup.get("edition") == location["ref"]]
        typed = {"status": "planned"} if status in ("available", "known_empty") else {"status": "pending", "reason": status}
        uses.extend((
            {"operation": "read_sampler_original", "status": "planned", **location},
            {"operation": "open_sampler_preset", **typed, **location},
            {"operation": "apply_scene_temperature", "status": "pending", "reason": edition["sampler_temperature"], **location},
            {"operation": "apply_other_sampling_controls", "status": "pending", "reason": "sampler_controls_pending",
             **({"diagnostics": diagnostics} if diagnostics else {}), **location},
            {"operation": "apply_non_scene_sampling_routes", "status": "pending", "reason": "sampler_routes_pending",
             **location},
        ))
        uses.extend(scopes or [{"operation": "review_sampler_scene_scope", "status": "pending",
                                "reason": "sampler_scope_selection_unreviewed", **location}])
    return uses or [{"operation": "import_sampler_preset", "status": "pending", "reason": "sampler_source_unavailable"}]


_WORLD_GAPS = {"tags.md": "resolve_world_tags", "calendar.json": "use_world_calendar"}
_LIBRARY_GAPS = {"pricing.json": "use_custom_prices", "chores.json": "restore_dismissals"}


def _gap_operation(path, owners, whole):
    parts = path.split("/")
    if len(parts) == 3 and parts[0] == "worlds" and parts[1] in owners["worlds"]:
        return _WORLD_GAPS.get(parts[2].casefold())
    if whole:
        if len(parts) == 2 and parts[0].lower() == "styles" and path.casefold().endswith(".md"):
            return "apply_custom_style"
        return _LIBRARY_GAPS.get(path.casefold())
    return None


def review_files(manifest, selection, mapping, not_imported, previous, scope, *, unresolved=(), response_lengths=None,
                 losses=(), local_files=()):
    """Describe independently reviewable uses and keep evidence for previously selected owners."""
    from grimoire.migrate_v1._layout import CAMPAIGN_CLOCK_FILES, CAMPAIGN_FACTS, TRACKER_FIELD_LAYER, TRACKER_INDEX, TRACKER_SNAPSHOT
    from ._instruction_sources import EVENT_FILE, literal_file_spelling, replay_candidates
    from .journal_records import FAMILY as JOURNAL
    from .relationship_records import FILES
    from .tracker_layer_input import _lookup
    from .story_ledgers import FILES as STORY_FILES, LIVE
    from . import roll_history
    from . import reference_data as reference
    from . import preserved_files
    from . import source_editions
    from grimoire.migrate_v1._sampling import FAMILY as SAMPLER, scoped_lookups

    scenes = {LegacyId.parse(row["legacy_id"]).path: row for row in mapping["scenes"]}
    selected_campaigns = set(selection.campaigns)
    ledgers = {item["path"]: item for item in mapping.get("instruction_sources", ()) if item["family"] in LIVE}
    references = {(item["path"], item.get("parent_sha256") or item["sha256"]): item
                  for item in mapping.get("instruction_sources", ())
                  if item["family"] in reference.PENDING}
    scene_paths = {row["path"] for row in manifest["scenes"] if row["campaign"] in selected_campaigns}
    authored = {LegacyId.parse(row["legacy_id"]).path: row["ref"] for row in mapping.get("records", ())}
    chosen = {"world": selection.worlds, "campaign": selected_campaigns}
    authored_paths = {row["path"] for row in manifest["records"] if row["scope_id"] in chosen.get(row["scope"], ())}
    sidecars = {row["legacy_id"]: row for row in mapping.get("portrayal_sidecars", ())}
    actors = {(LegacyId.parse(row["legacy_id"]).path, row["v1_ref"]): row["ref"]
              for row in mapping.get("actors", ()) if "v1_ref" in row}
    knowledge = {row["path"]: row for row in mapping.get("instruction_sources", ()) if row["family"] == "history_knowledge"}
    history_files = {row["path"]: row for row in mapping.get("instruction_sources", ())
                     if row["family"] in ("chronicle_source", "search_timeline_source", "commitments_source", "replay_source")}
    journals = {row["path"]: row for row in mapping.get("instruction_sources", ()) if row["family"] == JOURNAL}
    relationships = {row["path"]: row for row in mapping.get("instruction_sources", ()) if row["family"] in FILES.values()}
    facts = {row["path"]: row for row in mapping.get("instruction_sources", ()) if row["family"] == CAMPAIGN_FACTS}
    trackers = defaultdict(list)
    exact_trackers = defaultdict(list)
    for row in mapping.get("tracker_layers", ()):
        trackers[row["path"]].append(row)
    for row in mapping.get("tracker_originals", ()):
        exact_trackers[row["path"]].append(row)
    original_problems = {row["legacy_id"]: row["reason"] for row in unresolved
                         if row["reason"] in {"tracker_original_path_unstorable", "tracker_original_destination_unavailable"}}
    layer_problems = {row["legacy_id"]: row["reason"] for row in unresolved
                      if row["reason"] in {"tracker_layer_path_unstorable", "tracker_layer_destination_unavailable",
                                           "tracker_layer_conflict", "tracker_layer_scope_unverified"}}
    clocks = {row["path"]: row for row in mapping.get("instruction_sources", ()) if row["family"] in CAMPAIGN_CLOCK_FILES.values()}
    tracker_files = {path: row for row in mapping.get("tracker_history", ()) for path in row["inputs"]}
    schedules = {row["path"]: row for row in mapping.get("instruction_sources", ()) if row["family"] == EVENT_FILE}
    samplers = defaultdict(list)
    sampler_inventory = manifest.get("scene_sampling", {})
    sampler_catalog = sampler_inventory.get("catalog", {})
    sampler_whole = manifest.get("artwork_whole_library", False)
    sampler_requests = (sampler_inventory.get("lookups", {}) if sampler_whole
                        else scoped_lookups(sampler_inventory, selected_campaigns))
    sampler_lookups = {match["path"] for match in sampler_requests.values() if "path" in match}
    for saved in mapping.get("instruction_sources", ()):
        if saved["family"] == SAMPLER:
            samplers[saved["path"]].append(saved)
    pending = defaultdict(set)
    for omission in not_imported:
        if omission.get("reason") == "authored_runtime_pending":
            pending[omission["legacy_id"]].update(omission.get("gates", ()))
    full_owners = {"campaigns": selected_campaigns,
                   "worlds": set(scope["full_worlds"]) if scope else set(selection.worlds)}
    quick_replies = {row["path"]: row for row in mapping.get("instruction_sources", ())
                     if row["family"] == "quick_replies"}
    deferred_quick_replies = {omission["legacy_id"]: omission["entries"] for omission in not_imported
                              if omission.get("reason") == "quick_reply_actions_pending"}
    entries = {entry["path"]: entry for entry in manifest["entries"]}
    names = defaultdict(list)
    for path in entries:
        names[path.casefold()].append(path)
    seen = {entry["path"] for entry in manifest["entries"] if entry["kind"] == "file"}
    replay_entries = {entry["path"]: entry for entry in manifest["entries"] if entry["family"] == "campaign_replay"}
    replays = {campaign: replay_candidates(replay_entries, campaign) for campaign in selected_campaigns}
    reviewed = {}
    whole = (scope or {}).get("whole_library", manifest.get("reviewed_whole_library", False))
    for path, evidence in previous.items():
        family, _, remainder = path.partition("/")
        owner = remainder.partition("/")[0]
        fully_reviewed = whole or owner in full_owners.get(family, ())
        if fully_reviewed and evidence.get("preservation"):
            remaining = [u for u in evidence["uses"] if u.get("family") not in source_editions.FAMILIES
                         and u["operation"] not in source_editions.AUDIT_OPERATIONS]
            if not remaining:
                continue
            evidence = {"sha256": evidence["sha256"], "uses": remaining}
        if fully_reviewed and (reference.coordinate(path) or
                family == "campaigns" and remainder.partition("/")[2].lower() in STORY_FILES):
            # The reader retains approved editions. The coverage row describes only
            # this selection, even when the new file was skipped or unreadable.
            continue
        if fully_reviewed and any(use.get("reason") == "transfer_pending" for use in evidence["uses"]):
            # Recompute from reconciled losses, including upgrades that now handle this input.
            uses = [use for use in evidence["uses"] if use.get("reason") != "transfer_pending"]
            if not uses:
                continue
            evidence = {**evidence, "uses": uses}
        if path in seen or not fully_reviewed:
            reviewed[path] = evidence
    for entry in manifest["entries"]:
        path = entry["path"]
        parts = path.split("/")
        legacy = entry.get("legacy_id")
        if entry["kind"] != "file" or not legacy or legacy in selection.skip:
            continue
        kind = reference.coordinate(path)
        if kind and (whole if kind in reference.LIBRARY_KINDS or kind in preserved_files.CAMPAIGN
                     else parts[1] in full_owners["worlds"]):
            source = references.get((path, entry.get("sha256")))
            if not source:
                continue
            use = {"status": "planned", "family": kind, "scope": source["scope"], "ref": source["ref"]}
            original = ({"status": "pending", "reason": "reference_fields_withheld"}
                        if source.get("parent_sha256") and not source.get("preserved_original") else use)
            reviewed[path] = {"sha256": entry["sha256"], "uses": [
                {"operation": "read_reference_original", **original},
                *([{"operation": "read_reference_portable", **use}] if kind in preserved_files.PENDING else []),
                {"operation": "browse_reference_file", **use},
                {"operation": reference.PENDING[kind], "status": "pending", "reason": "reference_adoption_pending"},
            ]}
            continue
        if (len(parts) == 3 and parts[0] == "campaigns" and parts[1] in selected_campaigns
                and parts[2].lower() in STORY_FILES):
            family = STORY_FILES[parts[2].lower()]
            source = ledgers.get(path)
            if source and family in roll_history.LIVE and not roll_history.whole(source):
                source = None
            uses = []
            portable = source and source.get("parent_sha256")
            if portable:
                uses.append({"operation": "read_story_original", "status": "pending", "reason": "local_fields_withheld"})
            for operation in ("read_portable_history" if portable else "read_story_original", "browse_story_ledger"):
                use = {"operation": operation, "status": "pending", "reason": "story_source_unavailable"}
                if source and (portable or source["sha256"]) == entry["sha256"]:
                    if operation == "browse_story_ledger" and source.get("pending"):
                        use["reason"] = source["pending"]
                    else:
                        use = {"operation": operation, "status": "planned", "scope": source["scope"],
                               "ref": source["ref"], "family": family}
                uses.append(use)
            uses.append({"operation": LIVE[family], "status": "pending", "reason": "story_live_action_pending"})
            reviewed[path] = {"sha256": entry["sha256"], "uses": uses}
            continue
        is_scene = path in scene_paths
        is_authored = path in authored_paths
        journal = (parts[0] == "campaigns" and len(parts) == 3 and parts[1] in selected_campaigns
                   and parts[2].casefold() == "journal.json")
        is_facts = entry["family"] == CAMPAIGN_FACTS and parts[1] in selected_campaigns
        scheduled_events = entry["family"] == CAMPAIGN_EVENTS and parts[1] in selected_campaigns
        state = _play_state(parts, selected_campaigns)
        group_state = entry["family"] == "campaign_group_state" and parts[1] in selected_campaigns
        is_knowledge = entry["family"] == "campaign_knowledge" and parts[1] in selected_campaigns
        imported_chronicle = (entry["family"] in ("campaign_chronicle", "campaign_search_timeline")
                              and parts[1] in selected_campaigns)
        relationship = (len(parts) == 3 and parts[0] == "campaigns" and parts[1] in selected_campaigns
                        and FILES.get(parts[2].casefold()))
        is_quick_replies = entry["family"] == "quick_replies" and parts[1] in full_owners.get(parts[0], ())
        tracker = (entry["family"] == TRACKER_FIELD_LAYER
                   and (path in trackers or path in exact_trackers or legacy in original_problems or legacy in layer_problems
                        or parts[1] in full_owners.get(parts[0], ())))
        is_clock = entry["family"] in CAMPAIGN_CLOCK_FILES.values() and parts[1] in selected_campaigns
        replay = entry["family"] == "campaign_replay" and parts[1] in selected_campaigns
        tracker_history = entry["family"] in (TRACKER_INDEX, TRACKER_SNAPSHOT) and parts[1] in selected_campaigns
        commitments = entry["family"] == "campaign_commitments" and parts[1] in selected_campaigns
        sampler = entry["family"] == SAMPLER and (sampler_whole or path in sampler_requests or path in sampler_lookups)
        if not (is_scene or is_authored or journal or scheduled_events or state or group_state or is_knowledge
                or commitments or imported_chronicle or relationship or is_clock or is_facts or is_quick_replies or tracker or sampler or tracker_history or replay):
            continue
        row = {"sha256": entry["sha256"], "uses": []}
        before = previous.get(path)
        if is_scene:
            destination = scenes.get(path)
            usable = destination and destination["sha256"] == row["sha256"] and destination.get("original")
            if not usable and before and before["sha256"] == row["sha256"]:
                # Local deletions are observed by the destination reader without writing another receipt.
                continue
            for operation in ("read_transcript", "read_original"):
                use = {"operation": operation, "status": "pending"}
                if not usable:
                    use["reason"] = "unmapped_scene"
                elif operation == "read_transcript" and (
                    problem := destination.get("transcript_unavailable") or
                    ("transcript_unrepresentable" if destination["history_status"] == "transcript_unrepresentable" else None)
                ):
                    use["reason"] = problem
                else:
                    use.update(status="planned", chat=destination["chat"], original=destination["original"])
                row["uses"].append(use)
        elif is_authored:
            ref = authored.get(path)
            if not ref and before and before["sha256"] == row["sha256"]:
                continue
            row["uses"].append({"operation": "open_authored_revision", "status": "planned", "ref": ref}
                               if ref else {"operation": "open_authored_revision", "status": "pending",
                                            "reason": "unmapped_authored_record"})
            if legacy in pending:
                row["uses"].append({"operation": "use_in_play", "status": "pending",
                                    "reason": "authored_runtime_pending", "gates": sorted(pending[legacy])})
        elif state:
            if legacy not in sidecars and before and before["sha256"] == row["sha256"]:
                continue  # Reviewed earlier and unchanged: its recorded evidence stands.
            row["uses"] = _state_uses(path, state, legacy, sidecars, actors, bool(before))
        elif group_state:
            if legacy not in sidecars and before and before["sha256"] == row["sha256"]:
                continue
            row["uses"] = _group_uses(legacy, sidecars, bool(before))
        elif is_knowledge:
            source = knowledge.get(path)
            if not source and before and before["sha256"] == row["sha256"]:
                continue
            use = {"operation": "inspect_knowledge", "status": "pending", "reason": "knowledge_source_unavailable"}
            if source:
                use = {"operation": "inspect_knowledge", "status": "planned", "scope": source["scope"],
                       "ref": source["ref"], "legacy_id": legacy}
            row["uses"].append(use)
            if source:
                row["uses"].append({**use, "operation": "use_named_post_knowledge"})
        elif commitments:
            filename = parts[2]
            canonical = f"campaigns/{parts[1]}/commitments.json"
            if path != canonical and (canonical in seen or not effective_file_spelling(
                    filename, "commitments.json", entry.get("flat_lower_alias"))):
                row["uses"] = [{"operation": "v1_file_lookup", "status": "excluded", "reason": "filename_not_effective"}]
                reviewed[path] = row
                continue
            source = history_files.get(path)
            if not source and before and before["sha256"] == row["sha256"]:
                continue
            for operation, typed in (("read_commitment_original", False), ("open_imported_commitments", True),
                                     ("correct_imported_commitments", True)):
                if source and (not typed or source.get("typed_commitments")):
                    row["uses"].append({"operation": operation, "status": "planned", "scope": source["scope"],
                                        "legacy_id": legacy, "edition": source.get("typed_commitments")})
                else:
                    row["uses"].append({"operation": operation, "status": "pending", "reason": "commitment_evidence_unavailable"})
            row["uses"].extend({"operation": operation, "status": "pending", "reason": "commitment_consumer_pending"}
                               for operation in ("effective_commitment_merges", "actor_commitment_context", "age_commitments",
                                                 "absorb_commitments", "adopt_commitment", "undo_commitment"))
            row["uses"].extend({"operation": operation, "status": "pending", "reason": "commitment_scene_lifetime_unverified"}
                               for operation in ("link_commitment_scene", "date_commitment_beats"))
        elif replay:
            if path not in replays[parts[1]]:
                row["uses"].append({"operation": "read_replay_original", "status": "excluded",
                                    "reason": "filename_not_effective"})
                reviewed[path] = row
                continue
            source = history_files.get(path)
            if not source and before and before["sha256"] == row["sha256"]:
                continue
            for operation, flag in (("read_replay_original", None), ("open_imported_replay", "native_replay"),
                                    ("use_replay_prefix", "replay_binding")):
                blocked = source.get("replay_projection_problem") if source and flag == "replay_binding" else None
                if source and not blocked and (flag is None or source.get(flag)):
                    row["uses"].append({"operation": operation, "status": "planned", "scope": source["scope"],
                                        "legacy_id": legacy, "edition": source.get("native_replay")})
                else:
                    row["uses"].append({"operation": operation, "status": "pending",
                                        "reason": blocked or ("replay_source_unavailable" if not source else "replay_review_needed")})
            row["uses"] += [{"operation": operation, "status": "pending", "reason": "replay_consumer_pending"}
                            for operation in ("restore_replay", "resume_replay_generation", "accept_replay",
                                              "transfer_replay_proposals", "validate_replay_rolls", "replay_effects")]
        elif imported_chronicle:
            source = history_files.get(path)
            if source is None:
                if before and before["sha256"] == row["sha256"]:
                    continue
                row["uses"].append({"operation": "import_chronicle", "status": "pending",
                                    "reason": "chronicle_source_unavailable"})
            else:
                names = {"scope": source["scope"], "family": source["family"], "legacy_id": legacy}
                row["uses"].append({"operation": "read_chronicle_original", "status": "planned", **names})
                row["uses"].append({"operation": "open_imported_chronicle", "status": "planned", **names}
                                   if source.get("native_projection") else
                                   {"operation": "open_imported_chronicle", "status": "pending",
                                    "reason": "chronicle_document_unreadable"})
        elif sampler:
            if not samplers.get(path) and sampler_catalog.get(path) == "excluded" and path not in sampler_lookups:
                row["uses"] = [{"operation": "v1_file_lookup", "status": "excluded", "reason": "filename_not_effective"}]
            elif path not in samplers and before and before["sha256"] == row["sha256"]:
                continue
            else:
                row["uses"] = _sampling_uses(legacy, samplers[path], mapping.get("scene_sampling", ()))
                if before and before["sha256"] == row["sha256"]:
                    scopes = {edition["scope"] for edition in samplers[path]}
                    row["uses"].extend(use for use in before["uses"]
                                       if "scope" in use and use["scope"] not in scopes)
        elif journal:
            source = journals.get(path)
            if not source and before and before["sha256"] == row["sha256"]:
                continue
            if not effective_file_spelling(parts[2], "journal.json", entry.get("flat_lower_alias")):
                row["uses"] = [{"operation": "v1_file_lookup", "status": "excluded", "reason": "filename_not_effective"}]
            else:
                located = {"legacy_id": legacy, "scope": source["scope"]} if source else {}
                unavailable = {"status": "pending", "reason": "journal_approval_unavailable"}
                typed = {"status": "planned", **located} if source and source.get("native_projection") else unavailable
                original = {"status": "planned", **located} if source else unavailable
                row["uses"] = [
                    {"operation": "read_journal", **typed},
                    {"operation": "read_journal_original", **original},
                    {"operation": "link_journal_targets", "status": "pending", "reason": "journal_lifetime_unverified"},
                    {"operation": "undo_journal_change", "status": "pending", "reason": "journal_undo_pending"},
                ]
        elif relationship:
            source = relationships.get(path)
            if not source and before and before["sha256"] == row["sha256"]:
                continue
            if not effective_file_spelling(parts[2], parts[2].casefold(), entry.get("flat_lower_alias")):
                row["uses"] = [{"operation": "v1_file_lookup", "status": "excluded", "reason": "filename_not_effective"}]
            else:
                row["uses"] = _relationship_uses(legacy, relationship, source)
        elif is_facts:
            if not effective_file_spelling(parts[2], "facts.json", entry.get("flat_lower_alias")):
                row["uses"] = [{"operation": "read_facts", "status": "excluded", "reason": "filename_not_read_by_v1"}]
                reviewed[path] = row
                continue
            source = facts.get(path)
            if source is None and before and before["sha256"] == row["sha256"]:
                continue
            pending_fact = {"status": "pending", "reason": "fact_approval_unavailable"}
            original = ({"status": "planned", "scope": source["scope"], "legacy_id": legacy}
                        if source and source["sha256"] == row["sha256"] else pending_fact)
            typed = original if source and source.get("native_projection") else pending_fact
            row["uses"] = [
                {"operation": "read_facts", **typed},
                {"operation": "edit_facts", **typed},
                {"operation": "read_fact_original", **original},
                {"operation": "review_fact_snapshot", "status": "pending", "reason": "fact_absorb_pending"},
                {"operation": "undo_fact_change", "status": "pending", "reason": "fact_undo_pending"},
                *({"operation": operation, "status": "pending", "reason": "fact_consumer_pending"}
                  for operation in ("search_facts", "investigate_facts", "create_fact", "retire_fact",
                                    "correct_fact_scene", "delete_fact")),
            ]
        elif is_quick_replies:
            located = quick_replies.get(path)
            if before and before["sha256"] == row["sha256"] and not (located and located.get("native_projection")):
                continue
            if located and located["sha256"] == row["sha256"]:
                coordinates = {"legacy_id": legacy, "scope": located["scope"], "ref": located["ref"],
                               "size": located["size"]}
                row["uses"].append({"operation": "read_quick_reply_original", "status": "planned", **coordinates})
                if located.get("native_projection"):
                    row["uses"].append({"operation": "open_quick_replies", "status": "planned", **coordinates})
                else:
                    row["uses"].append({"operation": "open_quick_replies", "status": "pending",
                                        "reason": "quick_replies_layer_unavailable"})
            else:
                row["uses"].append({"operation": "read_quick_reply_original", "status": "pending",
                                    "reason": "quick_replies_source_unavailable"})
            if legacy in deferred_quick_replies:
                row["uses"].append({"operation": "run_deferred_quick_replies", "status": "pending",
                                    "reason": "quick_reply_actions_pending", "entries": deferred_quick_replies[legacy]})
        elif tracker:
            canonical = "/".join([*parts[:2], *(part.casefold() for part in parts[2:])])
            status, effective = _lookup(entries, names, canonical)
            if status == "absent" or status == "present" and effective != path:
                row["uses"] = [{"operation": "v1_file_lookup", "status": "excluded", "reason": "filename_not_effective"}]
                reviewed[path] = row
                continue
            available = [item for item in trackers[path] if item["status"] in ("available", "malformed")
                         and item["level"] != "unassigned-scene"]
            retained = exact_trackers[path]
            original_problem = original_problems.get(legacy)
            layer_problem = layer_problems.get(legacy)
            if not (available or retained or original_problem or layer_problem) and before and before["sha256"] == row["sha256"]:
                continue
            row["uses"] = _tracker_uses(legacy, available, retained, original_problem, layer_problem)
        elif is_clock:
            if not literal_file_spelling(path, entry, entries):
                row["uses"].append({"operation": "read_clock_history", "status": "excluded",
                                    "reason": "filename_not_effective"})
                reviewed[path] = row
                continue
            source = clocks.get(path)
            if source is None and before and before["sha256"] == row["sha256"]:
                continue
            unavailable = {"status": "pending", "reason": "clock_approval_unavailable"}
            raw = ({"status": "planned", "legacy_id": legacy, "scope": source["scope"]}
                   if source and source["sha256"] == row["sha256"] else unavailable)
            typed = raw if source and source.get("native_clock_history") else unavailable
            start = raw if source and source.get("native_clock_start") else {
                "status": "pending", "reason": "native_clock_initialization_unavailable",
            }
            row["uses"] = [
                {"operation": "read_clock_original", **raw}, {"operation": "read_clock_history", **typed},
                {"operation": "use_imported_clock", **start},
                *({"operation": operation, "status": "pending", "reason": "clock_consumer_pending"}
                  for operation in ("use_chronicle_clock_fallback", "apply_v1_calendar_settings",
                                    "review_clock_crossings", "use_clock_in_scene_context")),
            ]
        elif tracker_history:
            parent, _, observed = path.rpartition("/")
            if observed != observed.casefold() and f"{parent}/{observed.casefold()}" in entries:
                row["uses"] = [{"operation": "v1_file_lookup", "status": "excluded", "reason": "filename_not_effective"}]
                reviewed[path] = row
                continue
            source = tracker_files.get(path)
            if source is None and before and before["sha256"] == row["sha256"]:
                continue
            unapproved = {"status": "pending", "reason": "tracker_history_approval_unavailable"}
            location = {name: source[name] for name in ("scope", "lifetime", "ref")} if source else {}
            if source:
                location["tracker_chat"] = source["chat"]
            native = ({"status": "planned", "legacy_id": legacy, **location}
                      if source and source["ref"] and source["inputs"][path]["native"] else unapproved)
            custody = ({"status": "planned", "legacy_id": legacy, **location}
                       if source and path in source["originals"] else unapproved)
            play = (native if source and source["inputs"][path].get("play") else
                    {"status": "pending", "reason": "tracker_snapshot_audiences_pending"})
            row["uses"] = [
                {"operation": "read_tracker_history", **native},
                {"operation": "read_tracker_history_original", **custody},
                {"operation": "use_tracker_history_in_play", **play},
                {"operation": "run_tracker_updates", "status": "pending", "reason": "tracker_updates_pending"},
            ]
        elif scheduled_events:
            source = schedules.get(path)
            if not literal_file_spelling(path, entry, entries):
                row["uses"].append({"operation": "v1_file_lookup", "status": "excluded", "reason": "filename_not_effective"})
            elif source is None:
                if before and before["sha256"] == row["sha256"]:
                    continue
                row["uses"].append({"operation": "read_scheduled_event_original", "status": "pending",
                                    "reason": "scheduled_event_source_unavailable"})
            else:
                locate = {"scope": source["scope"], "family": source["family"], "legacy_id": legacy}
                row["uses"].append({"operation": "read_scheduled_event_original", "status": "planned", **locate})
                if source["family"] == EVENT_FILE:
                    edition = source.get("native_scheduled_events")
                    for operation in ("read_scheduled_events", "advance_scheduled_events", "director_today", "director_upcoming"):
                        use = {"operation": operation, "status": "planned" if edition else "pending", **locate}
                        if edition:
                            use["edition"] = edition
                        else:
                            use["reason"] = "scheduled_event_edition_unavailable"
                        row["uses"].append(use)
                    for operation in ("create_scheduled_event", "delete_scheduled_event", "unfire_scheduled_event",
                                      "observe_scene_date_for_event", "rewind_scheduled_events"):
                        row["uses"].append({"operation": operation, "status": "pending", "reason": "scheduled_event_operation_pending"})
        reviewed[path] = row
    for path, response in (response_lengths or {}).items():
        row = reviewed.get(path)
        if row is None or row["sha256"] != response["sha256"]:
            reviewed[path] = response
            continue
        prior = [use for use in row["uses"] if "record_scope" not in use and
                 not use["operation"].startswith(("read_response", "retain_response", "edit_response", "use_response",
                                                   "apply_other_layout"))]
        reviewed[path] = {**row, "uses": [*prior, *response["uses"]]}
    for path in dict.fromkeys(loss.get("path") for loss in losses):
        entry = entries.get(path)
        if not entry or entry["kind"] != "file" or not entry.get("sha256") or entry.get("legacy_id") in selection.skip:
            continue
        operation = _gap_operation(path, full_owners, whole)
        if operation and (path, entry["sha256"]) not in references:
            row = reviewed.get(path, {})
            uses = row["uses"] if row.get("sha256") == entry["sha256"] else []
            pending_use = {"operation": operation, "status": "pending", "reason": "transfer_pending"}
            reviewed[path] = {"sha256": entry["sha256"], "uses": [*uses, pending_use]}
    if (scope or {}).get("preserve_sources"):
        source_editions.account(entries, selection, mapping, reviewed, local_files, manifest["archive_id"])
    return reviewed


def _tracker_uses(legacy, available, retained, original_problem, layer_problem):
    uses = [{"operation": "read_tracker_original", "status": "planned", "target": item["target"],
             "legacy_id": legacy,
             "level": "campaign" if item["level"] == "world-dependency" else item["level"]}
            for item in retained]
    if original_problem or not uses:
        uses.append({"operation": "read_tracker_original", "status": "pending",
                     "reason": original_problem or "tracker_original_unavailable"})
    typed = []
    for item in available:
        coordinates = {"target": item["target"], "level": item["level"], "ref": item["ref"], "legacy_id": legacy}
        typed.extend({"operation": operation, "status": "planned", **coordinates}
                     for operation in ("read_tracker_directives", "open_tracker_fields"))
        if item["level"] != "world-dependency":
            typed.append({"operation": "edit_tracker_fields", "status": "planned", **coordinates})
    if layer_problem or not typed:
        typed.extend({"operation": operation, "status": "pending", "reason": layer_problem or "tracker_layer_unavailable"}
                     for operation in ("read_tracker_directives", "open_tracker_fields"))
    return [*uses, *typed,
            {"operation": "use_tracker_snapshots", "status": "pending", "reason": "tracker_snapshot_audiences_pending"},
            {"operation": "run_tracker_updates", "status": "pending", "reason": "tracker_updates_pending"}]


def _check_history(store, path, digest, use, archive, owner):
    from .replay_safety import original_requires_director, visibility

    chat = ChatRef.parse(use["chat"])
    found = find_history(store, chat)
    if found is None:
        raise ValueError("The imported scene is unavailable")
    history, stored = found
    if (stored.record.owner != owner
            or (history.source.archive_id, history.source.path, history.source.sha256) != (archive, path, digest)
            or str(history.source.original_ref(chat)) != use["original"]):
        raise ValueError("The imported scene does not match this file")
    if use["operation"] == "read_original":
        if original_requires_director(store, stored, history):
            from .replay_archive import verify_scene_original

            verify_scene_original(store, chat, history.source, owner)
        else:
            read_original(store, chat, history.source, owner)
        return

    if visibility(store, stored, history).accepted is not None:
        raise ValueError("Only the approved replay prefix is eligible for ordinary history")
    if history.status in {"transcript_unrepresentable", "scene_played_or_referenced", "scene_edited_in_v2",
                          "scene_transcript_changed", "scene_page_provenance_unverified", "scene_state_unreadable"}:
        raise ValueError("The scene has no verified native transcript")
    if has_response_projection(stored.record):
        selected_rows(store, history, stored, owner)
        return
    physical = store.chat_transcript(chat)
    if physical.problems or page_set_gap(history, physical.records) is not None:
        raise ValueError("The imported transcript is incomplete")
    ordinal = 0
    for address in sorted(physical.records, key=lambda ref: ref.seq):
        page = verified_page(history, owner, address, physical.records[address].record, ordinal)
        if page is not None:
            ordinal += len(page.posts)


def evidence_page(files, *, path=None, offset=0, limit=20, verify=None):
    paths = sorted(files) if path is None else [path] if path in files else []
    rows = []
    for key in paths[offset:offset + limit]:
        source = files[key]
        uses = []
        for use in source["uses"]:
            outcome = dict(use)
            proof = use if use["status"] == "planned" else None
            if use["operation"] == "use_group_state_in_play":
                bound = next((row for row in source["uses"]
                              if row["operation"] == "read_group_state" and row["status"] == "planned"), None)
                if bound:
                    proof = {**bound, "operation": use["operation"]}
            if verify is not None and proof is not None:
                try:
                    checked = verify(key, source["sha256"], proof)
                except (ApiRefused, KeyError, OSError, StoreError, TypeError, ValueError):
                    outcome.update(status="unavailable", reason="destination_unreadable")
                else:
                    outcome.update(checked or {"status": "supported" if use["operation"].startswith("edit_") else "verified"})
            uses.append(outcome)
        row = {"path": key, "sha256": source["sha256"], "uses": uses}
        if source.get("preservation"):
            from .source_editions import preservation
            row["preservation"] = preservation(uses, "verified" if verify else "planned")
        rows.append(row)
    next_offset = offset + len(rows)
    return {"rows": rows, "total": len(paths), "next_offset": next_offset if next_offset < len(paths) else None}


def receipt_page(store, files, archive, owner, *, path=None, offset=0, tracker_context=None, actor_entries=None):
    def verify_response(key, checksum, use):
        from grimoire.import_v1._plan import read_receipts, receipt_source
        from grimoire.response_lengths.library import _check_holds, _read_record
        from grimoire.response_lengths.presets import read_original as read_preset_original

        evidence = {}
        body = _read_record(store, archive, use["record_scope"], use["ref"], owner, evidence)
        if use["record_scope"].startswith("preset:"):
            origin = body["source"]
        elif use["operation"] == "read_response_budget_visibility":
            budget = body["budget"]
            origin = {"path": budget["layout_path"], "sha256": budget["layout_sha256"]}
        else:
            origin = body["header"]
        if (origin.get("path"), origin.get("sha256")) != (key, checksum):
            raise ValueError("The response preference does not match the reviewed source")
        receipt = read_receipts(store, archive)
        if use["operation"] == "read_response_preset_original":
            read_preset_original(store, archive, owner, receipt.run, origin, evidence)
        else:
            _check_holds(store, receipt_source(archive), receipt.run, evidence)

    def verify(key, digest, use):
        if use["operation"] == "verify_art_original":
            from grimoire.art_original import original_pin, copy_original
            from ._receipts import reviewed_head
            reviewed_head(store, archive, owner)
            if str(original_pin(archive, use["scope"], key, digest)) != use["pin"]:
                raise ValueError("Wrong artwork original")
            class Sink:
                def write(self, data):
                    return len(data)
            copy_original(store, use["pin"], use["scope"], owner, Sink())
            return
        if use["operation"] in ("verify_protected_original", "verify_protected_projection"):
            from .source_editions import verify_protected
            return verify_protected(store, archive, owner, key, digest, use)
        if use["operation"] in ("read_reference_original", "read_reference_portable", "browse_reference_file"):
            from .reference_files import check
            return check(store, archive, owner, key, digest, use)
        if use["operation"] in ("read_story_original", "read_portable_history", "browse_story_ledger"):
            from grimoire.core.identity import ScopeRef
            from .story_ledgers import KIND_BY_FAMILY, decode, verified

            kind = KIND_BY_FAMILY[use["family"]]
            source, data = verified(store, owner, ScopeRef.parse(use["scope"]), kind, use["ref"], archive=archive)
            portable = bool(source.parent_sha256)
            if (source.path != key or (source.parent_sha256 or source.sha256) != digest
                    or use["operation"] == "read_story_original" and portable
                    or use["operation"] == "read_portable_history" and not portable):
                raise ValueError("The planning edition does not match this file")
            if use["operation"] == "browse_story_ledger" and decode(source.family, data, portable=portable)[1]:
                return {"status": "pending", "reason": "malformed_story_records"}
            return None
        if use["operation"] == "open_authored_revision":
            found = store.check_definition(SourceRef.parse(use["ref"]))
            if (not isinstance(found, StoredDefinition) or found.envelope.owner != owner
                    or not isinstance(found.envelope.payload, Mapping)):
                raise ValueError("The authored revision is unavailable")
            origin = found.envelope.payload.get("v1_record", {})
            if not isinstance(origin, Mapping) or (origin.get("legacy_id"), origin.get("sha256")) != (
                    str(LegacyId(archive, key)), digest):
                raise ValueError("The authored revision does not match this file")
        elif "chat" in use:
            _check_history(store, key, digest, use, archive, owner)
        elif use.get("legacy_id") != str(LegacyId(archive, key)):
            raise ValueError("The recorded use names another file")
        elif use["operation"] in ("read_commitment_original", "open_imported_commitments", "correct_imported_commitments"):
            from grimoire.core.identity import ScopeRef
            from .commitment_archive import (
                document_members, load_document, load_manifest, manifest_path, reviewed_documents, scope_coordinates,
                verify_member_beats, verify_original,
            )
            from .commitment_view import editable_in_edition, view
            from .chronicle_view import held

            scope = ScopeRef.parse(use["scope"])
            coords = scope_coordinates(store, scope.campaign_id, owner)
            if not coords or coords["archive"] != archive:
                raise ValueError("Commitment authority differs from the selected source")
            if use["operation"] == "read_commitment_original":
                verify_original(store, coords, owner, key, digest)
                return
            index, opened = load_manifest(store, coords, owner)
            editions = reviewed_documents(store, index, opened, coords, owner) if opened else ()
            picked = next((version for version in editions if version["edition"] == use["edition"]), None)
            if not picked or picked["source"]["path"] != key or picked["source"]["sha256"] != digest:
                raise ValueError("The commitment edition does not match the approved source")
            document = load_document(store, index, coords, picked, owner)
            if use["operation"] == "open_imported_commitments":
                archive_view = view(store, coords, owner, edition=picked["edition"], include_resolved=True)
                missing = set(archive_view["missing_rows"])
                members, _ = document_members(store, index, document, owner)
                for identity in members.keys() - missing:
                    try:
                        verify_member_beats(store, index, coords, picked, identity, owner)
                    except (KeyError, OSError, StoreError, TypeError, ValueError):
                        missing.add(identity)
                gaps = [*sorted(missing), *(row["id"] for row in document.get("problems", ()))]
                total = (len(missing) + archive_view["missing_members"]
                         + document.get("problem_count", len(document.get("problems", ()))))
                if total:
                    return {"status": "partial" if archive_view["total"] else "unavailable",
                            "reason": "commitment_members_unverified", "members": gaps[:20], "member_count": total}
            if use["operation"] == "correct_imported_commitments":
                members, _ = document_members(store, index, document, owner)
                if held(store, manifest_path(index)) or not any(
                        editable_in_edition(store, coords, owner, identity, picked, member)
                        for identity, member in members.items()):
                    raise ValueError("The selected edition has no editable current commitment")
        elif use["operation"] in ("read_replay_original", "open_imported_replay", "use_replay_prefix"):
            from grimoire.core.identity import ScopeRef
            from .replay_archive import review_view, verify_edition, verify_original
            from .replay_safety import visibility

            scope = ScopeRef.parse(use["scope"])
            if use["operation"] == "read_replay_original":
                source = verify_original(store, scope.campaign_id, owner, key, digest)
                if source.archive != archive:
                    raise ValueError("The original replay belongs to a different V1 archive.")
                return
            if use["operation"] == "open_imported_replay":
                file = verify_edition(store, scope.campaign_id, owner, use["edition"])
                if (file["path"], file["sha256"]) != (key, digest):
                    raise ValueError("The reviewed replay edition belongs to a different file.")
                return
            opened = review_view(store, scope.campaign_id, owner, edition=use["edition"])
            if not opened["available"] or opened["file"]["sha256"] != digest or opened["file"]["path"] != key:
                raise ValueError("The reviewed replay edition is unavailable")
            if use["operation"] == "use_replay_prefix":
                binding = opened["binding"]
                if not binding:
                    raise ValueError("The replay no longer has a verified scene assignment")
                history, current = find_history(store, ChatRef.parse(binding["chat"]))
                visible = visibility(store, current, history)
                if not visible.qualified or visible.projection_problem or visible.accepted != opened["counts"]["mark"]:
                    raise ValueError("The accepted replay prefix could not be verified")
        elif "record_scope" in use:
            verify_response(key, digest, use)
        elif use["operation"] in ("inspect_knowledge", "use_named_post_knowledge"):
            from grimoire.core.identity import ScopeRef
            from .history_knowledge import campaign_ledger

            query = actor_entries if use["operation"] == "use_named_post_knowledge" else None
            shown = campaign_ledger(store, owner, ScopeRef.parse(use["scope"]), actor_entries=query)
            if not shown or not any((file["path"], file["sha256"]) == (key, digest) and file["original"] is not None
                                    for file in (shown, *shown["alternatives"])):
                if use["operation"] == "use_named_post_knowledge":
                    return {"status": "pending", "reason": "knowledge_post_projection_unverified", "entries": []}
                raise ValueError("The imported visibility file does not match this source.")
            if use["operation"] == "use_named_post_knowledge":
                if (shown["path"], shown["sha256"]) != (key, digest):
                    raise ValueError("Only the current reviewed ledger can provide actor context.")
                rows = [row for row in shown["rows"] if row["status"] in ("knows", "suspects")
                        and row["audience"].startswith("characters:") and row["subject"]["kind"] == "posts"]
                usable = [row["id"] for row in rows if row["applicability"] == "actor_context"]
                if not rows and shown["intact"]:
                    return {"status": "excluded", "reason": "no_named_post_grants"}
                incomplete = len(usable) != len(rows) or not shown["intact"]
                return {"status": ("partial" if usable else "pending") if incomplete else "verified",
                        "entries": usable, **({"reason": "knowledge_post_projection_unverified"} if incomplete else {})}
        elif use["operation"] in ("read_chronicle_original", "open_imported_chronicle"):
            from grimoire.core.identity import ScopeRef
            from .chronicle_view import original, view

            scope = ScopeRef.parse(use["scope"])
            if use["operation"] == "read_chronicle_original":
                found, _ = original(store, owner, scope, use["family"], edition=digest, path=key)
                if found.path != key or found.archive != archive:
                    raise ValueError("The reviewed original has different source coordinates.")
            else:
                current = view(store, owner, scope)
                field = "chronicle_source" if use["family"] == "chronicle_source" else "timeline_source"
                source = current.get(field) if current else None
                if (not source or current["archive"] != archive or (source["path"], source["sha256"]) != (key, digest)
                        or (field == "timeline_source" and "timeline.md" in current["unavailable"])):
                    raise ValueError("The active chronicle edition has different source coordinates.")
        elif use["operation"] in {"read_journal", "read_journal_original"}:
            from grimoire.core.identity import ScopeRef
            from .journal_view import coverage, original

            scope = ScopeRef.parse(use["scope"])
            if use["operation"] == "read_journal":
                return coverage(store, owner, scope, key, digest)
            original(store, owner, scope, key, digest)
        elif "family" in use and use["operation"] in {
            "read_relationship_original", "read_relationship_standing", "edit_relationship_standing",
            "read_relationship_history",
        }:
            from grimoire.core.identity import ScopeRef
            from .relationship_records import STANDING
            from .relationship_view import original, view

            scope = ScopeRef.parse(use["scope"])
            if use["operation"] == "read_relationship_original":
                original(store, owner, scope, key, digest)
            else:
                family = "standing" if use["family"] == STANDING else "history"
                shown = view(store, owner, scope).get(family)
                if (not shown or shown["unavailable"] or shown["conflicted"]
                        or (shown["source"]["path"], shown["source"]["sha256"]) != (key, digest)):
                    raise ValueError("The current relationship source does not match the reviewed edition.")
        elif use["operation"] in {"read_facts", "edit_facts", "read_fact_original"}:
            from grimoire.core.identity import ScopeRef
            from .fact_view import coverage, original

            scope = ScopeRef.parse(use["scope"])
            if use["operation"] != "read_fact_original":
                coverage(store, owner, scope, key, digest, current_only=use["operation"] == "edit_facts")
            else:
                original(store, owner, scope, key, digest)
        elif use["operation"] in {"read_quick_reply_original", "open_quick_replies"}:
            from .quick_reply_records import FAMILY
            from .quick_reply_view import open_layer, original

            if use["operation"] == "read_quick_reply_original":
                original(store, owner, use["scope"], key, digest, expected_archive=archive)
            else:
                layer, _, conflicted = open_layer(store, owner, archive, use["scope"])
                source = {"path": key, "sha256": digest, "size": use["size"], "family": FAMILY}
                if not layer or layer["source"] != source or layer["state"] != "admitted" or conflicted:
                    raise ValueError("The native quick-reply set does not match this file")
        elif use["operation"] in ("read_tracker_original", "read_tracker_directives", "open_tracker_fields", "edit_tracker_fields"):
            from .tracker_layer_records import address
            from .tracker_layer_view import edition, original, view

            level, target = use["level"], use["target"]
            if use["operation"] == "read_tracker_original":
                original(store, owner, archive, level, target, key, digest, 1)
            elif use["operation"] == "read_tracker_directives":
                edition(store, owner, archive, level, target, use["ref"], source_file=(key, digest))
            else:
                shown = view(store, owner, archive, "campaign" if level == "world-dependency" else level, target)
                entry = shown["inherited_revision"] if level == "world-dependency" else shown["revision"]
                if shown["effective"] is None or entry != use["ref"]:
                    raise ValueError("The active tracker layer differs from this edition.")
                if use["operation"] == "edit_tracker_fields":
                    edit = address(archive, level, shown["layer_target"], edited=True).at("r-" + "0" * 26)
                    if not store.definition_fits(edit) or not store.manifest_fits(edit.source):
                        raise ValueError("The tracker correction cannot fit this library.")
        elif use["operation"] in {"read_clock_original", "read_clock_history", "use_imported_clock"}:
            from grimoire.core.identity import ScopeRef
            from .clock_archive import coverage, originals

            scope = ScopeRef.parse(use["scope"])
            if use["operation"] == "read_clock_original":
                originals(store, owner, scope, path=key, sha=digest)
            else:
                coverage(store, owner, scope, key, digest, native=use["operation"] == "use_imported_clock")
        elif use["operation"] == "use_group_state_in_play":
            from grimoire.play.group_state import coverage_status

            from .portrayal_sidecars import reviewed_original

            if reviewed_original(store, owner, use["legacy_id"], SourceRef.parse(use["ref"]))["sha256"] != digest:
                raise ValueError("The retained original does not match this group state")
            return coverage_status(store, owner, use["campaign"], SourceRef.parse(use["group"]), key)
        elif use["operation"] in ("read_tracker_history", "read_tracker_history_original", "use_tracker_history_in_play"):
            from .tracker_history_view import coverage
            return coverage(store, owner, archive, key, digest, use, tracker_context=tracker_context)
        elif use["operation"] in ("read_scheduled_event_original", "read_scheduled_events", "advance_scheduled_events",
                                  "director_today", "director_upcoming"):
            from grimoire.core.identity import ScopeRef
            from .scheduled_event_view import coverage

            return coverage(store, owner, ScopeRef.parse(use["scope"]), archive, key, digest, use)
        elif use["operation"] == "review_sampler_scene_scope":
            from grimoire.core.identity import ScopeRef
            from .scene_sampler_view import _reviewed_lookup, _selection

            campaign = ScopeRef.parse(use["campaign_scope"]).campaign_id
            data, receipt, _ = _selection(store, owner, archive, campaign)
            selection = next((row for row in receipt["mapping"].get("scene_sampling", ())
                              if row["scope"] == use["campaign_scope"]), None)
            if data is None or selection is None or selection["ref"] != use["selection"]:
                raise ValueError("The reviewed sampler scope changed.")
            preset = _reviewed_lookup(store, owner, archive, use["campaign_scope"], receipt, data, use["requested_preset"])
            if (preset is None or preset["revision"] != use["ref"]
                    or (preset["original"]["path"], preset["original"]["sha256"]) != (key, digest)):
                raise ValueError("The approved scope does not use this source edition.")
        elif use["operation"] in {"open_sampler_preset", "read_sampler_original"}:
            from grimoire.core.identity import ScopeRef
            from .scene_sampler_records import LIBRARY
            from .scene_sampler_view import catalog, original

            campaign = None if use["scope"] == LIBRARY else ScopeRef.parse(use["scope"]).campaign_id
            if use["operation"] == "read_sampler_original":
                original(store, owner, archive, key, digest, 1, campaign=campaign, scope=use["scope"])
            elif not any(edition["revision"] == use["ref"] and edition["original"]["sha256"] == digest
                         and edition["original"]["path"] == key and edition["source"] is not None
                         for row in catalog(store, owner, archive, campaign=campaign) for edition in row["editions"]):
                raise ValueError("The approved native preset does not match the requested original.")
        elif use["operation"] == "read_original":
            from .portrayal_sidecars import reviewed_original

            if reviewed_original(store, owner, use["legacy_id"], SourceRef.parse(use["ref"]))["sha256"] != digest:
                raise ValueError("The retained original does not match this file")
        elif use["operation"] in {"read_play_state", "read_group_state", "edit_group_state"}:
            import base64
            import hashlib

            from .portrayal_sidecars import reviewed_original

            # The receipted pin first: a stale coverage row must not verify against a different field.
            if reviewed_original(store, owner, use["legacy_id"], SourceRef.parse(use["ref"]))["sha256"] != digest:
                raise ValueError("The retained original does not match this file")
            if use["operation"] == "read_play_state":
                from .play_state import view

                actor = InstanceRef.parse(use["actor"])
                shown = view(store, None, owner, actor.campaign_id, actor)
            else:
                from .group_state import view

                shown = view(store, None, owner, use["campaign"], SourceRef.parse(use["group"]))
            if shown["path"] != key or shown["original"] is None or hashlib.sha256(
                    base64.b64decode(shown["original"])).hexdigest() != digest:
                raise ValueError("The native state does not match this file")
        else:
            raise ValueError("Unknown file use")

    with store.read_pass():
        return evidence_page(files, path=path, offset=offset, verify=verify)
