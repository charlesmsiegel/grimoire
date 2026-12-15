"""Owner-facing native response inspection. Public story projections never walk the private ledger."""
from __future__ import annotations

from grimoire.history_original import OriginalUnavailable
import json

from grimoire.scene_responses.library import load_choices, scene_posts, source_files
from grimoire.scene_responses.projections import visible_candidate
from grimoire.scene_responses.rewrites import originals
from grimoire.chats.schemas import base_schema
from grimoire.scene_responses.selection import ChoiceRefused, invalidation, put_state, read_state, revised_variant
from grimoire.scene_material import read_file
from grimoire.import_v1._history_publish import local_state
from grimoire.store.layout import address_parts
from grimoire.sync.turns import open_conflicts
from . import recovered
from .errors import ApiRefused


def _read(api, args):
    chat, history, current = recovered._required(api, args)
    try:
        choices, posts = load_choices(api.store, history, current, api.owner)
    except ChoiceRefused as error:
        raise ApiRefused(error.reason, str(error)) from error
    except OriginalUnavailable as error:
        raise ApiRefused("response_evidence_unavailable", str(error)) from error
    return chat, current, choices, posts


def listing(api, args):
    with api.store.read_pass():
        chat, current, choices, _ = _read(api, args)
        _, history, _ = recovered._required(api, args)
        impacts = read_state(api.store, history, current.record)["invalidation"]
        from .response_conflicts import inspect
        conflict = inspect(api, chat, history, current)
        return {"chat": str(chat), "expected": current.etag, "invalidation": impacts, "conflict":conflict,
                "groups": [{"id": group["id"], "kind": group["kind"], "count": len(group["variants"]),
                            "active": group["active"], "blocked": group.get("blocked")} for group in choices.values()]}


def _current_variant(group):
    if group.get("edited"):
        return group.get("record", {}).get("active_variant")
    return group["active"]


def compare(api, args):
    with api.store.read_pass():
        _, current, choices, posts = _read(api, args)
        _, history, _ = recovered._required(api, args)
        key = args.get("group")
        if not isinstance(key, str) or key not in choices:
            raise ApiRefused("response_not_found", "The requested response does not belong to this chat.")
        group = choices[key]
        from grimoire.scene_responses.regex import Rules
        rules = Rules(api.store, history, current.record, api.owner) if current.record.extra.get("response_rules") else None
        return {k: v for k, v in {**group, "expected": current.etag,
                                  "current_edit": (visible_candidate(group["current_edit"], rules=rules,
                                                   ordinals=group["ordinals"], total=len(posts)) if group.get("edited") else None),
                                  "restores": [r for r in originals(api.store,history,api.owner,group,posts)
                                               if "<!--" not in r["original"] and "-->" not in r["original"]],
                                  "variants": [{**visible_candidate(v, rules=rules, ordinals=group["ordinals"], total=len(posts)),
                                                "can_retire": not group.get("blocked") and v["id"] != _current_variant(group)}
                                               for v in group["variants"]]}.items() if k not in ("record", "rounds")}


def _witnesses(api, history):
    files = source_files(api.store, history, api.owner)
    root, _, filename = history.source.path.rpartition("/scenes/")
    sid = filename[:-3]
    witnesses = {}
    for name, expected in (("rolls.json", list), ("proposals.json", dict)):
        pin = files.get(root + "/" + name)
        try:
            value = json.loads(read_file(api.store, pin, api.owner)) if pin else expected()
            if not isinstance(value, expected):
                raise ValueError
            witnesses[name] = value
        except (ValueError, TypeError, RecursionError) as error:
            raise ApiRefused("state_witness_unverified", "The mechanical or provisional boundary could not be verified.") from error
    return (any(isinstance(r, dict) and r.get("scene") == sid for r in witnesses["rolls.json"]),
            witnesses["proposals.json"].get(sid))


