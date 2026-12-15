"""Select one physical scene owner across cumulative reviewed import receipts."""
from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping
from dataclasses import replace

from grimoire.core.identity import ChatRef, LegacyId
from grimoire.recovered_history import (
    HistorySource, chat_id_of, file_chat_id, recovered_chat_from_payload, recovered_chat_to_payload,
)
from grimoire.store import RecordNotFound, StoreError
from grimoire.store.layout import address_parts
from grimoire.store.envelope import scope_record_document
from grimoire.store.jsonfmt import etag, render

from ._map import MARKER


class SceneClaims:
    def __init__(self, receipts):
        self.by_file = defaultdict(list)
        self.by_chat = defaultdict(set)
        self.by_digest = defaultdict(set)
        for row in receipts.mapping.get("scenes", ()):
            if isinstance(row, Mapping) and isinstance(row.get("legacy_id"), str):
                self.by_file[row["legacy_id"]].append(row)
                if isinstance(row.get("chat"), str):
                    self.by_chat[row["chat"]].add(row["legacy_id"])
                    try:
                        legacy = LegacyId.parse(row["legacy_id"])
                        ref = ChatRef.parse(row["chat"])
                        area, campaign, family, name = legacy.path.split("/")
                        if area == "campaigns" and family == "scenes" and name.endswith(".md") and isinstance(row.get("sha256"), str):
                            key = (legacy.archive_id, campaign, ref.campaign_id, row["sha256"])
                            self.by_digest[key].add((row["legacy_id"], ref))
                    except (TypeError, ValueError):
                        continue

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
            if any(row["sha256"] != source.sha256 for row in rows):
                # Keep the established chat's current disposition visible in a repeat preview.
                path = "/".join(address_parts(ref))
                target = plan._decide(path, "chat", scene.legacy_id, None)
                target.v1_changed = True
                plan._unresolve(scene.legacy_id, "v1_changed", path)
                return False
        elif source.scene_id and scene.history.status != "scene_identity_duplicate" and (
                candidates := self.by_digest.get((plan.archive_id, campaign.v1_id, campaign.campaign_id, source.sha256))):
            # An exact byte match also proves the original embedded scene identity. Two such
            # physical files cannot be distinguished from a later rename, even after one vanished.
            if len(candidates) != 1:
                raise ValueError
            old_legacy, ref = next(iter(candidates))
            if (self.by_chat[str(ref)] != {old_legacy} or ref.chat_id not in (file_chat_id(old_legacy), identified.chat_id)
                    or self._live_owner(plan, ref) != (old_legacy, source.sha256)):
                raise ValueError
            for row in self.by_file[old_legacy]:
                if row.get("chat") != str(ref) or row.get("sha256") != source.sha256:
                    raise ValueError
                self._verified_claim(row, ref, plan, campaign)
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


def history_base(record, history, label):
    """Canonical identity-bearing contents; the owner may edit the title or explicitly approve a future."""
    payload = recovered_chat_to_payload(replace(history, label=label, future=None))
    return etag(render(scope_record_document(replace(_identity_record(record), payload=payload), None)))


def _identity_record(record):
    from grimoire.chats.schemas import KNOWLEDGE_BINDING, base_schema, knowledge_protected, replay_protected
    from .replay_archive import MARKER as REPLAY

    extra = dict(record.extra)
    schema = record.schema
    for field, protected in ((KNOWLEDGE_BINDING, knowledge_protected), (REPLAY, replay_protected)):
        marker = extra.get(field)
        if not isinstance(marker, Mapping):
            continue
        prior = marker.get("identity_schema")
        if protected(schema) and not protected(prior) and base_schema(prior) == base_schema(schema):
            schema = prior
        if not protected(schema):
            extra.pop(field)
    return replace(record, schema=schema, extra=extra)


