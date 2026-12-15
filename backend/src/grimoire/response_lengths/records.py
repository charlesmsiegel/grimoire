"""Content-addressed imported response settings and exact original coordinates."""

from __future__ import annotations

from grimoire.core.identity import SourceRef
from grimoire.scene_instructions.records import digest
from grimoire.scene_material import SourceFile
from grimoire.store import RecordEnvelope


SCHEMA = "grimoire.v1-response-lengths/1"
KIND = "response-lengths"
ORIGINAL_FAMILY = "response_preset"


def library_scope(archive: str) -> str:
    return f"library:{archive}"


def revision(archive: str, scope: str, owner: str, payload: dict) -> RecordEnvelope:
    body = {"archive": archive, "scope": scope, **payload}
    key = digest(body)[:32]
    ref = SourceRef(f"import:{archive}", KIND, f"r-{key}", "v1")
    return RecordEnvelope(ref, body, owner=owner, extra={"schema": SCHEMA})


def original_file(archive: str, source: dict) -> SourceFile:
    return SourceFile(archive, library_scope(archive), source["path"], ORIGINAL_FAMILY,
                      source["sha256"], source["size"])
