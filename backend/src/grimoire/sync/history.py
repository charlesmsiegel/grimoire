"""Validate the affected V1 history bundles against the receiver's proposed canonical files."""
from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Mapping

from grimoire import history_directions as directions
from grimoire.chats import CHAT_SCHEMA, chat_from_payload
from grimoire.chats.schemas import KNOWLEDGE_BINDING, base_schema, knowledge_protected, replay_protected
from grimoire.core.identity import ChatRef, ScopeRef, SourceRef, TranscriptRef
from grimoire.history_original import ORIGINAL_SCHEMA, OriginalUnavailable, decode_part, descriptors
from grimoire.recovered_history import (
    RECOVERED_CHAT_SCHEMA, HistorySource, page_set_gap, recovered_chat_from_payload, verified_page,
)
from grimoire.store.envelope import parse_record, parse_scope_record, parse_source
from grimoire.store.jsonfmt import etag, parse_strict, thaw
from grimoire.store.layout import address_parts, classify, manifest_parts, name_key


class _Missing(ValueError):
    def __init__(self, path, detail):
        super().__init__(detail)
        self.path = path


def _path(ref):
    return "/".join(address_parts(ref))


def _kind(path):
    parts = tuple(path.split("/"))
    if (parts[:2] == ("sources", "import") or
            parts[0] == "campaigns" and len(parts) >= 3 and parts[2] in ("scope.json", "chats", "transcripts")):
        found = classify(parts)
        if found:
            return found
    return None, None


def _document(files, path, decode, detail):
    raw = files.get(path)
    if raw is not None:
        try:
            record, _ = decode(parse_strict(raw))
            return record
        except (TypeError, ValueError, KeyError, AttributeError):
            pass
    raise _Missing(path, detail)


def _original(files, pin, manifests):
    path = _path(pin)
    root = _document(files, path, parse_record, "original-file index missing or malformed")
    try:
        if root.address != pin or root.extra.get("schema") != ORIGINAL_SCHEMA or not root.owner:
            raise OriginalUnavailable("invalid original-file index address, schema or owner")
        body = root.payload
        ref = ChatRef.parse(body["chat"])
        source = HistorySource(**body["source"])
        if source.original_ref(ref) != pin:
            raise OriginalUnavailable("original-file index pins a different scene")
        chunks = descriptors(pin, body, ref, source)
    except (TypeError, ValueError, KeyError, AttributeError) as error:
        raise _Missing(path, "original-file index metadata or address differs") from error
    manifest_path = "/".join(manifest_parts(pin.source))
    if manifest_path not in manifests:
        manifests[manifest_path] = _document(files, manifest_path, parse_source, "original archive manifest is unavailable")
    manifest = manifests[manifest_path]
    if manifest.source != pin.source or manifest.owner != root.owner:
        raise _Missing(manifest_path, "original archive manifest address or owner differs")
    _verify_bytes(files, pin, chunks, root.owner, source.size, source.sha256)
    return ref, source, root.owner


def _verify_bytes(files, pin, chunks, owner, size, digest):
    total = 0
    checksum = hashlib.sha256()
    for seq, item in enumerate(chunks, 1):
        chunk_path = _path(SourceRef.parse(item["ref"]))
        chunk = _document(files, chunk_path, parse_record, "original chunk missing or malformed")
        try:
            part = decode_part(item, seq, chunk, etag(files[chunk_path]), owner)
        except (TypeError, ValueError, KeyError, AttributeError) as error:
            raise _Missing(chunk_path, "original chunk owner, ordinal, pin or bytes differ") from error
        total += len(part)
        checksum.update(part)
    if total != size or checksum.hexdigest() != digest:
        raise _Missing(_path(pin), "assembled original differs from its reviewed byte length or SHA-256")


def _pages(files, chat, owner, physical):
    gap = page_set_gap(chat, physical)
    if gap is not None:
        raise _Missing(_path(gap), "historical transcript page set differs")
    next_ordinal = 0
    notes = set()
    for ref in sorted(physical, key=lambda r: r.seq):
        path = _path(ref)
        page = _document(files, path, parse_scope_record, "historical transcript page missing or malformed")
        try:
            parsed = verified_page(chat, owner, ref, page, next_ordinal)
        except (TypeError, ValueError, KeyError, AttributeError) as error:
            raise _Missing(path, "historical transcript page owner, source, address or ordinals differ") from error
        if parsed is not None:
            next_ordinal += len(parsed.posts)
            notes.update(post.ordinal for post in parsed.posts if post.kind == "note")
    return notes


