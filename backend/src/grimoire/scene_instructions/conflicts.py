"""An authenticated owner sees both source-qualified edits before resolving a field head."""
from __future__ import annotations

from grimoire.peersync import AuthenticationFailed, NotPaired, resolve_conflict
from grimoire.store.envelope import parse_source
from grimoire.store.jsonfmt import etag, parse_strict
from grimoire.store.layout import manifest_parts
from grimoire.sync import device_of
from grimoire.sync.turns import open_conflicts
from .records import InstructionRefused, digest, revision_value


def inspect(store, field, owner):
    path = "/".join(manifest_parts(field.ref.source))
    conflict, complete = open_conflicts(store, path, (path,), require_kept=True)
    if not complete:
        raise InstructionRefused("instruction_conflict_unreadable", "A retained version of this edit is unavailable.")
    if path not in conflict:
        raise InstructionRefused("changed", "The instruction no longer has this conflict.")
    mine = store.read_exact(path)
    versions = []
    for raw in (mine, *conflict[path]):
        if raw is None:
            versions.append({"etag": None, "value": None})
            continue
        manifest, _ = parse_source(parse_strict(raw))
        value = revision_value(store, field, owner, manifest)
        versions.append({"etag": etag(raw), "value": value})
    if len(versions) == 1:
        versions.append({"etag": None, "value": None})
    tags = [v["etag"] for v in versions]
    return {"versions": versions, "mine": tags[0], "expected": digest([path, tags])}


def resolve(api, field, args):
    path = "/".join(manifest_parts(field.ref.source))
    return resolve_versions(api, args, path, lambda: inspect(api.store, field, api.owner))


def resolve_versions(api, args, path, read_view):
    peer = args.get("peer")
    if not isinstance(peer, str) or peer not in api.peers:
        raise InstructionRefused("unknown_peer", "Choose a configured paired device.")
    with api.store.read_pass():
        view = read_view()
        if not view or not view.get("versions"):
            raise InstructionRefused("changed", "The reviewed conflict is unavailable.")
        tags = [row["etag"] for row in view["versions"]]
        chosen = args.get("keep")
        if (args.get("expected") != view["expected"] or "keep" not in args or chosen not in tags):
            raise InstructionRefused("changed", "The competing edits changed. Read them again.")
        if len(tags) != 2:
            raise InstructionRefused("multiple_peers", "Resolve this edit from the device holding a single opposing version.")
        expected = {device_of(api.store):tags[0], peer:tags[1]}
    try:
        result = resolve_conflict(api.store, api.authority, peer, api.peers[peer], path, chosen, expected,
                                  timeout=api.transfer_timeout)
    except (NotPaired, AuthenticationFailed) as error:
        raise InstructionRefused("unauthenticated", "The paired device could not be authenticated.") from error
    return {"status": result.status, "reason": result.reason, "peer": peer}
