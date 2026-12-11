"""Create an independent native entity and its pack-provided sheet in one guarded write."""
from collections.abc import Mapping
from dataclasses import replace
import json

from grimoire.cards import ENTITY_SCHEMA, LOREBOOK_SCHEMA
from grimoire.chats.codec import scope_from_payload
from grimoire.context import MAX_ENTRY_TEXT, MAX_KEYS, safe_text, valid_key
from grimoire.core.entity import EntityDefinition
from grimoire.core.entity_codec import definition_to_payload
from grimoire.core.facets import FacetSet, Spatial
from grimoire.core.identity import LegacyId, ScopeRef, SourceRef, validate_segment
from grimoire.import_v1 import read_receipts
from grimoire.import_v1._authored_records import KINDS, record_id
from grimoire.import_v1.authored_scope import _campaign, _removed_heads
from grimoire.migrate_v1._text import decode, parse_frontmatter, safe_id, split_list
from grimoire.store import RecordEnvelope, SourceManifest, StoreError

from .v1_pack import _hash_json, _member_records, _record, open_pack, read_member, stage_revision
from .v1_climates import climate_bytes
from .v1_rules import effective_sheet
from .v1_sheets import compiled_rules, read_sheet, resolve_binding, sheet_ref


_TEXT_FIELDS = {"items": ("item_type", "rarity"), "groups": ("group_type",), "creatures": ("creature_type", "threat"),
                "locations": ("weather_zone", "persistence"), "lore": ()}
_REF_FIELDS = {"items": {"holder": ("characters", "pcs", "groups", "locations")},
               "groups": {"leader": ("characters", "pcs"), "members": ("characters", "pcs"), "headquarters": ("locations",)},
               "creatures": {"habitat": ("locations",)}, "locations": {}, "lore": {}}
_RELEASED_CLIMATES = {"boreal", "equatorial", "high-desert", "monsoon", "temperate-coastal", "temperate-interior"}


def _fields(kind, meta, climates):
    """The released instantiate routes copy only declared fields, and keep references symbolic."""
    fields = {key: meta[key] for key in _TEXT_FIELDS[kind] if key in meta}
    if kind == "locations":
        if "climate" in meta:
            if meta["climate"] and meta["climate"] not in _RELEASED_CLIMATES and meta["climate"] not in climates:
                raise ValueError("the location's custom climate is missing or invalid in the pack's reviewed registry")
            fields["climate"] = meta["climate"]
        if fields.get("persistence") and not 0 <= float(fields["persistence"]) <= 1:
            raise ValueError("location persistence must be a number between zero and one")
    for key, kinds in _REF_FIELDS[kind].items():
        if key not in meta:
            continue
        fields[key] = meta[key]
        if not fields[key]:
            continue
        refs = [part.strip() for part in fields[key].split(",") if part.strip()]
        if not refs or len(refs) > 1 and key not in ("members", "habitat"):
            raise ValueError(f"invalid {kind} reference field: {key}")
        for item in refs:
            family, _, ident = item.partition(":")
            if family not in kinds or not safe_id(ident) or ident.splitlines() != [ident]:
                raise ValueError(f"invalid {kind} reference field: {key}")
    return {key: value for key, value in fields.items() if value}


def sample_scopes(store, archive, owner, *, receipts=None):
    """Only the currently owned destinations of this exact imported archive."""
    mapping = (receipts or read_receipts(store, archive)).mapping
    result = {}
    for row in mapping.get("sources", ()):
        source = row["source"]
        legacy = row["legacy_id"]
        if not legacy.startswith(f"v1:{archive}:worlds/") or not legacy.endswith("/world.md"):
            continue
        found = store.check_source(source)
        marker = {"archive_id": archive, "legacy_id": legacy}
        if not isinstance(found, str) and found.manifest.owner == owner and found.manifest.extra.get("v1_import") == marker:
            result[source] = (found.manifest.title or source, legacy, source)
    for row in mapping.get("campaigns", ()):
        scope = ScopeRef(row["campaign_id"])
        try:
            record = store.read(scope).record
        except StoreError:
            continue
        data = scope_from_payload(scope, record.schema, record.payload)
        marker = {"archive_id": archive, "legacy_id": row["legacy_id"]}
        if record.owner == owner and data.extras.get("v1_import") == marker:
            result[str(scope)] = (data.title or str(scope), row["legacy_id"], f"samples:{archive}:{scope.campaign_id}")
    return result


def _target_source(store, source, scope, owner):
    stored = store.check_source(source)
    if not scope.startswith("campaign:"):
        return stored.manifest, stored.etag
    if stored == "missing_source" and source not in store.source_facts().prints:
        return SourceManifest(source, owner, "Campaign samples", {}, (), extra={"sample_scope": scope}), None
    if (isinstance(stored, str) or stored.manifest.owner != owner
            or stored.manifest.extra.get("sample_scope") != scope):
        raise ValueError("the campaign content source is unavailable or belongs to another scope")
    return stored.manifest, stored.etag


