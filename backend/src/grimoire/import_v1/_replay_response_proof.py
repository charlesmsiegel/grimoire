"""Qualify accepted Replay slots with the raw released response ledger."""
import re
from collections import Counter
from collections.abc import Mapping
from itertools import chain

from grimoire.core.identity import ScopeRef
from grimoire.migrate_v1._scenes import SYNTHETIC_PREFIX, post_address
from grimoire.store.jsonfmt import MAX_FILE_BYTES, parse_segments


SPLIT_GROUPS = "v1-replay-response-groups/2"
WITNESS_NAMES = {
    "responses": "responses.json",
    "proposal_witness": "proposals.json",
    "roll_witness": "rolls.json",
}
_PROPOSAL_ID = re.compile(r"pr-[0-9a-f]{32}")


def response_files(plan, campaign):
    scope = str(ScopeRef(campaign.campaign_id))
    pins = {row["ref"] for row in plan.instruction_mapping
            if row["scope"] == scope and row["status"] == "verified_original"
            and row["family"] in WITNESS_NAMES
            and row["path"] == f"campaigns/{campaign.v1_id}/{WITNESS_NAMES[row['family']]}"}
    return {source.family: (source, data) for source, data, _ in plan.desired.instruction_files
            if str(source.pin) in pins}


def _json(data, *, array=False):
    chunks = (data[i:i + MAX_FILE_BYTES] for i in range(0, len(data), MAX_FILE_BYTES))
    return parse_segments(chain((b'{"rolls":',), chunks, (b"}",)))["rolls"] if array else parse_segments(chunks)


def knowledge_parts(data, source, original, accepted):
    """Read selected parts from the exact response file already qualified against this Replay prefix."""
    from grimoire.scene_responses.evidence import source_part

    records = _json(data)["scenes"][source.scene_id]["responses"]
    parts = {}
    for post in original[:accepted]:
        rid = post.response.get("response_id")
        if not isinstance(rid, str) or post.excluded or post.response.get("legacy_unkeyed"):
            continue
        record = records.get(rid)
        if not isinstance(record, Mapping) or record.get("id") != rid or record.get("status") != "complete":
            continue
        row = {"response_id": rid, "post_id": post.post_id, "response_part": post.response.get("response_part")}
        part = source_part({rid: {"record": record, "active": record.get("active_variant")}}, row, source.sha256)
        if part is not None:
            parts[post.index] = part, record.get("actor_ref"), post.content
    return parts


def accepted_responses(scene, posts, mark, campaign, mapper, files):
    """Verify every tagged response in the visible prefix, including pre-cut history."""
    members = {}
    for post in posts:
        if post.index < mark and any(key.startswith("response_") for key in post.response):
            rid = post_address(post.response.get("response_id"))
            if rid is None:
                return None
            members.setdefault(rid, [])
    if not members:
        return {}
    try:
        source, data = files["responses"]
        ledger = _json(data)
        lifetime = ledger["scenes"][scene.history.source.scene_id]
        if lifetime.get("rounds_unverified"):
            return None
        responses, rounds = lifetime["responses"], lifetime["rounds"]
        appearances = {a.ref: a for a in scene.history.appearances if a.role != "player" and
                       a.availability == "available" and a.member}
        actor_rows = mapper.campaign_actors[campaign.v1_id]
        ids = Counter(post.post_id for post in posts if post.post_id is not None)
        for post in posts:
            rid = post.response.get("response_id")
            if isinstance(rid, str) and rid in members:
                members[rid].append(post)
        links = []
        continuations = []
        dependencies = {}
        proposal = None
        rolls = None
        for rid, slots in members.items():
            record = responses[rid]
            approved = _variant(record, rounds, rid, appearances, actor_rows)
            if approved is None or slots[-1].index >= mark:
                return None
            variant, witness = approved
            labels = _matches_slots(posts, scene.historical_posts, record, variant, slots, ids)
            if labels is None:
                return None
            if labels == ("",):
                continue
            after = slots[-1].index
            before = slots[0].index if len(slots) == 2 else None
            if labels == ("before", "after"):
                if before + 1 != after:
                    return None
                links.append([before, after])
                continue
            pid = labels[-1]
            if not _proposal_id(pid, witness, record["actor_ref"]):
                return None
            sid = scene.extras["v1_import"]["sid"]
            if proposal is None:
                attachment, raw = files["proposal_witness"]
                proposal = _json(raw)[sid]
                dependencies[attachment.family] = _pin(attachment)
            resolution = proposal["resolution"]
            roll = after - 1 if resolution is not None else None
            start = before if before is not None else roll if roll is not None else after
            if not _narrated_proposal(proposal, witness, pid, start, after, scene.historical_posts):
                return None
            if before is not None and after - before != (1 if roll is None else 2):
                return None
            if roll is not None:
                if roll < 0:
                    return None
                if rolls is None:
                    attachment, raw = files["roll_witness"]
                    rolls = _json(raw, array=True)
                    dependencies[attachment.family] = _pin(attachment)
                if not _verified_roll(resolution, rolls, pid, sid, posts[roll]):
                    return None
            if before is None:
                continuations.append([after, roll])
            else:
                links.append([before, after])
        return {**_pin(source), "format": SPLIT_GROUPS, "splits": sorted(links),
                "continuations": sorted(continuations), "dependencies": dependencies}
    except (KeyError, AttributeError, TypeError, ValueError, RecursionError):
        return None


