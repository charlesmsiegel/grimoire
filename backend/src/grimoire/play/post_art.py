"""Resolve a localized reference through the playing campaign's reviewed overlay."""
import re

from grimoire.core.identity import InstanceRef, OwnerRef, SourceRef
from grimoire.images import Shown
from grimoire.import_v1 import read_receipts
from grimoire.import_v1._authored_records import record_id
from grimoire.import_v1._scope_art import gallery_slot
from grimoire.import_v1.authored_scope import _campaign, _scope, authored_evidence
from grimoire.migrate_v1 import _images, _text
from grimoire.store import StoredDefinition


class CampaignScopeArtwork:
    def __init__(self, store, images, owner, cid, archive, original_campaign):
        self.store, self.images, self.owner = store, images, owner
        self.campaign_id, self.original_campaign = cid, original_campaign
        self.campaign = "campaign:" + cid
        scope = _scope(store, cid)
        self.receipt = read_receipts(store, archive)
        found = _campaign(store, scope, self.receipt, archive)
        self.cast, self.overlay = found or (None, {})
        self.world = self.overlay.get("parent")
        self.deleted = set(self.overlay.get("deleted", ()))
        self.detached = set(self.overlay.get("detached", ()))
        self.placements = {}
        self.actors = {}
        for actor in self.receipt.mapping.get("actors", ()):
            addr = InstanceRef.parse(actor["ref"])
            if addr.campaign_id == cid:
                self.actors.setdefault(actor["v1_ref"], []).append((addr, actor["derives_from"]))

    def _slot(self, subject, name):
        if subject not in self.placements:
            self.placements[subject] = self.images.effective_placements(subject)
        slot = self.placements[subject].slot(name)
        allowed = {self.world, self.cast, self.campaign}
        if isinstance(slot, Shown) and slot.image.scope in allowed:
            if self.store.read(slot.image).record.owner == self.owner:
                return slot.image, True
        return None, slot is not None

    def _library(self, name):
        value, exists = self._slot(OwnerRef(self.campaign), gallery_slot(name))
        if exists:
            return value
        if self.world and f"assets/library/{name}" not in self.deleted:
            return self._slot(OwnerRef(self.world), gallery_slot(name))[0]
        return None

    def _actor(self, record, version, name):
        candidates = []
        for addr, pin in self.actors.get(record, ()):
            base = self.store.check_definition(SourceRef.parse(pin))
            actor = self.store.read(addr).envelope
            meta = actor.payload.get("v1", {})
            if (actor.owner != self.owner or actor.derived_from != pin or meta.get("ref") != record
                    or not isinstance(base, StoredDefinition) or base.envelope.owner != self.owner):
                continue
            original = base.envelope.payload.get("v1", {})
            if original.get("version") == version:
                candidates.append(addr)
        return self._slot(candidates[0], name)[0] if len(candidates) == 1 else None

    def _record(self, family, rid, name):
        kind = {"locations": "location", "items": "item", "groups": "group",
                "greetings": "scenario", "lore": "lorebook"}.get(family)
        if not kind:
            return None
        record = f"{family}/{rid}"
        if record in self.deleted:
            return None
        for source, path in ((self.cast, "campaigns/" + self.original_campaign),
                             (self.world, "worlds/" + str(self.overlay.get("v1_parent")))):
            if not source:
                continue
            target = SourceRef(source, kind, record_id(f"{path}/{record}.md"))
            entry = self.store.check_definition(target)
            if not isinstance(entry, StoredDefinition) or entry.envelope.owner != self.owner:
                continue
            if not authored_evidence(self.store, entry.ref, self.campaign_id):
                return None
            if source == self.world and (record in self.detached or f"assets/{record}/default/{name}" in self.deleted):
                return None
            return self._slot(target, name)[0]
        return None

    def _collection(self, collection, name):
        if not self.world or not re.fullmatch(r"[0-9a-f]{32}", collection):
            return None
        subject = OwnerRef(self.world)
        address = re.fullmatch(r"members/(0|[1-9][0-9]{0,3})", name)
        if name != "image" and not address:
            return None
        prefix = "v1-collection." + collection + "."
        if address:
            slots = [prefix + f"{int(address[1]):04}"]
        else:
            refs, _ = self.store.list_placements(subject)
            slots = sorted(ref.slot for ref in refs if ref.slot.startswith(prefix))
        from grimoire.core.identity import PlacementRef
        for slot in slots:
            image, present = self._slot(subject, slot)
            if not present:
                continue
            placement, _ = self.images.read_placement(PlacementRef(subject, slot))
            origin = placement.provenance or {}
            member = origin.get("v1_member")
            if not isinstance(member, str) or origin.get("v1_collection") != collection:
                continue
            if not _text.IMAGE_ID.fullmatch(member):
                image = self._library(member)
            if image is not None:
                return image
        return None

    def occurrences(self, text):
        from grimoire.store import StoreError
        result = []
        for offset, end, alt, url in _text.image_occurrences(text):
            row = {"offset": offset, "end": end, "alt": alt, "status": "unavailable"}
            try:
                image = self.image(url)
            except (ValueError, OSError, StoreError):
                image = None
            if image is not None:
                row.update(status="shown", image=str(image))
            elif _text.is_external(url):
                row["status"] = "external"
            result.append(row)
        return result

    def image(self, url):
        if not self.overlay.get("verified") or _text.is_external(url):
            return None
        route = _images._route(url)
        if route is None:
            return None
        _, _, family, rid, version, segment = route
        if family == "collection":
            return self._collection(rid, segment)
        for name in _text.decoded_names(segment):
            if family == "library":
                image = self._library(name)
            elif family in ("characters", "pcs"):
                image = self._actor(f"{family}/{rid}", version, name)
            else:
                image = self._record(family, rid, name)
            if image is not None:
                return image
        return None


class CampaignArtwork(CampaignScopeArtwork):
    def __init__(self, store, images, history, owner):
        super().__init__(store, images, owner, history.ref.campaign_id, history.source.archive_id, history.source.campaign)
