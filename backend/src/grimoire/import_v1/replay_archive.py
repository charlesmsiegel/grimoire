"""Reviewed V1 replay editions and their independent typed and exact-byte proofs."""
from __future__ import annotations

import json
from collections import defaultdict
from hashlib import sha256

from grimoire.core.identity import ChatRef, ScopeRef, SourceRef
from grimoire.history_original import OriginalUnavailable
from grimoire.migrate_v1._scenes import RESPONSE_METADATA, post_address
from grimoire.migrate_v1._text import safe_id
from grimoire.scene_material import SourceFile, file_descriptors, read_file
from grimoire.store import StoredDefinition, StoreError
from grimoire.store.jsonfmt import depth_exceeds, render
from grimoire.store.layout import address_parts, manifest_parts

from ._instruction_sources import REPLAY
from .chronicle_records import _LegacyObject, _has_repeated_fields, _token, custody, revision
from .chronicle_view import _document, _scope, held


MARKER = "v1_replay"
GROUPED_ACCEPTANCE = "v1-replay-tracked-acceptance/1"
INDEX, APPROVAL, EDITION, PAGE = (f"grimoire.v1-replay-{kind}/1" for kind in ("index", "approval", "edition", "page"))
FAILURES = (KeyError, OSError, StoreError, TypeError, ValueError)
_KINDS = frozenset(("generation", "kept", "verbatim"))
_MESSAGE_FIELDS = {"role", "speaker", "content", "excluded", *RESPONSE_METADATA}
_PAGE_BYTES = 192 * 1024


def address(coords):
    return SourceRef("import:rpl:" + _token(sha256(render(coords)).digest()), "index", "current")


def coordinates(archive, scope, campaign):
    return {"archive": archive, "scope": str(scope), "campaign": campaign}


def read_replay(raw):
    """Retain physical step and message slots, using V1's order of slicing and filtering."""
    try:
        document = json.loads(raw.decode("utf-8"), object_pairs_hook=_LegacyObject)
    except RecursionError as error:
        raise ValueError("The V1 replay document is nested too deeply.") from error
    if not isinstance(document, _LegacyObject) or document.repeated or not isinstance(document.get("steps"), list):
        raise ValueError("The V1 replay document has no unambiguous step list.")
    steps = document["steps"]
    problems = []
    counts = {}
    for key in ("cut", "mark", "done", "staged", "staged_steps"):
        observed = document.get(key, 1 if key == "staged_steps" and document.get("staged") else 0)
        if type(observed) is int and abs(observed) < 2**53:
            counts[key] = observed
        else:
            counts[key] = None
            problems.append(f"invalid_{key}")
    scene = document.get("scene", "")
    if not _readable_text(scene, 1024) or not safe_id(scene):
        scene = ""
        problems.append("invalid_scene")
    created = document.get("created", "")
    if not _readable_text(created, 4096):
        created = ""
        problems.append("invalid_created")
    done, staged, staged_steps = counts["done"], counts["staged"], counts["staged_steps"]
    valid_pending = None if done is None else [step for step in steps[max(done, 0):] if isinstance(step, dict)]
    ahead = None if staged is None else (staged_steps if staged else 0)
    next_kind = None
    if valid_pending is not None and ahead is not None and ahead >= 0:
        next_kind = valid_pending[ahead].get("kind") if ahead < len(valid_pending) else "done"
    next_kind = "verbatim" if next_kind == "kept" else next_kind
    summary = {
        "scene": scene, "created": created, "cut": counts["cut"], "done": counts["done"], "steps": len(steps),
        "turns_left": None if valid_pending is None else sum(step.get("kind") == "generation" for step in valid_pending),
        "staged": None if staged is None else bool(staged),
        "next": next_kind if isinstance(next_kind, str) and next_kind in ("generation", "verbatim", "done") else None,
        "pending": None, "gone": None,
    }
    rows = []
    for position, step in enumerate(steps, 1):
        if not isinstance(step, _LegacyObject) or step.repeated:
            rows.append({"step": position, "problem": "malformed_step"})
            continue
        kind, messages = step.get("kind"), step.get("messages")
        gen = step.get("gen")
        row = {"step": position, "kind": kind if isinstance(kind, str) and kind in _KINDS else None,
               "gen": gen if type(gen) is int and abs(gen) < 2**53 else None,
               "messages": len(messages) if isinstance(messages, list) else None}
        if row["kind"] is None or row["messages"] is None:
            row["problem"] = "malformed_step"
        rows.append(row)
        if isinstance(messages, list):
            for number, message in enumerate(messages, 1):
                rows.append(_message(position, number, message))
    _mark_conflicting_ids(rows)
    return summary, counts, problems, rows


