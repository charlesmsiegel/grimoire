"""Read existing V1 roll witnesses without affecting live resolution or Replay."""
from __future__ import annotations

import json
import random
from collections import Counter
from collections.abc import Mapping

from grimoire.mechanics.v1 import dice

ROLL, PROPOSAL = "roll_witness", "proposal_witness"
LIVE = {ROLL: "resume_campaign_rolls", PROPOSAL: "review_campaign_proposals"}
STATES = ("pending", "resolving", "resolved", "declined", "narrated", "superseded")
FILTERS = {"rolls": ("match", "mismatch", "unavailable"), "proposals": (*STATES, "unavailable")}
MAX_RECORDS = 100_000
MAX_ISSUES = 100


def parse(data):
    from .continuity import DecisionObject

    remaining = 500_000

    def bounded_object(pairs):
        nonlocal remaining
        remaining -= 1
        if remaining < 0:
            raise ValueError("History exceeds the object limit")
        return DecisionObject(pairs)

    return json.loads(data.decode("utf-8"), object_pairs_hook=bounded_object)


def whole(row):
    return (row.get("status") == "verified_original" and not row.get("custody") and not row.get("response_only")
            and not row.get("parent_sha256") and not row.get("members"))


def approved_editions(store, owner, archive, campaign, scope, head, candidates):
    """Older writers recorded whole response witnesses even on appearance skips.

    Qualify each pin against the selection of the run that first or later
    authorized it. A cumulative mapping alone cannot prove that selection.
    """
    from ._receipts import archived_receipts

    prefix = f"v1:{archive}:campaigns/{campaign}/"
    approved = {}

    def collect(receipt):
        selected = receipt.get("selection")
        mapping = receipt.get("run_mapping")
        if not isinstance(selected, Mapping) or not isinstance(mapping, Mapping):
            return
        skipped = selected.get("skip")
        campaigns = selected.get("campaigns")
        mapped = mapping.get("campaigns")
        sources = mapping.get("instruction_sources")
        if (not isinstance(skipped, (list, tuple)) or not all(isinstance(s, str) for s in skipped)
                or prefix + "appearances.json" in skipped or prefix + "campaign.md" in skipped
                or not isinstance(campaigns, Mapping) or campaigns.get(campaign) != scope.campaign_id
                or not isinstance(mapped, (list, tuple)) or not isinstance(sources, (list, tuple))
                or not any(row.get("legacy_id") == prefix + "campaign.md" and row.get("campaign_id") == scope.campaign_id
                           for row in mapped if isinstance(row, Mapping))):
            return
        for row in sources:
            if not isinstance(row, Mapping) or not isinstance(row.get("ref"), str):
                continue
            pin = row.get("ref")
            source = candidates.get(pin)
            if (source and whole(row) and f"v1:{archive}:{source.path}" not in skipped
                    and prefix + source.path.rsplit("/", 1)[-1].lower() not in skipped
                    and (row.get("scope"), row.get("path"), row.get("family"), row.get("sha256"), row.get("size"))
                    == (source.scope, source.path, source.family, source.sha256, source.size)):
                approved[pin] = source

    collect(head)
    if len(approved) < len(candidates):
        for earlier, is_current in archived_receipts(store, archive, owner):
            if not is_current:
                collect(earlier)
            if len(approved) == len(candidates):
                break
    return approved


def _duplicates(item):
    if isinstance(item, dict):
        return bool(item.duplicates) or any(_duplicates(v) for v in item.values())
    return isinstance(item, list) and any(_duplicates(v) for v in item)


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _fields(entry, keys):
    return all(entry.get(k) is None or isinstance(entry[k], str) for k in keys)


def _compute(result):
    if (not isinstance(result, dict) or not {"notation", "seed", "dice", "modifier", "pool_target",
            "vs", "total", "successes", "outcome"} <= result.keys()):
        return None
    seed, notation = result.get("seed"), result.get("notation")
    if type(seed) is not int or abs(seed) >= 2**53 or not _text(notation) or len(notation) > 500:
        return None
    rng = random.Random(seed)
    try:
        faces = result["dice"]
        count = dice.parse(notation)["count"]
        if (not isinstance(faces, list) or not count <= len(faces) <= count + dice.MAX_EXPLOSIONS
                or any(not isinstance(d, dict) or type(d.get("kept")) is not bool or type(d.get("value")) is not int
                       or not isinstance(d.get("rolls"), list) or not d["rolls"]
                       or any(type(v) is not int for v in d["rolls"]) for d in faces)):
            return None
        return {**dice.resolve(notation.strip(), lambda sides: rng.randint(1, sides)), "seed": seed}
    except dice.DiceError:
        return None