def _history(data, ref):
    try:
        document = parse_strict(data)
    except (TypeError, ValueError):
        return None
    if not isinstance(document, Mapping):
        return None
    schema, payload = base_schema(document.get("schema")), document.get("payload")
    if schema == CHAT_SCHEMA and isinstance(payload, Mapping) and "v1_history" in payload:
        payload = payload["v1_history"]
    elif schema != RECOVERED_CHAT_SCHEMA:
        return None
    env, _ = parse_scope_record(document)
    if env.address != ref or not env.owner:
        raise _Missing(_path(ref), "historical chat address or owner differs")
    if schema == CHAT_SCHEMA:
        chat_from_payload(ref, env.schema, env.payload)
    return recovered_chat_from_payload(ref, RECOVERED_CHAT_SCHEMA, payload), env


def _knowledge_dependencies(files, history, envelope, dependencies):
    from grimoire.scene_material import SourceFile, file_descriptors

    scene = _path(history.ref)
    binding = envelope.extra.get(KNOWLEDGE_BINDING)
    if (not knowledge_protected(envelope.schema) or not isinstance(binding, Mapping)
            or binding.get("archive") != history.source.archive_id or binding.get("campaign") != history.source.campaign):
        raise _Missing(scene, "imported visibility metadata differs from its scene")
    if binding.get("file") is None and isinstance(binding.get("pending"), str):
        return
    pin = SourceRef.parse(binding["file"])
    path = _path(pin)
    dependencies.add(path)
    record = _document(files, path, parse_record, "V1 visibility file is unavailable")
    source = SourceFile(**record.payload["source"])
    if (record.owner != envelope.owner or source.pin != pin or record.address != pin
            or source.archive != history.source.archive_id or source.scope != str(history.ref.scope)
            or source.family != "history_knowledge" or source.path != f"campaigns/{history.source.campaign}/knowledge.json"):
        raise _Missing(path, "V1 visibility file owner, scope or identity differs")
    manifest_path = "/".join(manifest_parts(pin.source))
    dependencies.add(manifest_path)
    manifest = _document(files, manifest_path, parse_source, "V1 visibility archive is unavailable")
    if manifest.source != pin.source or manifest.owner != envelope.owner:
        raise _Missing(manifest_path, "V1 visibility archive ownership differs")
    chunks = file_descriptors(pin, record)
    dependencies.update(_path(SourceRef.parse(item["ref"])) for item in chunks)
    _verify_bytes(files, pin, chunks, record.owner, source.size, source.sha256)


def _require_current_knowledge_schema(current, candidate, path):
    if path not in current:
        return
    try:
        schema = parse_strict(current[path]).get("schema")
    except ValueError:
        return
    if knowledge_protected(schema):
        if not knowledge_protected(parse_strict(candidate).get("schema")):
            raise _Missing(path, "a protected V1 visibility scene cannot be replaced with unprotected metadata")


def replay_downgrade(path, before, after):
    """A kept protected version is also sufficient evidence against unprotected replacement."""
    from grimoire.import_v1.replay_archive import MARKER

    kind, _ = _kind(path)
    if before is None or kind not in ("chat", "scope"):
        return False
    try:
        previous, _ = parse_scope_record(parse_strict(before))
        current = parse_scope_record(parse_strict(after))[0] if after is not None else None
        if kind == "chat":
            return replay_protected(previous.schema) and (
                current is None or not replay_protected(current.schema) or current.extra.get(MARKER) is None)
        prior = previous.extra.get(MARKER)
        if prior is None:
            return False
        candidate = current.extra.get(MARKER) if current is not None else None
        return (not isinstance(candidate, Mapping) or prior["archive"] != candidate["archive"]
                or prior["campaign"] != candidate["campaign"] or not prior["chats"].keys() <= candidate["chats"].keys())
    except (ValueError, TypeError, KeyError, AttributeError):
        return True


