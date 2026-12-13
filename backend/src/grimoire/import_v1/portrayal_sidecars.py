"""Per-file V1 portrayal guidance. Each editable field has its own sync manifest and revision chain."""
from __future__ import annotations

import base64
import hashlib
import json
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, replace

from grimoire.core.identity import InstanceRef, LegacyId, SourceRef
from grimoire.migrate_v1 import parse_frontmatter
from grimoire.store import RecordEnvelope, SourceManifest, StoredDefinition, StoreError
from grimoire.store.jsonfmt import thaw
from grimoire.textapi.errors import ApiRefused

from ._map import MARKER

FIELD_FILES = {"tagline": "tagline.md", "voice_anchor": "voice_anchor.md", "voice_drift": "voice_drift.md",
               "dossier": "dossier.md", "state": "state.md", "group_state": "state.md"}
CHUNK_BYTES = 96 * 1024
SCHEMA = "grimoire.portrayal-field/1"
ORIGINAL_SCHEMA = "grimoire.portrayal-original/1"


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def content_id(value):
    return digest(json.dumps(thaw(value), sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode())


@dataclass(frozen=True)
class Coordinate:
    archive: str
    owner_source: str
    folder: str
    field: str
    file_name: str | None = None

    def __post_init__(self):
        if self.file_name is not None and (
            self.field != "group_state" or not isinstance(self.file_name, str)
            or self.file_name.casefold() != FIELD_FILES[self.field]
        ):
            raise ValueError("Invalid group-state filename.")

    @property
    def fields(self):
        fields = {"archive": self.archive, "owner_source": self.owner_source, "folder": self.folder, "field": self.field}
        if self.file_name is not None:
            fields["file_name"] = self.file_name
        return fields

    @property
    def source(self):
        return f"guidance:{self.archive}:{content_id(self.fields)[:24]}"

    @property
    def path(self):
        return f"{self.folder}/{self.file_name or FIELD_FILES[self.field]}"

    @property
    def legacy(self):
        return str(LegacyId(self.archive, self.path))

    @property
    def ref(self):
        return SourceRef(self.source, "guidance", "current")


def _encoded(raw):
    return base64.b64encode(raw).decode("ascii")


@dataclass(frozen=True)
class Setting:
    text: str = ""
    nonce: str = ""
    disabled: bool = False
    malformed: bool = False
    fingerprint: str = ""

    @classmethod
    def read(cls, field, raw, authored):
        if field in ("state", "group_state"):
            try:
                text = (raw or b"").decode("utf-8")
            except UnicodeDecodeError:
                return cls(malformed=True)
            if field == "group_state":  # The dedicated editor interprets the five fields.
                return cls()
            return cls(parse_frontmatter(text.replace("\r\n", "\n").replace("\r", "\n"))[1].strip())
        if isinstance(authored, str):  # Native tagline.
            return cls(authored)
        if isinstance(authored, Mapping):
            return cls(**authored)
        if raw is None:
            return cls()
        try:
            text = raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
        except UnicodeDecodeError:
            return cls(malformed=True)
        if field in ("tagline", "dossier"):
            return cls(text.strip())
        meta, body = parse_frontmatter(text)
        if field == "voice_drift":
            return cls(body.strip(), fingerprint=str(meta.get("anchor") or ""))
        return cls(body.strip(), str(meta.get("id") or ""), str(meta.get("disabled", "")).strip().lower() == "true")

    def authored(self, field, submitted, inherited, campaign):
        text = submitted.replace("\r\n", "\n").replace("\r", "\n").strip()
        if field in ("tagline", "dossier"):
            return Setting(text)
        if not text:
            return Setting(disabled=bool(campaign and (self.disabled or self.text or inherited.text)))
        if self.text == text or (not self.disabled and not self.text and text.split() == inherited.text.split()):
            return self
        return Setting(text, self.nonce or uuid.uuid4().hex)

    def matches_anchor(self, text, nonce):
        return not self.fingerprint or any(
            self.fingerprint == anchor_fingerprint(form, nonce) for form in (" ".join(text.split()), text.strip()))


def _revision(base, data, owner, schema):
    return RecordEnvelope(base.at("r-" + content_id(data)[:24]), data, owner=owner, extra={"schema": schema})


def capture(coord, raw, owner):
    chunks = []
    for i, offset in enumerate(range(0, len(raw), CHUNK_BYTES)):
        payload = {"coordinates": coord.fields, "ordinal": i, "bytes": _encoded(raw[offset:offset + CHUNK_BYTES])}
        record = _revision(SourceRef(coord.source, "original", f"part-{i}"), payload, owner, ORIGINAL_SCHEMA)
        chunks.append(str(record.address))
        yield record
    yield _revision(coord.ref, {"coordinates": coord.fields, "original": {"sha256": digest(raw), "chunks": chunks},
                                "setting": None}, owner, SCHEMA)


def _read_record(store, ref, owner, schema, coord):
    found = store.check_definition(ref)
    if (not isinstance(found, StoredDefinition) or found.ref != ref or found.envelope.owner != owner
            or found.envelope.extra.get("schema") != schema or not isinstance(found.envelope.payload, Mapping)):
        raise ValueError("Unverified portrayal record.")
    data = found.envelope.payload
    if data.get("coordinates") != coord.fields or ref.revision != "r-" + content_id(data)[:24]:
        raise ValueError("Portrayal record identity changed.")
    return data


def _original(store, coord, descriptor, owner):
    if descriptor is None:
        return None
    parts = []
    for i, pin in enumerate(descriptor["chunks"]):
        ref = SourceRef.parse(pin)
        if ref.unpinned() != SourceRef(coord.source, "original", f"part-{i}"):
            raise ValueError("Unexpected original part.")
        payload = _read_record(store, ref, owner, ORIGINAL_SCHEMA, coord)
        if payload.get("ordinal") != i:
            raise ValueError("Original order changed.")
        parts.append(base64.b64decode(payload["bytes"], validate=True))
    raw = b"".join(parts)
    if digest(raw) != descriptor["sha256"]:
        raise ValueError("Portrayal original changed.")
    return raw


def reviewed_original(store, owner, legacy_id, pin):
    """Read only the immutable bytes named in this archive's owner-reviewed mapping, including unattached fields."""
    from ._plan import _path_of, read_receipts

    try:
        legacy = LegacyId.parse(legacy_id)
        with store.read_pass():
            receipt = read_receipts(store, legacy.archive_id)
            if not any(r["legacy_id"] == legacy_id and r["ref"] == str(pin)
                       for r in receipt.mapping.get("portrayal_sidecars", ())):
                raise ValueError("Missing file receipt.")
            stored = store.check_definition(pin)
            if not isinstance(stored, StoredDefinition) or receipt.written.get(_path_of(pin)) != stored.etag:
                raise ValueError("The imported file changed.")
            coord = Coordinate(**stored.envelope.payload["coordinates"])
            if coord.legacy != legacy_id or pin.unpinned() != coord.ref:
                raise ValueError("Different file coordinates.")
            data = _read_record(store, pin, owner, SCHEMA, coord)
            raw = _original(store, coord, data["original"], owner)
            return {"path": coord.path, "bytes": _encoded(raw), "sha256": digest(raw)}
    except (TypeError, KeyError, ValueError) as error:
        raise ApiRefused("guidance_unavailable", "The reviewed original file cannot be verified.") from error


class FieldEvidence:
    """Receipt and per-file indexes scoped to one read pass, shared by a cast or picker."""

    def __init__(self, store):
        self.store = store
        self.archives = {}
        self.campaigns = {}

    def archive(self, archive):
        from ._plan import read_receipts

        if archive not in self.archives:
            receipt = read_receipts(self.store, archive)
            actors = {}
            for row in receipt.mapping.get("definitions", ()):
                pin = SourceRef.parse(row["ref"])
                actors.setdefault((row["legacy_id"], pin.unpinned()), []).append(pin)
            originals = {r["legacy_id"]: r for r in receipt.mapping.get("portrayal_sidecars", ())}
            self.archives[archive] = receipt, actors, originals
        return self.archives[archive]

    def campaign(self, archive, campaign):
        from .authored_scope import _campaign, _scope

        key = archive, campaign
        if key not in self.campaigns:
            self.campaigns[key] = _campaign(self.store, _scope(self.store, campaign), self.archive(archive)[0], archive)
        return self.campaigns[key]


def _state(store, coord, owner, evidence):
    from grimoire.peersync.pairing import pairing_ended
    from grimoire.store.layout import manifest_parts
    from grimoire.sync.turns import open_conflicts

    path = "/".join(manifest_parts(coord.source))
    conflicts, complete = open_conflicts(store, path, (path,), ended=lambda peer: pairing_ended(store, peer))
    if conflicts or not complete:
        raise ApiRefused("guidance_conflict", "Resolve the competing portrayal versions in Devices and sync.")
    source = store.check_source(coord.source)
    reviewed = evidence.archive(coord.archive)[2].get(coord.legacy)
    if source == "missing_source":
        if reviewed:
            raise ValueError("Previously imported portrayal field is missing.")
        return None, None, None, Setting()
    if (isinstance(source, str) or source.manifest.owner != owner
            or source.manifest.extra.get("portrayal") != coord.fields
            or source.manifest.extra.get(MARKER) != {"archive_id": coord.archive, "legacy_id": coord.legacy}):
        raise ValueError("Portrayal field owner changed.")
    revision = source.manifest.heads.get("guidance/current")
    if not revision:
        raise ValueError("Portrayal field has no current revision.")
    data = _read_record(store, coord.ref.at(revision), owner, SCHEMA, coord)
    prior = data.get("previous")
    if prior is not None:
        pin = SourceRef.parse(prior)
        if pin.unpinned() != coord.ref or pin.revision == revision:
            raise ValueError("Unexpected portrayal predecessor.")
        _read_record(store, pin, owner, SCHEMA, coord)
    if reviewed:
        original_ref = SourceRef.parse(reviewed["ref"])
        if original_ref.unpinned() != coord.ref:
            raise ValueError("Unexpected imported field.")
        initial = _read_record(store, original_ref, owner, SCHEMA, coord)
        if data["original"] != initial["original"] or initial["setting"] is not None:
            raise ValueError("The field no longer describes its reviewed original.")
    elif data["original"] is not None:
        raise ValueError("The original file has no reviewed receipt.")
    raw = _original(store, coord, data["original"], owner)
    return source, data, raw, Setting.read(coord.field, raw, data["setting"])


def actor_coordinate(store, ref, owner, field, evidence):
    from ._plan import _path_of

    actor = store.check_definition(ref)
    if not isinstance(actor, StoredDefinition) or actor.ref.kind != "character" or actor.envelope.owner != owner:
        raise ValueError("Select an imported character.")
    v1 = actor.envelope.payload.get("v1")
    if not isinstance(v1, Mapping):
        raise ValueError("Select an imported character.")
    legacy = LegacyId.parse(v1["legacy_id"])
    folder, filename = legacy.path.rsplit("/", 1)
    if folder.split("/")[-2:] != ["characters", v1.get("record")] or filename != v1.get("version", "") + ".json":
        raise ValueError("Unsupported actor family.")
    receipt, pins, _ = evidence.archive(legacy.archive_id)
    for pin in reversed(pins.get((str(legacy), actor.ref.unpinned()), ())):
        original = actor if actor.ref == pin else store.check_definition(pin)
        if (isinstance(original, StoredDefinition) and original.envelope.owner == owner
                and receipt.written.get(_path_of(pin)) == original.etag and original.envelope.payload.get("v1") == v1):
            return Coordinate(legacy.archive_id, ref.source, folder, field)
    raise ValueError("Character provenance differs.")


def _coordinates(store, ref, owner, field, campaign, evidence):
    coord = actor_coordinate(store, ref, owner, field, evidence)
    if not campaign:
        return coord, None
    scoped = evidence.campaign(coord.archive, campaign)
    if not scoped or not scoped[1]["verified"]:
        raise ValueError("Campaign identity is unavailable.")
    cast, overlay = scoped
    campaign_root = LegacyId.parse(overlay["owner"]).path.removesuffix("/campaign.md")
    actor = "/".join(coord.folder.split("/")[-2:])
    if coord.owner_source == cast and coord.folder == f"{campaign_root}/{actor}":
        if actor in overlay["deleted"]:
            raise ValueError("Deleted campaign character.")
        parent = (Coordinate(coord.archive, overlay["parent"], f"worlds/{overlay['v1_parent']}/{actor}", field)
                  if overlay["parent"] and actor not in overlay["detached"] else None)
        return coord, parent
    if (coord.owner_source != overlay["parent"] or coord.folder != f"worlds/{overlay['v1_parent']}/{actor}"
            or actor in overlay["deleted"] or actor in overlay["detached"]):
        raise ValueError("Character does not belong to this campaign.")
    return Coordinate(coord.archive, cast, campaign_root + "/" + actor, field), coord


def _stage_setting(store, tx, owner, coord, source, data, setting):
    fields = {"coordinates": coord.fields, "original": data["original"] if data else None, "setting": setting}
    if source:
        fields["previous"] = str(coord.ref.at(source.manifest.heads["guidance/current"]))
    row = _revision(coord.ref, fields, owner, SCHEMA)
    manifest = source.manifest if source else SourceManifest(coord.source, owner, "Portrayal guidance",
        extra={MARKER: {"archive_id": coord.archive, "legacy_id": coord.legacy}, "portrayal": coord.fields})
    manifest = replace(manifest, heads={**manifest.heads, "guidance/current": row.address.revision})
    existing = store.check_definition(row.address)
    if not isinstance(existing, StoredDefinition):
        tx.put(row, None)
    else:
        _read_record(store, row.address, owner, SCHEMA, coord)
    tx.put(manifest, source.etag if source else None)


def stage_drift(store, tx, owner, ref, campaign, *, note, fingerprint):
    """Stage one decision inside the transaction that validated every selected scene row."""
    evidence = FieldEvidence(store)
    coord, _ = _coordinates(store, ref, owner, "voice_drift", campaign, evidence)
    source, data, _, _ = _state(store, coord, owner, evidence)
    _stage_setting(store, tx, owner, coord, source, data, {"text": note, "fingerprint": fingerprint})


def guidance(store, handle, owner, ref, field, campaign=None, *, edit=None, evidence=None, history=False, instance=None):
    if field not in FIELD_FILES or field in ("state", "group_state") or (field == "dossier" and instance is None):
        raise ApiRefused("invalid_field", "Choose a supported portrayal field.")
    if field == "voice_drift" and (not campaign or edit is not None):
        raise ApiRefused("review_required", "Review voice drift from the campaign scene.")
    try:
        with store.read_pass():
            evidence = evidence or FieldEvidence(store)
            if field == "dossier":
                from .campaign_dossiers import dossier_coordinate
                coord = dossier_coordinate(store, owner, campaign, instance, evidence)
                parent = None
            else:
                coord, parent = _coordinates(store, ref, owner, field, campaign, evidence)
            source, data, raw, local = _state(store, coord, owner, evidence)
            inherited = Setting()
            parent_source = parent_raw = None
            pending = False
            if parent and field != "voice_drift" and not (local.text or local.disabled or local.malformed):
                parent_source, _, parent_raw, inherited = _state(store, parent, owner, evidence)
                history = evidence.archive(coord.archive)[0].report.get("scope_history", {}).get("worlds", {})
                pending = (parent_source is None and
                           history.get(parent.folder.split("/")[1], {}).get("status") == "dependencies_only")
            current = source.etag if source else None
            if parent_source or pending:
                current = content_id([current, parent_source.etag if parent_source else None, pending])
            if edit is not None:
                expected, value = edit
                if expected != current:
                    raise ApiRefused("changed", "The portrayal field changed. Reopen the editor.")
                proposed = local.authored(field, value, inherited, coord.folder.startswith("campaigns/"))
                if proposed != local:
                    setting = proposed.text if field in ("tagline", "dossier") else {"text": proposed.text, "nonce": proposed.nonce,
                                                                       "disabled": proposed.disabled}
                    tx = store.transaction()
                    _stage_setting(store, tx, owner, coord, source, data, setting)
                    tx.commit(handle)
                return guidance(store, handle, owner, ref, field, campaign, instance=instance)
            effective = local if local.text or local.disabled or local.malformed else inherited
            origin = ("malformed" if effective.malformed else "disabled" if local.disabled else "local" if local.text
                      else "inherited" if inherited.text else "cleared" if data and data["setting"] is not None
                      else "pending parent review" if pending else "blank" if raw is not None else "missing")
            extra = {}
            if history:
                revisions = []
                item = data
                seen = set()
                while item and len(revisions) < 50:
                    pin = str(coord.ref.at("r-" + content_id(item)[:24]))
                    if pin in seen:
                        raise ValueError("Cyclic portrayal revisions.")
                    seen.add(pin)
                    state = Setting.read(field, raw, item["setting"])
                    revisions.append({"ref": pin, "text": state.text, "disabled": state.disabled,
                                      "nonce": state.nonce, "fingerprint": state.fingerprint})
                    parent_pin = item.get("previous")
                    if not parent_pin:
                        break
                    prior = SourceRef.parse(parent_pin)
                    if prior.unpinned() != coord.ref:
                        raise ValueError("Unexpected portrayal predecessor.")
                    item = _read_record(store, prior, owner, SCHEMA, coord)
                extra["revisions"] = revisions
            if field == "voice_drift":
                anchor = guidance(store, handle, owner, ref, "voice_anchor", campaign, evidence=evidence)
                text = anchor["effective"]
                nonce = anchor["nonce"]
                extra.update(fingerprint=local.fingerprint, live=bool(local.text and text and local.matches_anchor(text, nonce)))
            return {**extra, "field": field, "effective": effective.text, "origin": origin, "nonce": effective.nonce,
                    "local": local.text, "original": _encoded(raw) if raw is not None else None,
                    "path": coord.path, "etag": current,
                    "inherited_original": _encoded(parent_raw) if parent_raw is not None else None,
                    "inherited_path": parent.path if parent_raw is not None else None}
    except ApiRefused:
        raise
    except (KeyError, TypeError, ValueError) as error:
        raise ApiRefused("guidance_unavailable", "The portrayal field or its source cannot be verified.") from error


def anchor_fingerprint(text, nonce):
    if not text:
        return ""
    return digest((nonce + "\n" + text if nonce else text).encode())


def addressable(scene, name):
    """A tagged transcript label must identify this locked card unambiguously in both directions."""
    from grimoire.migrate_v1._scenes import match_name

    reserved = ("You", "Grimoire")
    def writable(value):
        return (isinstance(value, str) and re.fullmatch(r"[^*\r\n]{1,64}", value)
                and re.sub(r" \([^)\n]+\)$", "", value) not in reserved)

    def labels(value):
        return {v for v in {value, *(value[:i] for i in range(1, len(value)) if not value[i].isalnum())} if v.strip()}

    if not writable(name):
        return False
    roster = [scene.names[a] for a in scene.on_stage if scene.names.get(a)] + list(reserved)
    mine = labels(name)
    if any(match_name(label, roster) != name for label in mine):
        return False
    folded = {label.strip().lower() for label in mine}
    return not any(folded.intersection(label.strip().lower() for label in labels(other))
                   for other in roster if other != name and (other in reserved or writable(other)))


def scene_original_pin(store, chat, archive, owner):
    from grimoire.play.historical_pages import history_record

    try:
        record = store.read(chat).record
        history = history_record(record, chat)
    except (StoreError, ValueError, OSError):
        return None
    if record.owner == owner and history is not None and history.source.archive_id == archive:
        return str(history.source.original_ref(chat))
    return None


def _offscreen_players(store, owner, scene, overlay, receipt, original):
    """Only the exact reviewed campaign appearances may provide a missing player name."""
    from ._plan import _path_of

    if original not in overlay.get("pcless_scenes", ()):
        return ""
    names = []
    for row in overlay.get("offscreen_players", ()):
        actor = InstanceRef.parse(row["actor"])
        if actor.campaign_id != scene.chat.campaign_id:
            continue
        try:
            found = store.read(actor)
        except (StoreError, OSError):
            continue
        if found.envelope.owner == owner and found.etag == receipt.written.get(_path_of(actor)):
            names.append(row["name"])
    return ", ".join(names)


def speaker_sections(store, handle, owner, scene, snapshot, actor, voice, recent, pack, policy):
    from grimoire.generation.portrayal import speaker_guidance
    from .authored_scope import _scope
    from .portrayal_macros import expand, scene_datetime
    from .voice import v1_voice_texts

    ref = voice.actor_revision
    if ref is None:
        return None
    definition = snapshot.definition(ref)
    if not isinstance(definition.extras.get("v1"), Mapping):
        return None
    scope = _scope(store, actor.campaign_id)
    campaign = actor.campaign_id if MARKER in scope.extras else None
    policy = policy_for_scope(scope, policy)
    evidence = FieldEvidence(store)
    try:
        anchor = guidance(store, handle, owner, ref, "voice_anchor", campaign, evidence=evidence)
        drift = guidance(store, handle, owner, ref, "voice_drift", campaign, evidence=evidence) if campaign else None
    except ApiRefused:
        return None
    texts = v1_voice_texts(definition)
    dialogue = texts.examples if texts and texts.imported == voice.imported and voice.portrayal == ref else ""
    if anchor["origin"] == "missing" and not dialogue.strip():
        return None
    archive = scope.extras[MARKER]["archive_id"] if campaign else None
    qualified = evidence.campaign(archive, campaign) if campaign else None
    original = scene_original_pin(store, scene.chat, archive, owner) if qualified else None
    calendar = qualified[1].get("scene_calendar", {}) if qualified else {}
    datetime_values = scene_datetime(calendar.get("provider"), calendar.get("times", {}).get(original))
    players = ", ".join(scene.names[a] for a in scene.on_stage if a in scene.players and scene.names.get(a))
    if not players and qualified:
        players = _offscreen_players(store, owner, scene, qualified[1], evidence.archive(archive)[0], original)
    correction = note = ""
    if drift and drift["live"] and texts and addressable(scene, texts.speaker):
        note = expand(drift["local"], players, datetime_values)
        correction = (f"{texts.speaker} has drifted out of voice, and the correction is still outstanding. "
                      f"{note} Bring {texts.speaker} back to how they actually speak.\n\n"
                      "Apply this correction to expression only. Keep current facts, revised decisions, "
                      "the player's control of their character, and knowledge limits intact.")
    return speaker_guidance(actor, ref, voice.name, expand(anchor["effective"], players, datetime_values),
                            expand(dialogue, players, datetime_values), recent, pack.budget.max_tokens - pack.tokens,
                            correction=correction, note=note, card_examples=bool(dialogue.strip()), policy=policy)


def policy_for_scope(scope, default):
    fields = scope.extras.get("portrayal_layout")
    return replace(default, **fields) if isinstance(fields, Mapping) else default