def _readable_text(value, limit):
    if not isinstance(value, str) or len(value) > limit:
        return False
    try:
        value.encode("utf-8")
    except UnicodeError:
        return False
    return True


def _mark_conflicting_ids(rows):
    by_id = defaultdict(list)
    for row in rows:
        message = row.get("original")
        if message and (identity := post_address(message.get("post_id"))) is not None:
            by_id[identity].append(row)
    for occurrences in by_id.values():
        first = occurrences[0]["original"]
        try:
            disagree = any(row["original"] != first for row in occurrences[1:])
        except RecursionError:
            disagree = True
        if disagree:
            for row in occurrences:
                row["problem"] = "conflicting_post_id"


def _message(step, number, message):
    location = {"step": step, "message": number}
    if (not isinstance(message, _LegacyObject) or message.repeated
            or not all(isinstance(message.get(field), str) for field in ("role", "speaker", "content"))):
        return {**location, "problem": "malformed_message"}
    if _has_repeated_fields(message):
        retained = {field: value for field, value in message.items() if field in _MESSAGE_FIELDS}
        if any(_has_repeated_fields(value) for value in retained.values()):
            return {**location, "problem": "malformed_message"}
        return {**location, "original": retained, "metadata_in_original": True}
    return {**location, "original": dict(message)}


def _page_row(row):
    # Binding uses the parsed original slots. Only the Director's stored page is size bounded.
    message = row.get("original")
    if message is None:
        return row
    if _exceeds_page_depth(message):
        retained = {field: value for field, value in message.items() if not _exceeds_page_depth({field: value})}
        row = {**row, "original": retained, "metadata_in_original": True}
        if _MESSAGE_FIELDS.intersection(message.keys() - retained.keys()):
            row["problem"] = "unrepresentable_message_metadata"
    if _fits_page(row):
        return row
    retained = {field: value for field, value in row["original"].items() if field in _MESSAGE_FIELDS}
    if len(retained) != len(row["original"]):
        projected = {**row, "original": retained, "metadata_in_original": True}
        if _fits_page(projected):
            return projected
    return {"step": row["step"], "message": row["message"], "problem": "unrepresentable_message"}


def _fits_page(row):
    try:
        return len(render(row)) <= _PAGE_BYTES
    except (StoreError, ValueError):
        return False


def _exceeds_page_depth(message):
    # Include the canonical definition envelope, page payload, list and row.
    return depth_exceeds({"payload": {"rows": [{"original": message}]}})