def _replay_dependencies(files, ref, path):
    from grimoire.import_v1.chronicle_records import revision
    from grimoire.import_v1.replay_archive import APPROVAL, EDITION, INDEX, MARKER, address, approval_address

    record = _document(files, path, parse_scope_record, "replay-protected chat is unavailable")
    witness = record.extra.get(MARKER)
    if witness is None and not replay_protected(record.schema):
        return
    if not isinstance(witness, Mapping) or not replay_protected(record.schema):
        raise _Missing(path, "replay-protected chat has incomplete metadata")
    coords = thaw(witness["coordinates"])
    scope = ScopeRef(ref.campaign_id)
    scope_path = _path(scope)
    home = _document(files, scope_path, parse_scope_record, "replay-protected campaign is unavailable")
    if coords["scope"] != str(scope) or home.owner != record.owner:
        raise _Missing(scope_path, "replay-protected chat and campaign differ")
    binding = witness["binding"]
    if not binding:
        return
    if binding["chat"] != str(ref):
        raise _Missing(path, "replay assignment names a different chat")
    source = address(coords)
    manifest_path = "/".join(manifest_parts(source.source))
    header = _document(files, manifest_path, parse_source, "replay selector is unavailable")
    if header.owner != record.owner or header.extra.get(MARKER) != coords:
        raise _Missing(manifest_path, "replay selector has different owner or scope")
    selector = source.at(header.heads["index/current"])
    selected = _document(files, _path(selector), parse_record, "replay selector revision is unavailable")
    if (selected.owner != record.owner or selected.extra.get("schema") != INDEX
            or revision(source, INDEX, record.owner, thaw(selected.payload)).address != selector):
        raise _Missing(_path(selector), "replay selector differs from its pinned revision")
    index = selected.payload
    selection = witness["selection"]
    # Offline competing choices may remain canonical. Readers independently withhold mismatched selections.
    if index["current"] != selection or index["binding"] != binding:
        return
    pin = SourceRef.parse(selection["edition"])
    proof = SourceRef.parse(selection["approval"])
    if pin.source != source.source or pin.kind != "edition" or proof.unpinned() != approval_address(pin):
        raise _Missing(path, "replay approval crosses archive boundaries")
    expected = {}
    for key, schema in ((pin, EDITION), (proof, APPROVAL)):
        location = _path(key)
        record_at_key = _document(files, location, parse_record, "replay approval dependency is unavailable")
        body = thaw(record_at_key.payload)
        if (record_at_key.owner != record.owner or record_at_key.extra.get("schema") != schema
                or revision(key.unpinned(), schema, record.owner, body).address != key):
            raise _Missing(location, "replay approval dependency differs from its pinned revision")
        expected[schema] = body
    if expected[APPROVAL] != {"edition": str(pin), "file": expected[EDITION]["file"]}:
        raise _Missing(_path(proof), "replay edition and approval differ")


