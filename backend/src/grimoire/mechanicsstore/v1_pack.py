"""Canonical, pinned pack members. The reference to one rule is independent of other rule sizes."""
from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, replace

from grimoire.core.identity import SourceRef
from grimoire.migrate_v1 import released_packs
from grimoire.migrate_v1._text import decode, parse_frontmatter
from grimoire.store.jsonfmt import thaw
from grimoire.store import RecordEnvelope, SourceManifest, StoredDefinition

CHUNK_BYTES = 192 * 1024
PAGE_MEMBERS = 128


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _hash_json(data):
    return _digest(json.dumps(thaw(data), ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode())


def _schema(kind):
    return f"grimoire.{kind}/1"


def pack_ref(archive, module, origin="user"):
    identity = module if origin == "user" else [origin, module]
    return SourceRef(f"import:{archive}:mechanics", "rules-pack", "p-" + _hash_json(identity)[:24])


def _record(base, data, owner):
    ref = base.at("r-" + _hash_json(data)[:32])
    return RecordEnvelope(ref, data, owner=owner, extra={"schema": _schema(ref.kind)})


def _head_ref(base):
    source = base.source.removesuffix(":mechanics") + ":edit-" + _hash_json(str(base))[:24]
    return SourceRef(source, "rules-head", "current")


def _witness(base, owner):
    ref = SourceRef(base.source, "rules-witness", f"w-{base.kind}-{base.entity_id}")
    return _record(ref, {"subject": str(base)}, owner)


def witnessed(store, base, owner):
    record = _witness(base, owner)
    found = store.check_definition(record.address.unpinned())
    if found == "missing_entity":
        return False
    if not isinstance(found, StoredDefinition) or found.envelope != record:
        raise ValueError("The independent rules record has a damaged creation witness.")
    return True


def _edit_head(store, base, owner):
    head = _head_ref(base)
    source = store.check_source(head.source)
    if source == "missing_source":
        return head, None
    if (isinstance(source, str) or source.manifest.owner != owner
            or source.manifest.extra.get("rules_record") != str(base)):
        raise ValueError("The edited rules record has a different owner or origin.")
    return head, source


def current_revision(store, manifest, base, owner):
    archived = manifest.heads.get(f"{base.kind}/{base.entity_id}")
    if not archived:
        return None
    head, source = _edit_head(store, base, owner)
    if source is None:
        if witnessed(store, base, owner):
            raise ValueError("The independently edited rules head is missing.")
        return archived
    if source.manifest.extra.get("archive_revision", archived) != archived:
        raise ValueError("The shared and independently edited rules heads have both changed.")
    revision = source.manifest.heads.get("rules-head/current")
    if revision is None:
        raise ValueError("The current rules revision was removed.")
    data = _read(store, head.at(revision), head, owner)
    pin = SourceRef.parse(data["active"])
    if data["subject"] != str(base) or pin.unpinned() != base or not pin.pinned:
        raise ValueError("The edited rules revision belongs to a different record.")
    return pin.revision


def publish_head(store, txn, pin, owner):
    """Publish each mutable choice under its own source. Pack members stay immutable."""
    base = pin.unpinned()
    head, source = _edit_head(store, base, owner)
    if source:
        manifest = source.manifest
    else:
        archived = store.read_source(base.source).manifest.heads[f"{base.kind}/{base.entity_id}"]
        manifest = SourceManifest(head.source, owner, "Rules revision",
                                  extra={"rules_record": str(base), "archive_revision": archived})
    record = _record(head, {"subject": str(base), "active": str(pin)}, owner)
    stage_immutable(store, txn, _witness(base, owner), owner)
    stage_immutable(store, txn, record, owner)
    heads = {**manifest.heads, "rules-head/current": record.address.revision}
    txn.put(replace(manifest, heads=heads), source.etag if source else None)


def _member_ref(base, path, role, digest=None):
    coordinates = [str(base), path] if digest is None else [str(base), path, role, digest]
    return SourceRef(base.source, "rules-member", "m-" + _hash_json(coordinates)[:24])


def _member_records(base, path, role, raw, owner, *, immutable=False):
    digest = _digest(raw)
    member = _member_ref(base, path, role, digest if immutable else None)
    chunks = []
    for index, start in enumerate(range(0, len(raw), CHUNK_BYTES)):
        chunk = SourceRef(base.source, "rules-chunk", member.entity_id + "-" + str(index))
        record = _record(chunk, {"member": str(member), "index": index,
                                 "data": base64.b64encode(raw[start:start+CHUNK_BYTES]).decode("ascii")}, owner)
        yield record
        chunks.append(str(record.address))
    record = _record(member, {"pack": str(base), "path": path, "role": role,
                              "size": len(raw), "sha256": digest, "chunks": chunks}, owner)
    yield record


def make_records(base, pack, read, owner):
    """Yield verified immutable member chunks, ordered directory pages, then the pack revision."""
    entries, pages = [], []
    climates = {}
    if pack.get("climates"):
        from .v1_climates import climate_records
        for row in pack["climates"]:
            for record in climate_records(base.source, row, read, owner):
                yield record
            climates[row["id"]] = str(record.address)
    origin = pack.get("origin", "user")
    if origin == released_packs.RELEASE:
        read = released_packs.read
    for position, row in enumerate(pack["members"], 1):
        path = row["path"].removeprefix(pack["path"] + "/")
        raw = read(row["path"])
        if len(raw) != row["size"] or _digest(raw) != row["sha256"]:
            raise ValueError("pack member differs from its reviewed digest")
        for record in _member_records(base, path, row["role"], raw, owner):
            yield record
        entries.append({"path": path, "role": row["role"], "ref": str(record.address)})
        if len(entries) == PAGE_MEMBERS or position == len(pack["members"]):
            page = SourceRef(base.source, "rules-page", base.entity_id + "-" + str(len(pages)))
            record = _record(page, {"pack": str(base), "index": len(pages), "entries": entries}, owner)
            yield record
            pages.append(str(record.address))
            entries = []
    yield _record(base, {"id": pack["id"], "origin": origin, "name": pack["name"], "pages": pages,
                         "files": len(pack["members"]), "load_errors": pack.get("load_errors", []),
                         "has_css": bool(pack.get("has_css")), **({"climates": climates} if climates else {})}, owner)


@dataclass(frozen=True)
class Pack:
    ref: SourceRef
    id: str
    name: str
    members: Mapping
    load_errors: tuple
    has_css: bool
    climates: Mapping


def _read(store, ref, base, owner):
    if ref.unpinned() != base or not ref.pinned:
        raise ValueError("unexpected pack member address")
    found = store.check_definition(ref)
    if not isinstance(found, StoredDefinition):
        raise ValueError("missing pack member")
    env = found.envelope
    if (env.owner != owner or env.address != ref or env.extra.get("schema") != _schema(ref.kind)
            or not isinstance(env.payload, Mapping) or ref.revision != "r-" + _hash_json(env.payload)[:32]):
        raise ValueError("pack member owner, schema or digest differs")
    return env.payload


def open_pack(store, ref, *, owner):
    with store.read_pass():
        parts = ref.source.split(":")
        if len(parts) != 3 or parts[0] != "import" or parts[2] != "mechanics" or ref.kind != "rules-pack":
            raise ValueError("invalid imported pack address")
        source = store.check_source(ref.source)
        if (isinstance(source, str) or source.manifest.owner != owner
                or source.manifest.extra.get("rules_archive") != parts[1]):
            raise ValueError("rules archive owner or provenance differs")
        base = ref.unpinned()
        if not ref.pinned:
            head = current_revision(store, source.manifest, base, owner)
            if not head:
                raise ValueError("rules pack has no current revision")
            ref = ref.at(head)
        body = _read(store, ref, base, owner)
        if pack_ref(parts[1], body["id"], body.get("origin", "user")) != base:
            raise ValueError("rules pack identity differs")
        members = {}
        for seq, pin in enumerate(body["pages"]):
            page = SourceRef(base.source, "rules-page", base.entity_id + "-" + str(seq))
            actual = SourceRef.parse(pin)
            if actual.source != base.source or actual.kind != page.kind:
                raise ValueError("rules directory page differs")
            data = _read(store, actual, actual.unpinned(), owner)
            if actual.unpinned() != page and actual.unpinned() != _page_ref(page, data):
                raise ValueError("rules directory page coordinates differ")
            if data["index"] != seq or data["pack"] != str(base) or not 0 < len(data["entries"]) <= PAGE_MEMBERS:
                raise ValueError("rules directory page differs")
            for row in data["entries"]:
                path = row["path"]
                target = SourceRef.parse(row["ref"])
                if (path in members or target.unpinned() != _member_ref(base, path, row["role"], row.get("sha256"))
                        or not target.pinned):
                    raise ValueError("ambiguous or misattributed rules member")
                members[path] = (row["role"], target)
        if len(members) != body["files"] or "module.md" not in members:
            raise ValueError("rules directory is incomplete")
        climates = body.get("climates", {})
        if not isinstance(climates, Mapping):
            raise ValueError("The pack refers to another archive's climate.")
        for pointer in climates.values():
            climate = SourceRef.parse(pointer)
            if climate.source != base.source or climate.kind != "rules-climate" or not climate.pinned:
                raise ValueError("The pack's climate reference is invalid.")
        return Pack(ref, body["id"], body["name"], members, tuple(body.get("load_errors", ())), bool(body.get("has_css")), climates)


def read_member(store, pack, path, *, owner):
    with store.read_pass():
        role, pin = pack.members[path]
        base = pack.ref.unpinned()
        return member_bytes(store, base, path, role, pin, owner)


def _member_index(store, base, path, role, pin, owner):
    expected = pin.unpinned()
    if expected.source != base.source or expected.kind != "rules-member":
        raise ValueError("rules member coordinates differ")
    data = _read(store, pin, expected, owner)
    if (data["pack"] != str(base) or data["path"] != path or data["role"] != role
            or expected not in (_member_ref(base, path, role), _member_ref(base, path, role, data["sha256"]))):
        raise ValueError("rules member coordinates differ")
    size = data["size"]
    if type(size) is not int or size < 0 or len(data["chunks"]) != (size + CHUNK_BYTES - 1) // CHUNK_BYTES:
        raise ValueError("rules member chunk count differs")
    return expected, data


def _chunk_bytes(store, expected, data, index, owner):
    address = SourceRef.parse(data["chunks"][index])
    chunk = SourceRef(expected.source, "rules-chunk", expected.entity_id + "-" + str(index))
    part = _read(store, address, chunk, owner)
    if part["index"] != index or part["member"] != str(expected):
        raise ValueError("rules chunk coordinates differ")
    raw = base64.b64decode(part["data"], validate=True)
    if len(raw) != min(data["size"] - index * CHUNK_BYTES, CHUNK_BYTES):
        raise ValueError("rules chunk size differs")
    return raw


def original_chunk(store, pack, path, index, owner):
    """Return one bounded part of the original member verified against the archive manifest."""
    manifest = store.read_source(pack.ref.source).manifest
    pin = pack.ref.at(manifest.extra["original_packs"]["rules-pack/" + pack.ref.entity_id])
    original = pack if pack.ref == pin else open_pack(store, pin, owner=owner)
    role, member = original.members[path]
    expected, info = _member_index(store, original.ref.unpinned(), path, role, member, owner)
    count = len(info["chunks"])
    if type(index) is not int or not 0 <= index < max(1, count):
        raise ValueError("original file part outside its recorded range")
    raw = _chunk_bytes(store, expected, info, index, owner) if count else b""
    return {"path": path, "original": str(pin), "parts": count, "size": info["size"], "sha256": info["sha256"],
            "base64": base64.b64encode(raw).decode("ascii")}


def member_bytes(store, base, path, role, pin, owner):
    expected, data = _member_index(store, base, path, role, pin, owner)
    buffer = bytearray()
    for index in range(len(data["chunks"])):
        buffer.extend(_chunk_bytes(store, expected, data, index, owner))
    if len(buffer) != data["size"] or _digest(buffer) != data["sha256"]:
        raise ValueError("rules member bytes differ")
    return bytes(buffer)


def stage_revision(store, txn, heads, record, owner):
    key = f"{record.address.kind}/{record.address.entity_id}"
    heads[key] = record.address.revision
    stage_immutable(store, txn, record, owner)


def stage_immutable(store, txn, record, owner):
    existing = store.check_definition(record.address)
    if isinstance(existing, StoredDefinition):
        _read(store, record.address, record.address.unpinned(), owner)
    else:
        txn.put(record, None)


def _page_ref(page, data):
    return SourceRef(page.source, page.kind, "d-" + _hash_json(data)[:24])


def edit_member(store, handle, expected, path, raw, *, owner):
    """Replace one member, its directory page and the current head in one native transaction."""
    if not expected.pinned or not isinstance(raw, bytes):
        raise ValueError("an edit needs a pinned pack and bytes")
    with store.read_pass():
        pack = open_pack(store, expected.unpinned(), owner=owner)
        if pack.ref != expected:
            raise ValueError("the pack changed; reopen it before editing")
        if path not in pack.members:
            raise ValueError("choose an existing pack member")
        if read_member(store, pack, path, owner=owner) == raw:
            return expected
        from .v1_rules import compile_members

        def proposed_bytes(member_path):
            return raw if member_path == path else read_member(store, pack, member_path, owner=owner)

        rules = compile_members(pack, proposed_bytes)
        if rules["errors"]:
            raise ValueError("Cannot publish this rules pack: " + "; ".join(rules["errors"]))
        base = pack.ref.unpinned()
        root = _read(store, pack.ref, base, owner)
        role, old_member = pack.members[path]
        txn = store.transaction()

        for member in _member_records(base, path, role, raw, owner, immutable=True):
            stage_immutable(store, txn, member, owner)
        pages = list(root["pages"])
        index = list(pack.members).index(path) // PAGE_MEMBERS
        page = SourceRef.parse(pages[index])
        data = _read(store, page, page.unpinned(), owner)
        entries = [{**row, "ref": str(member.address), "sha256": _digest(raw)} if row["ref"] == str(old_member) else dict(row)
                   for row in data["entries"]]
        directory = {**data, "entries": entries}
        revised_page = _record(_page_ref(page, directory), directory, owner)
        stage_immutable(store, txn, revised_page, owner)
        pages[index] = str(revised_page.address)
        name = pack.name
        if path == "module.md":
            name = parse_frontmatter(decode(raw))[0].get("name") or pack.id
        updated = _record(base, {**root, "name": name, "pages": pages}, owner)
        stage_immutable(store, txn, updated, owner)
        publish_head(store, txn, updated.address, owner)
        txn.commit(handle)
        return updated.address
