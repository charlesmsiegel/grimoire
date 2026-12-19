"""Capture reviewed source bytes before V1 is closed. Every locator has an explicit selected owner."""
from __future__ import annotations

import hashlib
import json
import re

from grimoire.core.identity import ScopeRef
from grimoire.library import LibraryPathError
from grimoire.migrate_v1 import TooLarge
from grimoire.migrate_v1._layout import (
    CAMPAIGN_CLOCK_FILES, CAMPAIGN_FACTS, CHANGE_JOURNAL, REFUSED, RELATIONSHIP_FILES, ROLL_FILES,
    TRACKER_FIELD_LAYER, TRACKER_INDEX, TRACKER_SNAPSHOT, UNREADABLE, effective_file_spelling,
)
from grimoire.scene_material import SourceFile
from grimoire.store import StoreError
from grimoire.store.jsonfmt import etag
from grimoire.store.layout import address_parts
from .quick_reply_records import FAMILY as QUICK_REPLIES

_CAMPAIGN_FILES = {"responses.json": "responses", "authors_notes.json": "authors_notes",
                   "default_prompt.md": "campaign_default", "regex.json": "campaign_regex",
                   **ROLL_FILES,
                   "chronicle.json": "chronicle_source", "timeline.md": "search_timeline_source"}
CHRONICLE_FILES = frozenset(("chronicle_source", "search_timeline_source"))
EVENT_FILE = "scheduled_events_source"
EVENT_CALENDAR = CAMPAIGN_CLOCK_FILES["calendar.json"]
COMMITMENTS = "commitments_source"
REPLAY = "replay_source"
_DIGEST_FILE = re.compile(r"(?:primary|resume)-([a-f0-9]{64})\.json")
_RESPONSE = re.compile(r"[a-f0-9]{32}")


def _campaign_file(rest, scenes, identities):
    if len(rest) == 1 and rest[0] in _CAMPAIGN_FILES:
        return _CAMPAIGN_FILES[rest[0]]
    if len(rest) == 1 and rest[0].casefold() in RELATIONSHIP_FILES:
        return RELATIONSHIP_FILES[rest[0].casefold()]
    if len(rest) == 1 and rest[0].casefold() == "knowledge.json":
        return "history_knowledge"
    if len(rest) == 1 and rest[0].casefold() == "commitments.json":
        return COMMITMENTS
    if len(rest) == 1 and rest[0].casefold() == "replay.json":
        return REPLAY
    if len(rest) == 1 and rest[0].casefold() in ("chronicle.json", "timeline.md"):
        return _CAMPAIGN_FILES[rest[0].casefold()]
    if len(rest) == 1 and rest[0].casefold() == "journal.json":
        return CHANGE_JOURNAL
    if len(rest) == 1 and rest[0].casefold() == "facts.json":
        return CAMPAIGN_FACTS
    if len(rest) == 1 and rest[0].casefold() == "quick_replies.json":
        return QUICK_REPLIES
    if len(rest) == 1 and rest[0].casefold() in CAMPAIGN_CLOCK_FILES:
        return CAMPAIGN_CLOCK_FILES[rest[0].casefold()]
    if len(rest) == 2 and rest[0] == "scenes":
        for suffix, family in ((".alts.json", "alternates"), (".steering.json", "steering"), (".review.json", "review_witness")):
            if rest[1].endswith(suffix) and rest[1].removesuffix(suffix) in scenes:
                return family
    if len(rest) == 2 and rest[0] == "rewrites" and rest[1].endswith(".json"):
        if rest[1].removesuffix(".json") in identities:
            return "rewrites"
    if (len(rest) == 3 and rest[0] == "response-prompts" and _RESPONSE.fullmatch(rest[1])
            and _DIGEST_FILE.fullmatch(rest[2])):
        return "response_snapshot"
    return None


def partial_campaign(mapper, cid):
    return any(campaign == cid for campaign, _ in mapper.declined_appearances) or any(
        skip.startswith(f"v1:{mapper.archive}:campaigns/{cid}/scenes/") and skip.endswith(".md")
        for skip in mapper.sel.skip)


def literal_file_spelling(path, row, entries):
    directory, _, filename = path.rpartition("/")
    lowered = filename.casefold()
    if filename != lowered and f"{directory}/{lowered}" in entries:
        # The tagged reader opens its literal coordinate. A differently cased
        # hardlink can name the same bytes without owning that lookup.
        return False
    return effective_file_spelling(filename, lowered, row.get("flat_lower_alias"))


