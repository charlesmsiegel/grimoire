"""The released campaign roster's standing account of a particular character."""
from collections.abc import Mapping

from grimoire.core import DIRECTOR
from grimoire.core.authority import AuthorityError, controller_of
from grimoire.core.entity_codec import instance_from_payload
from grimoire.core.identity import InstanceRef, LegacyId, ScopeRef, SourceRef, paired_instances
from grimoire.store import StoreError
from grimoire.store.layout import address_parts

from ._map import MARKER
from .portrayal_sidecars import Coordinate, FieldEvidence, _state


def _roster(store, owner, campaign, evidence, bases=("characters/",)):
    scope = store.read(ScopeRef(campaign)).record
    marker = scope.payload.get(MARKER)
    if scope.owner != owner or not isinstance(marker, Mapping):
        raise ValueError("The campaign import is unavailable.")
    legacy = LegacyId.parse(marker["legacy_id"])
    folder, filename = legacy.path.rsplit("/", 1)
    if filename != "campaign.md" or legacy.archive_id != marker["archive_id"]:
        raise ValueError("The original campaign is unavailable.")
    receipts = evidence.archive(legacy.archive_id)[0]
    if not any(row["campaign_id"] == campaign and row["legacy_id"] == str(legacy)
               for row in receipts.mapping.get("campaigns", ())):
        raise ValueError("The original campaign identity differs.")
    ledger = str(LegacyId(legacy.archive_id, folder + "/appearances.json"))
    rows = {}
    for row in receipts.mapping.get("actors", ()):
        if (not isinstance(row, Mapping) or row.get("legacy_id") != ledger
                or not str(row.get("v1_ref") or "").startswith(bases)):
            continue
        try:
            ref = InstanceRef.parse(row["ref"])
        except (KeyError, TypeError, ValueError):
            continue  # One unusable row must not hide the rest of the roster.
        if ref.campaign_id == campaign:
            rows[ref] = None if ref in rows else row
    ambiguous = paired_instances(store.campaign_instances(campaign))
    return legacy.archive_id, folder, {key: row for key, row in rows.items() if row and key not in ambiguous}


def _character(store, owner, campaign, actor, row, archive, folder, evidence, field="dossier"):
    stored = store.read(actor)
    env = stored.envelope
    current = instance_from_payload(actor, env.extra["schema"], env.payload)
    appearance = current.extras.get("v1", {})
    if env.owner != owner or appearance.get("legacy_id") != row["legacy_id"]:
        raise ValueError("The campaign character's appearance is unavailable.")
    subject = row["v1_ref"]
    bases = ("characters/", "pcs/") if field == "state" else ("characters/",)
    if subject != appearance.get("ref") or not subject.startswith(bases) or subject.count("/") != 1:
        raise ValueError("The campaign character's identity changed.")
    pin = SourceRef.parse(row["derives_from"])
    if not pin.pinned:
        raise ValueError("The original character revision is unavailable.")
    definition = store.read(pin)
    if definition.envelope.owner != owner:
        raise ValueError("The character's source belongs to another owner.")
    if current.source != pin:
        receipt, _, _ = evidence.archive(archive)
        path = "/".join(address_parts(actor))
        if (current.source != pin.unpinned() or env.base != str(pin) or env.base_etag != definition.etag
                or receipt.written.get(path) != stored.etag):
            raise ValueError("The campaign character's identity changed.")
    play = "/play" if field == "state" and subject.startswith("pcs/") else ""  # V1 keeps a PC's beside its versions
    coord = Coordinate(archive, f"cast:{archive}:{campaign}", folder + "/" + subject + play, field)
    name = current.local_name or definition.envelope.name or subject.split("/")[1]
    return coord, name


def dossier_coordinate(store, owner, campaign, actor, evidence):
    if not isinstance(actor, InstanceRef) or actor.campaign_id != campaign:
        raise ValueError("Choose a character from this campaign.")
    archive, folder, actors = _roster(store, owner, campaign, evidence)
    coord, _ = _character(store, owner, campaign, actor, actors[actor], archive, folder, evidence)
    return coord


def directory(store, owner, campaign, *, scene=None, evidence=None):
    """Each qualified campaign character, or its eligible off-scene director paragraph."""
    with store.read_pass():
        evidence = evidence or FieldEvidence(store)
        archive, folder, actors = _roster(store, owner, campaign, evidence)
        entries = []
        for actor, row in sorted(actors.items(), key=lambda item: item[1]["v1_ref"]):
            if scene is not None and (actor in scene.cast or row["role"] != "npc"):
                continue
            try:
                if scene is not None and controller_of(campaign, actor.instance_id, scene.controls) not in (None, DIRECTOR):
                    continue
                coord, name = _character(store, owner, campaign, actor, row, archive, folder, evidence)
                if scene is None:
                    entries.append({"actor": str(actor), "name": name})
                    continue
                _, _, _, field = _state(store, coord, owner, evidence)
                if field.text:
                    sidecars = evidence.archive(archive)[2]
                    family = sidecars.get(coord.legacy, {}).get("family_name")
                    label = family if isinstance(family, str) and family else row["v1_ref"].split("/")[1]
                    entries.append({"ref": row["v1_ref"].replace("/", ":", 1), "name": label, "dossier": field.text})
            except (AuthorityError, KeyError, TypeError, ValueError, StoreError):
                continue
        return entries


def offstage(store, owner, scene, evidence=None):
    return directory(store, owner, scene.chat.campaign_id, scene=scene, evidence=evidence)
