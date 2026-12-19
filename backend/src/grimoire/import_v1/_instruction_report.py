"""Retire per-file inventory omissions only after the selected native readers can open them."""
from __future__ import annotations

import json

from grimoire.chats.schemas import base_schema
from grimoire.scene_instructions.composition import normalized_note
from grimoire.store.layout import address_parts

FAMILIES = {"steering": "scene_steering", "authors_notes": "campaign_state"}


def _pinned_scenes(plan):
    by_pin = {}
    for campaign in plan.desired.campaigns:
        for scene in campaign.scenes:
            if scene.ref not in plan.scene_mapping:
                continue
            location = "/".join(address_parts(scene.ref))
            target = plan.targets.get(location)
            if target is None or target.outcome not in ("write", "present", "kept"):
                continue
            record = target.envelope if target.outcome == "write" else plan.store.read(scene.ref).record
            if record.schema == base_schema(record.schema):
                continue
            for pin in record.extra.get("response_files", ()):
                by_pin.setdefault(pin, []).append(scene.history)
    return by_pin


def _consumers(family, data, scenes):
    if not scenes:
        return (), "native_scene_unavailable"
    try:
        doc = json.loads(data)
    except (ValueError, RecursionError):
        return (), "unreadable_document"
    if not isinstance(doc, dict):
        return (), "unreadable_document"
    if family == "steering":
        entries = doc.get("entries")
        if not isinstance(entries, list) or not all(isinstance(e, dict) and isinstance(e.get("text"), str)
                                                     and e["text"].strip() for e in entries):
            return (), "unreadable_steering_entries"
        return ("scene.end_review", "steering.read", "steering.save"), None

    if doc.get("campaign") is not None and normalized_note(doc["campaign"]) is None:
        return (), "unreadable_campaign_note"
    actors = {a.ref.replace("/", ":", 1) for scene in scenes for a in scene.appearances
              if a.member and a.availability == "available"}
    identities = {scene.source.scene_id for scene in scenes}
    for name, keys in (("scenes", identities), ("characters", actors)):
        notes = doc.get(name, {})
        if not isinstance(notes, dict) or any(k not in keys or normalized_note(v) is None for k, v in notes.items()):
            return (), "unbound_or_unreadable_note"
    return ("instructions.read", "instructions.save", "generate", "scene.generate_offscreen", "scene.generate_opener"), None