def _clock_files(mapper, campaigns):
    by_scope = {cid: {} for cid in campaigns}
    for path, row in mapper.entries.items():
        parts = path.split("/")
        if len(parts) != 3 or parts[0] != "campaigns" or parts[1] not in by_scope:
            continue
        name = parts[2].casefold()
        if name in CAMPAIGN_CLOCK_FILES and literal_file_spelling(path, row, mapper.entries):
            by_scope[parts[1]].setdefault(name, []).append(path)
    return by_scope


def clock_selection_incomplete(mapper, campaign, candidates=None):
    if candidates is None:
        candidates = _clock_files(mapper, (campaign,))[campaign]
    return partial_campaign(mapper, campaign) or any(
        mapper.skipped(mapper.legacy(path)) for name in CAMPAIGN_CLOCK_FILES
        for path in (f"campaigns/{campaign}/{name}", *candidates.get(name, ())))


def commitment_candidates(entries, campaign):
    directory = f"campaigns/{campaign}"
    canonical = f"{directory}/commitments.json"
    if canonical in entries:
        return [canonical]
    eligible = []
    for path, row in entries.items():
        parent, _, name = path.rpartition("/")
        if (parent == directory and name.casefold() == "commitments.json"
                and (row.get("flat_lower_alias") or row["disposition"] in (REFUSED, UNREADABLE))):
            eligible.append(path)
    return eligible


def replay_candidates(entries, campaign):
    canonical = f"campaigns/{campaign}/replay.json"
    if canonical in entries:
        return [canonical]
    return [path for path, row in entries.items()
            if path.rpartition("/")[0] == f"campaigns/{campaign}" and path.casefold() == canonical.casefold()
            and (row.get("flat_lower_alias") or row["disposition"] in (REFUSED, UNREADABLE))]


def _declined_evidence_source(mapper, campaign):
    from grimoire.migrate_v1._layout import ACTOR_BASES, FLAT_KINDS

    prefix = f"v1:{mapper.archive}:campaigns/{campaign}/"
    for path in mapper.sel.skip:
        if not path.startswith(prefix):
            continue
        parts = path[len(prefix):].split("/")
        if len(parts) >= 4 and parts[2].casefold() == "assets":
            continue  # Declining a picture leaves the record and sheet selected.
        if parts[0].casefold() in (*ACTOR_BASES, *FLAT_KINDS, "sheets"):
            return True
    return False


def _declined_weather_location(mapper, campaign):
    prefixes = [f"v1:{mapper.archive}:campaigns/{campaign.v1_id}/locations/"]
    if campaign.world is not None:
        world = mapper.out.sources[campaign.world]["world"]
        prefixes.append(f"v1:{mapper.archive}:worlds/{world}/locations/")
    return any(path.rpartition("/")[0] + "/" in prefixes and path.lower().endswith(".md")
               for path in mapper.sel.skip)


