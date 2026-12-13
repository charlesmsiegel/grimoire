"""Owner-only current state of an effective imported campaign group."""
from collections.abc import Mapping

from grimoire.core.identity import LegacyId, ScopeRef, SourceRef
from grimoire.migrate_v1 import parse_frontmatter
from grimoire.store import InvalidEnvelope, StoredDefinition, StoreError
from grimoire.textapi import ApiRefused

from ._map import MARKER, ImportRefused
from .authored_scope import campaign_authored_records
from .portrayal_sidecars import (
    Coordinate,
    FieldEvidence,
    _encoded,
    _stage_setting,
    _state,
)

LABELS = {"goals": "Goals", "resources": "Resources", "focus": "Focus",
          "public_perception": "Public perception", "secrets": "Secrets"}
PENDING_OPERATIONS = ("use_group_state_in_play", "investigate_group_state", "review_group_state", "undo_group_state")
_HEADINGS = {value.lower(): key for key, value in LABELS.items()}
_FAILURES = (KeyError, TypeError, ValueError, OSError, StoreError, ImportRefused)


def _heading(line):
    line = line.strip()
    return _HEADINGS.get(line[3:].strip().lower()) if line.startswith("## ") else None


def read_original(raw):
    """Match the tagged groupstate reader, including its unstructured legacy body."""
    try:
        text = (raw or b"").decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    except UnicodeDecodeError:
        return None
    meta, body = parse_frontmatter(text)
    fields = dict.fromkeys(LABELS, "")
    lines = body.splitlines()
    first = next((line for line in lines if line.strip()), "")
    if _heading(first) is None:
        fields["goals"] = body.strip()
    else:
        field, content = None, []
        for line in lines:
            key = _heading(line)
            if key is None:
                content.append(line)
                continue
            if field is not None:
                fields[field] = "\n".join(content).strip()
            field, content = key, []
        fields[field] = "\n".join(content).strip()
    return {**fields, "updated": meta.get("updated", "")}


def _bindings(store, owner, campaign, evidence):
    scope = store.read(ScopeRef(campaign)).record
    marker = scope.payload.get(MARKER)
    if scope.owner != owner or not isinstance(marker, Mapping):
        return []
    legacy = LegacyId.parse(marker["legacy_id"])
    if legacy.archive_id != marker["archive_id"] or not legacy.path.endswith("/campaign.md"):
        raise ValueError("Invalid campaign origin.")
    receipt = evidence.archive(legacy.archive_id)[0]
    if not any(row["legacy_id"] == str(legacy) and row["campaign_id"] == campaign
               for row in receipt.mapping.get("campaigns", ())):
        raise ValueError("Campaign receipt unavailable.")
    root = legacy.path.removesuffix("/campaign.md")
    by_group = {}
    for row in receipt.mapping.get("portrayal_sidecars", ()):
        if row.get("campaign") == campaign and row.get("group") and row.get("status") == "available":
            ref = row["group"]
            by_group[ref] = None if ref in by_group else row
    result = []
    for item in campaign_authored_records(store, campaign):
        if item["family"] != "groups":
            continue
        pin = SourceRef.parse(item["ref"])
        row = by_group.get(str(pin.unpinned()))
        if row is None:
            continue
        definition = store.check_definition(pin)
        source = store.check_source(pin.source)
        if (not isinstance(definition, StoredDefinition) or definition.envelope.owner != owner
                or isinstance(source, str) or source.manifest.owner != owner):
            continue
        origin = definition.envelope.payload.get("v1_record")
        if not isinstance(origin, Mapping) or origin.get("legacy_id") != row["group_legacy_id"]:
            continue
        coord = Coordinate(legacy.archive_id, f"cast:{legacy.archive_id}:{campaign}",
                           f"{root}/groups/{item['id']}", "group_state")
        if row["legacy_id"] != coord.legacy or SourceRef.parse(row["ref"]).unpinned() != coord.ref:
            continue
        result.append((pin, coord, item))
    return result


def _open(store, owner, coord, evidence):
    source, data, raw, _ = _state(store, coord, owner, evidence)
    original = read_original(raw)
    if source is None or raw is None or original is None:
        raise ValueError("The imported group state is unavailable.")
    setting = data["setting"]
    fields = {key: original[key] for key in LABELS}
    if setting is not None:
        if not isinstance(setting, Mapping) or set(setting) != LABELS.keys() or not all(
            isinstance(value, str) for value in setting.values()
        ):
            raise ValueError("Invalid group state revision.")
        fields = dict(setting)
    return source, data, raw, fields, original["updated"] if setting is None else ""


def directory(store, owner, campaign):
    with store.read_pass():
        evidence = FieldEvidence(store)
        groups = []
        for pin, coord, item in _bindings(store, owner, campaign, evidence):
            status = "ok"
            try:
                _open(store, owner, coord, evidence)
            except ApiRefused as error:
                status = "unavailable:" + error.reason
            except _FAILURES:
                status = "unavailable:unverified"
            groups.append({"id": item["id"], "name": item["name"], "ref": str(pin), "status": status})
        return groups


def view(store, handle, owner, campaign, group, *, edit=None):
    try:
        with store.read_pass():
            evidence = FieldEvidence(store)
            match = [(coord, item) for pin, coord, item in _bindings(store, owner, campaign, evidence)
                     if pin == group or pin.unpinned() == group]
            if len(match) != 1:
                raise ValueError("Select the effective imported group.")
            coord, item = match[0]
            source, data, raw, fields, updated = _open(store, owner, coord, evidence)
            if edit is not None:
                expected, submitted = edit
                if group.revision is None or expected != source.etag:
                    raise ApiRefused("changed", "The group state changed. Reopen the editor.")
                if set(submitted) != LABELS.keys() or not all(isinstance(value, str) for value in submitted.values()):
                    raise ApiRefused("invalid_field", "Save the group fields shown in the editor.")
                proposed = {key: value.replace("\r\n", "\n").replace("\r", "\n").strip()
                            for key, value in submitted.items()}
                if proposed != fields:
                    tx = store.transaction()
                    _stage_setting(store, tx, owner, coord, source, data, proposed)
                    tx.commit(handle)
                    return view(store, handle, owner, campaign, group)
            return {**fields, "name": item["name"], "updated": updated, "original": _encoded(raw),
                    "etag": source.etag, "path": coord.path}
    except ApiRefused:
        raise
    except InvalidEnvelope as error:
        raise ApiRefused("group_state_invalid", str(error)) from error
    except _FAILURES as error:
        raise ApiRefused("guidance_unavailable", "The group state or its source cannot be verified.") from error