def _matches(result, replay):
    # A bool in a saved numeric slot must never compare equal to an integer.
    return replay is not None and json.dumps(replay, sort_keys=True) == json.dumps(result, sort_keys=True)


def _replay(row, entry):
    if not _fields(entry, ("label", "scene", "proposal", "tier")) or not _text(entry.get("ts")):
        return
    row.update(label=entry.get("label"), scene=entry.get("scene"), when=entry["ts"],
               proposal=entry.get("proposal"), tier=entry.get("tier"))
    result = entry.get("result")
    replay = _compute(result)
    if replay is None:
        return
    row.update(notation=result["notation"], seed=str(result["seed"]))
    if _matches(result, replay):
        row["status"] = "match"
    else:
        row["status"] = "mismatch"


def display_page(rows):
    """Only materialize the extra dice details for the requested page."""
    for row in rows:
        if row["status"] == "mismatch":
            replay = _compute(json.loads(row["record"])["result"])
            row["recomputed"] = json.dumps(replay, indent=2)


def _decision(row, entry):
    status = entry.get("status")
    if (not _text(row["scene"]) or status not in STATES or not _text(entry.get("created"))
            or not isinstance(entry.get("payload"), dict)
            or any(type(entry[k]) is not int or entry[k] < 0 for k in ("post", "narration_intent") if k in entry)):
        return
    resolution = entry.get("resolution")
    if resolution is not None:
        if (status not in ("resolved", "narrated", "superseded") or not isinstance(resolution, dict)
                or "roll_id" in resolution and not _text(resolution["roll_id"])
                or "line_intent" in resolution and (type(resolution["line_intent"]) is not int
                                                     or resolution["line_intent"] < 0)):
            return
        result = resolution.get("result")
        if not _matches(result, _compute(result)):
            return
    elif status == "resolved":
        return
    row.update(status=status, when=entry["created"], post=str(entry["post"]) if "post" in entry else "",
               intent=str(entry["narration_intent"]) if "narration_intent" in entry else "",
               payload=json.dumps(entry["payload"], ensure_ascii=False),
               resolution=json.dumps(resolution, ensure_ascii=False) if resolution is not None else "")


def project(family, doc):
    rolls = family == ROLL
    if not isinstance(doc, list if rolls else dict):
        raise ValueError("Wrong historical ledger shape")
    if len(doc) > MAX_RECORDS:
        raise ValueError("History exceeds the display limit")
    records = enumerate(doc) if rolls else doc.items()
    ids = Counter(r["id"] for r in (doc if rolls else doc.values()) if isinstance(r, dict) and _text(r.get("id")))
    rows, issues = [], []
    omitted = 0
    for pos, (key, record) in enumerate(records, 1):
        try:
            if not isinstance(record, dict) or (not rolls and key in doc.duplicates):
                raise ValueError
            detail = json.dumps(record, ensure_ascii=False, allow_nan=False)
            detail.encode()
            if not rolls:
                key.encode()
            ident = record.get("id")
            row = {"id": ident if _text(ident) else "", "position": pos, "status": "unavailable",
                   "record": detail, "scene": None if rolls else key}
            if _text(ident) and ids[ident] == 1 and not _duplicates(record):
                if rolls:
                    _replay(row, record)
                else:
                    _decision(row, record)
            rows.append(row)
            if row["status"] not in ("unavailable", "mismatch"):
                continue
        except (ValueError, RecursionError):
            pass
        if len(issues) < MAX_ISSUES:
            issues.append(f"record {pos}")
        else:
            omitted += 1
    if omitted:
        issues.append(f"{omitted} more records")
    if rolls:
        rows.reverse()
    return rows, issues
