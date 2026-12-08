"""Native directory identity evidence for V1's inherited group display slots."""
from ._text import safe_id, split_list


def actor_tokens(value):
    if isinstance(value, str):
        for token in split_list(value):
            kind, _, aid = token.partition(":")
            if kind in ("characters", "pcs") and safe_id(aid) and aid.splitlines() == [aid]:
                yield token


def capture_groups(snap, campaign, groups):
    detached = {}
    for ref in campaign.detached:
        kind, _, aid = ref.partition("/")
        if kind in ("characters", "pcs"):
            detached.setdefault(kind, set()).add(aid)
    if not detached or not campaign.inherits:
        return None
    actors, pending, witnesses = {}, [], set()
    marker_dirs = {}

    def probe(root, kind, aid):
        parts = (*root, kind)
        raw = "/".join((*parts, aid))
        witnesses.add(raw)
        status, canonical = snap.actor_directory(parts, aid)
        if canonical:
            witnesses.add(canonical)
        return status, canonical

    def resolve(token):
        kind, _, aid = token.partition(":")
        if aid in detached[kind]:
            return "detached"
        local = ("campaigns", campaign.id)
        world = ("worlds", campaign.world)
        side, directory = probe(local, kind, aid)
        if side == "pending":
            return "pending"
        roots = [local, world]
        if directory:
            header = directory + ("/character.md" if kind == "characters" else "/pc.md")
            witnesses.add(header)
            if header in snap.entries:
                if not snap.is_file(header):
                    return "pending"
                roots = [local]
        uncertain = False
        for root in roots:
            side, directory = probe(root, kind, aid)
            if side == "absent":
                continue
            if side == "pending":
                uncertain = True
                continue
            key = root, kind
            if key not in marker_dirs:
                probes = [probe(root, kind, other) for other in sorted(detached[kind])]
                marker_dirs[key] = ({path for state, path in probes if state == "present"},
                                    any(state == "pending" for state, _ in probes))
            directories, unknown = marker_dirs[key]
            if directory in directories:
                return "detached"
            uncertain |= unknown
        return "pending" if uncertain else "distinct"

    for group in groups:
        leader = next(actor_tokens(group.meta.get("leader")), None)
        members = dict.fromkeys(actor_tokens(group.meta.get("members")))
        slots = ([("leader", leader)] if leader else []) + [("members", token) for token in members]
        for field, token in slots:
            if token.partition(":")[0] not in detached:
                continue
            witnesses.add(group.path)
            if token not in actors:
                actors[token] = resolve(token)
            if actors[token] == "pending":
                pending.append([group.path, field, token])
    if actors:
        return {"actors": actors, "pending": sorted(pending), "witnesses": sorted(witnesses)}
    return None