def queue_digest(counts, rows):
    """Fingerprint the released backlog fields kept across V1 stage and accept."""
    digest = sha256()
    encode = json.JSONEncoder(sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode
    try:
        digest.update(encode(counts["cut"]).encode("ascii"))
        for row in rows:
            if "original" in row:
                original = {key: value for key, value in row["original"].items() if key in _MESSAGE_FIELDS}
                row = {key: value for key, value in row.items() if key != "metadata_in_original"}
                row["original"] = original
            digest.update(b"\n")
            digest.update(encode(row).encode("ascii"))
    except (RecursionError, ValueError):
        return None
    return digest.hexdigest()


def edition_records(ref, source, owner, summary, counts, problems, rows):
    key = _token(bytes.fromhex(source.sha256))
    edition = SourceRef(ref.source, "edition", f"e-{key}")
    pages = []
    pending = []
    size = 0
    for entry in rows:
        row = _page_row(entry)
        cost = len(render(row))
        if pending and size + cost > _PAGE_BYTES:
            pages.append(pending)
            size, pending = 0, []
        pending.append(row)
        size += cost
    if pending:
        pages.append(pending)
    typed = [revision(SourceRef(ref.source, "page", f"p-{key}-{number}"), PAGE, owner,
                      {"file": custody(source), "number": number, "rows": page})
             for number, page in enumerate(pages, 1)]
    record = revision(edition, EDITION, owner,
                      {"file": custody(source), "summary": summary, "counts": counts, "problems": problems,
                       "pages": [{"ref": str(page.address), "count": len(rows)}
                                 for page, rows in zip(typed, pages, strict=True)]})
    proof = revision(approval_address(record.address), APPROVAL, owner,
                     {"edition": str(record.address), "file": custody(source)})
    return record, proof, typed


def approval_address(pin):
    return SourceRef(pin.source, "approval", "a-" + pin.entity_id.removeprefix("e-"))


def _open_archive(store, ref, coords, owner):
    path = "/".join(manifest_parts(ref.source))
    if store.read_exact(path) is None:
        return None
    opened = store.read_source(ref.source)
    if opened.manifest.owner != owner or opened.manifest.extra.get(MARKER) != coords:
        raise OriginalUnavailable("The saved replay belongs to a different campaign or owner.")
    return opened


def open_index(store, coords, owner):
    ref = address(coords)
    opened = _open_archive(store, ref, coords, owner)
    if opened is None:
        return None, None
    return _read_index(store, ref, opened, coords, owner, False), opened


def _read_index(store, ref, opened, coords, owner, allow_held):
    pin = ref.at(opened.manifest.heads["index/current"])
    if not allow_held and held(store, "/".join(address_parts(pin))):
        raise OriginalUnavailable("The replay selector revision has a held version.")
    body = _document(store, pin, INDEX, owner)
    if body["coordinates"] != coords:
        raise OriginalUnavailable("The replay selector has a different campaign.")
    return body


def open_edition(store, ref, selected, owner):
    pin = SourceRef.parse(selected["edition"])
    approval = SourceRef.parse(selected["approval"])
    if pin.source != ref.source or pin.kind != "edition" or approval.unpinned() != approval_address(pin):
        raise OriginalUnavailable("The selected replay edition does not belong to the campaign.")
    if any(held(store, "/".join(address_parts(item))) for item in (pin, approval)):
        raise OriginalUnavailable("The replay edition or its approval has a held version.")
    proof = _document(store, approval, APPROVAL, owner)
    found = _document(store, pin, EDITION, owner)
    if proof != {"edition": str(pin), "file": found["file"]}:
        raise OriginalUnavailable("The replay edition does not match its approval.")
    return found


def _selector_held(store, ref, opened):
    pin = ref.at(opened.manifest.heads["index/current"])
    return (held(store, "/".join(manifest_parts(ref.source)))
            or held(store, "/".join(address_parts(pin))))


def _reviewed_index(store, ref, coords, owner):
    opened = _open_archive(store, ref, coords, owner)
    if opened is None:
        return None, None
    try:
        return _read_index(store, ref, opened, coords, owner, True), opened
    except FAILURES:
        editions = []
        for key, version in opened.manifest.heads.items():
            if not key.startswith("approval/a-"):
                continue
            try:
                proof = SourceRef(ref.source, "approval", key.removeprefix("approval/"), version)
                if held(store, "/".join(address_parts(proof))):
                    continue
                selected = SourceRef.parse(_document(store, proof, APPROVAL, owner)["edition"])
                if selected.source == ref.source and selected.kind == "edition" and approval_address(selected) == proof.unpinned():
                    editions.append({"edition": str(selected), "approval": str(proof)})
            except FAILURES:
                continue
        return {"current": None, "binding": None, "editions": editions}, opened


def review_view(store, campaign, owner, *, edition=None, page=1, waiting_page=1):
    scope = ScopeRef(campaign)
    with store.read_pass():
        origin = _scope(store, owner, scope)
        if origin is None:
            return {"available": False}
        coords = coordinates(origin[0], scope, origin[1])
        ref = address(coords)
        index, opened = _reviewed_index(store, ref, coords, owner)
        if index is None:
            return {"available": False}
        if index["current"] is None and edition is None:
            return {"available": False, "unavailable": True, "editions": index["editions"]}
        conflicted = index["current"] is not None and _selector_held(store, ref, opened)
        earlier = [candidate for candidate in index["editions"] if candidate != index["current"]]
        if conflicted and (edition is None or index["current"]["edition"] == edition):
            return {"available": False, "conflicted": True, "editions": earlier}
        picked = index["current"] if edition is None else next(
            (key for key in index["editions"] if key["edition"] == edition), None)
        if picked is None:
            raise OriginalUnavailable("The chosen replay edition has no approval.")
        try:
            body = open_edition(store, ref, picked, owner)
        except FAILURES:
            alternatives = [candidate for candidate in index["editions"] if candidate != picked
                            and (not conflicted or candidate != index["current"])]
            if alternatives:
                return {"available": False, "unavailable": True, "editions": alternatives}
            raise
        pages = body["pages"]
        if not 1 <= page <= max(len(pages), 1):
            raise OriginalUnavailable("The chosen replay history page does not exist.")
        page_unavailable = False
        try:
            rows = _read_page(store, ref, owner, body, page) if pages else []
        except FAILURES:
            rows = []
            page_unavailable = True
        live = index["binding"] if picked == index["current"] and not conflicted else None
        binding, scene_file = _live_binding(store, live, body)
        summary = {**body["summary"], **(binding["notice"] if binding else {})}
        counts = body["counts"]
        rows = [{**row, "provenance": _provenance(row, counts, binding)} for row in rows]
        waiting = _waiting_posts(store, binding, counts, waiting_page) if binding else None
        return {"available": True, "conflicted": conflicted, "summary": summary, "counts": body["counts"],
                "problems": body["problems"], "page": page, "pages": len(pages), "rows": rows,
                "page_unavailable": page_unavailable,
                "file": body["file"], "editions": earlier if conflicted else index["editions"],
                "selected": picked["edition"], "binding": binding, "scene_original": scene_file, "waiting": waiting}


def _provenance(row, counts, binding):
    done, staged_steps = counts["done"], counts["staged_steps"]
    if row.get("problem") or done is None or done < 0:
        return "unverified"
    if row["step"] <= done:
        return "completed_original"
    if binding is None:
        return "unplaced_original"
    return "staged_original" if row["step"] <= done + staged_steps else "held_original"


def _waiting_posts(store, binding, counts, page):
    from grimoire.play.historical_pages import history_record
    from grimoire.recovered_history import verified_page

    start = counts["mark"] + counts["staged"]
    count = binding["landed"] - start
    per_page = 20
    total = (count + per_page - 1) // per_page
    if page > max(total, 1):
        raise OriginalUnavailable("Choose an existing waiting reply page.")
    ref = ChatRef.parse(binding["chat"])
    current = store.read(ref).record
    history = history_record(current, ref)
    left = start + (page - 1) * per_page
    rows = []
    ordinal = 0
    for address, item in sorted(store.chat_transcript(ref).records.items(), key=lambda entry: entry[0].seq):
        parsed = verified_page(history, current.owner, address, item.record, ordinal)
        if parsed is None:
            continue
        ordinal += len(parsed.posts)
        rows.extend({"ordinal": post.ordinal, "speaker": post.label, "role": post.role,
                     "text": post.text, "excluded": post.excluded, "kind": post.kind}
                    for post in parsed.posts if left <= post.ordinal < left + per_page)
    return {"page": page, "pages": total, "rows": rows}


def _page_pin(ref, pointer):
    pin = SourceRef.parse(pointer["ref"])
    if pin.source != ref.source or pin.kind != "page":
        raise OriginalUnavailable("The selected replay page has a different origin.")
    return pin


def _read_page(store, ref, owner, edition, page, *, check_held=True):
    pointer = edition["pages"][page - 1]
    pin = _page_pin(ref, pointer)
    if check_held and held(store, "/".join(address_parts(pin))):
        raise OriginalUnavailable("The selected replay page has a held version.")
    body = _document(store, pin, PAGE, owner)
    if body["file"] != edition["file"] or body["number"] != page or len(body["rows"]) != pointer["count"]:
        raise OriginalUnavailable("The replay page does not match its edition.")
    return body["rows"]


def verify_pages(store, ref, owner, edition):
    from grimoire.peersync.pairing import pairing_ended
    from grimoire.sync.turns import open_conflicts

    paths = tuple("/".join(address_parts(_page_pin(ref, pointer))) for pointer in edition["pages"])
    if paths:
        manifest = "/".join(manifest_parts(ref.source))
        conflicts, complete = open_conflicts(store, manifest, additional_paths=paths,
                                             ended=lambda peer: pairing_ended(store, peer), require_kept=True)
        if not complete or any(path in conflicts for path in paths):
            raise OriginalUnavailable("The replay edition has a held page.")
    for page in range(1, len(paths) + 1):
        _read_page(store, ref, owner, edition, page, check_held=False)


def verify_edition(store, campaign, owner, edition):
    scope = ScopeRef(campaign)
    with store.read_pass():
        origin = _scope(store, owner, scope)
        if origin is None:
            raise OriginalUnavailable("The replay campaign has no reviewed origin.")
        coords = coordinates(origin[0], scope, origin[1])
        ref = address(coords)
        index, opened = _reviewed_index(store, ref, coords, owner)
        selected = next((key for key in index["editions"] if key["edition"] == edition), None) if index else None
        if selected is None:
            raise OriginalUnavailable("The chosen replay edition has no approval.")
        if selected == index["current"] and _selector_held(store, ref, opened):
            raise OriginalUnavailable("The current replay selector has a held version.")
        body = open_edition(store, ref, selected, owner)
        verify_pages(store, ref, owner, body)
        return body["file"]


def _live_binding(store, binding, edition):
    if binding:
        from grimoire.play.historical_pages import history_record
        from .replay_safety import visibility

        try:
            ref = ChatRef.parse(binding["chat"])
            current = store.read(ref)
            history = history_record(current.record, ref)
            safe = visibility(store, current, history)
            live = binding if safe.qualified and safe.accepted == edition["counts"]["mark"] else None
            source = history.source if history else None
            if (source is not None and (source.path, source.sha256, source.scene_id, source.size) ==
                    (binding["scene_path"], binding["scene_sha256"], binding["identity"], binding["size"])):
                try:
                    verify_scene_original(store, ref, source, current.record.owner)
                except FAILURES:
                    return live, None
                return live, {"chat": str(ref), "path": source.path, "sha256": source.sha256, "size": source.size}
            return live, None
        except FAILURES:
            pass
    return None, None


def original_versions(store, campaign, owner):
    with store.read_pass():
        versions, checked = [], set()
        for source in _original_sources(store, campaign, owner):
            key = source.path, source.sha256
            if key in checked:
                continue
            checked.add(key)
            try:
                read_file(store, source.pin, owner)
            except FAILURES:
                continue
            versions.append({"path": source.path, "sha256": source.sha256, "size": source.size})
        return tuple(versions)


def _original_sources(store, campaign, owner, requested=None):
    from ._receipts import archived_receipts

    scope = ScopeRef(campaign)
    origin = _scope(store, owner, scope)
    if origin is None:
        return
    archive, legacy = origin
    approved = False
    for receipt, _ in archived_receipts(store, archive, owner):
        approved = True
        for row in receipt["mapping"].get("instruction_sources", ()):
            try:
                path = row.get("path")
                if (row.get("scope") != str(scope) or row.get("family") != REPLAY
                        or not isinstance(path, str) or path.casefold() != f"campaigns/{legacy}/replay.json".casefold()
                        or requested is not None and (path, row["sha256"]) != requested):
                    continue
                source = SourceFile(archive, str(scope), path, REPLAY, row["sha256"], row["size"])
                if row["ref"] == str(source.pin) and _approved_original_index(store, owner, receipt, source):
                    yield source
            except FAILURES:
                continue
    if not approved:
        raise OriginalUnavailable("An independently readable replay approval is unavailable.")


def _approved_original_index(store, owner, receipt, source):
    definition = store.check_definition(source.pin)
    if (not isinstance(definition, StoredDefinition)
            or definition.etag != receipt["written"].get("/".join(address_parts(source.pin)))
            or definition.envelope.owner != owner
            or SourceFile(**definition.envelope.payload["source"]) != source):
        return False
    paths = (source.pin, *(SourceRef.parse(chunk["ref"]) for chunk in file_descriptors(source.pin, definition.envelope)))
    return not any(held(store, "/".join(address_parts(ref))) for ref in paths)


def _approved_original(store, campaign, owner, path, digest):
    source = next(_original_sources(store, campaign, owner, (path, digest)), None)
    if source is None:
        raise OriginalUnavailable("The reviewed original replay file is unavailable.")
    return source


def _scene_original_parts(store, chat, source, owner):
    from grimoire.history_original import descriptors
    from ._receipts import archived_receipts

    pin = source.original_ref(chat)
    index_path = "/".join(address_parts(pin))
    item = store.check_definition(pin)
    if (not isinstance(item, StoredDefinition) or item.envelope.owner != owner or held(store, index_path)
            or not any(item.etag == receipt["written"].get(index_path)
                       for receipt, _ in archived_receipts(store, source.archive_id, owner))):
        raise OriginalUnavailable("The protected scene original index differs from its approved version or is held.")
    return descriptors(pin, item.envelope.payload, chat, source)


def _check_scene_original_parts(store, chunks):
    if any(held(store, "/".join(address_parts(SourceRef.parse(chunk["ref"])))) for chunk in chunks):
        raise OriginalUnavailable("The protected scene original chunk has a held version.")


def scene_original_page(store, chat, source, owner, part):
    from grimoire.history_original import original_page

    with store.read_pass():
        chunks = _scene_original_parts(store, chat, source, owner)
        if not 1 <= part <= len(chunks):
            raise OriginalUnavailable("Choose an existing protected original page.")
        _check_scene_original_parts(store, (chunks[part - 1],))
        return original_page(store, chat, source, owner, part)


def verify_scene_original(store, chat, source, owner):
    from grimoire.history_original import read_original

    with store.read_pass():
        chunks = _scene_original_parts(store, chat, source, owner)
        _check_scene_original_parts(store, chunks)
        read_original(store, chat, source, owner)


def exact_original(store, campaign, owner, path, digest, part):
    from grimoire.scene_material import file_page

    with store.read_pass():
        source = _approved_original(store, campaign, owner, path, digest)
        data, parts = file_page(store, source.pin, owner, part)
        return data, parts, source


def verify_original(store, campaign, owner, path, digest):
    with store.read_pass():
        source = _approved_original(store, campaign, owner, path, digest)
        read_file(store, source.pin, owner)
        return source