def _reserve_destination(store, receipts, archive, scope, targets, kind, holder):
    """Check the owning flat namespace and any independently edited live parent under the commit lock."""
    key = f"{kind}/{holder}"
    sources = [(scope, scope, targets[scope][1])]
    if scope.startswith("campaign:"):
        ref = ScopeRef(scope.removeprefix("campaign:"))
        current = store.read(ref).record
        campaign = _campaign(store, scope_from_payload(ref, current.schema, current.payload), receipts, archive)
        if campaign is None or not campaign[1]["verified"]:
            raise ValueError("the campaign's local records and tombstones could not be verified")
        overlay = campaign[1]
        if key in overlay["local"] or key in overlay["deleted"]:
            raise ValueError("the campaign already reserves this record id")
        sources = [(f"overlay:{archive}:{ref.campaign_id}", campaign[0], targets[scope][1])]
        parent = overlay["parent"]
        if overlay["v1_parent"]:
            if parent not in targets:
                raise ValueError("review the original parent world to verify this destination id")
            sources.append((parent, parent, targets[parent][1]))
    components = receipts.report.get("source_components", {})
    for witness, source, original_scope in sources:
        root = LegacyId.parse(original_scope).path.removesuffix("/world.md").removesuffix("/campaign.md")
        # An unchanged native record can survive a newer review that no longer has the V1 file.
        imported = record_id(f"{root}/{key}.md")
        found = store.check_source(source)
        if not isinstance(found, str):
            logical = f"{KINDS[kind]}/{holder}"
            aliases = found.manifest.extra.get("sample_aliases", {})
            if not isinstance(aliases, Mapping):
                raise ValueError("the destination's sample IDs could not be verified")
            if logical in aliases:
                raise ValueError("this record id already exists in the destination or its parent")
            removed = _removed_heads(receipts, found.manifest)
            for ident in (imported, holder):
                if f"{KINDS[kind]}/{ident}" not in removed:
                    record = store.check_definition(SourceRef(source, KINDS[kind], ident))
                    if record != "missing_entity":
                        raise ValueError("this record id already exists in the destination or its parent")
        elif found != "missing_source":
            raise ValueError("the current records in this scope could not be verified")
        reserved = components.get(witness, {}).get("flat_reservations")
        if not isinstance(reserved, (list, tuple)):
            raise ValueError("review this scope's original flat records to verify the destination id")
        if key in reserved:
            raise ValueError("this id already belongs to a record or its asset directory")
    return [witness for witness, _, _ in sources]


def _sheet_records(base, legacy, scope, kind, holder, module, pack, path, raw, review, owner):
    originals = list(_member_records(base, path, "sheet_original", raw, owner))
    original = str(originals[-1].address)
    selected = json.loads(raw)
    document = {"sheet_type": selected["sheet_type"], "fields": selected.get("fields", {}),
                "gen": _hash_json([str(base), review])[:32]}
    encoded = json.dumps(document, ensure_ascii=False).encode("utf-8")
    current = list(_member_records(base, path, "sheet_current", encoded, owner))
    data = {"scope": scope, "legacy_scope": legacy, "kind": kind, "holder": holder, "module_scope": module,
            "path": path, "pack": str(pack.ref), "original": original, "current": str(current[-1].address),
            "role": "sheet_current"}
    return [*originals, *current, _record(base, data, owner)]


