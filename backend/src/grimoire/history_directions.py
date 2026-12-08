"""Portable coordinates and content commitments for owner-edited inline V1 directions."""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping

from grimoire.core.identity import SourceRef

SCHEMA = "grimoire.v1-history-direction/1"


def source_for(archive):
    return f"import:{archive}:history"


def check_manifest(archive, owner, manifest):
    if (manifest.source != source_for(archive) or manifest.owner != owner
            or manifest.extra.get("history_directions") != archive):
        raise ValueError("direction archive owner, address or origin differs")


def direction_ref(history, ordinal):
    coordinate = [str(history.ref), history.source.sha256, ordinal]
    entity = hashlib.sha256(json.dumps(coordinate).encode()).hexdigest()[:24]
    return SourceRef(source_for(history.source.archive_id), "v1-direction", "d-" + entity)


def revision_of(data):
    return "r-" + hashlib.sha256(json.dumps(dict(data), sort_keys=True).encode()).hexdigest()[:32]


def verified_text(history, ordinal, owner, ref, env):
    data = env.payload
    if (env.address != ref or env.owner != owner or env.extra.get("schema") != SCHEMA
            or not isinstance(data, Mapping) or set(data) != {"chat", "ordinal", "original_sha256", "previous", "text"}
            or data["chat"] != str(history.ref) or type(data["ordinal"]) is not int or data["ordinal"] != ordinal
            or data["original_sha256"] != history.source.sha256 or not isinstance(data["text"], str)
            or not isinstance(data["previous"], str)
            or not re.fullmatch(r"original|r-[0-9a-f]{32}", data["previous"])
            or ref != direction_ref(history, ordinal).at(revision_of(data))):
        raise ValueError("direction revision or coordinates differ")
    return data["text"]
