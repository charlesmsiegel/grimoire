"""Validate the affected V1 history bundles against the receiver's proposed canonical files."""
from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Mapping

from grimoire.chats import CHAT_SCHEMA, chat_from_payload
from grimoire.core.identity import ChatRef, SourceRef, TranscriptRef
from grimoire.history_original import ORIGINAL_SCHEMA, OriginalUnavailable, decode_part, descriptors
from grimoire.recovered_history import (
    RECOVERED_CHAT_SCHEMA, HistorySource, history_page_from_payload, recovered_chat_from_payload,
)
from grimoire.store.envelope import parse_record, parse_scope_record, parse_source
from grimoire.store.jsonfmt import etag, parse_strict
from grimoire.store.layout import address_parts, classify, manifest_parts


class _Missing(ValueError):
    def __init__(self, path, detail):
        super().__init__(detail)
        self.path = path


def _path(ref):
    return "/".join(address_parts(ref))


def _kind(path):
    parts = tuple(path.split("/"))
    if (parts[:2] == ("sources", "import") or
            parts[0] == "campaigns" and len(parts) >= 4 and parts[2] in ("chats", "transcripts")):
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
    total = 0
    checksum = hashlib.sha256()
    for seq, item in enumerate(chunks, 1):
        chunk_path = _path(SourceRef.parse(item["ref"]))
        chunk = _document(files, chunk_path, parse_record, "original chunk missing or malformed")
        try:
            part = decode_part(item, seq, chunk, etag(files[chunk_path]), root.owner)
        except (TypeError, ValueError, KeyError, AttributeError) as error:
            raise _Missing(chunk_path, "original chunk owner, ordinal, pin or bytes differ") from error
        total += len(part)
        checksum.update(part)
    if total != source.size or checksum.hexdigest() != source.sha256:
        raise _Missing(path, "assembled original differs from its reviewed byte length or SHA-256")
    return ref, source, root.owner


def _pages(files, chat, owner):
    next_ordinal = 0
    for seq in range(chat.first_page, chat.first_page + chat.page_count):
        ref = TranscriptRef(chat.ref.campaign_id, chat.ref.chat_id, seq)
        path = _path(ref)
        page = _document(files, path, parse_scope_record, "historical transcript page missing or malformed")
        try:
            posts = history_page_from_payload(ref, page.schema, page.payload)
            if (page.address != ref or page.owner != owner or posts.source_sha256 != chat.source.sha256
                    or posts.posts[0].ordinal != next_ordinal):
                raise ValueError("historical page provenance or ordinal does not match")
        except (TypeError, ValueError, KeyError, AttributeError) as error:
            raise _Missing(path, "historical transcript page owner, source, address or ordinals differ") from error
        next_ordinal += len(posts.posts)


def needs_check(writes, removals):
    for path in (*writes, *removals):
        kind, ref = _kind(path)
        if kind in ("chat", "transcript", "manifest") or (kind == "definition" and
                ref.kind in ("scene-file", "scene-file-chunk")):
            return True
    return False


def invalid_changes(current, writes, removals=(), *, inspect=()):
    """Return conflicts only for proposed participants. Unrelated scenes can still sync.

    Chunk addresses identify their index; transcript addresses identify their chat. A changed
    index or archive manifest can also affect an existing, unchanged chat. Read each affected
    original once, hashing its bounded chunks incrementally. A claimed page range stops at its
    first missing file, even when its untrusted declared count vastly exceeds the real library.
    """
    changed = set(writes) | set(removals) | set(inspect)
    indexes, chats, archives = defaultdict(set), defaultdict(set), set()
    for path in changed:
        kind, ref = _kind(path)
        if kind == "manifest" and ref.count(":") == 1:
            archives.add(ref)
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
    if not (indexes or chats or archives):
        return {}
    files = current
    if writes or removals:
        files = {**current, **writes}
        for path in removals:
            files.pop(path, None)
    problems = {}
    checked = {}
    manifests = {}

    def block(paths, failure):
        for path in paths:
            if path in changed:
                problems[path] = f"{failure}: {failure.path}"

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

    for path in files:
        if "/chats/" not in path:
            continue
        kind, ref = _kind(path)
        if kind != "chat" or (ref not in chats and not (indexes or archives)):
            continue
        try:
            document = parse_strict(files[path])
        except (TypeError, ValueError):
            continue
        if not isinstance(document, Mapping):
            continue
        schema = document.get("schema")
        payload = document.get("payload")
        if schema == CHAT_SCHEMA and isinstance(payload, Mapping) and "v1_history" in payload:
            payload = payload["v1_history"]
        elif schema != RECOVERED_CHAT_SCHEMA:
            continue
        try:
            env, _ = parse_scope_record(document)
            history = recovered_chat_from_payload(ref, RECOVERED_CHAT_SCHEMA, payload)
            pin = history.source.original_ref(ref)
            if ref not in chats and pin not in indexes and pin.source not in archives:
                continue
            if env.address != ref or not env.owner:
                raise _Missing(path, "historical chat address or owner differs")
            if env.schema == CHAT_SCHEMA:
                chat_from_payload(ref, env.schema, env.payload)
            try:
                linked, source, owner = read_original(pin)
            except _Missing as error:
                raise _Missing(_path(pin), f"original-file index missing or invalid ({error})") from error
            if linked != ref or source != history.source or owner != env.owner:
                failure = _Missing(_path(pin), "original-file index and historical chat differ in owner or provenance")
                block(indexes.get(pin, ()), failure)
                raise failure
            _pages(files, history, env.owner)
        except _Missing as failure:
            block((*chats.get(ref, ()), failure.path), failure)
        except (ValueError, TypeError, KeyError, AttributeError):
            block(chats.get(ref, ()), _Missing(path, "historical chat metadata is malformed"))
    return problems