def _responses(files, chat, env, verified, dependencies):
    from grimoire.scene_material import SourceFile, file_descriptors
    from grimoire.scene_responses.selection import STATE, _pin

    scene_path = _path(chat.ref)
    scope_ref = ScopeRef(chat.ref.campaign_id)
    scope_path = _path(scope_ref)
    pins = env.extra.get("response_files", ())
    archive = "import:" + chat.source.archive_id
    if pins:
        dependencies.add(scope_path)
        scope = _document(files, scope_path, parse_scope_record, "response source campaign is unavailable")
        if scope.owner != env.owner or scope.address != scope_ref:
            raise _Missing(scope_path, "response source campaign differs from the chat")
        world = scope.payload.get("world")
        world_source = world.get("source") if isinstance(world, Mapping) else None
        paths = set()
        for raw in pins:
            pin = SourceRef.parse(raw)
            path = _path(pin)
            dependencies.add(path)
            if pin.source != archive or pin.kind != "instruction-file":
                raise _Missing(scene_path, "response file pin belongs to another archive")
            if (pin, env.owner) not in verified:
                root = _document(files, path, parse_record, "response source file is unavailable")
                try:
                    if root.address != pin or root.owner != env.owner:
                        raise ValueError("response file owner or address differs")
                    parts = file_descriptors(pin, root)
                    source = SourceFile(**root.payload["source"])
                except (TypeError, ValueError, KeyError, AttributeError) as error:
                    raise _Missing(path, "response source file has inconsistent provenance") from error
                _verify_bytes(files, pin, parts, env.owner, source.size, source.sha256)
                verified[pin, env.owner] = source
            source = verified[pin, env.owner]
            if source.scope not in (str(scope_ref), world_source) or source.path in paths:
                raise _Missing(scene_path, "response file has a different scope or an ambiguous source path")
            paths.add(source.path)
            dependencies.discard(path)
        dependencies.discard(scope_path)

    value = env.extra.get("response_state")
    seen = set()
    while value is not None:
        ref = SourceRef.parse(value)
        path = _path(ref)
        dependencies.add(path)
        if ref in seen:
            raise _Missing(path, "response revision ancestry repeats")
        seen.add(ref)
        record = _document(files, path, parse_record, "response revision is unavailable")
        body = thaw(record.payload)
        if (not isinstance(body, dict) or ref != _pin(chat, body) or record.address != ref or record.owner != env.owner
                or record.extra.get("schema") != STATE or body.get("chat") != str(chat.ref)
                or body.get("source_sha256") != chat.source.sha256):
            raise _Missing(path, "response revision differs from its chat or source")
        value = body.get("previous")


def _direction_source(source):
    return source.startswith("import:") and source.endswith(":history") and source.count(":") == 2


def _directions(files, source, revisions, scenes, read_notes, prior_manifest):
    """Check active and offline revisions against this archive and the actual note in its scene."""
    archive = source.split(":")[1]
    manifest_path = "/".join(manifest_parts(source))
    if manifest_path not in files and not revisions:
        return  # An unedited archive needs no direction source.
    original_source = f"import:{archive}"
    original_path = "/".join(manifest_parts(original_source))
    original = _document(files, original_path, parse_source, "direction archive has no original source")
    manifest = _document(files, manifest_path, parse_source, "direction source is missing")
    try:
        if original.source != original_source or not original.owner:
            raise ValueError("original archive differs")
        directions.check_manifest(archive, original.owner, manifest)
        heads = manifest.head_refs()
    except ValueError as error:
        raise _Missing(manifest_path, "direction source address, owner, origin or heads differ") from error
    if revisions and not heads:
        raise _Missing(manifest_path, "edited directions have no active heads")
    if prior_manifest is not None:
        # Normal edit operations add or advance a head. Only an explicit keep-both choice may
        # drop an unrelated offline edit's head; its immutable version remains in the archive.
        try:
            previous, _ = parse_source(parse_strict(prior_manifest))
            directions.check_manifest(archive, original.owner, previous)
        except (TypeError, ValueError, KeyError, AttributeError):
            pass  # A valid native manifest can repair one that never had verified ownership.
        else:
            if previous.heads.keys() - manifest.heads.keys():
                raise _Missing(manifest_path, "an existing direction head disappeared without explicit resolution")
    for ref, head in heads.items():
        if ref.kind != "v1-direction" or ref.at(head) not in revisions:
            raise _Missing(manifest_path, "direction source head is missing or invalid")
    for ref in sorted(revisions, key=str):
        path = _path(ref)
        env = _document(files, path, parse_record, "direction revision is missing or malformed")
        try:
            data = env.payload
            scene = ChatRef.parse(data["chat"])
            history, owner = scenes[scene]
            ordinal = data["ordinal"]
            if (owner != manifest.owner or history.source.archive_id != archive
                    or type(ordinal) is not int or ordinal not in read_notes(history, owner)):
                raise ValueError("revision does not identify a note owned by this archive")
            directions.verified_text(history, ordinal, owner, ref, env)
            if data["previous"] != "original" and ref.at(data["previous"]) not in revisions:
                raise _Missing(_path(ref.at(data["previous"])), "direction's earlier revision is missing")
        except _Missing:
            raise
        except (TypeError, ValueError, KeyError, AttributeError) as error:
            raise _Missing(path, "direction revision does not match its scene, owner, ordinal or content") from error