def _describe(row, data, scenes):
    family = row["family"]
    if family == "commitments_source":
        row["consumers"] = ["time.imported_commitment_original"]
        if row.get("typed_commitments"):
            row["consumers"].extend(("time.imported_commitments", "time.imported_commitment_review",
                                     "time.imported_commitment_plan", "time.imported_commitment_apply"))
        row["pending_consumers"] = ["effective_commitment_merges", "actor_commitment_context", "age_commitments",
                                    "absorb_commitments", "adopt_commitment", "undo_commitment"]
        return
    if family == "replay_source":
        row["consumers"] = ["forks.imported_replay_original"]
        if row.get("native_replay"):
            row["consumers"].append("forks.imported_replay")
        row["pending_consumers"] = ["restore_replay", "resume_replay_generation", "accept_replay",
                                    "transfer_replay_proposals", "validate_replay_rolls", "replay_effects"]
        return
    if family in ("chronicle_source", "search_timeline_source"):
        row["consumers"] = ["chronicle.imported_original"]
        if row.get("native_projection"):
            row["consumers"].append("chronicle.imported_history")
            if family == "chronicle_source":
                row["consumers"].append("chronicle.correct_imported_recap")
        return
    if family in ("world_default", "campaign_default"):
        try:
            raw = data.decode("utf-8")
            row["consumers"] = ["instructions.scope_read", "instructions.scope_save", "generate"]
            if not raw.strip():
                row["disposition"] = "empty"
        except UnicodeError:
            row["pending"] = "unreadable_document"
        return
    try:
        doc = json.loads(data)
    except (ValueError, RecursionError):
        row["pending"] = "unreadable_document"
        return
    if family.endswith("_regex"):
        from grimoire.scene_responses.regex import rule_issues
        if not isinstance(doc, dict) or not isinstance(doc.get("rules", []), list):
            row["pending"] = "unreadable_document"
            return
        row["consumers"] = ["responses.compare", "responses.export", "generate", "responses.restore"]
        issues = rule_issues(doc)
        if issues:
            row["rule_issues"] = issues
    elif family == "responses":
        row["pending_consumers"] = ["tracker", "provisional_roll", "rolling_summary", "scene_break"]
        if not isinstance(doc, dict) or not isinstance(doc.get("scenes"), dict):
            row["pending"] = "unreadable_document"
            return
        identities = {h.source.scene_id for h in scenes}
        omissions = {}
        def missing(reason):
            omissions[reason] = omissions.get(reason, 0) + 1
        for identity, scene in doc["scenes"].items():
            if identity not in identities:
                missing("unbound_scene")
                continue
            if not isinstance(scene, dict) or not isinstance(scene.get("responses"), dict):
                missing("unreadable_scene")
                continue
            for rid, record in scene["responses"].items():
                if not isinstance(record, dict) or record.get("id",rid) != rid or not isinstance(record.get("variants"),list):
                    missing("unreadable_response")
                    continue
                for variant in record["variants"]:
                    if not isinstance(variant,dict) or not isinstance(variant.get("id"),str) or not isinstance(variant.get("content"),str):
                        missing("unreadable_candidate")
        if omissions:
            row["limitations"] = omissions
        row["consumers"] = ["responses.compare", "responses.activate"]
    elif family == "response_snapshot":
        row["consumers"] = ["responses.reroll", "responses.extend"]
        if not scenes:
            row["pending"] = "unreferenced_snapshot"
        elif not isinstance(doc,dict) or doc.get("version") != 1 or not isinstance(doc.get("unprofiled"),list):
            row["pending"] = "unsupported_snapshot"
    elif family == "review_witness":
        row["consumers"] = ["responses.reroll", "responses.extend"]
        row["pending_consumers"] = ["pending_end_review"]
    elif family in ("roll_witness", "proposal_witness"):
        row["consumers"] = ["responses.activate"]
        row["pending_consumers"] = ["campaign_state"]
    elif family in ("alternates", "rewrites", "layout"):
        row["consumers"] = {"alternates":["responses.compare","responses.activate"],
                            "rewrites":["responses.restore"], "layout":["instructions.read","generate"]}[family]
        if not isinstance(doc,dict):
            row["pending"] = "unreadable_document"


def reconcile_losses(plan, review):
    from . import reference_data, reference_files, roll_history, story_ledgers
    originals = {str(s.pin): data for s, data, _ in plan.desired.instruction_files }
    if not originals:
        return set()
    by_pin = _pinned_scenes(plan)
    resolved = set()
    for row in review["mapping"].get("instruction_sources", ()):
        family, pin = row["family"], row["ref"]
        if pin not in originals:
            continue
        if family in reference_data.PENDING:
            what = reference_files.describe(row, originals[pin])
            if what:
                resolved.add((row["path"], what))
            else:
                review["unresolved"].append({"legacy_id": f"v1:{plan.archive_id}:{row['path']}",
                                             "reason": "reference_review"})
            continue
        if family in roll_history.LIVE:
            # Keep the existing canonical witness for response safety and Replay.
            # Declining appearances does not authorize the Director history reader.
            folder = row["path"].rpartition("/")[0]
            if f"v1:{plan.archive_id}:{folder}/appearances.json" in plan.selection.skip:
                row["response_only"] = True
            if not roll_history.whole(row):
                _describe(row, originals[pin], by_pin.get(pin, ()))
                continue
        if family in story_ledgers.LIVE:
            healthy = story_ledgers.describe(row, originals[pin])
            if family in roll_history.LIVE and row["path"].endswith("/" + story_ledgers.KIND_BY_FAMILY[family] + ".json"):
                row["consumers"].append("responses.activate")
            if healthy:
                resolved.add((row["path"], "campaign_state"))
            else:
                review["unresolved"].append({"legacy_id": f"v1:{plan.archive_id}:{row['path']}",
                    "reason": row.get("pending", "malformed_story_records"), "detail": row.get("limitations", {})})
            continue
        if family not in FAMILIES:
            _describe(row, originals[pin], by_pin.get(pin, ()))
            continue
        consumers, failure = _consumers(family, originals[pin], by_pin.get(pin, ()))
        if failure:
            row["pending"] = failure
        else:
            row["consumers"] = list(consumers)
            if row.get("custody") != "selected_members":
                resolved.add((row["path"], FAMILIES[family]))
    review["losses"] = [r for r in review["losses"] if (r.get("path"), r.get("what")) not in resolved]
    return resolved
