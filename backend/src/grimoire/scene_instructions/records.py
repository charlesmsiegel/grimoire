"""Each editable direction has its own sync head and immutable, source-qualified revisions."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, replace

from grimoire.core.identity import SourceRef
from grimoire.store import RecordEnvelope, SourceManifest, StoredDefinition, StoredSource
from grimoire.store.jsonfmt import thaw
from grimoire.store.layout import manifest_parts
from grimoire.sync.turns import open_conflicts

SCHEMA = "grimoire.scene-instruction/1"


class InstructionRefused(ValueError):
    def __init__(self, reason, message):
        self.reason = reason
        super().__init__(message)


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


@dataclass(frozen=True)
class Field:
    archive: str
    scope: str
    level: str
    target: str
    original: str
    initial: object

    @property
    def key(self):
        return [self.archive, self.scope, self.level, self.target]

    @property
    def ref(self):
        return SourceRef("import:" + self.archive + ":i-" + digest(self.key)[:32], "direction", "value")


def current(store, field, owner):
    ref = field.ref
    path = "/".join(manifest_parts(ref.source))
    conflicts, complete = open_conflicts(store, path, (path,))
    if not complete or path in conflicts:
        raise InstructionRefused("instruction_conflict", "Resolve the conflicting instruction before using it.")
    found = store.check_source(ref.source)
    if found == "missing_source":
        return field.initial, "source-" + digest([field.key, field.original, field.initial]), None
    if not isinstance(found, StoredSource):
        raise InstructionRefused("instruction_unavailable", "The instruction source is unreadable.")
    return revision_value(store, field, owner, found.manifest), found.etag, found


def revision_value(store, field, owner, manifest):
    ref = field.ref
    if (manifest.source != ref.source or manifest.owner != owner or
            thaw(manifest.extra.get("instruction")) != field.key):
        raise InstructionRefused("instruction_unavailable", "The instruction head has another owner or coordinate.")
    revision = manifest.heads.get("direction/value")
    item = store.check_definition(ref.at(revision)) if revision else None
    if (not isinstance(item, StoredDefinition) or item.envelope.owner != owner or
            item.envelope.extra.get("schema") != SCHEMA or not isinstance(item.envelope.payload, Mapping)):
        raise InstructionRefused("instruction_unavailable", "The current instruction revision is unavailable.")
    payload = thaw(item.envelope.payload)
    if (payload.get("key") != field.key or payload.get("original") != field.original or
            revision != "r-" + digest(payload)[:32]):
        raise InstructionRefused("instruction_basis_changed", "The source or scope of this instruction changed.")
    return payload["value"]


def stage(store, txn, field, owner, value, expected):
    before, version, found = current(store, field, owner)
    if version != expected:
        raise InstructionRefused("changed", "The instruction changed after it was opened.")
    if before == value:
        return False
    ref = field.ref
    parent = str(ref.at(found.manifest.heads["direction/value"])) if found else None
    data = {"key": field.key, "original": field.original, "parent": parent, "value": value}
    revision = "r-" + digest(data)[:32]
    pin = ref.at(revision)
    record = RecordEnvelope(pin, data, owner=owner, extra={"schema": SCHEMA})
    old = store.check_definition(pin)
    if isinstance(old, StoredDefinition):
        if old.envelope != record:
            raise InstructionRefused("instruction_conflict", "The instruction revision has different contents.")
    else:
        txn.put(record, None)
    if found:
        manifest = replace(found.manifest, heads={**found.manifest.heads, "direction/value": revision})
    else:
        manifest = SourceManifest(ref.source, owner, heads={"direction/value": revision}, extra={"instruction": field.key})
    txn.put(manifest, found.etag if found else None)
    return True