def _writable(api, chat):
    path = "/".join(address_parts(chat))
    conflicts, complete = open_conflicts(api.store, path.rsplit("/", 1)[0], [path])
    if not complete or path in conflicts:
        raise ApiRefused("response_conflict", "Resolve the conflicting scene versions before editing.")


def _dependencies(api, history, group, posts, args):
    rolls, proposal = _witnesses(api, history)
    first = min(group["ordinals"], default=group.get("anchor", len(posts)))
    if (group.get("record", {}).get("mechanically_locked") or
            rolls and not any(p["kind"] == "roll" for p in posts) or
            any(p["kind"] == "roll" for p in posts[first:])):
        raise ApiRefused("applied_mechanics", "Applied mechanics depend on this response.")
    rounds = group.get("rounds", {})
    open_rounds = [rid for rid, row in rounds.items() if isinstance(row, dict)
                   and row.get("status") in ("pending", "incomplete", "paused")] if isinstance(rounds, dict) else []
    pending = isinstance(proposal, dict) and proposal.get("status") in ("pending", "resolving", "resolved", "declined")
    if (open_rounds or pending) and args.get("supersede") is not True:
        raise ApiRefused("provisional_work", "Review and supersede the pending round or roll proposal.")
    return first, open_rounds, pending, proposal


def _edit(api, args, operation):
    try:
        with api.store.lock:
            chat, current, groups, posts = _read(api, args)
            _, history, _ = recovered._required(api, args)
            if current.record.schema == base_schema(current.record.schema):
                raise ApiRefused("response_upgrade_required", "Review the source-backed upgrade before editing these replies.")
            if args.get("expected") != current.etag:
                raise ApiRefused("changed", "The scene changed. Reopen its response choices.")
            key, vid = args.get("group"), args.get("variant")
            group = groups.get(key) if isinstance(key, str) else None
            variant = next((v for v in group["variants"] if v["id"] == vid), None) if group else None
            if variant is None:
                raise ApiRefused("response_not_found", "The selected candidate is unavailable.")
            if group.get("blocked"):
                raise ApiRefused(group["blocked"], "The original response ownership could not be verified.")
            _writable(api, chat)
            state = read_state(api.store, history, current.record)
            if operation == "retire":
                if _current_variant(group) == vid:
                    raise ApiRefused("response_current", "Choose another current response before retiring this alternate.")
                state.setdefault("retired", {}).setdefault(key, []).append(vid)
            elif operation == "revise":
                index = args.get("part", 0)
                submitted = args.get("content")
                from grimoire.scene_responses.regex import Rules
                rules = Rules(api.store,history,current.record,api.owner)
                edited = revised_variant(group, variant, submitted, index)
                key_parts = "segments" if group["kind"] == "legacy" else "posts"
                part = edited[key_parts][index]
                stored, fired, _ = rules.run({**part, "role":"assistant"}, "store", 0)
                if fired:
                    edited = revised_variant(group, variant, stored, index)
                    part_key = key + ("#" + part["response_part"] if part.get("response_part") else "")
                    edited["stored_rewrites"] = {part_key:{"original":submitted,"stored":stored,"rules":fired,"variant":edited["id"]}}
                if edited["id"] in state.get("retired", {}).get(key, ()):
                    raise ApiRefused("response_retired", "That revision was previously retired.")
                if not any(v["id"] == edited["id"] for v in group["variants"]):
                    state["edits"].setdefault(key, []).append(edited)
                else:
                    return compare(api, args)
            else:
                if variant.get("status") != "complete":
                    raise ApiRefused("variant_incomplete", "Only a completed candidate can be selected.")
                if group.get("active") == vid:
                    return compare(api, args)
                boundary = local_state(api.store, chat, {})
                if boundary:
                    raise ApiRefused(boundary, "Existing play or accepted records depend on this scene.")
                if group.get("edited") and args.get("preserve_edit") is not True:
                    raise ApiRefused("response_hand_edited", "Preserve the currently edited reply before replacing it.")
                first, open_rounds, pending, proposal = _dependencies(api, history, group, posts, args)
                for other in state["choices"]:
                    if other != key and set(groups[other]["ordinals"]).intersection(group["ordinals"]):
                        raise ApiRefused("overlapping_selection", "The two captured response formats claim the same posts.")
                header, _ = scene_posts(api.store, history, api.owner, [])
                try:
                    covered = max(0, int(header.get("rolling_at") or 0))
                except (ValueError, TypeError):
                    covered = len(posts)
                impact = invalidation(posts, group, covered=covered)
                impact.update(variant=vid, superseded_rounds=open_rounds,
                              superseded_proposal=proposal.get("id") if pending else None,
                              tracker_after_last_part=max(group["ordinals"], default=first))
                if group.get("edited"):
                    keep = {"id": "kept-" + current.etag.split(":")[-1][:32], "status": "complete",
                            "posts": [p for p in posts if p.get("response_id") == key], "made_by": {"kind": "owner_edit"}}
                    keep["content"] = "\n\n".join(p["content"] for p in keep["posts"])
                    state["edits"].setdefault(key, []).append(keep)
                # Verify all placements now, before publishing the selected pointer.
                from grimoire.scene_responses.selection import project_variant
                projected = project_variant(posts, group, variant)
                impact["tracker_after_last_part"] = max((i for i, p in enumerate(projected)
                                                         if p.get("choice_group") == key), default=first)
                state["invalidation"][key] = impact
                state["choices"][key] = vid
            put_state(api.store, history, current, state, api.owner_handle)
        return compare(api, args)
    except ChoiceRefused as error:
        raise ApiRefused(error.reason, str(error)) from error


