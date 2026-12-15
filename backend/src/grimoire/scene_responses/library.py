"""Read source-qualified scene materials without consulting the V1 filesystem."""
from __future__ import annotations

import json
from collections import Counter
from collections.abc import Mapping

from grimoire.core.identity import ScopeRef, SourceRef
from grimoire.history_original import OriginalUnavailable, read_original
from grimoire.migrate_v1 import decode_v1_text, parse_frontmatter, parse_posts
from grimoire.migrate_v1._layout import TRACKER_INDEX, TRACKER_SNAPSHOT
from grimoire.recovered_history import page_set_gap, verified_page
from grimoire.scene_material import SourceFile, file_descriptors, read_file

from .legacy import resolve_runs
from .selection import apply_state, read_state


def pinned_files(store, history, record, owner):
    """Read a chat's immutable file coordinates without consulting a possibly newer receipt."""
    from grimoire.store import StoredDefinition
    result = {}
    scope = str(ScopeRef(history.ref.campaign_id))
    scope_record = store.read(ScopeRef(history.ref.campaign_id)).record
    if scope_record.owner != owner or record.owner != owner:
        raise OriginalUnavailable("the history and campaign must have the same owner")
    world = scope_record.payload.get("world")
    world_ref = world.get("source") if isinstance(world, Mapping) else None
    for raw in record.extra.get("response_files", ()):
        pin = SourceRef.parse(raw)
        stored = store.check_definition(pin)
        if (not isinstance(stored, StoredDefinition) or stored.envelope.owner != owner or
                pin.kind != "instruction-file" or pin.source != "import:" + history.source.archive_id):
            raise OriginalUnavailable("the original file is missing or has different ownership")
        file_descriptors(pin, stored.envelope)
        source = SourceFile(**stored.envelope.payload["source"])
        if source.family in (TRACKER_INDEX, TRACKER_SNAPSHOT):
            raise OriginalUnavailable("Tracker snapshots have a separate Director history.")
        if source.scope not in (scope, world_ref) or source.path in result:
            raise OriginalUnavailable("the original file has a different or ambiguous origin")
        result[source.path] = (pin, source)
    return result


def source_files(store, history, owner, record=None):
    if record is None:
        record = store.read(history.ref).record
    return {path: pin for path, (pin, _) in pinned_files(store, history, record, owner).items()}


def _json(store, files, path, owner):
    if path not in files:
        return {}
    try:
        value = json.loads(read_file(store, files[path], owner))
    except (UnicodeError, ValueError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def scene_posts(store, history, owner, players):
    raw = read_original(store, history.ref, history.source, owner)
    header, body = parse_frontmatter(decode_v1_text(raw))
    parsed, _ = parse_posts(body, players or [])
    historical = []
    physical = store.chat_transcript(history.ref)
    if physical.problems or page_set_gap(history, physical.records) is not None:
        raise OriginalUnavailable("response history has a missing or unexpected transcript page")
    for address, stored in sorted(physical.records.items(), key=lambda item: item[0].seq):
        try:
            page = verified_page(history, owner, address, stored.record, len(historical))
        except ValueError as error:
            raise OriginalUnavailable("response posts have different evidence") from error
        if page is not None:
            historical.extend(page.posts)
    if len(historical) != len(parsed):
        raise OriginalUnavailable("the canonical scene has no verified response membership")
    posts = []
    for row, post in zip(historical, parsed):
        if row.ordinal != post.index or (row.kind != "comment" and row.original_id != post.post_id):
            raise OriginalUnavailable("response parts differ from the historical page")
        evidence = {a.ref: any(span.start <= row.ordinal and (span.end is None or row.ordinal < span.end)
                               for span in a.presence) for a in history.appearances if a.presence}
        metadata = post.response if row.kind != "comment" else {}
        posts.append({**metadata, "speaker": post.speaker if row.kind != "comment" else None, "role": row.role,
                      "kind": row.kind, "label": row.label, "content": row.text, "ordinal": row.ordinal,
                      "stamp": row.stamp, "audience": evidence if row.kind != "comment" else {}})
    return header, posts


def load_choices(store, history, current, owner):
    from grimoire.import_v1.replay_safety import refusal

    refusal(store, current, history)
    files = source_files(store, history, owner, current.record)
    marker = current.record.payload.get("v1_import", {})
    players = current.record.extra.get("response_players", marker.get("response_players") if isinstance(marker, Mapping) else None)
    header, posts = scene_posts(store, history, owner, players)
    path = history.source.path
    sidecar = _json(store, files, path[:-3] + ".alts.json", owner)
    choices = {}
    if sidecar:
        legacy = resolve_runs(sidecar, posts, header.get("turn_sizes", ""), players or ())
        if legacy:
            if players is None:
                legacy["blocked"] = "historical_player_names_unverified"
            choices["legacy"] = legacy
    ledger = _json(store, files, path.rsplit("/scenes/", 1)[0] + "/responses.json", owner)
    scenes = ledger.get("scenes")
    scope = scenes.get(history.source.scene_id) if isinstance(scenes, dict) and history.source.scene_id else None
    if not isinstance(scope, dict) or not isinstance(scope.get("responses"), dict):
        return choices, apply_state(choices, posts, read_state(store, history, current.record))
    ids = Counter(p["post_id"] for p in posts if isinstance(p.get("post_id"), str))
    for rid, record in scope["responses"].items():
        if not isinstance(record, dict) or record.get("id", rid) != rid or not isinstance(record.get("variants"), list):
            continue
        members = [p for p in posts if p.get("response_id") == rid]
        variants = [v for v in record["variants"] if isinstance(v, dict) and isinstance(v.get("id"), str)
                    and isinstance(v.get("content"), str)]
        active = next((v for v in variants if v["id"] == record.get("active_variant")), None)
        text = "\n\n".join(p["content"] for p in members)
        edited = bool(active and members and active["content"].strip() != text.strip())
        block = "response_rounds_unverified" if scope.get("rounds_unverified") else None
        if not members:
            block = "response_not_published"
        elif any(p.get("post_id") and ids.get(p["post_id"], 0) != 1 for p in members):
            block = "ambiguous_post_id"
        elif len({v["id"] for v in variants}) != len(variants):
            block = "ambiguous_variant_id"
        elif any(p["role"] != "assistant" or p["kind"] != "text" for p in members):
            block = "response_authorship_unverified"
        for v in variants:
            if active is v and members and not edited:
                v["posts"] = [{k: p[k] for k in ("content", "post_id", "response_part", "scene_state_token",
                                "audience", "connection") if k in p} |
                              {"after_post_id": posts[p["ordinal"] - 1].get("post_id") if p["ordinal"] else None}
                              for p in members]
        owner_edit = None
        if edited:
            from grimoire.scene_instructions.records import digest
            owner_edit = {"id": "kept-" + digest([str(history.ref), history.source.sha256, rid, text])[:32],
                          "content": text, "posts": members, "status": "complete", "parent": active["id"],
                          "handoff": active.get("handoff"), "made_by": {"kind": "owner_edit"}}
        choices[rid] = {"current_edit": owner_edit, "id": rid, "kind": "response", "active": active["id"] if active and members and not edited else None,
                        "edited": edited, "variants": variants, "ordinals": [p["ordinal"] for p in members],
                        "blocked": block, "record": record, "rounds": scope.get("rounds", {})}
    return choices, apply_state(choices, posts, read_state(store, history, current.record))