def instantiate_sample(store, handle, *, owner, pin, path, scope, holder, review=None, commit=False):
    validate_segment(holder, "destination entity id")
    if not pin.pinned or not isinstance(path, str) or not isinstance(scope, str):
        raise ValueError("choose a pinned pack, a sample and a destination")
    with store.read_pass():
        pack = open_pack(store, pin, owner=owner)
        archive = pin.source.split(":")[1]
        receipts = read_receipts(store, archive)
        targets = sample_scopes(store, archive, owner, receipts=receipts)
        if scope not in targets:
            raise ValueError("choose a destination in this pack's imported archive")
        _, legacy, source = targets[scope]
        target, expected = _target_source(store, source, scope, owner)
        cache = {}
        rules = compiled_rules(store, str(pin), owner, cache)
        if rules["errors"]:
            raise ValueError("the selected pack is invalid")
        entry = next((member for member in rules["content"] if member["path"] == path), None)
        if entry is None:
            raise ValueError("choose a pack content entry")
        kind = entry["kind"]
        meta, body = parse_frontmatter(decode(read_member(store, pack, path, owner=owner)))
        fields = _fields(kind, meta, pack.climates)
        climate = pack.climates.get(fields.get("climate"))
        if climate:
            climate_bytes(store, SourceRef.parse(climate), fields["climate"], owner)
        native_kind = KINDS[kind]
        logical = f"{native_kind}/{holder}"
        aliases = target.extra.get("sample_aliases", {})
        if not isinstance(aliases, Mapping):
            raise ValueError("the destination's sample IDs could not be verified")
        used = store.source_entities(source)
        entity_id = aliases.get(logical, holder)
        alternate_id = "sample-" + _hash_json(logical)[:24]
        if logical in aliases and entity_id != alternate_id:
            raise ValueError("the recorded sample ID has a different destination")
        if logical not in aliases and any(rid == holder and family != native_kind for family, rid in used):
            # Flat V1 families can share a slug. A V2 source cannot reuse its physical ID across kinds.
            entity_id = alternate_id
        entity = SourceRef(source, native_kind, entity_id, "r1")
        key = f"{entity.kind}/{entity.entity_id}"
        origin = {"scope": scope, "pack": str(pin), "path": path, "family": kind}
        module = None if scope.startswith("campaign:") else pack.id
        base = sheet_ref(archive, scope, kind, holder, module)
        existing = store.check_definition(entity)
        if not isinstance(existing, str):
            saved = existing.envelope.payload.get("rules_sample", {})
            if (commit and key in target.heads and saved.get("id", entity_id) == holder
                    and saved.get("review") == review and isinstance(review, str)
                    and existing.envelope.owner == owner and all(saved.get(k) == v for k, v in origin.items())):
                if saved.get("sheet"):
                    original = SourceRef.parse(saved["sheet"])
                    if original.unpinned() != base or read_sheet(store, original, owner=owner, cache=cache)["pack"] != str(pin):
                        raise ValueError("the existing copy has a different companion sheet")
                elif entry["sheet_type"]:
                    raise ValueError("the existing copy is missing its companion sheet")
                return {"entity": str(entity), "sheet": saved.get("sheet"), "already": True}
            raise ValueError("the destination id already belongs to an entity")
        if any(rid == entity_id for _, rid in used):
            raise ValueError("the destination id is already in use")
        namespace = _reserve_destination(store, receipts, archive, scope, targets, kind, holder)
        sheet_type = entry["sheet_type"]
        mechanics = store.read_source(pin.source)
        if store.check_definition(base) != "missing_entity" or f"{base.kind}/{base.entity_id}" in mechanics.manifest.heads:
            raise ValueError("a sheet already belongs to this destination id")
        companion = path[:-3] + ".sheet.json"
        raw = None
        if companion in pack.members:
            if module is None and resolve_binding(store, archive, scope, owner=owner, cache=cache)["pack"] != str(pin):
                raise ValueError("the campaign must be bound to this exact pack to receive its sample sheet")
            raw = read_member(store, pack, companion, owner=owner)
            effective = effective_sheet(rules, kind, json.loads(raw))
            if effective["errors"] or not sheet_type:
                raise ValueError("the sample's sheet is invalid")
        token = _hash_json([origin, str(entity), expected, sheet_type, namespace])
        answer = {"entity": str(entity), "name": entry["name"], "sheet_type": sheet_type, "review": token}
        keys = split_list(meta.get("keys", ""))
        if kind == "lore" and keys:
            if len(set(keys)) > MAX_KEYS or not all(valid_key(key) for key in keys) or not safe_text(body, MAX_ENTRY_TEXT):
                answer["activation_note"] = "The copy retains this lore. Edit its keys or text to fit the native lore reader before using it in a scene."
            else:
                answer["activation_note"] = "This lore can activate on a literal key in the current input of its play scope."
        if not commit:
            return answer
        if review != token:
            raise ValueError("review the current sample and destination before creating it")
        txn = store.transaction()
        records = _sheet_records(base, legacy, scope, kind, holder, module, pack, companion, raw, token, owner) if raw else []
        sheet = str(records[-1].address) if records else None
        if records:
            heads = dict(mechanics.manifest.heads)
            for record in records:
                stage_revision(store, txn, heads, record, owner)
            txn.put(replace(mechanics.manifest, heads=heads), mechanics.etag)
        if kind == "lore":
            schema = LOREBOOK_SCHEMA
            payload = {"name": entry["name"], "entries": [
                {"keys": keys, "content": body, "enabled": True}]}
        else:
            schema = ENTITY_SCHEMA
            facets = FacetSet((Spatial(),)) if kind == "locations" else FacetSet(())
            payload = definition_to_payload(EntityDefinition(entity, entry["name"], "individual", facets, body))
        payload["rules_sample"] = {**origin, "id": holder, "review": token, "sheet": sheet, "keys": meta.get("keys", ""),
                                   "fields": fields, **({"climate": climate} if climate else {})}
        txn.put(RecordEnvelope(entity, payload, name=entry["name"], owner=owner, extra={"schema": schema}), None)
        samples = dict(target.extra.get("rules_samples", {}))
        samples[key] = scope
        extra = {**target.extra, "rules_samples": samples}
        if holder != entity_id:
            extra["sample_aliases"] = {**aliases, logical: entity_id}
        txn.put(replace(target, heads={**target.heads, key: entity.revision},
                        extra=extra), expected)
        txn.commit(handle)
        return {**answer, "sheet": sheet, "already": False}
