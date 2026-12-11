"""Immutable, archive-qualified climate dependencies of copied locations."""
from grimoire.core.identity import SourceRef
from grimoire.migrate_v1._mechanics import climate_document

from .v1_pack import _digest, _hash_json, _member_records, _read, _record, member_bytes


def _ref(source, ident, digest):
    return SourceRef(source, "rules-climate", "c-" + _hash_json([ident, digest])[:24])


def climate_records(source, row, read, owner):
    ident, path = row["id"], row["path"]
    if path != f"climates/{ident}.json":
        raise ValueError("Unexpected climate registry path.")
    raw = read(path)
    digest = _digest(raw)
    if digest != row["sha256"] or len(raw) != row["size"]:
        raise ValueError("Climate dependency differs from the reviewed bytes.")
    climate_document(raw, ident)
    base = _ref(source, ident, digest)
    for member in _member_records(base, path, "climate", raw, owner, immutable=True):
        yield member
    yield _record(base, {"id": ident, "member": str(member.address), "sha256": digest}, owner)


def climate_bytes(store, pin, ident, owner):
    parts = pin.source.split(":")
    if len(parts) != 3 or parts[0] != "import" or parts[2] != "mechanics" or pin.kind != "rules-climate":
        raise ValueError("The climate comes from a different source.")
    with store.read_pass():
        source = store.read_source(pin.source).manifest
        if source.owner != owner or source.extra.get("rules_archive") != parts[1]:
            raise ValueError("The climate source has a different owner or archive.")
        data = _read(store, pin, pin.unpinned(), owner)
        base = _ref(pin.source, ident, data["sha256"])
        if data["id"] != ident or pin.unpinned() != base:
            raise ValueError("The climate belongs to another registry entry.")
        raw = member_bytes(store, base, f"climates/{ident}.json", "climate", SourceRef.parse(data["member"]), owner)
        if _digest(raw) != data["sha256"]:
            raise ValueError("The original climate bytes are unavailable.")
        climate_document(raw, ident)
        return raw