def is_direction_manifest(path):
    if not path.endswith("/manifest.json"):
        return False
    kind, ref = _kind(path)
    return kind == "manifest" and _direction_source(ref)


def uncertain_pages(scan):
    """Folders whose chat_transcript() listing would report an unreadable or unrecognized entry."""
    found = set()
    for path in (*scan.blocked, *scan.skipped):
        parts = tuple(name_key(p) for p in path.split("/")) if path else ()
        if not parts or (parts[0] == "campaigns" and (len(parts) < 3 or parts[2] == "transcripts")):
            found.add(parts[:4])
    return found


def needs_check(writes, removals):
    for path in (*writes, *removals):
        kind, ref = _kind(path)
        if kind in ("chat", "transcript", "manifest", "scope") or (kind == "definition" and
                ref.kind in ("scene-file", "scene-file-chunk", "v1-direction", "instruction-file", "response-state")):
            return True
    return False


def invalid_changes(current, writes, removals=(), *, inspect=(), uncertain=(), resolving=None):
    """Return conflicts only for proposed participants. Unrelated scenes can still sync.

    Chunk addresses identify their index; transcript addresses identify their chat. A changed
    index or archive manifest can also affect an existing, unchanged chat. Read each affected
    original once, hashing its bounded chunks incrementally. A claimed page range stops at its
    first missing file, even when its untrusted declared count vastly exceeds the real library.
    """
    from . import scheduled_events

    changed = set(writes) | set(removals) | set(inspect)
    indexes, chats, archives = defaultdict(set), defaultdict(set), set()
    direction_changes = defaultdict(set)
    response_archives, scopes = set(), set()
    for path in changed:
        kind, ref = _kind(path)
        if kind == "manifest" and _direction_source(ref):
            direction_changes[ref].add(path)
        elif kind == "definition" and _direction_source(ref.source) and ref.kind == "v1-direction":
            direction_changes[ref.source].add(path)
        elif kind == "manifest" and ref.count(":") == 1:
            archives.add(ref)
        elif kind == "scope":
            scopes.add(ref.campaign_id)
        elif kind == "definition" and (ref.kind in ("instruction-file", "response-state") or
                                       ref.kind == "scene-file-chunk" and ref.entity_id.startswith("m-")):
            response_archives.add(ref.source)
        elif kind == "definition" and ref.kind == "scene-file":
            indexes[ref].add(path)
        elif kind == "definition" and ref.kind == "scene-file-chunk":
            parent, separator, seq = ref.entity_id.rpartition("-")
            if parent and separator and seq.isascii() and seq.isdigit():
                indexes[SourceRef(ref.source, "scene-file", parent, "r1")].add(path)
        elif kind == "chat":
            chats[ref].add(path)
        elif kind == "transcript":
            chats[ChatRef(ref.campaign_id, ref.chat_id)].add(path)
    if not (indexes or chats or archives or direction_changes or response_archives or scopes
            or any(scheduled_events.manifest_candidate(path) for path in changed)):
        return {}
    files = current
    if writes or removals:
        files = {**current, **writes}
        for path in removals:
            files.pop(path, None)
    physical = defaultdict(list)
    revisions = defaultdict(set)
    for path in files:
        if "/v1-direction/" in path:
            kind, ref = _kind(path)
            if kind == "definition" and _direction_source(ref.source) and ref.kind == "v1-direction":
                revisions[ref.source].add(ref)
        elif "/transcripts/" in path:
            kind, ref = _kind(path)
            if kind == "transcript":
                physical[ChatRef(ref.campaign_id, ref.chat_id)].append(ref)
    problems = scheduled_events.invalid_changes(current, files, changed)
    checked = {}
    manifests = {}

    def block(paths, failure):
        for path in paths:
            if path in changed:
                problems[path] = f"{failure}: {failure.path}"

    for path in (*writes, *removals):
        if replay_downgrade(path, current.get(path), files.get(path)):
            block((path,), _Missing(path, "V1 replay closure cannot be removed by synchronization"))

    def read_original(pin):
        if pin not in checked:
            try:
                checked[pin] = _original(files, pin, manifests)
            except _Missing as failure:
                checked[pin] = failure
                block((*indexes.get(pin, ()), failure.path), failure)
        answer = checked[pin]
        if isinstance(answer, _Missing):
            raise answer
        return answer

    # Standalone reconciled archives also have an owner and content commitments.
    for path in files:
        if "/scene-file/" not in path:
            continue
        kind, pin = _kind(path)
        if kind == "definition" and (pin in indexes or pin.source in archives):
            try:
                read_original(pin)
            except _Missing:
                pass

    scenes = {}
    response_sources = {}
    notes = {}
    # A changed transcript can invalidate an offline revision even if its head did not change.
    dependent_paths = defaultdict(set)
    for root in archives:
        dependent_paths[root + ":history"].add("/".join(manifest_parts(root)))

    def read_notes(history, owner):
        directory = ("campaigns", history.ref.campaign_id, "transcripts", history.ref.chat_id)
        if any(directory[:n] in uncertain for n in range(5)):
            raise _Missing("/".join(directory), "historical transcript directory contains unreadable entries")
        if history.ref not in notes:
            notes[history.ref] = _pages(files, history, owner, physical[history.ref])
        return notes[history.ref]

    for path in files:
        if "/chats/" not in path:
            continue
        kind, ref = _kind(path)
        if kind != "chat":
            continue
        try:
            if ref in chats:
                _require_current_knowledge_schema(current, files[path], path)
                _replay_dependencies(files, ref, path)
            entry = _history(files[path], ref)
            if entry is None:
                continue
            history, envelope = entry
            chat_owner = envelope.owner
            scenes[ref] = (history, chat_owner)
            if ref in chats:
                dependent_paths[directions.source_for(history.source.archive_id)].update(chats[ref])
            pin = history.source.original_ref(ref)
            if (knowledge_protected(envelope.schema) or envelope.extra.get(KNOWLEDGE_BINDING) is not None) and (
                    ref in chats or pin.source in archives or pin.source in response_archives or ref.campaign_id in scopes):
                dependencies = {path}
                try:
                    _knowledge_dependencies(files, history, envelope, dependencies)
                except (ValueError, TypeError, KeyError) as error:
                    failure = error if isinstance(error, _Missing) else _Missing(path, "invalid V1 visibility dependency")
                    block((*dependencies, failure.path), failure)
                    raise failure from error if failure is not error else None
            if (envelope.extra.get("response_files") or envelope.extra.get("response_state")) and (
                    ref in chats or pin.source in archives or pin.source in response_archives or ref.campaign_id in scopes):
                dependencies = {path}
                try:
                    _responses(files, history, envelope, response_sources, dependencies)
                except _Missing as error:
                    block((*dependencies, error.path), error)
                    raise
            if ref not in chats and pin not in indexes and pin.source not in archives:
                continue
            try:
                linked, source, owner = read_original(pin)
            except _Missing as error:
                raise _Missing(_path(pin), f"original-file index missing or invalid ({error})") from error
            if linked != ref or source != history.source or owner != chat_owner:
                failure = _Missing(_path(pin), "original-file index and historical chat differ in owner or provenance")
                block(indexes.get(pin, ()), failure)
                raise failure
            read_notes(history, chat_owner)
        except _Missing as failure:
            block((*chats.get(ref, ()), failure.path), failure)
        except (ValueError, TypeError, KeyError, AttributeError):
            block(chats.get(ref, ()), _Missing(path, "historical chat metadata is malformed"))
    # Removing a chat or its history marker must also preserve its existing direction revisions.
    for ref in chats.keys() - scenes.keys():
        chat_path = _path(ref)
        if chat_path not in current:
            continue
        try:
            prior = _history(current[chat_path], ref)
        except (ValueError, TypeError, KeyError, AttributeError):
            continue
        if prior is not None:
            dependent_paths[directions.source_for(prior[0].source.archive_id)].update(chats[ref])
    for source in direction_changes.keys() | dependent_paths.keys():
        try:
            manifest_path = "/".join(manifest_parts(source))
            prior = current.get(manifest_path) if manifest_path in writes and manifest_path != resolving else None
            _directions(files, source, revisions.get(source, set()), scenes, read_notes, prior)
        except _Missing as failure:
            block((*direction_changes[source], *dependent_paths[source], failure.path), failure)
    return problems
