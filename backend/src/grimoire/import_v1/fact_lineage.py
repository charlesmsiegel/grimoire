"""Resolve fact lifetimes and supersession using only reviewed edition evidence."""
from __future__ import annotations

from .fact_records import compact


def advance(rows, observed, previous_rows, lifetimes, source, identity):
    """Start or continue proven lifetimes and prepare an atomic edition."""
    known = dict(lifetimes)
    for key, record in lifetimes.items():
        if key not in observed and not record["ended"]:
            known[key] = {**record, "ended": True}
    old = {row["id"]: row for row in previous_rows if "unrepresentable_id" not in row["problems"]}
    admitted = {}
    for row in rows:
        if not row["identity_ready"]:
            continue
        key = row["id"]
        prior = known.get(key)
        if prior and prior["ended"]:
            row["problems"].append("reused_fact_id")
            continue
        if prior is None:
            birth = {"path": source["path"], "sha256": source["sha256"]}
            incarnation = compact({**identity, "id": key, "first": birth})
            prior = known[key] = {"incarnation": incarnation, "first": birth, "ended": False}
        row["incarnation"] = prior["incarnation"]
        admitted[key] = row
    for key in observed - admitted.keys():
        if key in known and not known[key]["ended"]:
            known[key] = {**known[key], "last_edge": {"unverified": True}}
    _links(admitted, old, lifetimes, known)
    return rows, known


def _links(admitted, prior_rows, lifetimes, next_lifetimes):
    by_incarnation = {row["incarnation"]: row for row in admitted.values()}
    directions = {}
    for record in admitted.values():
        key = record["id"]
        pointer = record.get("superseded_by")
        malformed = "superseded_by" in record["problems"]
        if not pointer:
            last_edge = {"unverified": True} if malformed else {"pointer": "", "target": None}
            next_lifetimes[key] = {**next_lifetimes[key], "last_edge": last_edge}
            continue
        before = prior_rows.get(key)
        target = admitted.get(pointer)
        target_incarnation = target["incarnation"] if target else None
        last_edge = lifetimes.get(key, {}).get("last_edge")
        if last_edge is None and key in lifetimes:
            if before is None or not before.get("identity_ready"):
                last_edge = {"unverified": True}
            else:
                last_edge = {"pointer": before.get("superseded_by"), "target": before.get("edge_incarnation")}
        # Exact archive replay leaves the latest novel observation intact.
        if last_edge and (last_edge.get("unverified") or
                          last_edge["pointer"] == pointer and last_edge["target"] != target_incarnation):
            target_incarnation = None
        if malformed:
            target_incarnation = None
        last_edge = {"unverified": True} if malformed else {"pointer": pointer, "target": target_incarnation}
        next_lifetimes[key] = {**next_lifetimes[key], "last_edge": last_edge}
        record["edge_incarnation"] = target_incarnation
        if record["state"] != "retired":
            record["problems"].append("standing_pointer")
        elif target_incarnation is None or target_incarnation == record["incarnation"]:
            record["problems"].append("replacement_unverified")
        else:
            directions[record["incarnation"]] = target_incarnation
    loops = _cycles(directions)
    for source, target in directions.items():
        row = by_incarnation[source]
        if source in loops:
            row["problems"].append("replacement_cycle")
        else:
            row["replacement"] = {"id": by_incarnation[target]["id"], "incarnation": target}


def _cycles(directions):
    finished, loops = set(), set()
    for start in directions:
        positions = {}
        cursor = start
        while cursor in directions and cursor not in finished and cursor not in positions:
            positions[cursor] = len(positions)
            cursor = directions[cursor]
        if cursor in positions:
            loops.update(value for value, number in positions.items() if number >= positions[cursor])
        finished.update(positions)
    return loops
