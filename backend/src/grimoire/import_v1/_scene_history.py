"""Read V1 scene bytes before deciding which of the recorded actors can play."""
from __future__ import annotations

import json
import re
from collections.abc import Mapping

from grimoire.core.identity import ChatRef
from grimoire.migrate_v1 import decode_v1_text, parse_frontmatter, parse_posts, post_row
from grimoire.migrate_v1._scenes import RESERVED_LABELS, match_name
from grimoire.recovered_history import HistoricalAppearance, HistoricalPost, HistorySource, Presence, RecoveredChat, file_chat_id

from ._map import MARKER, Campaign, Scene, _Mapper, _display, _sha, chat_id_of

_SYNTHETIC = {"\u2063Roll": "roll", "\u2063Scene": "transition", "\u2063Note": "note"}


def pending_consumers(loss):
    family, path = loss.get("what"), loss.get("path", "")
    if family == "scene_steering":
        pending = "Imported reroll guidance is pending for end-of-scene review."
    elif family == "campaign_state" and path.rsplit("/", 1)[-1] == "authors_notes.json":
        pending = "Authored standing instructions are pending for prompt scope, placement and cadence."
    else:
        return loss
    return {**loss, "detail": " ".join(filter(None, (loss.get("detail"), pending)))}


def _verified(mapper, path, family):
    entry = mapper.entries.get(path, {})
    if (entry.get("kind"), entry.get("family"), entry.get("disposition")) != ("file", family, "interpreted"):
        raise ValueError("disallowed_source")
    data = mapper.read(path)
    if _sha(data) != entry.get("sha256") or len(data) != entry.get("size"):
        raise ValueError("source_digest_mismatch")
    return data


def appearance_ledger(mapper, campaign):
    path = f"{campaign['path']}/appearances.json"
    if path not in mapper.entries:
        return {}
    try:
        raw = json.loads(_verified(mapper, path, "ledger_appearances"))
        if isinstance(raw, dict):
            return raw
    except (ValueError, KeyError, RecursionError):
        pass
    return None


def _appearances(mapper, campaign, parent, sid, ledger):
    mapped = {a.extras["v1"]["ref"]: a.ref for a in campaign.actors}
    historical, cast, players, others = [], [], [], []
    uncertain_players = parent.get("semantics") != "resolved" or parent.get("world_status") != "resolved" or ledger is None
    incomplete = uncertain_players
    rows = {a["ref"]: a for a in parent["appearances"]}
    for ref, raw in (ledger or {}).items():
        if not isinstance(raw, Mapping):
            incomplete = uncertain_players = True
            continue
        scenes, presences = raw.get("scenes"), raw.get("presence", {})
        if not isinstance(scenes, list) or not isinstance(presences, dict):
            incomplete = uncertain_players = True
        member = isinstance(scenes, list) and sid in scenes
        present = isinstance(presences, dict) and sid in presences
        if not member and not present:
            continue
        row = rows.get(ref, {})
        role, version = row.get("role"), row.get("version")
        actor = mapper.campaign_actors[campaign.v1_id].get(ref, {})
        locked = next((v for v in actor.get("versions", ()) if v["id"] == version), None)
        intervals = []
        availability = "available"
        if present:
            try:
                if not isinstance(presences[sid], list):
                    raise ValueError
                intervals = [Presence(item["start"], item["end"]) for item in presences[sid]]
            except (KeyError, TypeError, ValueError):
                availability = "invalid_presence"
        if not row.get("valid"):
            availability = "invalid_appearance"
        elif (campaign.v1_id, ref) in mapper.declined_appearances or (
                locked and mapper.legacy(locked["path"]) in mapper.sel.skip):
            availability = "deselected"
        elif locked is None:
            availability = "missing_locked_version"
        elif locked.get("malformed") or ref not in mapped:
            availability = "locked_version_unavailable"
        # V1 serializes named player posts using scene membership. Attendance intervals
        # carry historical presence separately and cannot turn a later name match into a player.
        if member:
            if locked is not None and isinstance(locked.get("display_name"), str) and not locked.get("malformed"):
                (players if role == "player" else others).append(locked["display_name"])
                if role is None:
                    uncertain_players = True
            elif role in ("player", None):
                uncertain_players = True
        historical.append(HistoricalAppearance(ref, role, version, row.get("base"), member, tuple(intervals), availability))
        if member and availability == "available":
            cast.append(mapped[ref])
        if availability != "available" or not member:
            incomplete = True
    if sum(a.role == "player" for a in historical) > 1:
        incomplete = True
    return tuple(historical), cast, players, others, uncertain_players, incomplete


def _historical_posts(body, parsed, players, others, uncertain):
    # A comment may start in the preamble or enclose multiple V1 speaker markers.
    comments = iter(re.finditer(r"<!--.*?(?:-->|\Z)", body, flags=re.DOTALL))
    comment = next(comments, None)

    def visible(start, end):
        nonlocal comment
        while comment is not None and comment.end() <= start:
            comment = next(comments, None)
        parts = []
        while comment is not None and comment.start() < end:
            parts.append(body[start:max(start, comment.start())])
            start = max(start, comment.end())
            if start >= end:
                break
            comment = next(comments, None)
        parts.append(body[start:end])
        return "".join(parts)

    for post in parsed:
        start, end = post.marker_span
        public_marker = visible(start, end)
        text = visible(post.content_start, post.content_start + len(post.content))
        if public_marker != body[start:end]:
            # Preserve original ordinals for presence and variants; a hidden marker
            # cannot establish authorship for a visible tail after its comment.
            yield HistoricalPost(post.index, None, "", "unresolved", "comment", text, True)
        else:
            yield _historical_post(post, text, players, others, uncertain)