def activate(api, args):
    return _edit(api, args, "activate")


def revise(api, args):
    return _edit(api, args, "revise")


def retire(api, args):
    return _edit(api, args, "retire")


def restore(api, args):
    with api.store.lock:
        chat, history, here = recovered._required(api,args)
        if args.get("expected") != here.etag:
            raise ApiRefused("changed", "The scene changed after the original was shown.")
        groups, posts = load_choices(api.store, history, here, api.owner)
        group = groups.get(args.get("group"))
        if not group or group.get("blocked") or group["active"] != args.get("variant"):
            raise ApiRefused("response_changed", "Choose the current response and its original.")
        hit = next((r for r in originals(api.store,history,api.owner,group,posts)
                    if r["key"] == args.get("key") and r["original"] == args.get("original")), None)
        if not hit:
            raise ApiRefused("original_mismatch", "This original no longer describes the selected part.")
        _writable(api, chat)
        first, rounds, pending, proposal = _dependencies(api, history, group, posts, args)
        if local_state(api.store,chat,{}):
            raise ApiRefused("dependent_play", "Accepted records depend on this scene.")
        outgoing = [p for p in posts if p.get("response_id") == group["id"]]
        index = outgoing.index(posts[hit["index"]])
        selected = next(v for v in group["variants"] if v["id"] == group["active"])
        restored = revised_variant(group,{**selected, "posts":outgoing},hit["original"],index)
        restored["made_by"] = {"kind":"restore","key":hit["key"]}
        state = read_state(api.store,history,here.record)
        if restored["id"] in state.get("retired", {}).get(group["id"], ()):
            raise ApiRefused("response_retired", "That restored revision was previously retired.")
        state["edits"].setdefault(group["id"],[]).append(restored)
        state["choices"][group["id"]] = restored["id"]
        impact = invalidation(posts,group,covered=len(posts))
        impact.update(variant=restored["id"], superseded_rounds=rounds,
                      superseded_proposal=proposal.get("id") if pending else None,
                      tracker_after_last_part=max(group["ordinals"], default=first))
        state["invalidation"][group["id"]] = impact
        put_state(api.store,history,here,state,api.owner_handle)
    return compare(api,args)