def map_files(mapper):
    from . import reference_files, review_history
    from .audit_history import LIVE as AUDIT_FAMILIES
    from .story_ledgers import FILES as STORY_FILES
    from .tracker_layer_input import capture

    reference_files.capture(mapper)
    mapper.tracker_layer_inputs = capture(mapper)
    campaigns = {c.v1_id: c for c in mapper.out.campaigns}
    scene_ids = {cid: {s.history.source.path.rsplit("/", 1)[-1][:-3] for s in c.scenes}
                 for cid, c in campaigns.items()}
    identities = {cid: {s.history.source.scene_id for s in c.scenes} for cid, c in campaigns.items()}
    declined_cast = {cid for cid, _ in mapper.declined_appearances}
    partial = {cid for cid in campaigns if partial_campaign(mapper, cid)}
    journals = {}
    story = {}
    events = {}
    for path, row in mapper.entries.items():
        parts = path.split("/")
        if (len(parts) == 3 and parts[0] == "campaigns" and parts[2].lower() in STORY_FILES
                and row.get("kind") == "file" and literal_file_spelling(path, row, mapper.entries)):
            story.setdefault((parts[1], parts[2].lower()), []).append(path)
        if (len(parts) == 3 and parts[0] == "campaigns" and parts[2].casefold() == "journal.json"
                and row.get("kind") == "file"
                and effective_file_spelling(parts[2], "journal.json", row.get("flat_lower_alias"))):
            journals.setdefault(parts[1], []).append(path)
        if (len(parts) == 3 and parts[0] == "campaigns" and parts[2].casefold() == "events.json"
                and row.get("kind") == "file" and literal_file_spelling(path, row, mapper.entries)):
            events.setdefault(parts[1], []).append(path)
    relationship_paths = {}
    for path, row in mapper.entries.items():
        parts = path.split("/")
        if (len(parts) == 3 and parts[0] == "campaigns" and parts[2].casefold() in RELATIONSHIP_FILES
                and row.get("kind") == "file"
                and effective_file_spelling(parts[2], parts[2].casefold(), row.get("flat_lower_alias"))):
            relationship_paths.setdefault((parts[1], parts[2].casefold()), []).append(path)
    fact_paths = {}
    for path, row in mapper.entries.items():
        parts = path.split("/")
        if (len(parts) == 3 and parts[0] == "campaigns" and row.get("kind") == "file"
                and effective_file_spelling(parts[2], "facts.json", row.get("flat_lower_alias"))):
            fact_paths.setdefault(parts[1], []).append(path)
    clock_paths = _clock_files(mapper, campaigns)
    commitments = {cid: commitment_candidates(mapper.entries, cid) for cid in campaigns}
    replays = {cid: replay_candidates(mapper.entries, cid) for cid in campaigns}
    snapshot_members = {}
    for path, row in sorted(mapper.entries.items(), key=lambda item: (not item[0].endswith("/responses.json"), item[0])):
        parts = path.split("/")
        if len(parts) < 3 or row.get("kind") != "file" or not row.get("sha256"):
            continue
        root, scope, *rest = parts
        if (root == "worlds" and scope in mapper.sel.worlds and len(rest) == 1
                and rest[0].casefold() == "quick_replies.json"):
            if scope not in mapper.m.get("reviewed_full_worlds", mapper.sel.worlds):
                continue
            family, dest = QUICK_REPLIES, mapper.sel.worlds[scope]
        elif root == "worlds" and scope in mapper.sel.worlds and rest in (["default_prompt.md"], ["regex.json"]):
            family = "world_default" if rest[0] == "default_prompt.md" else "world_regex"
            dest = mapper.sel.worlds[scope]
        elif root == "campaigns" and scope in campaigns:
            family = _campaign_file(rest, scene_ids[scope], identities[scope])
            name = rest[0].lower()
            if len(rest) == 1 and name in STORY_FILES:
                legacy = mapper.legacy(path)
                if story.get((scope, name)) != [path]:
                    mapper.unresolved(legacy, "story_filename_unverified")
                    continue
                if name in ROLL_FILES:
                    if mapper.skipped(legacy) or mapper.skipped(mapper.legacy(f"campaigns/{scope}/{name}")):
                        continue
                    if name != rest[0] and (scope in partial or
                            mapper.skipped(mapper.legacy(f"campaigns/{scope}/appearances.json"))):
                        mapper.unresolved(legacy, "whole_file_excluded_by_selection")
                        continue
                elif (scope in partial or mapper.skipped(legacy)
                        or (STORY_FILES[name] in review_history.LIVE and review_history.declined(mapper, campaigns[scope]))
                        or (name == "weather.json" and _declined_weather_location(mapper, campaigns[scope]))
                        or (STORY_FILES[name] in AUDIT_FAMILIES and _declined_evidence_source(mapper, scope))
                        or mapper.skipped(mapper.legacy(f"campaigns/{scope}/appearances.json"))
                        or mapper.skipped(mapper.legacy(f"campaigns/{scope}/{name}"))):
                    mapper.unresolved(legacy, "whole_file_excluded_by_selection")
                    continue
                family = STORY_FILES[name]
            if path in events.get(scope, ()) and scope not in partial:
                if len(events[scope]) == 1:
                    family = EVENT_FILE
                else:
                    mapper.unresolved(mapper.legacy(path), "scheduled_event_filename_ambiguous")
            if not family:
                continue
            dest = str(ScopeRef(campaigns[scope].campaign_id))
        else:
            continue
        legacy = mapper.legacy(path)
        if mapper.skipped(legacy):
            continue
        if family == EVENT_FILE and any(
            mapper.skipped(mapper.legacy(candidate)) for candidate in (
                f"campaigns/{scope}/events.json", *events[scope],
            )
        ):
            mapper.unresolved(legacy, "scheduled_events_selection_incomplete")
            continue
        if family == CHANGE_JOURNAL:
            effective = journals.get(scope, ())
            if path not in effective:
                continue
            if len(effective) != 1:
                mapper.unresolved(legacy, "journal_filename_ambiguous")
                continue
        if family in RELATIONSHIP_FILES.values():
            effective = relationship_paths.get((scope, rest[0].casefold()), ())
            if path not in effective:
                continue
            if len(effective) > 1:
                mapper.unresolved(legacy, "relationship_path_ambiguous")
                continue
        if family == CAMPAIGN_FACTS:
            observed = fact_paths.get(scope, ())
            if path not in observed:
                continue
            if len(observed) != 1:
                mapper.unresolved(legacy, "fact_filename_ambiguous")
                continue
        if family in CAMPAIGN_CLOCK_FILES.values():
            candidates = clock_paths[scope]
            files = candidates.get(rest[0].casefold(), ())
            if path not in files:
                continue
            if len(files) != 1:
                mapper.unresolved(legacy, "clock_filename_ambiguous")
                continue
            if clock_selection_incomplete(mapper, scope, candidates):
                mapper.unresolved(legacy, "whole_file_excluded_by_selection")
                continue
        if family == COMMITMENTS:
            if commitments[scope] != [path] or mapper.skipped(mapper.legacy(f"campaigns/{scope}/commitments.json")):
                continue
        if family == REPLAY:
            if len(replays[scope]) != 1 or path != replays[scope][0]:
                continue
            if mapper.skipped(mapper.legacy(f"campaigns/{scope}/replay.json")):
                continue
        if scope in partial and (family in ("history_knowledge", CHANGE_JOURNAL, CAMPAIGN_FACTS, COMMITMENTS, REPLAY)
                                 or family in CHRONICLE_FILES or family in RELATIONSHIP_FILES.values()):
            mapper.unresolved(legacy, "whole_file_excluded_by_selection")
            continue
        if scope in partial and family == "response_snapshot":
            if "/".join(rest[1:]) not in snapshot_members.get(scope, ()):
                continue
        try:
            data = mapper.read(path)
        except TooLarge:
            if family in ROLL_FILES.values() and rest[0] in ROLL_FILES:
                from ._map import ImportRefused
                raise ImportRefused("The V1 roll or proposal file exceeds the response verification limit.",
                                    "state_witness_too_large") from None
            if family not in STORY_FILES.values():
                raise
            mapper.unresolved(legacy, "story_file_too_large")
            continue
        digest = hashlib.sha256(data).hexdigest()
        if len(data) != row["size"] or digest != row["sha256"]:
            mapper.unresolved(legacy, "instruction_source_changed")
            continue
        parent, members = None, ()
        status = "verified_original"
        if family in review_history.LIVE:
            try:
                data, projected = review_history.capture(family, data)
            except (ValueError, TypeError, RecursionError):
                mapper.unresolved(legacy, "review_history_withheld")
                continue
            if projected:
                parent, digest = digest, hashlib.sha256(data).hexdigest()
                members, status = review_history.MEMBERS, "selected_members"
        if root == "campaigns" and scope in partial and family in ("responses", "authors_notes", "roll_witness", "proposal_witness"):
            from ._instruction_members import subset
            actors = {a.extras["v1"]["ref"].replace("/", ":", 1) for a in campaigns[scope].actors}
            try:
                data, members = subset(family, data, identities[scope], scene_ids[scope], actors, scope in declined_cast)
            except (ValueError, TypeError, RecursionError):
                mapper.unresolved(legacy, "shared_members_unreadable")
                continue
            parent, digest = digest, hashlib.sha256(data).hexdigest()
            status = "selected_members"
            mapper.unresolved(legacy, "whole_file_excluded_by_selection")
            if family == "responses":
                snapshot_members[scope] = {p for pins in snapshot_paths(data).values() for p in pins}
        source = SourceFile(mapper.archive, dest, path, family, digest, len(data), parent, members)
        if family == "response_snapshot" and _DIGEST_FILE.fullmatch(rest[-1]).group(1) != digest:
            status = "snapshot_digest_mismatch"
            mapper.unresolved(legacy, status)
        mapper.out.instruction_files.append((source, data, status))


