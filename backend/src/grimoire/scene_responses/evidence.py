"""The tagged tracker coordinates of the active, source-proven transcript."""
from __future__ import annotations

import re
from collections.abc import Mapping

_V1_ID = re.compile(r"[0-9a-f]{32}")


def _id(value):
    return isinstance(value, str) and _V1_ID.fullmatch(value) is not None


def tracker_keys(groups, posts):
    """Return sorted (final index, V1 key) rows and each tracked part's owning key.

    A tracker reader still verifies its own portable index and body, source
    actor and content proofs, and status. An excluded post keeps its historic key but
    cannot supply a visible snapshot in the current walk.
    """
    ordered, owners, parts = [], {}, {}
    for index, post in enumerate(posts):
        if post.get("kind") != "text" or post.get("role") == "unresolved":
            continue
        rid = post.get("response_id")
        if _id(rid):
            parts.setdefault(rid, []).append(index)
        elif post.get("role") == "user" and _id(post.get("post_id")):
            key = "p-" + post["post_id"]
            ordered.append((index, key))
            owners[index] = key
    for rid, indices in parts.items():
        group = groups.get(rid, {})
        active = group.get("active")
        if group.get("blocked") or not _id(active):
            continue
        key = "r-" + rid + "-" + active
        ordered.append((indices[-1], key))
        owners.update(dict.fromkeys(indices, key))
    return sorted(ordered), owners


def source_part(groups, row, scene_sha256):
    """Exact imported response coordinates for an already authorized active-story post."""
    rid, pid = row.get("response_id"), row.get("post_id")
    if not _id(rid) or not _id(pid):
        return None
    group = groups.get(rid, {})
    active = group.get("active")
    if not _id(active) or group.get("blocked") or group.get("edited"):
        return None
    candidate = next((v for v in group.get("record", {}).get("variants", ())
                      if isinstance(v, Mapping) and v.get("id") == active and v.get("status") == "complete"), None)
    if candidate is None:
        return None
    parts = candidate.get("posts") or [candidate]
    part_id = row.get("response_part") or ""
    matches = [p for p in parts if isinstance(p, Mapping) and p.get("post_id") == pid
               and (p.get("response_part") or "") == part_id]
    if len(matches) != 1:
        return None
    return {"scene_sha256":scene_sha256,"response_id":rid,"variant":active,
            "post_id":pid,"response_part":part_id}