def export(api, args):
    with api.store.read_pass():
        _, history, current = recovered._required(api, args)
        _, rows = load_choices(api.store, history, current, api.owner)
        fmt = args.get("format")
        if fmt not in ("markdown", "text", "json"):
            raise ApiRefused("invalid_field", "Choose Markdown, text or JSON.")
        if fmt != "json" and current.record.extra.get("response_rules"):
            from grimoire.scene_responses.regex import Rules
            rows = Rules(api.store, history, current.record, api.owner).project(rows, "display")
        rows = [p for p in rows if p["kind"] == "text" and p["role"] != "unresolved" and not p.get("excluded")]
        if fmt == "json":
            output = json.dumps([{k:p[k] for k in ("label","role","content")} for p in rows], ensure_ascii=False)
        else:
            mark = "**" if fmt == "markdown" else ""
            output = "\n\n".join(f"{mark}{p['label']}:{mark} {p['content']}" for p in rows)
        return {"format":fmt, "content":output}


def _original_rows(api, args):
    from grimoire.import_v1.replay_safety import refusal_frozen
    from grimoire.scene_responses.library import pinned_files

    _, history, here = recovered._required(api, args)
    if args.get("audience") != "director":
        # A response ledger or captured request may include withheld posts from a sibling chat.
        try:
            refusal_frozen(api.store, here, history)
        except ApiRefused as error:
            if error.reason != "replay_review_required":
                raise
            return None
    return pinned_files(api.store, history, here.record, api.owner)


def sources(api, args):
    from dataclasses import asdict
    with api.store.read_pass():
        rows = _original_rows(api, args)
        if rows is None:
            return {"files": [], "director_required": True}
        return {"files": [dict(asdict(source), ref=str(pin)) for pin, source in rows.values()]}


def original(api, args):
    import base64
    from grimoire.scene_material import file_page
    with api.store.read_pass():
        rows = _original_rows(api, args)
        if rows is None:
            raise ApiRefused("original_requires_director", "Open the Director history to download original response files.")
        row = next((v for v in rows.values() if str(v[0]) == args.get("ref")), None)
        if row is None:
            raise ApiRefused("source_not_found", "Choose an original belonging to this chat.")
        pin, source = row
        number = args.get("page", 1)
        if type(number) is not int or number < 1:
            raise ApiRefused("invalid_field", "Choose a positive page number.")
        try:
            data, count = file_page(api.store, pin, api.owner, number)
        except ValueError as error:
            raise ApiRefused("original_unavailable", "The requested original page is unavailable.") from error
        return {"page": number, "pages": count, "size": source.size, "sha256": source.sha256,
                "data": base64.b64encode(data).decode("ascii")}


def _generate(api, args, mode):
    from grimoire.scene_responses.continuation import generate
    from grimoire.scene_instructions.records import InstructionRefused
    try:
        return generate(api, args, mode)
    except (ChoiceRefused, InstructionRefused) as error:
        raise ApiRefused(error.reason, str(error)) from error
    except OriginalUnavailable as error:
        raise ApiRefused("snapshot_unavailable", str(error)) from error


def cancel(api, args):
    from grimoire.scene_responses.continuation import cancel_request
    try:
        return cancel_request(api, args)
    except ChoiceRefused as error:
        raise ApiRefused(error.reason, str(error)) from error


from .response_conflicts import resolve as resolve_selection


OPS = {"responses.resolve":resolve_selection, "responses.cancel":cancel, "responses.sources":sources, "responses.original":original, "responses.reroll":lambda api,args: _generate(api,args,"reroll"),
       "responses.extend":lambda api,args: _generate(api,args,"extend"),
       "responses.restore":restore, "responses.export":export, "responses.list": listing, "responses.compare": compare,
       "responses.activate": activate, "responses.revise": revise, "responses.retire": retire}