def _historical_post(post, visible, players, others, uncertain):
    label = post.speaker if post.speaker is not None else post.marker
    kind = _SYNTHETIC.get(label, "text")
    if kind != "text":
        role = "system"
    elif post.marker in RESERVED_LABELS:
        role = RESERVED_LABELS[post.marker]
    elif match_name(label, players) and not match_name(label, others):
        role = "user"
    else:
        low = label.strip().lower()
        ambiguous = any(n.lower() == low or (n.lower().startswith(low)
                        and not n.lower()[len(low):len(low) + 1].isalnum()) for n in players)
        role = "unresolved" if uncertain or ambiguous else "assistant"
    return HistoricalPost(post.index, post.post_id, label, role, kind, visible, post.excluded, post.speaker)


def map_scene(mapper: _Mapper, campaign: Campaign, parent, row, ledger, claims):
    path = row["path"]
    legacy = mapper.legacy(path)
    if mapper.skipped(legacy):
        return
    if path != f"campaigns/{campaign.v1_id}/scenes/{row['sid']}.md" or "/" in row["sid"]:
        mapper.unresolved(legacy, "scene_path_refused")
        return
    try:
        original = _verified(mapper, path, "scene")
        header, body = parse_frontmatter(decode_v1_text(original))
        source = HistorySource(mapper.archive, campaign.v1_id, path, _sha(original), len(original), row.get("identity"))
        if source.scene_id is not None and header.get("identity") != source.scene_id:
            raise ValueError("scene_identity_mismatch")
        parsed, _ = parse_posts(body, list(row.get("players", ())))
        keys = ("index", "speaker", "role", "synthetic", "post_id", "content_sha256")
        if [tuple(p.get(k) for k in keys) for p in row.get("posts", ())] != [
                tuple(post_row(p)[k] for k in keys) for p in parsed]:
            raise ValueError("posts_differ")
    except (ValueError, KeyError, OSError) as error:
        mapper.unresolved(legacy, "transcript_unverified", type(error).__name__)
        return
    appearances, cast, players, others, uncertain, incomplete = _appearances(mapper, campaign, parent, row["sid"], ledger)
    for appearance in appearances:
        if appearance.availability not in ("available", "deselected"):
            mapper.unresolved(legacy, "cast_not_imported", appearance.ref)
    players_here = [entry.ref for entry in appearances if entry.role == "player"]
    for additional in players_here[1:]:
        mapper.unresolved(legacy, "second_persona", additional)
    status = "complete"
    if not source.scene_id:
        status = "scene_no_identity"
    elif claims[source.scene_id] > 1:
        status = "scene_identity_duplicate"
    elif ledger is None or parent.get("semantics") != "resolved":
        status = "appearance_ledger_unreadable"
    elif incomplete:
        status = "cast_review_required"
    elif row.get("authorship") != "resolved":
        status = "scene_authorship_unresolved"
    if status in ("scene_no_identity", "scene_identity_duplicate"):
        chat_id = file_chat_id(legacy)
        mapper.unresolved(legacy, status, source.scene_id)
    else:
        chat_id = chat_id_of(campaign.legacy_id, source.scene_id)
    chat = ChatRef(campaign.campaign_id, chat_id)
    label = _display(row.get("title"), row["sid"])
    historical = tuple(_historical_posts(body, parsed, players, others, uncertain))
    if status == "complete" and any(p.role == "unresolved" and p.kind != "comment" for p in historical):
        status = "scene_authorship_unresolved"
    history = RecoveredChat(chat, label, source, appearances, status)
    keys = ("post_id", "index", "role", "speaker", "synthetic", "content_sha256")
    marker = {"legacy_id": legacy, "sha256": source.sha256, "sid": row["sid"], "identity": source.scene_id,
              "number": row.get("number"), "title": row.get("title"),
              "posts": [{key: p.get(key) for key in keys} for p in row.get("posts", ())]}
    times = [value for value in header.get("time_history", "").split(",") if value]
    dismissed = tuple(value for value in header.get("dismissed", "").split(",") if value)
    has_responses = (path[:-3] + ".alts.json" in mapper.entries or
                     f"campaigns/{campaign.v1_id}/responses.json" in mapper.entries)
    response_players = sorted(players) if has_responses and not uncertain else None
    stage_tokens = {post.index: post.stage_token for post in parsed if post.with_stage_token}
    stage_location = next((value for value in reversed(header.get("location_history", "").split(",")) if value), None)
    locations = [part for part in header.get("location_history", "").split(",") if part]
    if locations:
        marker["current_location"] = locations[-1]
    if campaign.mechanics_scan_depth != 8:
        marker["mechanics_scan_depth"] = campaign.mechanics_scan_depth
    campaign.scenes.append(Scene(chat, legacy, label, cast, {MARKER: marker}, history, historical, original,
                                 current_time=times[-1] if times else "", pcless=header.get("pcless") == "true",
                                 dismissed=dismissed,
                                 stage_tokens=stage_tokens, response_players=response_players,
                                 stage_location=stage_location, stage_players=tuple(row.get("players", ()))))
