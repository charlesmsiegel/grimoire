"""Select one physical scene owner across cumulative reviewed import receipts."""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import replace

from grimoire.core.identity import ChatRef, LegacyId
from grimoire.recovered_history import HistorySource, chat_id_of, file_chat_id
from grimoire.store import RecordNotFound, StoreError
from grimoire.store.layout import address_parts

from ._map import MARKER


class SceneClaims:
    def __init__(self, receipts):
        self.by_file = defaultdict(list)
        self.by_chat = defaultdict(set)
        for row in receipts.mapping.get("scenes", ()):
            if isinstance(row, Mapping) and isinstance(row.get("legacy_id"), str):
                self.by_file[row["legacy_id"]].append(row)
                if isinstance(row.get("chat"), str):
                    self.by_chat[row["chat"]].add(row["legacy_id"])

    def _verified_claim(self, row, ref, plan, campaign):
        legacy = LegacyId.parse(row["legacy_id"])
        source = HistorySource(legacy.archive_id, campaign.v1_id, legacy.path, row["sha256"], 0, None)
        if (legacy.archive_id != plan.archive_id or ref.campaign_id != campaign.campaign_id
                or "/".join(address_parts(ref)) not in plan.receipts.written):
            raise ValueError
        if "original" in row:
            pin = source.original_ref(ref)
            if row["original"] != str(pin) or "/".join(address_parts(pin)) not in plan.receipts.written:
                raise ValueError

    def _live_owner(self, plan, ref):
        """Confirm the qualified source of an occupied address, including an untouched released /1."""
        from ._history_publish import _historical
        try:
            stored = plan.store.read(ref).record
        except RecordNotFound:
            return None
        except (StoreError, OSError) as error:
            raise ValueError from error
        if stored.owner != plan.owner:
            raise ValueError
        prior = _historical(stored)
        if prior is not None:
            return str(LegacyId(prior.source.archive_id, prior.source.path)), prior.source.sha256
        marker = stored.payload.get(MARKER) if isinstance(stored.payload, Mapping) else None
        if isinstance(marker, Mapping):
            return marker.get("legacy_id"), marker.get("sha256")
        raise ValueError

    def anchor(self, scene, plan, campaign):
        """Rows may repeat with later reconciliation statuses. A physical file can own just one chat."""
        source, ref = scene.history.source, scene.ref
        physical = ChatRef(campaign.campaign_id, file_chat_id(scene.legacy_id))
        identified = ChatRef(campaign.campaign_id, chat_id_of(campaign.legacy_id, source.scene_id)) if source.scene_id else None
        rows = self.by_file.get(scene.legacy_id, ())
        if not rows:
            for candidate in (physical, identified):
                if (candidate is not None and "/".join(address_parts(candidate)) in plan.receipts.written
                        and not self.by_chat.get(str(candidate))):
                    live = self._live_owner(plan, candidate)
                    if candidate == ref or live is None or live[0] == scene.legacy_id:
                        raise ValueError
        if rows:
            addresses = {row["chat"] for row in rows}
            if len(addresses) != 1:
                raise ValueError
            ref = ChatRef.parse(addresses.pop())
            if ref not in (physical, identified) or self.by_chat[str(ref)] != {scene.legacy_id}:
                raise ValueError
            for row in rows:
                self._verified_claim(row, ref, plan, campaign)
                if row["sha256"] != source.sha256:
                    plan._unresolve(scene.legacy_id, "v1_changed", str(ref))
                    return False
        elif str(ref) in self.by_chat:
            # The other file may no longer be in the V1 directory. Its V2 owner stays reserved.
            prior = self.by_chat[str(ref)]
            if len(prior) != 1 or ref == physical:
                raise ValueError
            old_legacy = next(iter(prior))
            live = self._live_owner(plan, ref)
            for row in self.by_file[old_legacy]:
                if live is not None and live != (old_legacy, row.get("sha256")):
                    raise ValueError
                if row.get("chat") != str(ref):
                    raise ValueError
                self._verified_claim(row, ref, plan, campaign)
            if any(row["sha256"] != source.sha256 for row in self.by_file[old_legacy]):
                ref = physical
            # The same bytes and identity at a sole new path have the existing rename
            # disposition. Publication reports the changed V1 path and keeps its old original.
        if ref == physical and self.by_chat.get(str(ref), set()) - {scene.legacy_id}:
            raise ValueError
        if ref != scene.ref:
            scene.ref = ref
            scene.history = replace(scene.history, ref=ref)
        if ref == physical and source.scene_id and scene.history.status in (
                "complete", "cast_review_required", "scene_authorship_unresolved"):
            scene.history = replace(scene.history, status="scene_identity_reconciled")
        return True