def snapshot_paths(data):
    """Get frozen inputs through a scene's own response ledger entries, including superseded resumes."""
    try:
        doc = json.loads(data)
    except (ValueError, RecursionError):
        return {}
    scenes = doc.get("scenes") if isinstance(doc, dict) else None
    paths = {}
    if not isinstance(scenes, dict):
        return paths
    for sid, scene in scenes.items():
        rows = scene.get("responses") if isinstance(scene, dict) else None
        if not isinstance(rows, dict):
            continue
        pins = paths.setdefault(sid, set())
        for rid, row in rows.items():
            if not isinstance(row, dict) or not _RESPONSE.fullmatch(rid) or row.get("id", rid) != rid:
                continue
            resumes = row.get("resume_snapshot_refs")
            refs = [row.get("snapshot_ref"), row.get("resume_snapshot_ref"), *(resumes if isinstance(resumes, list) else [])]
            for item in refs:
                if isinstance(item, str) and item.startswith(rid + "/") and _DIGEST_FILE.fullmatch(item[len(rid) + 1:]):
                    pins.add(item)
    return paths


def publish_files(plan, admitted):
    from .reference_data import LIBRARY, LIBRARY_KINDS
    from grimoire.migrate_v1._sampling import FAMILY as SAMPLER_PRESET
    from .scene_sampler_records import LIBRARY as SAMPLER_LIBRARY, preset_record

    campaign_scopes = {str(ScopeRef(cid)) for cid in admitted}
    for source, data, status in plan.desired.instruction_files:
        if source.scope.startswith("campaign:"):
            if source.scope not in campaign_scopes:
                continue
        elif source.scope == LIBRARY and source.family in LIBRARY_KINDS:
            pass
        elif (source.family != SAMPLER_PRESET or source.scope != SAMPLER_LIBRARY) and not plan._source_usable(source.scope):
            continue
        legacy = f"v1:{source.archive}:{source.path}"
        targets = []
        issue = "instruction_source_conflict"
        preset = preset_record(source, data, plan.owner) if source.family == SAMPLER_PRESET else None
        records = source.records(data, plan.owner)
        if preset is not None:
            records = (*records, preset)
        for record in records:
            path = "/".join(address_parts(record.address))
            if source.family in (TRACKER_FIELD_LAYER, TRACKER_INDEX, TRACKER_SNAPSHOT):
                try:
                    fits = plan.store.definition_fits(record.address)
                except (LibraryPathError, StoreError, OSError):
                    issue = "tracker_original_destination_unavailable"
                    break
                if not fits:
                    issue = "tracker_original_path_unstorable"
                    break
            rendered = plan._rendered(path, "instruction_source", legacy, record)
            if rendered is None:
                break
            target = plan._decide(path, "instruction_source", legacy, rendered, record, etag(rendered))
            targets.append(target)
            if target.outcome not in ("present", "write") or (
                    target.outcome == "present" and (path not in plan.receipts.written or target.etag != etag(rendered))):
                break
        else:
            for target in targets:
                plan._put(target)
            if source.family == "responses":
                plan.response_snapshots[source.scope] = snapshot_paths(data)
            if preset is not None:
                for names, reason in (("invalid_controls", "sampler_invalid_control"),
                                      ("unknown_controls", "sampler_unknown_control"),
                                      ("unknown_members", "sampler_unknown_member"),
                                      ("unrepresentable_controls", "sampler_unrepresentable_control")):
                    for name in preset.payload[names]:
                        plan._unresolve(legacy, reason, name)
            plan.instruction_mapping.append({"path": source.path, "scope": source.scope, "family": source.family,
                                  "ref": str(source.pin), "sha256": source.sha256, "size": source.size, "status": status,
                                  **({"native_sampler_preset": str(preset.address),
                                      "sampler_disposition": preset.payload["disposition"],
                                      "sampler_temperature": preset.payload["temperature_status"],
                                      "sampler_diagnostics": {key: list(preset.payload[key]) for key in
                                                              ("invalid_controls", "unknown_controls", "unknown_members",
                                                               "unrepresentable_controls") if preset.payload[key]}}
                                     if preset is not None else {}),
                                  **({"custody": "selected_members", "parent_sha256": source.parent_sha256,
                                      "members": list(map(list, source.members))} if source.parent_sha256 else {})})
            continue
        plan._unresolve(legacy, issue)
        for target in targets:
            if target.outcome == "write":
                plan.targets.pop(target.path)