def identity_evidence(plan, inventory):
    """Retain the last importer-written native envelope and the last reviewed identity disposition."""
    previous = plan.receipts.report.get("scene_identities", {})
    result = dict(previous)
    counts = Counter((row["campaign"], row.get("identity")) for row in inventory["scenes"])
    selected = {c.v1_id for c in plan.desired.campaigns if c.campaign_id in plan.relied_scopes or
                c.campaign_id in plan.new_campaigns}
    for key, proof in previous.items():
        if proof["campaign"] in selected and counts[proof["campaign"], proof["identity"]] > 1 and proof["unique"]:
            result[key] = {**proof, "unique": False}
    for campaign in plan.desired.campaigns:
        for scene in campaign.scenes:
            if scene.ref not in plan.scene_mapping:
                continue
            source = scene.history.source
            path = "/".join(address_parts(scene.ref))
            target = plan.targets.get(path)
            unique = bool(source.scene_id) and counts[campaign.v1_id, source.scene_id] == 1
            prior = previous.get(str(scene.ref), {})
            readmitted = unique and prior.get("unique") is False
            if scene.ref in plan.readmissions:
                base = plan.readmissions[scene.ref]
            elif target is not None and target.outcome == "write":
                if scene.ref in plan.visibility_only and prior:
                    continue
                if readmitted:
                    record = target.envelope
                    actual = recovered_chat_from_payload(scene.ref, record.schema, record.payload)
                    base = history_base(record, actual, "")
                else:
                    base = etag(render(scope_record_document(_identity_record(target.envelope), None)))
            elif not unique and str(scene.ref) not in result:
                # A collision still forbids play when an old receipt lacks the proof and local
                # edits prevent replacing the chat.
                base = None
            else:
                continue
            result[str(scene.ref)] = {"campaign": campaign.v1_id, "legacy_id": scene.legacy_id,
                                      "identity": source.scene_id, "sha256": source.sha256,
                                      "unique": unique, "base": base}
            if readmitted:
                result[str(scene.ref)]["admitted_run"] = plan.receipts.run + 1
    return result


def verified_identity(view, history, stored):
    """Verify the importer's original bytes and its independent decision for this exact scene."""
    from grimoire.store.jsonfmt import is_etag
    from ._receipts import ReceiptHistory

    origin = history.source
    archive = f"import:{origin.archive_id}"
    source = view.sources[archive].manifest
    if source.owner != stored.record.owner:
        return False
    receipts = ReceiptHistory(origin.archive_id, source, view.source_revisions[archive], view.index.resolve)
    head, fields = receipts.read(receipts.head)
    legacy = str(LegacyId(origin.archive_id, origin.path))
    chat = str(history.ref)
    path = "/".join(address_parts(history.ref))
    original = str(origin.original_ref(history.ref))
    rows = [r for r in fields["mapping"].get("scenes", ()) if r.get("legacy_id") == legacy or r.get("chat") == chat]
    if (not rows or not is_etag(fields["written"].get(path)) or not any(r.get("original") == original for r in rows)
            or any(r.get("legacy_id") != legacy or r.get("chat") != chat or r.get("sha256") != origin.sha256 or
                   "original" in r and r["original"] != original for r in rows)):
        return False
    proof = fields.get("scene_identities", {}).get(chat)
    if proof is not None:
        run = proof.get("admitted_run")
        label = "" if run else history.label
        expected = {"campaign": origin.campaign, "identity": origin.scene_id, "legacy_id": legacy,
                    "sha256": origin.sha256, "unique": True, "base": history_base(stored.record, history, label)}
        if run:
            expected["admitted_run"] = run
        if proof != expected:
            return False
        if not run:
            return True
        # The decision names the immutable admission, even after unrelated imports advance the head.
        admission, witness = (head, fields) if run == receipts.run else receipts.read(f"r{run}")
        return admission.etag if witness.get("scene_identities", {}).get(chat) == proof else False

    return written_history(receipts, fields, stored.record, history, for_play=True)


def written_history(receipts, fields, record, history, *, for_play):
    """Match the last actual native write. Play also requires every later disposition to allow it."""
    legacy = str(LegacyId(history.source.archive_id, history.source.path))
    path = "/".join(address_parts(history.ref))
    chat = str(history.ref)
    original = str(history.source.original_ref(history.ref))
    base = replace(record, payload=recovered_chat_to_payload(replace(history, future=None)))

    def version(previous=None):
        return etag(render(scope_record_document(base, previous)))

    # Older receipts stored exact written bytes (including their native previous etag) and
    # per-run mappings. A cumulative mapping can contain several contradictory past states.
    for run in range(fields["run"], 0, -1):
        if for_play and any(row.get("legacy_id") == legacy and row.get("reason") == "scene_identity_duplicate"
               for row in fields.get("unresolved", ())):
            return False
        recorded = [r for r in fields.get("run_mapping", {}).get("scenes", ()) if r.get("chat") == chat]
        wrote = path in fields.get("writes", ())
        if recorded and (for_play or wrote) and (len(recorded) != 1 or recorded[0].get("original") != original or
                recorded[0].get("legacy_id") != legacy or recorded[0].get("sha256") != history.source.sha256 or
                recorded[0].get("history_status") != history.status):
            return False
        if wrote:
            if not recorded:
                return False
            expected = fields["written"][path]
            if expected == version():
                return True
            return run > 1 and expected == version(receipts.read(f"r{run - 1}")[1]["written"].get(path))
        if run > 1:
            fields = receipts.read(f"r{run - 1}")[1]
    return False