def _variant(record, rounds, rid, appearances, actor_rows):
    actor = record["actor_ref"]
    base, sep, identity = actor.partition(":")
    ref = f"{base}/{identity}"
    appearance = appearances.get(ref)
    if not sep or appearance is None or record["id"] != rid or record["status"] != "complete":
        return None
    actor_row = actor_rows[ref]
    name = next((version["display_name"] for version in actor_row["versions"]
                 if version["id"] == appearance.version and not version.get("malformed")), None)
    if name is None or record["speaker"] != name:
        return None
    round_id = record["round_id"]
    witness = rounds[round_id]
    if witness["id"] != round_id or witness["status"] != "complete":
        return None
    used = witness.get("used", ())
    if (not isinstance(used, tuple) or
            actor not in used and (witness.get("actor_ref"), witness.get("pending_response")) != (actor, rid)):
        return None
    variants = record["variants"]
    variant_ids = [row["id"] for row in variants]
    if len(set(variant_ids)) != len(variant_ids):
        return None
    variant = next((row for row in variants
                    if row["id"] == record["active_variant"] and row["status"] == "complete"), None)
    return (variant, witness) if variant is not None else None


def _matches_slots(posts, historical, record, variant, slots, ids):
    stored = variant.get("posts")
    if not isinstance(stored, tuple) or len(stored) != len(slots):
        return None
    labels = tuple(row.get("response_part") or "" for row in stored)
    if (labels not in (("",), ("before", "after")) and
            not (labels and labels[:-1] in ((), ("",)) and isinstance(labels[-1], str)
                 and _PROPOSAL_ID.fullmatch(labels[-1]))):
        return None
    if variant["content"] != "\n\n".join(slot.content for slot in slots) or (variant.get("part") or "") != labels[-1]:
        return None
    variants = {row["id"]: row for row in record["variants"]}
    for slot, part, label in zip(slots, stored, labels, strict=True):
        prior_id = posts[slot.index - 1].post_id if slot.index else None
        physical = historical[slot.index]
        if (not isinstance(part, Mapping) or slot.role != "assistant" or slot.synthetic or
                physical.kind != "text" or physical.role != "assistant" or slot.speaker != record["speaker"] or
                physical.original_id != slot.post_id or not slot.post_id or ids[slot.post_id] != 1 or
                part["post_id"] != slot.post_id or part["content"] != slot.content or
                part.get("after_post_id") != prior_id or label != (slot.response.get("response_part") or "") or
                slot.response.get("response_status") != "complete" or
                part.get("scene_state_token") != slot.response.get("scene_state_token") or
                bool(part.get("legacy_unkeyed")) != bool(slot.response.get("legacy_unkeyed"))):
            return None
        thinking = slot.response.get("response_thinking")
        if thinking is not None:
            pointed = variants[thinking]
            if (not pointed.get("reasoning") or pointed.get("post_id") != slot.post_id or
                    (pointed.get("part") or "") != label or pointed.get("part_content") != slot.content):
                return None
    return labels


def _pin(source):
    return {"pin": str(source.pin), "sha256": source.sha256}


def _proposal_id(pid, witness, speaker):
    return witness.get("proposal_id") == pid and speaker in witness.get("used", ())


def _narrated_proposal(proposal, witness, pid, first, ordinal, historical):
    post = proposal.get("post")
    if (proposal["id"] != pid or proposal["status"] != "narrated"
            or type(witness.get("post")) is not type(post) or witness.get("post") != post
            or type(proposal["narration_intent"]) is not int or proposal["narration_intent"] != ordinal):
        return False
    if post is None:
        return True
    if type(post) is not int or not 0 <= post < first:
        return False
    origin = historical[post]
    return origin.ordinal == post and origin.kind == "text" and origin.role == "user" and not origin.excluded


def _verified_roll(resolution, rolls, pid, scene, line):
    marker = SYNTHETIC_PREFIX + "Roll"
    if (line.marker != marker or line.speaker != marker or line.role != "assistant" or line.excluded
            or line.response.get("response_id") is not None or type(resolution["line_intent"]) is not int
            or resolution["line_intent"] != line.index):
        return False
    if not isinstance(rolls, tuple):
        return False
    roll_id = resolution["roll_id"]
    candidates = [row for row in rolls if row.get("proposal") == pid or row.get("id") == roll_id]
    if len(candidates) != 1:
        return False
    roll = candidates[0]
    actor, check = resolution["actor_label"], resolution["check_label"]
    if not isinstance(actor, str) or not isinstance(check, str):
        return False
    label = f"{actor} — {check}"
    result, tier = resolution["result"], resolution.get("tier")
    return (roll["id"] == roll_id and roll["scene"] == scene and roll["proposal"] == pid
            and roll["label"] == label and roll.get("tier") == tier and roll["result"] == result
            and line.content == _roll_line(label, resolution.get("difficulty"), tier, result))


def _roll_line(label, difficulty, tier, result):
    """Render the saved V1 result for identification without drawing or applying a roll."""
    faces = []
    for die in result["dice"]:
        if (type(die["value"]) is not int or type(die["kept"]) is not bool
                or not isinstance(die["rolls"], tuple) or not die["rolls"]):
            return None
        face = str(die["value"]) + ("!" if len(die["rolls"]) > 1 else "")
        faces.append(face if die["kept"] else f"~~{face}~~")
    head = f"🎲 **{label}"
    if difficulty is not None:
        head += f" (diff {difficulty})"
    segment = "[" + ", ".join(faces) + "]"
    successes = result["successes"]
    if successes is not None:
        suffix = "" if successes == 1 else "es"
        segment += f" — **{successes} success{suffix}**"
    else:
        modifier = result["modifier"]
        if modifier:
            segment += f" {'+' if modifier > 0 else '−'} {abs(modifier)}"
        segment += f" = **{result['total']}**"
        if result["vs"] is not None:
            segment += f" vs {result['vs']} — **{result['outcome']}**"
    return f"{head}:** {segment}" + (f" · *{tier}*" if tier else "")
