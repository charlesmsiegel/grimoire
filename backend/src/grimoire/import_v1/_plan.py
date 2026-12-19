"""Plan a reviewed V0.2.1 import against one V2 library, then apply it as one guarded commit (026).

Every target is decided against the library and the receipts of earlier runs of the same archive:

- ``write``: absent, and no earlier run wrote it;
- ``present``: what an earlier run wrote is still there unchanged, or the exact bytes already are;
- ``kept``: an earlier run wrote it and it has been edited since; the V2 edit wins, nothing is written;
- ``removed``: an earlier run wrote it and it has been deleted since; it is not recreated.

Anything else at a target (a source, campaign, revision, actor, chat, picture or placement this
archive did not write) is ``unresolved``, as is everything that depends on it. A run with nothing to
``write`` writes nothing at all, not even a receipt. A ``present`` target whose V1 content has
changed since it was written is reported (``v1_changed``). A reviewed format-2 collection can fill
an unchanged, receipt-owned missing slot when its exact dependency arrives.
"""

from __future__ import annotations

from grimoire.scene_responses.schemas import base_schema

import hashlib
import json
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from functools import partial

from grimoire.chats import (
    CAMPAIGN_CONTINUITY, CHAT_SCHEMA, NOT_WITNESSED, SCOPE_SCHEMA, ChatModelError, ChatRecord, Launch, NewBinding,
    PlayScope, WorldBinding, chat_from_payload, chat_to_payload, scope_from_payload, scope_to_payload,
)
from grimoire.chatstore import campaign_plays, campaign_taken_ids, instance_plays
from grimoire.core.entity import EntityInstance
from grimoire.core.entity_codec import ENTITY_SCHEMA, definition_from_payload, definition_to_payload, instance_to_payload
from grimoire.core.identity import (
    ChatRef, ImageRef, InstanceRef, LegacyId, OwnerRef, PlacementRef, ScopeRef, SourceRef, TranscriptRef, paired_instances,
)
from grimoire.core.index import LegacyIdMap
from grimoire.images import IMAGE_SCHEMA, PLACEMENT_SCHEMA, placement_to_payload
from grimoire.imagestore import ImageBatch, ImageLibrary
from grimoire.ledgers import security_campaign_ids
from grimoire.migrate_v1 import open_verified
from grimoire.progress import phase
from grimoire.security import payload_digest
from grimoire.store import (
    InvalidEnvelope, LibraryStore, LinkSpec, RecordEnvelope, ScopeRecord, SourceManifest, StaleWrite,
    StoredDefinition, StoreError, TakenIdsUnlisted, UnstorableIdentifier, etag,
)
from grimoire.store.import_publication import ImportOperation, PreparedPreview, review_digest
from grimoire.store.jsonfmt import render, thaw
from grimoire.store.media import ImageBlob
from grimoire.transcripts import TRANSCRIPT_SCHEMA
from grimoire.recovered_history import HISTORY_PAGE_SCHEMA, RECOVERED_CHAT_SCHEMA
from grimoire.store.layout import address_parts, manifest_parts
from grimoire.store.library import CapturedPut
from grimoire.store.replica import CanonicalRecord

from ._art_collections import missing_member_change
from ._map import MARKER, Campaign, Definition, Desired, ImportRefused, Selection, _display, image_id_of, map_verified
from ._scene_identity import SceneClaims, identity_evidence
from .authored_refs import updated_evidence
from ._receipts import (
    RECEIPT_ENTITY, RECEIPT_KIND, RECEIPT_SCHEMA, ReceiptHistory, receipt_records, unavailable,
)

#: the ``format`` a V0.2.1 scene's transcript pages name in their origin (036)
V1_SCENE_FORMAT = "grimoire-v0.2.1-scene"
WRITE, PRESENT, KEPT, REMOVED = "write", "present", "kept", "removed"
_USABLE = frozenset({WRITE, PRESENT, KEPT})
_EDITABLE_ART = frozenset({"image-metadata", "outfit-library", "placement-metadata"})
_REVIEWED_HEADS = _EDITABLE_ART | {"v1-overlay"}


def receipt_source(archive_id: str) -> str:
    """The source that holds an archive's import receipts, one revision per applied run."""
    return f"import:{archive_id}"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _path_of(target: object) -> str:
    if isinstance(target, SourceManifest):
        return "/".join(manifest_parts(target.source))
    return "/".join(address_parts(target))  # type: ignore[arg-type]


def _digest(value: object) -> str:
    """A digest of what a target is meant to hold, independent of when it was written."""
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str)
    return "sha256:" + hashlib.sha256(text.encode("ascii")).hexdigest()


def _placement_digest(subject, slot, placement):
    return _digest({"subject": str(subject), "slot": slot, "placement": placement_to_payload(placement)})


def _render(store: LibraryStore, envelope: object) -> bytes:
    transaction = store.transaction()
    key = transaction.put(envelope, None)  # type: ignore[arg-type]
    return transaction.preview()[key]


@dataclass(frozen=True)
class Receipts:
    """What earlier applied runs of one archive wrote, from the newest receipt (cumulative)."""

    run: int
    written: Mapping[str, str]
    manifest_etag: str | None
    head_etag: str | None
    mapping: Mapping = field(default_factory=dict)  # every run's mapping rows, cumulative
    desired: Mapping[str, str] = field(default_factory=dict)  # path -> digest of the content it was written for
    #: the newest applied run's own report, as its receipt keeps it (``REPORT_KEYS``, each a list of rows, and
    #: ``applied_at``), so what was not carried over stays readable after the import; a key the receipt holds in
    #: another shape is listed under ``unreadable`` rather than shown as empty
    report: Mapping = field(default_factory=dict)


#: The parts of an applied run's review its receipt keeps, which ``Receipts.report`` reads back.
REPORT_KEYS = ("losses", "not_imported", "unresolved", "manifest_unresolved", "flags", "skipped")


def read_receipts(store: LibraryStore, archive_id: str) -> Receipts:
    """The newest receipt of ``archive_id``, or an empty one; ``ImportRefused`` if it cannot be read
    (an import that cannot tell what it wrote before must not guess)."""
    with store.read_pass():
        return _current_receipt(store, archive_id)


def _has_archive_evidence(store: LibraryStore, archive_id: str) -> bool:
    """Qualified provenance still identifies a prior import after loss of its receipt source."""
    slots = {"definition": (ENTITY_SCHEMA, "v1"), "instance": (ENTITY_SCHEMA, "v1"),
             "scope": (SCOPE_SCHEMA, MARKER), "chat": (CHAT_SCHEMA, MARKER),
             "transcript": (TRANSCRIPT_SCHEMA, "origin"), "image": (IMAGE_SCHEMA, "provenance"),
             "placement": (PLACEMENT_SCHEMA, "provenance")}

    def matches(kind: str, envelope: CanonicalRecord) -> bool:
        if isinstance(envelope, SourceManifest):
            marker = envelope.extra.get(MARKER)
            return isinstance(marker, Mapping) and marker.get("archive_id") == archive_id
        schema, slot = slots[kind]
        actual = envelope.extra.get("schema") if isinstance(envelope, RecordEnvelope) else envelope.schema
        if kind == "definition" and isinstance(envelope.payload, Mapping) and "v1_record" in envelope.payload:
            origin = envelope.payload["v1_record"]
            try:
                return isinstance(origin, Mapping) and LegacyId.parse(origin.get("legacy_id")).archive_id == archive_id
            except ValueError:
                return False
        if kind == "chat":
            actual = base_schema(actual)
        if kind == "transcript" and actual == HISTORY_PAGE_SCHEMA:
            try:
                return LegacyId.parse(envelope.extra.get("v1_scene")).archive_id == archive_id
            except ValueError:
                return False
        if kind == "chat" and actual == RECOVERED_CHAT_SCHEMA and isinstance(envelope.payload, Mapping):
            origin = envelope.payload.get("source")
            return isinstance(origin, Mapping) and origin.get("archive_id") == archive_id
        if actual != schema or not isinstance(envelope.payload, Mapping):
            return False
        marker = envelope.payload.get(slot)
        if not isinstance(marker, Mapping):
            return False
        if kind == "scope":
            return marker.get("archive_id") == archive_id
        if kind == "transcript" and marker.get("format") != V1_SCENE_FORMAT:
            return False
        try:
            return LegacyId.parse(marker.get("legacy_id")).archive_id == archive_id
        except ValueError:
            return False

    return store.any_record(frozenset({"manifest", *slots}), matches)


def _current_receipt(store: LibraryStore, archive_id: str) -> Receipts:
    source = receipt_source(archive_id)
    found = store.check_source(source)
    if found == "missing_source":
        if store.source_entities(source) or _has_archive_evidence(store, archive_id):
            raise ImportRefused("the receipts of an earlier import are missing", "receipt_missing")
        return Receipts(0, {}, None, None)
    if isinstance(found, str):
        raise ImportRefused(f"the receipts of {archive_id} cannot be read ({found})", "receipt_unavailable")
    receipts = ReceiptHistory(archive_id, found.manifest, store.source_entities(source), store.check_definition)
    head, fields = receipts.read(receipts.head)
    return Receipts(receipts.run, dict(fields["written"]), found.etag, head.etag, thaw(fields["mapping"]),
                    dict(fields.get("desired", {})), _report_of(fields))


def _report_of(fields: Mapping) -> dict:
    """The newest run's report from its receipt payload: each ``REPORT_KEYS`` list, and when it was applied."""
    report: dict = {"run": fields.get("run")}
    for key in ("source_fingerprint", "source_origin", "scope_history", "source_components", "reviewed_scope",
                "reference_evidence", "scene_identities", "scene_mechanics", "group_activation",
                "replay_scope_attestations",
                "tracker_play_heads", "tracker_play_layers"):
        if key in fields:
            report[key] = thaw(fields[key])
    selection = fields.get("selection", {})
    if isinstance(selection, Mapping) and isinstance(selection.get("skip"), (list, tuple)):
        report["selection_skip"] = list(selection["skip"])
    if type(fields.get("applied_at")) is str:
        report["applied_at"] = fields["applied_at"]
    unreadable = []
    coverage = fields.get("file_coverage", {})
    if "file_coverage" in fields:
        if isinstance(coverage, Mapping):
            valid = {}
            for path, row in coverage.items():
                if (isinstance(row, Mapping) and "sha256" in row and isinstance(row.get("uses"), (tuple, list))
                        and all(isinstance(use, Mapping) and isinstance(use.get("operation"), str)
                                and use.get("status") in ("pending", "planned", "excluded") for use in row["uses"])):
                    valid[path] = thaw(row)
            if len(valid) != len(coverage):
                unreadable.append("file_coverage")
            report["file_coverage"] = valid
        else:
            unreadable.append("file_coverage")
    if "outcomes" in fields:
        outcomes = fields["outcomes"]
        if isinstance(outcomes, Mapping) and all(isinstance(value, str) for value in outcomes.values()):
            report["outcomes"] = dict(outcomes)
        else:
            unreadable.append("outcomes")
    if isinstance(fields.get("knowledge_sources"), (list, tuple)):
        report["knowledge_sources"] = thaw(fields["knowledge_sources"])
    run_mapping = fields.get("run_mapping", {})
    for key, value in (("findings", fields.get("findings", ())),
                       ("instruction_sources", run_mapping.get("instruction_sources", ())
                        if isinstance(run_mapping, Mapping) else None)):
        if isinstance(value, (tuple, list)) and all(isinstance(row, Mapping) for row in value):
            report[key] = thaw(value)
        else:
            unreadable.append(key)
    if isinstance(run_mapping, Mapping) and "portrayal_sidecars" in run_mapping:
        report["portrayal_sidecars"] = thaw(run_mapping["portrayal_sidecars"])
    records = run_mapping.get("records", ()) if isinstance(run_mapping, Mapping) else None
    if isinstance(records, (tuple, list)) and all(isinstance(r, Mapping) and
            isinstance(r.get("legacy_id"), str) and isinstance(r.get("ref"), str) for r in records):
        report["authored_records"] = thaw(records)
    else:
        unreadable.append("run_mapping.records")
    for key in REPORT_KEYS:
        value = fields.get(key, [])
        if isinstance(value, (list, tuple)):
            report[key] = thaw(list(value))
        else:
            unreadable.append(key)
    report["unreadable"] = unreadable
    return report


def legacy_map(receipt_payload: Mapping) -> LegacyIdMap:
    """The receipt's portrayal mapping as 002's reviewed ``LegacyIdMap`` (V1 file -> pinned revision)."""
    return LegacyIdMap((LegacyId.parse(row["legacy_id"]), SourceRef.parse(row["ref"]))
                       for row in receipt_payload["mapping"]["definitions"])


@dataclass
class _Target:
    path: str
    kind: str
    legacy_id: str | None
    outcome: str
    etag: str | None = None  # what a dependent pins: the current file's etag or the one being written
    envelope: object = None
    v1_changed: bool = False
    captured: CapturedPut | None = None


@dataclass
class ImportResult:
    etags: Mapping[str, str]
    receipt: SourceRef | None
    review: Mapping


@dataclass
class ImportPlan:
    """A planned import: ``review()`` what it maps and refuses, ``preview()`` the exact bytes, ``apply()``.

    ``apply`` commits everything ``write`` as **one** store transaction through 018's image batch,
    with the receipt, under the given handle: an untrusted handle needs a covering grant and an
    approval of each previewed target's exact bytes, keyed by its path."""

    store: LibraryStore
    handle: object
    owner: str
    at: str
    archive_id: str
    fingerprint: str
    selection: Selection
    desired: Desired
    receipts: Receipts
    reviewed_scope: dict | None = None
    source_origin: str | None = None
    catalog_guard: Callable[[], object] | None = None
    scope_evidence: dict = field(default_factory=dict)
    source_expected: dict = field(default_factory=dict)
    journal_heads: dict[str, tuple[str, str | None]] = field(default_factory=dict)
    fact_heads: dict[str, tuple[str, str | None]] = field(default_factory=dict)
    clock_watch: dict[str, str | None] = field(default_factory=dict)
    event_heads: dict[str, tuple[dict, str | None, tuple]] = field(default_factory=dict)
    source_components: dict = field(default_factory=dict)
    targets: dict[str, _Target] = field(default_factory=dict)
    unresolved: list[dict] = field(default_factory=list)
    new_authored_sources: set[str] = field(default_factory=set)
    external_link_targets: set[SourceRef] = field(default_factory=set)
    new_campaigns: set[str] = field(default_factory=set)
    new_actors: dict[str, set[str]] = field(default_factory=dict)
    images: list[tuple] = field(default_factory=list)
    art_blobs: dict = field(default_factory=dict)
    captured_leaves: list[CapturedPut] = field(default_factory=list)
    places: list[tuple] = field(default_factory=list)
    art_originals: list[dict] = field(default_factory=list)
    verified_images: dict[ImageRef, tuple[str, int]] = field(default_factory=dict)
    puts: list[object] = field(default_factory=list)
    receipt: SourceRef | None = None
    digests: dict[str, str] = field(default_factory=dict)  # this run's writes: path -> desired digest
    relied_scopes: dict[str, str] = field(default_factory=dict)  # existing campaign -> scope its writes need
    bound: dict[str, set[InstanceRef]] = field(default_factory=dict)  # campaign -> actors this run's new chats bind
    readmissions: dict[ChatRef, str] = field(default_factory=dict)
    history_expected: dict[str, str] = field(default_factory=dict)
    scene_mapping: dict[ChatRef, dict] = field(default_factory=dict)
    scene_claims: SceneClaims = field(init=False)
    direction_entities: dict[str, set] = field(default_factory=dict)
    direction_absences: dict[str, set] = field(default_factory=dict)
    # None means the post previously had no exact stage.
    stage_heads_before: dict[SourceRef, SourceRef | None] = field(default_factory=dict)
    instruction_mapping: list[dict] = field(default_factory=list)
    sampler_selections: list[dict] = field(default_factory=list)
    knowledge_sources: list[dict] = field(default_factory=list)
    relationship_heads: dict[str, tuple[str, str | None]] = field(default_factory=dict)
    tracker_heads: dict[str, tuple[str | None, str, dict[str, str | None]]] = field(default_factory=dict)
    tracker_layers: list[dict] = field(default_factory=list)
    tracker_play_layers: dict[str, dict] = field(default_factory=dict)
    tracker_source_guard: Callable[[], object] | None = None
    tracker_originals: list[dict] = field(default_factory=list)
    visibility_only: set[ChatRef] = field(default_factory=set)
    chronicle_heads: set[str] = field(default_factory=set)
    tracker_history_mapping: list[dict] = field(default_factory=list)
    tracker_history_heads: dict[str, tuple[str | None, tuple[str, ...]]] = field(default_factory=dict)
    tracker_history_guard: Callable[[], object] | None = None
    commitment_watch: dict[str, str | None] = field(default_factory=dict)
    replay_watch: dict[str, str | None] = field(default_factory=dict)
    replay_candidates: list[dict] = field(default_factory=list)
    replay_bound: set[str] = field(default_factory=set)
    replay_scope_attestations: dict[str, str] = field(default_factory=dict)
    tracker_prior_witnesses: dict[ChatRef, dict[str, str]] = field(default_factory=dict)
    tracker_field_witnesses: dict[tuple[str, str], dict[str, str]] = field(default_factory=dict)
    chronicle_admission_etags: dict[str, str] = field(default_factory=dict)
    chronicle_mapping: list[dict] = field(default_factory=list)
    quick_reply_heads: set[str] = field(default_factory=set)
    response_snapshots: dict = field(default_factory=dict)
    response_length_heads: list[dict] = field(default_factory=list)
    response_length_coverage: dict[str, dict] = field(default_factory=dict)
    local_scene_state: dict[str, set[str] | None] = field(default_factory=dict)
    upgrading: set[ChatRef] = field(default_factory=set)
    transcripts: dict[object, int] = field(default_factory=dict)  # chat -> pages this run plans for it (036)
    pack_mapping: list[dict] = field(default_factory=list)
    binding_mapping: list[dict] = field(default_factory=list)
    sheet_mapping: list[dict] = field(default_factory=list)
    _paired: dict[str, frozenset[InstanceRef]] = field(default_factory=dict)
    _played: dict[InstanceRef, SourceRef] = field(default_factory=dict)  # actor -> revision ``_plays`` found
    #: campaign -> its chats at the etags read when a played revision was taken from them; re-checked at apply
    played_from: dict[str, dict[ChatRef, str]] = field(default_factory=dict)
    _probe: object = None
    _review: dict = field(default_factory=dict)
    _preview: Mapping[str, bytes] = field(default_factory=dict)
    _placed: set = field(default_factory=set)
    _batch: object = None
    _committed: bool = False

    # -- deciding ---------------------------------------------------------------------------
    def _decide(self, path: str, kind: str, legacy_id: str | None, rendered: bytes | None,
                envelope: object = None, desired: str | None = None,
                changed: Callable[[str], tuple[str, str]] | None = None) -> _Target:
        prior = self.receipts.written.get(path)
        try:
            current = self.store.read_exact(path)
        except (StoreError, ValueError, OSError) as error:  # a look-alike, a link, an unreadable file
            target = _Target(path, kind, legacy_id, "conflict", None, envelope)
            self.targets[path] = target
            self._unresolve(legacy_id, f"{kind}_unreadable", f"{path}: {type(error).__name__}")
            return target
        if prior is not None:
            outcome = REMOVED if current is None else PRESENT if etag(current) == prior else KEPT
        elif current is None:
            outcome = WRITE
        else:
            outcome = PRESENT if rendered is not None and current == rendered else "conflict"
        found = etag(current) if current is not None else etag(rendered) if outcome == WRITE and rendered else None
        target = _Target(path, kind, legacy_id, outcome, found, envelope)
        self.targets[path] = target
        if outcome == "conflict":
            self._unresolve(legacy_id, f"{kind}_exists", path)
        if desired is not None:
            if outcome == WRITE:
                self.digests[path] = desired
            elif prior is not None and (previous := self.receipts.desired.get(path, desired)) != desired:
                reason, detail = changed(previous) if outcome == PRESENT and changed else ("v1_changed", path)
                if reason == WRITE:
                    target.outcome = WRITE  # exact old bytes and prior desired placement both match
                    self.digests[path] = desired
                    return target
                target.v1_changed = True
                self._unresolve(legacy_id, reason, detail)
        return target

    def _rendered(self, path: str, kind: str, legacy_id: str | None, envelope: object) -> bytes | None:
        """The bytes ``envelope`` would be stored as, or ``None`` (unresolved) if no library could hold them."""
        try:
            return _render(self.store, envelope)
        except InvalidEnvelope as error:  # e.g. past the store's document size limit
            self.targets[path] = _Target(path, kind, legacy_id, "conflict")
            self._unresolve(legacy_id, "too_large", f"{path}: {error}")
            return None

    def _unresolve(self, legacy_id: str | None, reason: str, detail: str | None = None) -> None:
        row: dict = {"legacy_id": legacy_id, "reason": reason}
        if detail is not None:
            row["detail"] = detail
        self.unresolved.append(row)

    def _usable(self, path: str) -> bool:
        target = self.targets.get(path)
        return target is not None and target.outcome in _USABLE

    def _put(self, target: _Target) -> None:
        if target.outcome == WRITE:
            if target.captured is None:
                self.puts.append(target.envelope)
            else:
                self.captured_leaves.append(target.captured)

    def plan_records(self, mapper, library: ImageLibrary) -> None:
        """Finish each dependency before using it in another record's identity or pin."""
        self.scene_claims = SceneClaims(self.receipts)
        from ._scope_art import map_metadata
        if self.desired.post_image_settings is not None:
            from grimoire.play.picture_settings import SCHEMA, SOURCE
            values = self.desired.post_image_settings
            legacy = f"v1:{self.archive_id}:config.md"
            settings = SourceManifest(SOURCE, self.owner, "Post image settings", extra={
                "settings_schema": SCHEMA, **values, MARKER: {"archive_id": self.archive_id, "legacy_id": legacy}})
            content = _render(self.store, settings)
            self._put(self._decide(_path_of(settings), "post_image_settings", legacy, content, settings, etag(content)))
        independent = {s: info for s, info in self.desired.sources.items() if "campaign_id" not in info}
        for source, info in independent.items():
            empty = info.get("empty_plot_overlay")
            heads = self.source_components.get(source, {}).get("heads", {})
            if empty is not None and f"{empty.ref.kind}/{empty.ref.entity_id}" in heads:
                self.desired.definitions[empty.ref] = empty
        phase("Planning V1 sources", len(self.desired.sources), "total sources")
        self.plan_sources(independent)
        worlds = (p for ref, p in self.desired.pictures.items() if ref.campaign_id is None)
        map_metadata(mapper, self.plan_images(library, worlds))
        phase("Planning V1 definitions", len(self.desired.definitions), "total definitions")
        self.plan_definitions(independent)
        overlay_sources = {ref.source for ref in self.desired.definitions if ref.kind in _REVIEWED_HEADS}
        self.extend_sources({s: info for s, info in independent.items() if self.reviewed_scope or "world" not in info})
        if not self.reviewed_scope:
            self.extend_sources({s: info for s, info in independent.items() if s in overlay_sources and "world" in info},
                                overlay_only=True)

        phase("Planning V1 campaigns", len(self.desired.campaigns), "total campaigns")
        admitted = {}
        for campaign in self.desired.campaigns:
            taken = self.plan_campaign_scope(campaign)
            if taken is not None:
                admitted[campaign.campaign_id] = campaign, taken
        campaign_images = (p for ref, p in self.desired.pictures.items() if ref.campaign_id is not None)
        map_metadata(mapper, self.plan_images(library, campaign_images))
        cast = {s: info for s, info in self.desired.sources.items() if "campaign_id" in info}
        for info in cast.values():
            if info["campaign_id"] not in admitted:
                self._unresolve(info["legacy_id"], "campaign_not_imported", info["campaign_id"])
        self.plan_sources({s: info for s, info in cast.items() if info["campaign_id"] in admitted})
        self.plan_definitions(cast)
        from ._instruction_sources import publish_files
        from ._journal_publish import publish_journal
        from ._fact_publish import publish_facts
        from ._clock_publish import publish_clock
        from ._scheduled_event_publish import publish_events
        from ._knowledge_publish import protect_campaign
        from ._chronicle_publish import publish_chronicle
        from ._relationship_publish import publish_relationships
        from ._quick_reply_publish import publish_quick_replies
        from ._tracker_layers_publish import publish_tracker_layers
        from ._tracker_history_publish import publish as publish_tracker_history
        from ._commitment_publish import publish_commitments
        from ._replay_publish import publish_replay
        publish_files(self, admitted)
        publish_quick_replies(self, mapper, admitted)
        from .scene_sampler_records import publish_selections
        publish_selections(self, mapper, admitted)
        for campaign, taken in admitted.values():
            publish_clock(self, mapper, campaign)
            for actor in campaign.actors:
                self._plan_actor(campaign, actor, taken)
            self._plan_chats(campaign)
            protect_campaign(self, mapper, campaign)
            publish_chronicle(self, mapper, campaign)
            publish_journal(self, mapper, campaign)
            publish_relationships(self, mapper, campaign)
            publish_facts(self, mapper, campaign)
            publish_events(self, mapper, campaign)
            publish_commitments(self, mapper, campaign)
            publish_replay(self, mapper, campaign)
        if any(row["campaign"] not in self.replay_bound for row in mapper.sel.replay_bindings):
            raise ImportRefused("The selected replay did not qualify for an assignment.", "stale_replay_binding")

        publish_tracker_layers(self, mapper, admitted)
        for campaign, _ in admitted.values():
            publish_tracker_history(self, mapper, campaign)
        stage_sources = self.plan_stages(mapper, admitted, cast)
        self.extend_sources({**cast, **stage_sources})

    def plan_stages(self, mapper, admitted, cast):
        """Bind each stage to the actual imported chat after its original and pages are admitted."""
        from grimoire.historical_stage import stage_archive_source
        from ._stage_art import capture_stage
        from ._history_publish import _historical
        stage = {}
        stage_sources = {}
        for campaign, _ in admitted.values():
            if not campaign.scenes:
                continue
            legacy_source = mapper.cast_source(campaign.campaign_id)
            legacy_heads = self.source_components.get(legacy_source, {}).get("heads", {})
            legacy_stage = any(key.startswith(("historical-stage/", "historical-stage-base/",
                                               "historical-checkpoint/")) for key in legacy_heads)
            source = legacy_source if legacy_stage else stage_archive_source(self.archive_id, campaign.campaign_id)
            heads = self.source_components.get(source, {}).get("heads", {})
            earlier = {key.split("/", 1)[1] for key in heads if key.startswith("historical-stage/")}
            before = len(stage)
            for scene in campaign.scenes:
                if scene.ref not in self.scene_mapping:
                    continue
                target = self.targets[_path_of(scene.ref)]
                if target.outcome not in _USABLE:
                    continue
                record = target.envelope if target.outcome == WRITE else self.store.read(scene.ref).record
                current = _historical(record)
                if current is not None and current.source == scene.history.source and record.owner == self.owner:
                    capture_stage(mapper, campaign, scene, stage, earlier, source=source)
            if len(stage) == before or source in cast:
                continue
            root = f"campaigns/{campaign.v1_id}"
            if source == legacy_source:
                title = _display(f"{campaign.title} cast", campaign.v1_id)
            else:
                root += "/scene-history"
                title = _display(f"{campaign.title} historical stages", campaign.v1_id)
            stage_sources[source] = {"title": title, "legacy_id": mapper.legacy(root), "links": []}
        self.plan_sources(stage_sources)
        self.desired.sources.update(stage_sources)
        self.desired.definitions.update(stage)
        self.plan_definitions({**cast, **stage_sources}, stage)
        return stage_sources

    # -- sources and definitions ------------------------------------------------------------
    def _prior(self, key: str, field_name: str) -> dict[str, str]:
        """legacy id -> what an earlier run of this archive imported it as (from the cumulative receipt)."""
        return {row["legacy_id"]: row[field_name] for row in self.receipts.mapping.get(key, ())
                if isinstance(row.get("legacy_id"), str) and isinstance(row.get(field_name), str)}

    def plan_sources(self, sources: Mapping[str, dict]) -> None:
        prior = self._prior("sources", "source")
        for source, info in sorted(sources.items()):
            marker = {"archive_id": self.archive_id, "legacy_id": info["legacy_id"]}
            path = "/".join(manifest_parts(source))
            earlier = prior.get(info["legacy_id"])
            if earlier is not None and earlier != source:  # one V1 world is imported once, under one id
                self.targets[path] = _Target(path, "source", info["legacy_id"], "conflict")
                self._unresolve(info["legacy_id"], "already_imported_as", earlier)
                continue
            managed = bool(self.reviewed_scope) or "world" not in info
            links = tuple(LinkSpec(*link) for link in info["links"])
            manifest = SourceManifest(source, self.owner, info["title"], {}, () if managed else links,
                                      extra={MARKER: marker, **({"portrayal": info["portrayal"]} if "portrayal" in info else {})})
            path = _path_of(manifest)
            if path not in self.receipts.written:
                found = self.store.check_source(source)
                occupied = "world" not in info and source in self.store.source_facts().prints
                if found != "missing_source" or occupied:
                    if isinstance(found, str) or found.manifest.extra.get(MARKER) != marker:
                        self.targets[path] = _Target(path, "source", info["legacy_id"], "conflict")
                        self._unresolve(info["legacy_id"], "source_exists", source)
                        continue
                    raise ImportRefused(f"{source} was imported from {self.archive_id}, but its receipt is "
                                        "gone: the import cannot tell what was deleted since", "receipt_missing")
            rendered = _render(self.store, manifest)
            target = self._decide(path, "source", info["legacy_id"], rendered, manifest,
                                  None if path in self.receipts.written and (managed or "title" in self.source_components.get(source, {}))
                                  else etag(rendered))
            if target.outcome in (PRESENT, KEPT):
                stored = self.store.check_source(source)
                if isinstance(stored, str) or stored.manifest.extra.get(MARKER) != marker:
                    target.outcome = "conflict"
                    self._unresolve(info["legacy_id"], "source_unavailable", str(stored) if isinstance(stored, str)
                                    else source)
                    continue
                if not managed:
                    self._links_kept(stored.manifest, links, info["legacy_id"])
            self._put(target)

    def _links_kept(self, manifest: SourceManifest, links: Iterable[LinkSpec], legacy_id: str) -> None:
        have = {(link.subject, link.relation, link.object) for link in manifest.links}
        for link in links:
            if (link.subject, link.relation, link.object) not in have:
                self._unresolve(legacy_id, "link_not_added", f"{link.subject} {link.relation} {link.object}")

    def extend_sources(self, sources: Mapping[str, dict], *, overlay_only=False) -> None:
        """Add newly reviewed heads and links without restoring a component removed in V2."""
        usable = {}
        external_versions = {}
        for ref in self.desired.definitions:
            if ref.source in sources and self._usable(_path_of(ref)) and (not overlay_only or ref.kind in _REVIEWED_HEADS):
                usable.setdefault(ref.source, []).append(ref)
        for source, info in sources.items():
            path = "/".join(manifest_parts(source))
            if not self._source_usable(source):
                continue
            target = self.targets[path]
            creating = target.outcome == WRITE
            if creating and "world" not in info:
                if source not in usable:
                    self.puts.remove(target.envelope)
                    self.digests.pop(path, None)
                    target.outcome = "conflict"
                    self._unresolve(info["legacy_id"], "no_importable_versions", source)
                    continue
                self.new_authored_sources.add(source)
            base = target.envelope if creating else self.store.check_source(source).manifest
            prior = self.source_components.setdefault(source, {"heads": {}, "links": []})
            # Legacy receipts may predate component tracking. A still-owned manifest supplies
            # its original title; an edited manifest only attests that the V2 title must be kept.
            if "title" not in prior and (creating or target.outcome == PRESENT):
                prior["title"] = base.title
            if "title" in prior and prior["title"] != info["title"]:
                self._unresolve(info["legacy_id"], "v1_changed", path)
            elif base.title != info["title"]:
                self._unresolve(info["legacy_id"], "source_title_kept", path)
            heads, links = dict(base.heads), list(() if creating and not overlay_only else base.links)
            for ref in usable.get(source, ()):
                key = f"{ref.kind}/{ref.entity_id}"
                old_stage = self.stage_heads_before.get(ref)
                if (ref.kind == "v1-overlay" and key in heads and heads[key] == prior["heads"].get(key)
                        or old_stage is not None and heads.get(key) == prior["heads"].get(key) == old_stage.revision):
                    heads[key] = prior["heads"][key] = ref.revision
                elif key in prior["heads"] or key in heads:
                    if (ref.kind in _EDITABLE_ART and ref.revision != heads.get(key)
                            and heads.get(key) == prior["heads"].get(key) and heads.get(key)
                            and self._unchanged_metadata(ref.at(heads[key]))):
                        heads[key] = prior["heads"][key] = ref.revision
                    elif heads.get(key) != ref.revision:
                        self._unresolve(info["legacy_id"], "head_kept", key)
                elif creating or self.targets[_path_of(ref)].outcome == WRITE:
                    heads[key] = prior["heads"][key] = ref.revision
            reviewed_links = {tuple(triple) for triple in prior["links"]}
            for triple in (() if overlay_only else info["links"]):
                link = LinkSpec(*triple)
                ends = (SourceRef.parse(link.subject), SourceRef.parse(link.object))
                if not all(self._usable(_path_of(ref)) for ref in ends):
                    continue
                obj = ends[1]
                external = obj.source != source
                if external:
                    if obj not in external_versions:
                        external_versions[obj] = self._external_version_available(obj)
                    if not external_versions[obj]:
                        self._unresolve(info["legacy_id"], "link_target_unavailable", str(obj))
                        continue
                seen = triple in reviewed_links
                if not seen:
                    # Remember present, added and withheld relationships alike: later reviews
                    # must preserve a missing link even after adopting a legacy source.
                    prior["links"].append(list(triple))
                    reviewed_links.add(triple)
                if link in links:
                    continue
                # A revision added by the catalog can form a first-time pair with a legacy
                # portrayal. If both predate tracking, a missing link may be a V2 deletion.
                catalog_end = any(self.targets[_path_of(ref)].outcome == WRITE or
                                  (ref.source == source and prior["heads"].get(f"{ref.kind}/{ref.entity_id}")
                                   == ref.revision) for ref in ends)
                if seen or (not creating and not catalog_end):
                    self._unresolve(info["legacy_id"], "link_not_added", " ".join(triple))
                    continue
                links.append(link)
                if external and self.targets[_path_of(obj)].outcome != WRITE:
                    self.external_link_targets.add(obj)
            amended = replace(base, heads=heads, links=tuple(links))
            if creating:
                self.puts.remove(target.envelope)
            elif amended == base:
                continue
            expected = None if creating else target.etag
            self.source_expected[path] = expected
            target.envelope, target.outcome = amended, WRITE
            probe = ImageLibrary(self.store, self.handle, owner=self.owner).change()
            probe.put(amended, expected)
            target.etag = self.digests[path] = etag(probe.preview()[path])
            self.puts.append(amended)

    def _external_version_available(self, ref: SourceRef) -> bool:
        """An identical campaign copy can reuse only its resolvable, still-attributable world revision."""
        target = self.targets[_path_of(ref)]
        if target.outcome == WRITE:
            return True
        stored = self.store.check_definition(ref)
        if not isinstance(stored, StoredDefinition) or stored.etag != target.etag:
            return False
        if stored.envelope.extra.get("schema") != ENTITY_SCHEMA:
            return False
        try:
            actual = definition_from_payload(ref, ENTITY_SCHEMA, stored.envelope.payload)
        except ValueError:
            return False
        origin = actual.extras.get("v1")
        expected = target.envelope.payload["v1"]
        return isinstance(origin, Mapping) and all(origin.get(key) == expected[key]
                                                   for key in ("legacy_id", "sha256", "text"))

    def _source_usable(self, source: str) -> bool:
        return self._usable("/".join(manifest_parts(source)))

    def _unchanged_metadata(self, ref: SourceRef) -> bool:
        current = self.store.check_definition(ref)
        return isinstance(current, StoredDefinition) and self.receipts.written.get(_path_of(ref)) == current.etag

    def _owned_stage_head(self, existing: StoredDefinition, desired: RecordEnvelope) -> bool:
        """Only advance an unedited stage for this exact imported post."""
        from grimoire.historical_stage import presentation_for_stage

        old = existing.envelope
        ref = existing.ref
        if (old.owner != self.owner or old.extra.get("schema") != "grimoire.historical-stage.v1"
                or self.receipts.written.get(_path_of(ref)) != existing.etag
                or not isinstance(old.payload, Mapping)):
            return False
        if any(old.payload.get(field) != desired.payload[field] for field in ("chat", "source", "ordinal", "post_id")):
            return False
        source = self.store.check_source(ref.source)
        key = f"{ref.kind}/{ref.entity_id}"
        prior = self.source_components.get(ref.source, {}).get("heads", {})
        return (not isinstance(source, str) and source.manifest.owner == self.owner
                and source.manifest.heads.get(key) == prior.get(key) == ref.revision
                and self.store.check_definition(presentation_for_stage(ref)) == "missing_entity")

    def plan_definitions(self, sources: Mapping[str, dict], definitions=None) -> None:
        from grimoire.historical_stage import presentation_for_stage

        definitions = self.desired.definitions if definitions is None else definitions
        prior_by_entity = {}
        for path in self.receipts.written:
            prior_by_entity.setdefault(path.rpartition("/")[0], []).append(path)
        # Keep full-length ids from earlier receipts when the retained pin identifies this exact file.
        previous = self._prior("records", "ref")
        for ref, item in tuple(definitions.items()):
            if ref.source not in sources or item.legacy_id not in previous:
                continue
            provenance = item.envelope_parts.get("payload", {}).get("v1_record")
            if provenance is None:
                continue
            old = SourceRef.parse(previous[item.legacy_id])
            long_id = "v1-" + hashlib.sha256(provenance["path"].encode()).hexdigest()
            if old.source == ref.source and old.kind == ref.kind and old.entity_id == long_id:
                del self.desired.definitions[ref]
                item.ref = old.unpinned().at(ref.revision)
                self.desired.definitions[item.ref] = item
        occupied = {}
        absent_verdict = {}
        for ref, item in sorted(definitions.items(), key=lambda pair: str(pair[0])):
            if ref.source not in sources:
                continue
            if not self._source_usable(ref.source):
                self._unresolve(item.legacy_id, "source_not_imported", ref.source)
                continue
            envelope = self._definition_envelope(item)
            path = _path_of(ref)
            entity = path.rsplit("/", 1)[0] + "/"
            earlier = sorted(p for p in prior_by_entity.get(entity[:-1], ()) if p != path)
            authored = "v1_record" in item.envelope_parts.get("payload", {})
            overlay = ref.kind in _REVIEWED_HEADS
            if (authored or overlay) and not self.store.definition_fits(ref):
                self.targets[path] = _Target(path, "definition", item.legacy_id, "conflict")
                self._unresolve(item.legacy_id, "destination_path_limit", path)
                continue
            if (authored or overlay) and path not in self.receipts.written:
                if ref.source not in occupied:
                    coords = set(self.store.source_entities(ref.source))
                    source = self.store.check_source(ref.source)
                    if not isinstance(source, str):
                        coords.update(tuple(key.split("/", 1)) for key in source.manifest.heads)
                    ids = {}
                    for kind, eid in coords:
                        ids.setdefault(eid, set()).add(kind)
                    occupied[ref.source] = ids
                kinds = occupied[ref.source].get(ref.entity_id, set())
                if kinds and not (overlay and kinds == {ref.kind} and earlier):
                    self.targets[path] = _Target(path, "definition", item.legacy_id, "conflict")
                    self._unresolve(item.legacy_id, "entity_id_occupied", str(ref.unpinned()))
                    continue
            if path not in self.receipts.written and earlier and not self._any_present(earlier, item.legacy_id):
                for old in earlier:  # deleted in V2 since: a new V1 revision never brings the entity back
                    self.targets.setdefault(old, _Target(old, "definition", item.legacy_id, REMOVED))
                self._unresolve(item.legacy_id, "entity_removed", earlier[-1])
                continue
            stage_head = None
            stage_addition = False
            if path not in self.receipts.written or ref.kind == "historical-stage":
                # For an unused id, resolution depends only on admission of the source. Verify
                # it once under the enclosing read pass; the transaction rechecks id uniqueness.
                if authored:
                    if ref.source not in absent_verdict:
                        absent_verdict[ref.source] = self.store.check_definition(ref.unpinned())
                    existing = absent_verdict[ref.source]
                else:
                    existing = self.store.check_definition(ref.unpinned())
                owned_overlay = (ref.kind == "v1-overlay" and isinstance(existing, StoredDefinition)
                                 and self.receipts.written.get(_path_of(existing.ref)) == existing.etag)
                known_metadata = (ref.kind in _EDITABLE_ART and earlier
                                  and isinstance(existing, StoredDefinition)
                                  and existing.envelope.extra.get("schema") == f"grimoire.{ref.kind}.v1")
                if (ref.kind == "historical-stage" and isinstance(existing, StoredDefinition)
                        and existing.ref != ref and self._owned_stage_head(existing, envelope)):
                    stage_head = existing
                if (isinstance(existing, StoredDefinition) and existing.ref != ref
                        and not (known_metadata or owned_overlay or stage_head is not None)):
                    # another revision would leave the entity with two and no head: load() drops it
                    self.targets[path] = _Target(path, "definition", item.legacy_id, "conflict")
                    self._unresolve(item.legacy_id, "entity_has_revision", str(existing.ref))
                    continue
                if isinstance(existing, str) and existing not in ("missing_source", "missing_entity",
                                                                  "missing_revision"):
                    self.targets[path] = _Target(path, "definition", item.legacy_id, "conflict")
                    self._unresolve(item.legacy_id, "entity_unavailable", existing)
                    continue
                stage_addition = ref.kind == "historical-stage" and existing in ("missing_entity", "missing_revision")
                if stage_addition:
                    presentation = presentation_for_stage(ref)
                    if self.store.check_definition(presentation) != "missing_entity":
                        self.targets[path] = _Target(path, "definition", item.legacy_id, "conflict")
                        self._unresolve(item.legacy_id, "historical_presentation_kept", str(presentation))
                        continue
            rendered = self._rendered(path, "definition", item.legacy_id, envelope)
            if rendered is None:
                continue
            target = self._decide(path, "definition", item.legacy_id, rendered, envelope, etag(rendered))
            self._put(target)
            if stage_head is not None and target.outcome in (WRITE, PRESENT):
                self.stage_heads_before[ref] = stage_head.ref
                old_path = _path_of(stage_head.ref)
                self.targets.setdefault(old_path, _Target(old_path, "definition", item.legacy_id, PRESENT, stage_head.etag))
            elif stage_addition and target.outcome == WRITE:
                self.stage_heads_before[ref] = None

    def _any_present(self, paths: Iterable[str], legacy_id: str) -> bool:
        """Whether any of ``paths`` still holds a record (an unreadable one counts as present)."""
        for path in paths:
            try:
                if self.store.read_exact(path) is not None:
                    return True
            except (StoreError, ValueError, OSError):
                return True
        return False

    def _definition_envelope(self, item: Definition) -> RecordEnvelope:
        if "payload" in item.envelope_parts:
            return RecordEnvelope(item.ref, item.envelope_parts["payload"], name=item.envelope_parts["name"],
                                  owner=self.owner, extra={"schema": item.envelope_parts["schema"]})
        definition = item.envelope_parts["definition"]
        return RecordEnvelope(item.ref, definition_to_payload(definition), name=item.envelope_parts["name"],
                              owner=self.owner, extra={"schema": ENTITY_SCHEMA})

    # -- campaigns ---------------------------------------------------------------------------
    def _scope_readable(self, path: str, legacy: str) -> bool:
        try:
            self.store.read_exact(path)
        except (StoreError, ValueError, OSError) as error:  # a link, a look-alike, an unreadable file
            self.targets[path] = _Target(path, "campaign", legacy, "conflict")
            self._unresolve(legacy, "campaign_unreadable", f"{path}: {type(error).__name__}")
            return False
        return True

    def plan_campaign_scope(self, campaign: Campaign) -> frozenset[str] | None:
        """Admit the campaign once, before planning any writes that belong to it."""
        cid, legacy = campaign.campaign_id, campaign.legacy_id
        earlier = self._prior("campaigns", "campaign_id").get(legacy)
        if earlier is not None and earlier != cid:  # one V1 campaign is imported once, under one id
            self._unresolve(legacy, "already_imported_as", earlier)
            return
        if campaign.world is not None and not self._source_usable(campaign.world):
            self._unresolve(legacy, "campaign_world_not_imported", campaign.world)
            return
        scope_path = _path_of(ScopeRef(cid))
        marker = {"archive_id": self.archive_id, "legacy_id": legacy}
        presence = self.store.campaign_presence(cid)
        ours = scope_path in self.receipts.written
        if presence == "absent":
            if ours:  # deleted since an earlier run: never recreated under the same id
                self.targets[scope_path] = _Target(scope_path, "campaign", legacy, REMOVED)
                self._unresolve(legacy, "campaign_scope_removed", cid)
                return
            try:
                taken_by_ledger = cid in security_campaign_ids(self.store)
            except TakenIdsUnlisted as error:
                self._unresolve(legacy, "taken_ids_unlisted", str(error))
                return
            if self.store.campaign_authority_presence(cid) != "absent" or taken_by_ledger:
                self._unresolve(legacy, "campaign_id_taken", cid)
                return
        elif presence != "present":
            self._unresolve(legacy, "campaign_id_taken", cid)
            return
        elif ours and not self._scope_readable(scope_path, legacy):
            return
        elif ours and self.store.read_exact(scope_path) is not None and not self._ours(cid, marker):
            self._unresolve(legacy, "campaign_exists", cid)  # this archive's, but imported from another V1 campaign
            return
        elif ours and self.store.read_exact(scope_path) is not None and self.store.read(ScopeRef(cid)).record.owner != self.owner:
            self._unresolve(legacy, "campaign_owner_mismatch", cid)
            return
        elif not ours:
            if self._ours(cid, marker):
                raise ImportRefused(f"campaign {cid} was imported from {self.archive_id}, but its receipt is gone: "
                                    "the import cannot tell what was deleted since", "receipt_missing")
            self._unresolve(legacy, "campaign_exists", cid)
            return
        binding = None
        if campaign.world is not None:
            world_etag = self.targets["/".join(manifest_parts(campaign.world))].etag
            binding = WorldBinding(campaign.world, world_etag, self.at)
        if ours and presence == "present" and self.store.read_exact(scope_path) is not None:
            stored = self.store.read(ScopeRef(cid)).record
            prior_scope = scope_from_payload(ScopeRef(cid), stored.schema, stored.payload)
            if (prior_scope.world.source if prior_scope.world else None) != campaign.world:
                self._unresolve(legacy, "campaign_world_changed", cid)
                return
        scope = PlayScope(ScopeRef(cid), self.at, campaign.title, binding, extras={MARKER: marker})
        record = ScopeRecord(ScopeRef(cid), SCOPE_SCHEMA, scope_to_payload(scope), owner=self.owner)
        desired = _digest({"title": campaign.title, "world": campaign.world, "marker": marker})
        target = self._decide(scope_path, "campaign", legacy, None, record, desired)
        if target.outcome not in _USABLE:  # its scope was deleted in V2: nothing is added to the campaign
            self._unresolve(legacy, "campaign_scope_removed", cid)
            return
        self._put(target)
        if target.outcome != WRITE:
            self.relied_scopes[cid] = scope_path
        if presence == "absent":
            self.new_campaigns.add(cid)
            return frozenset()  # nothing names a campaign no folder or ledger knows
        try:
            return campaign_taken_ids(self.store, cid)
        except TakenIdsUnlisted as error:
            self._unresolve(legacy, "taken_ids_unlisted", str(error))
            return None

    def _ours(self, cid: str, marker: Mapping) -> bool:
        """Whether campaign ``cid``'s play scope carries this archive's marker for this V1 campaign."""
        try:
            ref = ScopeRef(cid)
            record = self.store.read(ref).record
            scope = scope_from_payload(ref, record.schema, record.payload)
        except (StoreError, ValueError, OSError):
            return False
        return scope.extras.get(MARKER) == marker

    def _plan_actor(self, campaign: Campaign, actor, taken: frozenset[str]) -> None:  # type: ignore[no-untyped-def]
        legacy = actor.extras["v1"]["legacy_id"]
        base_path = _path_of(actor.definition)
        if not self._usable(base_path):
            self._unresolve(legacy, "actor_base_not_imported", str(actor.ref))
            return
        base = self.targets[base_path]
        envelope = self._actor_envelope(actor, actor.definition, base.etag)
        path = _path_of(actor.ref)
        if path not in self.receipts.written and actor.ref.instance_id in taken:
            try:
                absent = self.store.read_exact(path) is None
            except (StoreError, ValueError, OSError) as error:  # a link or look-alike at the actor's path
                self.targets[path] = _Target(path, "actor", legacy, "conflict")
                self._unresolve(legacy, "actor_unreadable", f"{path}: {type(error).__name__}")
                return
            if absent:
                self._unresolve(legacy, "actor_id_taken", str(actor.ref))
                return
        rendered = self._rendered(path, "actor", legacy, envelope)
        if rendered is None:
            return
        desired = etag(rendered)
        if path in self.receipts.written and self.receipts.desired.get(path) != desired:
            # an actor an earlier build wrote follows its source (unpinned): the same V1 content, recorded
            # under that rendering's digest, so it is not ``v1_changed`` (and a real V1 change still is)
            earlier = self._rendered(path, "actor", legacy,
                                     self._actor_envelope(actor, actor.definition.unpinned(), base.etag))
            if earlier is not None and self.receipts.desired.get(path) == etag(earlier):
                desired = etag(earlier)
        target = self._decide(path, "actor", legacy, rendered, envelope, desired)
        if target.v1_changed and target.outcome in (PRESENT, KEPT) and not self._derives(actor.ref, actor.definition):
            # V1 detached/reassigned this seat after import. The established V2 actor still plays its old source.
            target.outcome = "conflict"
            self._unresolve(legacy, "actor_portrayal_conflict", str(actor.ref))
        if target.outcome == WRITE:
            self.new_actors.setdefault(campaign.campaign_id, set()).add(actor.ref.instance_id)
        self._put(target)

    def _actor_envelope(self, actor, source: SourceRef, base_etag: str | None) -> RecordEnvelope:  # type: ignore[no-untyped-def]
        """The actor's instance file with ``source`` (and ``derived_from``) as given: pinned to the imported
        revision, so the campaign plays it until a reviewed rebase (042); unpinned only to recognise what an
        earlier build wrote."""
        instance = EntityInstance(actor.ref, source=source, extras=actor.extras)
        return RecordEnvelope(actor.ref, instance_to_payload(instance), owner=self.owner, derived_from=str(source),
                              base=str(actor.definition), base_etag=base_etag, extra={"schema": ENTITY_SCHEMA})

    def _plays(self, actor) -> SourceRef:  # type: ignore[no-untyped-def]
        """The revision a chat binds ``actor`` at: the imported one for an actor this run writes, otherwise the
        one the campaign plays it at, by 042's ancestor rule (``ChatLibrary`` keeps the same rule): the one
        revision its active pinned chat bindings agree on, so an explicit rebind in a kept chat counts; with
        none, the stored instance's pinned ``source``, else its pinned ``base``. A scene first imported after
        a reviewed rebase so never pins the actor back to the old revision. When the bindings disagree or a
        chat cannot be read, the instance's own revision, never an unreviewed head. When the instance follows
        its head (an earlier build), or the revision it plays no longer resolves, the revision the head
        resolves to now: what such an actor plays today."""
        if self.targets[_path_of(actor.ref)].outcome == WRITE:
            return actor.definition
        if actor.ref not in self._played:  # one read of the campaign's chats per actor, not per scene
            self._played[actor.ref] = self._played_now(actor)
        return self._played[actor.ref]

    def _played_now(self, actor) -> SourceRef:  # type: ignore[no-untyped-def]
        reads: list[dict[ChatRef, str]] = []
        bound = campaign_plays(self.store, actor.ref, actor.definition, reads)
        for read in reads:  # a rebind in one of them before apply would pin this scene beside it
            chats = self.played_from.setdefault(actor.ref.campaign_id, {})
            for chat, chat_etag in read.items():
                chats.setdefault(chat, chat_etag)
        plays: SourceRef | None = None
        if bound is not None and len(bound) == 1:
            plays = next(iter(bound))
        else:
            try:
                envelope = self.store.read(actor.ref).envelope  # type: ignore[union-attr]
            except (StoreError, ValueError, OSError):
                return actor.definition
            payload = envelope.payload if isinstance(envelope.payload, Mapping) else {}
            source = payload.get("source")
            if not (isinstance(source, str) and _follows(source)):
                plays = instance_plays(envelope, actor.definition) or actor.definition
        if plays is not None and not isinstance(self.store.check_definition(plays), str):
            return plays
        found = self.store.check_definition(actor.definition.unpinned())
        return actor.definition if isinstance(found, str) else found.ref  # type: ignore[union-attr]

    def _plan_chats(self, campaign: Campaign) -> None:
        from ._history_publish import publish
        seen: set[InstanceRef] = set()
        actors = {actor.ref: actor for actor in campaign.actors}
        admitted = []
        for scene in campaign.scenes:
            try:
                if not self.scene_claims.anchor(scene, self, campaign):
                    continue
            except (ValueError, TypeError, KeyError, UnstorableIdentifier):
                self._unresolve(scene.legacy_id, "scene_provenance_unverified")
                continue
            admitted.append(scene)
            desired = _digest({"label": scene.label, "extras": scene.extras})
            if scene.history.status != "complete":
                publish(self, scene, None, desired, True)
                continue
            bindings, persona, dropped = [], None, []
            for ref in scene.cast:
                actor = actors[ref]
                if not self._bindable(actor, scene.legacy_id):
                    dropped.append(str(ref))
                    continue
                prior = CAMPAIGN_CONTINUITY if ref in seen else NOT_WITNESSED
                # pinned to the revision the campaign plays (the imported one, or what a reviewed rebase took):
                # a later world revision (a 043 change set, say) reaches the chat only through 042's rebase
                plays = self._plays(actor)
                binding = NewBinding(plays, "character", plays.revision, ref, prior)
                if actor.role == "player":
                    persona = replace(binding, role="persona")
                    continue
                bindings.append(binding)
            for ref in dropped:
                self._unresolve(scene.legacy_id, "cast_not_imported", ref)
            if persona is not None:
                bindings.append(persona)
            npc = next((b for b in bindings if b.role == "character"), None)
            launch = (Launch("character", npc.ref) if npc is not None
                      else Launch("premise", premise=scene.label or scene.extras[MARKER]["sid"]))
            try:
                record = ChatRecord.start(scene.ref, launch, self.at, tuple(bindings), scene.label)
            except ChatModelError as error:
                self._unresolve(scene.legacy_id, "scene_unmapped", getattr(error, "reason", str(error)))
                continue
            envelope = ScopeRecord(scene.ref, CHAT_SCHEMA, chat_to_payload(record), owner=self.owner)
            publish(self, scene, envelope, desired, bool(dropped))
            if self.scene_mapping.get(scene.ref, {}).get("history_status") == "complete":
                seen.update(binding.actor for binding in bindings)
                self.bound.setdefault(campaign.campaign_id, set()).update(b.actor for b in bindings)

        campaign.scenes = admitted

    def _bindable(self, actor, legacy_id: str) -> bool:  # type: ignore[no-untyped-def]
        """Whether a chat can bind ``actor`` to its V1 definition (a V2 edit may have re-sourced it)."""
        path = _path_of(actor.ref)
        if not self._usable(path):
            return False
        campaign = actor.ref.campaign_id
        if campaign not in self._paired:
            self._paired[campaign] = frozenset(paired_instances(self.store.campaign_instances(campaign)))
        if actor.ref in self._paired[campaign]:  # load() leaves both members of the pair out: no one to bind
            self._unresolve(legacy_id, "instance_id_conflict", str(actor.ref))
            return False
        if self._derives(actor.ref, actor.definition):
            return True
        self._unresolve(legacy_id, "actor_changed_in_v2", str(actor.ref))
        return False

    def _derives(self, ref: InstanceRef, definition: SourceRef) -> bool:
        """A V2 edit or changed V1 appearance can disagree with the actor's established portrayal."""
        target = self.targets.get(_path_of(ref))
        if target is None or (target.outcome != KEPT and not target.v1_changed):
            return True
        try:
            stored = self.store.read(ref)
            source = SourceRef.parse(stored.envelope.derived_from)  # type: ignore[union-attr, arg-type]
        except (StoreError, ValueError, TypeError):
            source = None
        return source is not None and source.entity_key == definition.entity_key

    def _cast_bound(self, ref: ChatRef, legacy_id: str, cast: list[InstanceRef]) -> None:
        """An imported chat keeps the cast it started with: an actor imported since is reported, never bound.

        A chat that binds a source unpinned (one an earlier build imported, or one made to follow with
        ``follow=True``) is never rewritten here: each such binding is reported (``binding_follows_head``),
        so a human can re-pin it (detach and re-attach in 107) or leave it following. 042's rebase
        re-pins only chats that are already pinned."""
        try:
            stored = self.store.read(ref)
            record = chat_from_payload(ref, stored.record.schema, stored.record.payload)
        except (StoreError, ValueError, ChatModelError):
            return  # a V2 edit that no longer parses is the chat's own business
        bound = {b.actor for b in record.bindings}
        for actor in cast:
            if actor not in bound:
                self._unresolve(legacy_id, "cast_not_bound", str(actor))
        for binding in record.active_bindings():
            if not binding.ref.pinned:
                self._unresolve(legacy_id, "binding_follows_head", f"{ref} {binding.ref}")

    # -- pictures ---------------------------------------------------------------------------
    def _need_ok(self, need: object) -> bool:
        if isinstance(need, OwnerRef):
            return (self._source_usable(need.scope) if need.campaign_id is None
                    else self._usable(_path_of(ScopeRef(need.campaign_id))))
        if isinstance(need, ImageRef):
            target = self.targets.get(_path_of(need))
            return need in self.verified_images and target.outcome in (WRITE, PRESENT) and not target.v1_changed
        if isinstance(need, (SourceRef, InstanceRef)):
            return self._usable(_path_of(need))
        return id(need) in self._placed  # an earlier placement this one adjusts

    def _other_encoding(self, library, image, blob):
        """A repair may coexist with an independently kept, edited or removed image."""
        recorded = self.receipts.desired.get(_path_of(image))
        desired = _digest({"sha256": blob, "provenance": self.desired.pictures[image].provenance})
        if recorded is not None and recorded != desired:
            return True
        try:
            held, _ = library.read_image(image)
        except (ValueError, StoreError, OSError):
            return False  # the ordinary planner handles missing, deleted or unreadable records
        return held.blob.sha256 != blob

    def _held_encoding(self, library, ref, expected, checked_blobs):
        """Read the native image and verify its actual content-addressed bytes once per blob."""
        try:
            held, tag = library.read_image(ref)
            blob = held.blob
            if (blob.sha256, blob.size) != expected:
                return None
            if blob not in checked_blobs:
                checked_blobs[blob] = len(self.store.read_blob(blob.sha256, blob.ext)) == blob.size
            return tag if checked_blobs[blob] else None
        except (ValueError, StoreError, OSError):
            return None

    def select_collection_images(self, library: ImageLibrary) -> None:
        """Select a verified encoding for every new or recoverable format-2 member."""
        reconsidered = {}
        qualified_images = {}
        encoding_refs = {}
        for placing in self.desired.placings:
            image, blob = placing.placement.image, placing.collection_blob_sha256
            if not image or not blob:
                continue
            path = _path_of(PlacementRef(placing.subject, placing.slot))
            previous = self.receipts.desired.get(path)
            digest = partial(_placement_digest, placing.subject, placing.slot)
            if previous == digest(placing.placement):
                continue  # this ordinary binding already belongs to the owner
            picture = self.desired.pictures[image]
            # The exact file identity is independent of which collection encounters it first.
            identity = json.dumps([image.scope, picture.legacy_id, blob], separators=(",", ":"))
            original = ImageRef(image.scope, image_id_of(identity))
            long_ref = ImageRef(image.scope, f"{image.image_id}-{blob}")
            if _path_of(long_ref) in self.receipts.written or (
                    previous is not None and previous == digest(replace(placing.placement, image=long_ref))):
                original = long_ref  # retain existing bindings from before compact image IDs
            qualified = replace(placing.placement, image=original)
            already_qualified = previous == digest(qualified)
            if already_qualified:
                placing.placement = qualified
            # A new position must be free. An existing hole must still have the bytes the
            # receipt recorded and permit this exact semantic transition.
            try:
                current = self.store.read_exact(path)
            except (ValueError, StoreError, OSError):
                allowed = False
            else:
                written = self.receipts.written.get(path)
                if current is None:
                    allowed = written is None and previous is None
                else:
                    allowed = etag(current) == written and (
                        already_qualified or missing_member_change(placing, previous, digest, path)[0] == WRITE)

            candidate = None
            if allowed:
                if already_qualified or _path_of(original) in self.receipts.written:
                    candidate = original
                else:
                    if image not in encoding_refs:
                        encoding_refs[image] = original if self._other_encoding(library, image, blob) else image
                    candidate = encoding_refs[image]
            if candidate == image:
                continue
            reconsidered[image] = blob
            placing.needs = tuple(need for need in placing.needs if need != image)
            if candidate is not None:
                self.desired.pictures.setdefault(original, replace(picture, ref=original))
                qualified_images[image] = original
                placing.placement = qualified
                placing.needs += (original,)
        if reconsidered:
            used = {need for placing in self.desired.placings for need in placing.needs if isinstance(need, ImageRef)}
            for ref in reconsidered.keys() - used:
                del self.desired.pictures[ref]
            for original in self.desired.originals.values():
                ref = original.image
                if ref in qualified_images and original.sha256 == reconsidered[ref]:
                    original.image = qualified_images[ref]

    def plan_images(self, library: ImageLibrary, pictures):
        """Yield only images whose exact reviewed file is durable or admitted by the native batch."""
        probe = None
        checked_blobs = {}
        for picture in pictures:
            ref = picture.ref
            scope_ok = (self._source_usable(ref.scope) if ref.campaign_id is None
                        else self._usable(_path_of(ScopeRef(ref.campaign_id))))
            if not scope_ok:
                self._unresolve(picture.legacy_id, "image_scope_not_imported", ref.scope)
                continue
            path = _path_of(ref)
            digest = picture.data.sha256
            expected = digest, picture.data.size
            desired = _digest({"sha256": digest, "provenance": picture.provenance})
            target = self._decide(path, "image", picture.legacy_id, None, None, desired)
            if target.outcome == WRITE:
                if probe is None:
                    probe = self._batch_of()
                try:
                    if digest not in self.art_blobs:
                        blob = ImageBlob(picture.data.read())
                        self.art_blobs[digest] = self._capture_file(blob)
                    captured = self.art_blobs[digest]
                    probe.add_captured_image(ref.scope, ref.image_id, captured, picture.provenance)
                except (ValueError, StoreError) as error:
                    target.outcome = "conflict"
                    self.digests.pop(path, None)
                    self._unresolve(picture.legacy_id, "image_unavailable", f"{path}: {error}")
                    continue
                self.images.append((ref.scope, ref.image_id, captured, picture.provenance))
            else:
                found = self._held_encoding(library, ref, expected, checked_blobs)
                if found is None:
                    if target.outcome in (PRESENT, KEPT) and not target.v1_changed:
                        self._unresolve(picture.legacy_id, "image_unavailable", path)
                    continue
                if target.outcome == "conflict":
                    target.outcome, target.etag = PRESENT, found
                    self.unresolved.pop()
            self.verified_images[ref] = expected
            yield picture

    def plan_placements(self) -> None:
        probe = self._batch_of()
        for placing in self.desired.placings:
            if not all(self._need_ok(need) for need in placing.needs):
                self._unresolve(placing.legacy_id, "placement_needs_not_imported", f"{placing.subject} {placing.slot}")
                continue
            if placing.derives_from is not None and isinstance(placing.subject, InstanceRef) \
                    and not self._derives(placing.subject, placing.derives_from):
                # the campaign's V1 art is about the world portrayal it played; a V2 edit re-sourced the
                # actor to another, whose art it must not hide or replace
                self._unresolve(placing.legacy_id, "actor_changed_in_v2", f"{placing.subject} {placing.slot}")
                continue
            path = _path_of(PlacementRef(placing.subject, placing.slot))
            digest = partial(_placement_digest, placing.subject, placing.slot)
            changed = (partial(missing_member_change, placing, digest=digest, path=path)
                       if placing.collection_blob_sha256 is not None else None)
            target = self._decide(path, "placement", placing.legacy_id, None, None, digest(placing.placement), changed)
            if target.outcome == "conflict":
                target.outcome = KEPT  # someone else's art choice in this slot wins; nothing is written
                self.unresolved.pop()
            if target.outcome == WRITE:
                try:
                    probe.place(placing.subject, placing.slot, placing.placement, target.etag)
                except (ValueError, StoreError) as error:  # e.g. an adjust whose inherited art changed meanwhile
                    target.outcome = "conflict"
                    self.digests.pop(target.path, None)
                    self._unresolve(placing.legacy_id, "invalid_placement", f"{target.path}: {error}")
                    continue
                self.places.append((placing.subject, placing.slot, placing.placement, target.etag))
            if target.outcome in (WRITE, PRESENT) and not target.v1_changed:
                self._placed.add(id(placing))
        self._probe = probe

    # -- the batch, the receipt and the review -------------------------------------------------
    def _batch_of(self, receipt: Iterable[tuple[object, str | None]] = ()) -> ImageBatch:
        batch = ImageLibrary(self.store, self.handle, owner=self.owner).change()
        for envelope in self.puts:
            expected = (self.source_expected.get(_path_of(envelope)) if isinstance(envelope, SourceManifest)
                        else self.history_expected.get(_path_of(envelope.address)))
            batch.put(envelope, expected)  # type: ignore[arg-type]
        for scope, image_id, captured, provenance in self.images:
            batch.add_captured_image(scope, image_id, captured, provenance)
        for leaf in self.captured_leaves:
            batch.put_captured_leaf(leaf)
        for subject, slot, placement, expected in self.places:
            batch.place(subject, slot, placement, expected)
        for envelope, expected in receipt:
            batch.put(envelope, expected)  # type: ignore[arg-type]
        return batch

    def _capture_file(self, envelope):
        return self.store.transaction().capture_immutable(
            envelope, lambda data: self.desired.art_capture.save(data).read)

    def plan_art_originals(self):
        archived = receipt_source(self.archive_id)
        available = set()
        for original in self.desired.originals.values():
            # Whole-library originals follow the scoped candidates. Reuse their custody only
            # after the image (or the opaque pages) is actually available in that scope.
            content = original.path, original.sha256
            if original.scope == archived and content in available:
                continue
            if original.image is not None:
                if self.verified_images.get(original.image) != (original.sha256, original.data.size):
                    continue
            elif original.scope.startswith("campaign:"):
                if not self._usable(_path_of(ScopeRef(original.scope.split(":", 1)[1]))):
                    continue
            elif original.scope != receipt_source(self.archive_id) and not self._source_usable(original.scope):
                continue
            legacy = f"v1:{self.archive_id}:{original.path}"
            targets = []
            for page in original.records(self.owner):
                path = _path_of(page.address)
                rendered = self._rendered(path, "art_original", legacy, page)
                if rendered is None:
                    break
                digest = etag(rendered)
                target = self._decide(path, "art_original", legacy, rendered, desired=digest)
                captured = self._capture_file(page) if target.outcome == WRITE else None
                targets.append((target, captured))
                if target.outcome != WRITE and not (target.outcome == PRESENT
                        and target.etag == digest and path in self.receipts.written):
                    break
            else:
                for _, captured in targets:
                    if captured is not None:
                        self.captured_leaves.append(captured)
                        self._probe.put_captured_leaf(captured)
                self.art_originals.append(original.row())
                available.add(content)
                continue
            for target, _ in targets:
                if target.outcome == WRITE:
                    self.targets.pop(target.path, None)
                    self.digests.pop(target.path, None)
            self._unresolve(legacy, "art_original_unavailable")

    def _mapping(self) -> dict:
        from ._portrayal_sidecars import review_files

        usable = self._usable
        desired = self.desired
        definitions = [{"legacy_id": d.legacy_id, "ref": str(ref)} for ref, d in desired.definitions.items()
                       if "definition" in d.envelope_parts and usable(_path_of(ref))]
        records = [{"legacy_id": d.legacy_id, "ref": str(ref)} for ref, d in desired.definitions.items()
                   if "v1_record" in d.envelope_parts.get("payload", {}) and usable(_path_of(ref))]
        sources = [{"legacy_id": info["legacy_id"], "source": source} for source, info in desired.sources.items()
                   if self._source_usable(source)]
        campaigns, actors, scenes = [], [], []
        for campaign in desired.campaigns:
            if not usable(_path_of(ScopeRef(campaign.campaign_id))):
                continue
            campaigns.append({"legacy_id": campaign.legacy_id, "campaign_id": campaign.campaign_id,
                              "world": campaign.world})
            for actor in campaign.actors:
                if usable(_path_of(actor.ref)):
                    v1 = actor.extras["v1"]
                    actors.append({"legacy_id": v1["legacy_id"], "v1_ref": v1["ref"], "ref": str(actor.ref),
                                   "derives_from": str(actor.definition), "control": actor.control,
                                   "role": actor.role})
            for scene in campaign.scenes:
                if scene.ref in self.scene_mapping:
                    scenes.append({"legacy_id": scene.legacy_id, "chat": str(scene.ref),
                                   "sha256": scene.history.source.sha256, **self.scene_mapping[scene.ref]})
        images = [{"legacy_id": p.legacy_id, "ref": str(ref)} for ref, p in desired.pictures.items()
                  if usable(_path_of(ref))]
        placements = [{"legacy_id": p.legacy_id, "ref": str(PlacementRef(p.subject, p.slot)),
                       "mode": p.placement.mode} for p in desired.placings
                      if usable(_path_of(PlacementRef(p.subject, p.slot))) and id(p) in self._placed]
        mapping = {"sources": sources, "definitions": definitions, "records": records,
                   "campaigns": campaigns, "actors": actors, "scenes": scenes,
                   "images": images, "placements": placements}
        sidecars = review_files(self, mapping)
        if sidecars:
            mapping["portrayal_sidecars"] = sidecars
        for family, rows in (("rules_packs", self.pack_mapping), ("rules_bindings", self.binding_mapping),
                             ("rules_sheets", self.sheet_mapping)):
            if rows:
                mapping[family] = rows
        if self.instruction_mapping:
            mapping["instruction_sources"] = self.instruction_mapping
        if self.response_length_heads:
            mapping["response_length_heads"] = self.response_length_heads
        if self.sampler_selections:
            mapping["scene_sampling"] = self.sampler_selections
        if self.chronicle_mapping:
            mapping["chronicle_admissions"] = self.chronicle_mapping
        if self.tracker_layers:
            mapping["tracker_layers"] = self.tracker_layers
        if self.tracker_originals:
            mapping["tracker_originals"] = self.tracker_originals
        if self.tracker_history_mapping:
            mapping["tracker_history"] = self.tracker_history_mapping
        metadata = [{"ref": str(ref), "scope": picture.metadata_scope, "legacy_id": picture.legacy_id,
                     "metadata": picture.metadata,
                     **({"definition": str(picture.metadata_ref)} if picture.metadata_ref
                        and usable(_path_of(picture.metadata_ref)) else {})}
                    for ref, picture in desired.pictures.items()
                    if picture.metadata and ref in self.verified_images]
        if desired.post_image_settings is not None:
            from grimoire.play.picture_settings import SOURCE
            status = self.targets["/".join(manifest_parts(SOURCE))].outcome
            mapping["post_image_settings"] = [{"scope": SOURCE, **desired.post_image_settings, "outcome": status}]
        if self.art_originals:
            mapping["art_originals"] = self.art_originals
        if metadata:
            mapping["picture_metadata"] = metadata
        return mapping

    def _record_overlay_reviews(self) -> bool:
        """A reviewed replacement that could not become the head invalidates older play evidence."""
        changed = False
        for ref, definition in self.desired.definitions.items():
            if ref.kind != "v1-overlay":
                continue
            path = _path_of(ref)
            target = self.targets.get(path)
            source = self.targets.get("/".join(manifest_parts(ref.source)))
            if source is None:  # the owning campaign was never admitted
                continue
            prior_review = self.source_components.get(ref.source, {}).get("overlay_review")
            if target is None and source.outcome not in _USABLE and prior_review is None:
                continue
            admitted = False
            written = target is not None and not target.v1_changed and (target.outcome == WRITE or (
                target.outcome == PRESENT and self.receipts.written.get(path) == target.etag))
            if written and source.outcome in _USABLE:
                manifest = source.envelope if source.outcome == WRITE else self.store.read_source(ref.source).manifest
                admitted = manifest.heads.get(f"{ref.kind}/{ref.entity_id}") == ref.revision
            if not admitted:
                for greeting in definition.envelope_parts["greetings"]:
                    self._unresolve(greeting, "greeting_overlay_unavailable", str(ref))
            component = self.source_components.setdefault(ref.source, {"heads": {}, "links": []})
            reviewed = {"ref": str(ref), "admitted": admitted}
            if component.get("overlay_review") != reviewed:
                component["overlay_review"] = reviewed
                changed = True
        return changed

    def finish(self, manifest: Mapping) -> None:
        overlays_changed = self._record_overlay_reviews()
        writes = sorted(path for path, target in self.targets.items() if target.outcome == WRITE)
        outcomes = {path: target.outcome for path, target in sorted(self.targets.items())}
        from ._scene_history import pending_consumers

        self._review = {
            "archive_id": self.archive_id, "source_fingerprint": self.fingerprint, "provider_calls": 0,
            "selection": self.selection.describe(), "writes": writes, "outcomes": outcomes,
            "mapping": self._mapping(), "unresolved": self.desired.unresolved + self.unresolved,
            "knowledge_sources": self.knowledge_sources,
            "replay_candidates": self.replay_candidates,
            "not_imported": self.desired.not_imported, "skipped": sorted(self.desired.skipped),
            "flags": self.desired.flags, "manifest_unresolved": list(manifest.get("unresolved", ())),
            "losses": [pending_consumers(loss) for loss in manifest.get("losses", ())],
        }
        from ._instruction_report import reconcile_losses
        resolved_losses = reconcile_losses(self, self._review)
        prior_samplers = {row["scope"]: row for row in self.receipts.mapping.get("scene_sampling", ())}
        samplers_changed = any(prior_samplers.get(row["scope"]) != row for row in self.sampler_selections)
        if self.source_origin:
            self._review["source_origin"] = self.source_origin
        if self.source_components or "source_components" in self.receipts.report:
            self._review["source_components"] = self.source_components
        history = thaw(self.receipts.report.get("scope_history", {}))
        previous = self.receipts.report.get("reference_evidence", {})
        evidence = updated_evidence(previous, manifest.get("records", ()), self._review["mapping"].get("records", ()),
                                    self.archive_id)
        if evidence:
            self._review["reference_evidence"] = evidence
        identities = identity_evidence(self, manifest)
        if identities:
            self._review["scene_identities"] = identities
        # An older receipt may already own these exact files without recording why they apply.
        def file_key(row):
            return row["legacy_id"], row["ref"]

        prior_sidecars = {file_key(row): row for row in self.receipts.mapping.get("portrayal_sidecars", ())}
        reviewed_sidecars = self._review["mapping"].get("portrayal_sidecars", ())
        sidecars_changed = any(prior_sidecars.get(file_key(row)) != row for row in reviewed_sidecars)
        coverage_changed = (overlays_changed or evidence != previous or sidecars_changed or samplers_changed
                            or identities != self.receipts.report.get("scene_identities", {}))
        old_tracker_rows = {render(row) for row in self.receipts.mapping.get("tracker_layers", ())}
        coverage_changed |= any(render(row) not in old_tracker_rows for row in self.tracker_layers)
        old_tracker_heads = self.receipts.report.get("tracker_play_heads", {})
        tracker_play_heads = dict(old_tracker_heads)
        if self.tracker_history_mapping:
            from .tracker_history_records import address

            for row in self.tracker_history_mapping:
                tracker = address(self.archive_id, row["scope"], row["lifetime"])
                tracker_play_heads[tracker.source] = row["ref"] if row["chat"] is not None else None
        if tracker_play_heads:
            self._review["tracker_play_heads"] = tracker_play_heads
        coverage_changed |= tracker_play_heads != old_tracker_heads
        old_play_layers = self.receipts.report.get("tracker_play_layers", {})
        play_layers = {**old_play_layers, **self.tracker_play_layers}
        if play_layers:
            self._review["tracker_play_layers"] = play_layers
        coverage_changed |= play_layers != old_play_layers
        old_lengths = {row["scope"]: row for row in self.receipts.mapping.get("response_length_heads", ())}
        coverage_changed |= any(old_lengths.get(row["scope"]) != row for row in self.response_length_heads)
        from .file_coverage import review_files
        prior_files = self.receipts.report.get("file_coverage", {})
        if "file_coverage" in self.receipts.report.get("unreadable", ()):
            if not (self.reviewed_scope or {}).get("whole_library", manifest.get("reviewed_whole_library", False)):
                raise ImportRefused("Earlier file coverage is unreadable. Review the whole library before applying changes.",
                                    "receipt_unavailable")
            coverage_changed = True
        reviewed_files = review_files(manifest, self.selection, self._review["mapping"],
                                      self._review["not_imported"], prior_files, self.reviewed_scope,
                                      unresolved=self.unresolved, response_lengths=self.response_length_coverage,
                                      losses=self._review["losses"], local_files=self.desired.local_files)
        if reviewed_files:
            self._review["file_coverage"] = reviewed_files
        coverage_changed |= reviewed_files != prior_files
        prior_replay_scopes = self.receipts.report.get("replay_scope_attestations", {})
        replay_scopes = {**prior_replay_scopes, **self.replay_scope_attestations}
        if replay_scopes:
            self._review["replay_scope_attestations"] = replay_scopes
            coverage_changed |= replay_scopes != prior_replay_scopes
        previous_mechanics = self.receipts.report.get("scene_mechanics", {})
        scene_mechanics = dict(previous_mechanics)
        for campaign in self.desired.campaigns:
            for scene in campaign.scenes:
                pin = str(scene.history.source.original_ref(scene.ref))
                if self.scene_mapping.get(scene.ref, {}).get("original") != pin:
                    continue
                scene_mechanics[pin] = {"location": scene.mechanics_location,
                                        "scan_depth": campaign.mechanics_scan_depth}
        if scene_mechanics:
            self._review["scene_mechanics"] = scene_mechanics
            coverage_changed |= scene_mechanics != previous_mechanics
        previous_activation = self.receipts.report.get("group_activation", {})
        activation = dict(previous_activation)
        bounded_groups = {row["campaign"] for row in (*prior_sidecars.values(), *reviewed_sidecars) if row.get("group")}
        known_campaigns = {row["campaign_id"] for row in self._review["mapping"]["campaigns"]} & bounded_groups
        for campaign in self.desired.campaigns:
            if campaign.campaign_id in known_campaigns:
                activation[campaign.campaign_id] = {"legacy_id": campaign.legacy_id, "policy": campaign.group_activation}
        if activation:
            self._review["group_activation"] = activation
            coverage_changed |= activation != previous_activation
        for source, info in self.desired.sources.items():
            if not self._source_usable(source):
                continue
            for field in ("plot_sha256", "flat_reservations"):
                if field in info:
                    prior = self.source_components.setdefault(source, {"heads": {}, "links": []})
                    if field not in prior or prior[field] != info[field]:
                        prior[field] = info[field]
                        coverage_changed = True
        if self.source_components:
            self._review["source_components"] = self.source_components
        coverage_changed = coverage_changed or any((r.get("path"), r.get("what")) in resolved_losses
                               for r in self.receipts.report.get("losses", ()))
        if not self.reviewed_scope and manifest.get("reviewed_whole_library"):
            self._review["findings"] = list(manifest.get("findings", ()))
        if self.reviewed_scope:
            scope = self.reviewed_scope
            self._review.update(reviewed_scope=scope, source_components=self.source_components,
                                findings=list(manifest.get("findings", ())))
            for family in ("worlds", "campaigns"):
                by_id = history.setdefault(family, {})
                ids = [key for kind, key in self.scope_evidence if kind == family]
                for key in sorted(ids):
                    partial = family == "worlds" and key not in scope["full_worlds"]
                    paths, signature = self.scope_evidence[family, key]
                    scope_path = f"{family}/{key}"
                    def belongs(path):
                        path = (path or "").removeprefix(f"v1:{self.archive_id}:")
                        return path == scope_path or path.startswith(scope_path + "/") or path in paths
                    outcomes_here = {t.outcome for t in self.targets.values() if belongs(t.legacy_id)}
                    issues = [r for r in self._review["unresolved"] + self._review["not_imported"]
                              if belongs(r.get("legacy_id"))]
                    issues.extend(r for field in ("manifest_unresolved", "losses") for r in self._review[field]
                                  if belongs(r.get("path")))
                    issues.extend(r for r in self._review["findings"] if r["severity"] != "info" and
                                  any(belongs(path) for path in r["paths"]))
                    old = by_id.get(key, {})
                    status = "dependencies_only" if partial else "reviewed_with_omissions" if (
                        issues or outcomes_here & {KEPT, REMOVED, "conflict"}) else "reviewed_complete"
                    if partial and old.get("status") in ("reviewed_complete", "reviewed_with_omissions"):
                        continue
                    evidence = {"status": status, "scope_digest": signature,
                                "exceptions": sorted(outcomes_here & {KEPT, REMOVED, "conflict"}),
                                "issues": _digest(sorted({_digest(r) for r in issues}))}
                    if evidence != {k: old.get(k) for k in evidence}:
                        coverage_changed = True
                        by_id[key] = {**evidence, "fingerprint": self.fingerprint,
                                      "run": self.receipts.run + 1, "applied_at": self.at}
        if history:
            self._review["scope_history"] = history
        # A pin identifies original source bytes. A later review can locate the same file
        # at a qualified image, even when every native record is already present.
        originals = {row["pin"]: row for row in self.receipts.mapping.get("art_originals", ())}
        originals_changed = any(originals.get(row["pin"]) != row for row in self.art_originals)
        if not writes and not coverage_changed and not originals_changed:
            self._preview = {}
            return
        rendered = (self._probe or self._batch_of()).preview(lazy=True)
        written = dict(self.receipts.written)
        written.update({path: rendered.etags[path] for path in writes})
        desired = {**self.receipts.desired, **{path: self.digests[path] for path in writes if path in self.digests}}
        mapping = {key: list(rows) for key, rows in self.receipts.mapping.items()}
        for key, rows in self._review["mapping"].items():
            if key == "portrayal_sidecars":
                prior_sidecars.update((file_key(row), row) for row in rows)
                mapping[key] = list(prior_sidecars.values())
                continue
            if key == "art_originals":
                originals.update((row["pin"], row) for row in rows)
                mapping[key] = list(originals.values())
                continue
            if key == "response_length_heads":
                old_lengths.update((row["scope"], row) for row in rows)
                mapping[key] = list(old_lengths.values())
                continue
            if key == "scene_sampling":
                prior_samplers.update((row["scope"], row) for row in rows)
                mapping[key] = list(prior_samplers.values())
                continue
            if key == "instruction_sources":
                # The ledger inspector opens the last reviewed edition, including a return to earlier bytes.
                reviewed = {row["ref"] for row in rows if row["family"] == "history_knowledge"}
                mapping[key] = [row for row in mapping.get(key, []) if row["ref"] not in reviewed]
            have = {json.dumps(row, sort_keys=True) for row in mapping.setdefault(key, [])}
            mapping[key].extend(row for row in rows if json.dumps(row, sort_keys=True) not in have)
        run = self.receipts.run + 1
        source = receipt_source(self.archive_id)
        self.receipt = SourceRef(source, RECEIPT_KIND, RECEIPT_ENTITY).at(f"r{run}")
        payload = {**self._review, "run": run, "applied_at": self.at, "written": written, "desired": desired,
                   "mapping": mapping, "run_mapping": self._review["mapping"]}
        receipt = RecordEnvelope(self.receipt, json.loads(json.dumps(payload)), name=f"V1 import, run {run}",
                                 owner=self.owner, extra={"schema": RECEIPT_SCHEMA})
        heads = dict(self.store.read_source(source).manifest.heads) if self.receipts.run else {}
        heads[f"{RECEIPT_KIND}/{RECEIPT_ENTITY}"] = f"r{run}"
        manifest_envelope = SourceManifest(source, self.owner, "V1 import receipts",
                                           heads,
                                           extra={MARKER: {"archive_id": self.archive_id, "receipts": True}})
        records = receipt_records(receipt)
        for record in records:
            if self.store.read_exact(_path_of(record.address)) is not None:
                raise unavailable()
        self._batch = self._batch_of([(manifest_envelope, self.receipts.manifest_etag),
                                      *((record, None) for record in records)])
        self._preview = self._batch.preview(lazy=True, keep_transaction=True)

    # -- the public face -------------------------------------------------------------------------
    def review(self) -> dict:
        """What this import maps, writes and leaves out, JSON-ready: the plan a human reviews."""
        return json.loads(json.dumps(self._review))

    def preview(self) -> Mapping[str, bytes]:
        """Open the exact review contents one path at a time, including before private preparation."""
        return self._preview

    def prepare_review(self, progress: Callable[[int], None]) -> PreparedPreview:
        """Move the rendered preview to private storage while retaining the plan's destination checks."""
        if isinstance(self._preview, PreparedPreview):
            return self._preview
        prepared = PreparedPreview.prepare(self.store, self._preview, progress)
        try:
            self._batch.use_prepared_files(prepared)  # type: ignore[union-attr]
        except Exception:
            prepared.close()
            raise
        self._preview = prepared
        self._probe = None
        self.images.clear()
        self.art_blobs.clear()
        self.captured_leaves.clear()
        for target in self.targets.values():
            target.captured = None
        self.desired.pictures.clear()
        self.desired.originals.clear()
        self.desired.art_capture.release()
        return prepared

    def apply(self, approvals: Mapping[str, str] | None = None, *,
              import_operation: ImportOperation | None = None) -> ImportResult:
        """Commit the plan as one transaction, after re-checking under the store lock what it relied on.

        ``StaleWrite`` if the receipts moved, a new campaign's id or a new actor's id was taken, a
        target changed since the plan, or a chat it writes transcript pages for gained a page past them;
        replan and review again."""
        review = self.review()
        store = self.store
        with store.lock:
            if self.catalog_guard:
                self.catalog_guard()
            if self.tracker_source_guard:
                self.tracker_source_guard()
            if self.tracker_history_guard:
                self.tracker_history_guard()
            if not self._preview:
                phase("No V1 changes to apply", 0, "paths")
                return ImportResult({}, None, review)
            phase("Rechecking V1 destination")
            if self._committed:
                raise StoreError("this import was already applied")
            now = read_receipts(store, self.archive_id)
            if (now.manifest_etag, now.head_etag) != (self.receipts.manifest_etag, self.receipts.head_etag):
                raise StaleWrite([("/".join(manifest_parts(receipt_source(self.archive_id))), "changed")])
            if self.journal_heads:
                from .journal_view import held

                for path, (source, expected) in self.journal_heads.items():
                    current = store.read_exact(path)
                    if (etag(current) if current is not None else None) != expected or held(store, source):
                        raise StaleWrite([(path, "journal approval changed or has a held revision")])
            if self.fact_heads:
                from .fact_view import held

                for path, (source, expected) in self.fact_heads.items():
                    current = store.read_exact(path)
                    if (etag(current) if current is not None else None) != expected or held(store, source):
                        raise StaleWrite([(path, "fact approval changed or has a held revision")])
            if self.clock_watch:
                from .clock_archive import held

                for path, expected in self.clock_watch.items():
                    current = store.read_exact(path)
                    if (etag(current) if current is not None else None) != expected or held(store, path):
                        raise StaleWrite([(path, "clock approval or native scope changed or has a held revision")])
            if self.event_heads:
                from .scheduled_event_view import FAILURES, require_clear

                for path, (coords, expected, dependencies) in self.event_heads.items():
                    try:
                        require_clear(store, ScopeRef.parse(coords["scope"]), tuple(pin for pin, _ in dependencies), anchor=path)
                    except FAILURES as error:
                        raise StaleWrite([(path, "Scheduled-event approval has a held or unreadable version.")]) from error
                    for pin, wanted in ((path, expected), *dependencies):
                        data = store.read_exact(pin)
                        if (etag(data) if data is not None else None) != wanted:
                            raise StaleWrite([(pin, "Scheduled-event approval changed during review.")])
            prepared = self._preview if isinstance(self._preview, PreparedPreview) else None
            spent = frozenset((approval, address, prepared.etags[address] if prepared is not None
                               else payload_digest(self._preview[address]))
                              for address, approval in (approvals or {}).items()
                              if type(address) is str and type(approval) is str and address in self._preview)
            for cid in sorted(self.new_campaigns):
                if store.campaign_presence(cid) != "absent":
                    raise StaleWrite([(f"campaigns/{cid}", "exists")])
                if store.campaign_authority_presence(cid) != "absent":
                    raise StaleWrite([(f"authority/campaigns/{cid}", "exists")])
                if cid in security_campaign_ids(store, spent=spent):
                    raise StaleWrite([("authority/security", f"a grant or approval names campaigns/{cid}")])
            for path, target in sorted(self.targets.items()):  # nothing the writes build on moved since the plan
                if target.outcome in (PRESENT, KEPT) and target.etag is not None:
                    try:
                        now_bytes = store.read_exact(path)
                    except (StoreError, ValueError, OSError):
                        now_bytes = None
                    if now_bytes is None or etag(now_bytes) != target.etag:
                        raise StaleWrite([(path, "changed since the plan")])
            if self.tracker_history_heads:
                from .tracker_history_records import held

                for path, (expected, required) in self.tracker_history_heads.items():
                    current = store.read_exact(path)
                    if (etag(current) if current is not None else None) != expected or held(store, path, required):
                        raise StaleWrite([(path, "Tracker history approval changed or has a held revision")])
            if self.tracker_prior_witnesses:
                from .tracker_history_view import prior_play_witnesses

                for chat, expected in self.tracker_prior_witnesses.items():
                    known = prior_play_witnesses(store, self.owner, chat, expected)
                    if any(known.get(key) is None or known[key][0] != pin for key, pin in expected.items()):
                        raise StaleWrite([(str(chat), "Earlier Tracker play evidence changed since the plan")])
            if self.tracker_field_witnesses:
                from .tracker_history_view import _UNAVAILABLE, registered_play_fields

                for (scope, lifetime), expected in self.tracker_field_witnesses.items():
                    try:
                        known = registered_play_fields(store, self.owner, self.archive_id, scope, lifetime, expected)
                    except _UNAVAILABLE:
                        known = {}
                    if any(known.get(key) is None or known[key][0] != pin for key, pin in expected.items()):
                        raise StaleWrite([(scope, "Earlier Tracker field evidence changed since the plan")])
            if self.chronicle_heads:
                from .chronicle_view import held

                conflicts = sorted(path for path in self.chronicle_heads if held(store, path))
                if conflicts:
                    raise StaleWrite([(path, "a chronicle conflict arrived during review") for path in conflicts])
            if self.commitment_watch:
                from .chronicle_view import held

                for path, expected in sorted(self.commitment_watch.items()):
                    raw = store.read_exact(path)
                    if held(store, path) or (etag(raw) if raw is not None else None) != expected:
                        raise StaleWrite([(path, "The commitment revision changed or was held during review.")])
            if self.replay_watch:
                from .chronicle_view import held

                for path, expected in sorted(self.replay_watch.items()):
                    value = store.read_exact(path)
                    if held(store, path) or (etag(value) if value is not None else None) != expected:
                        raise StaleWrite([(path, "Replay evidence changed or gained a held revision during review.")])
            for path, expected in self.chronicle_admission_etags.items():
                current = store.read_exact(path)
                if current is None or etag(current) != expected:
                    raise StaleWrite([(path, "the approved chronicle changed during review")])
            if self.quick_reply_heads:
                from .quick_reply_view import held

                conflicts = sorted(path for path in self.quick_reply_heads if held(store, path))
                if conflicts:
                    raise StaleWrite([(path, "a quick-reply conflict arrived during review") for path in conflicts])
            for cid, scope_path in sorted(self.relied_scopes.items()):
                if store.campaign_presence(cid) != "present" or store.read_exact(scope_path) is None:
                    raise StaleWrite([(scope_path, "removed")])  # never add to a campaign deleted since the plan
            if self.external_link_targets:
                with store.read_pass():
                    for ref in sorted(self.external_link_targets, key=str):
                        if not self._external_version_available(ref):
                            raise StaleWrite([(_path_of(ref), "linked world revision changed since the plan")])
            if self.new_authored_sources:
                occupied = self.new_authored_sources.intersection(store.source_facts().prints)
                if occupied:
                    raise StaleWrite([("/".join(manifest_parts(source)), "source occupied since the plan")
                                      for source in sorted(occupied)])
            for cid, ids in sorted(self.new_actors.items()):
                taken = campaign_taken_ids(store, cid, spent=spent)
                clash = sorted(ids & taken)
                if clash:
                    raise StaleWrite([(_path_of(InstanceRef(cid, "character", i)), "id taken") for i in clash])
            for cid, actors in sorted(self.bound.items()):  # another kind may have taken a bound actor's id since
                clash = sorted(str(ref) for ref in actors & paired_instances(store.campaign_instances(cid)))
                if clash:
                    raise StaleWrite([(ref, "id also used by another kind") for ref in clash])
            for cid, chats in sorted(self.played_from.items()):  # what an existing actor's played revision rests on
                found = store.campaign_chats(cid)
                moved = [problem.path for problem in found.problems]
                current = {ref: stored.etag for ref, stored in found.records.items()}
                moved += ["/".join(address_parts(ref)) for ref in sorted(set(chats) | set(current), key=str)
                          if chats.get(ref) != current.get(ref)]
                if moved:
                    raise StaleWrite([(path, "chat changed since the plan") for path in moved])
            from ._history_publish import local_state
            if self.relationship_heads:
                from .relationship_view import held

                for path, (source, expected) in self.relationship_heads.items():
                    current = store.read_exact(path)
                    if held(store, source) or (etag(current) if current is not None else None) != expected:
                        raise StaleWrite([(path, "reviewed relationship heads changed since the plan")])
            if self.tracker_heads:
                from .tracker_layer_records import held as tracker_held

                for path, (expected, destination, previous) in self.tracker_heads.items():
                    current = store.read_exact(path)
                    if (tracker_held(store, path, (destination, *previous))
                            or (etag(current) if current is not None else None) != expected):
                        raise StaleWrite([(path, "reviewed tracker layers changed since the plan")])
                    for dependency, revision in previous.items():
                        checked = store.read_exact(dependency)
                        if (etag(checked) if checked is not None else None) != revision:
                            raise StaleWrite([(dependency, "a Tracker field incarnation changed after review")])
            for source, keys in self.direction_absences.items():
                if keys.intersection(store.source_entities(source)):
                    raise StaleWrite([(source, "a historical direction changed since the plan")])
            if self.stage_heads_before:
                from grimoire.historical_stage import presentation_for_stage
                with store.read_pass():
                    for ref in self.stage_heads_before:
                        presentation = presentation_for_stage(ref)
                        if store.check_definition(presentation) != "missing_entity":
                            raise StaleWrite([(_path_of(ref), "historical presentation changed since the plan")])
            current_scene_state = {}
            for chat in self.upgrading:
                if local_state(store, chat, current_scene_state):
                    raise StaleWrite([(_path_of(chat), "history acquired local state since the plan")])
            for chat, count in sorted(self.transcripts.items(), key=lambda item: str(item[0])):
                found = store.chat_transcript(chat)  # a page added since the plan would join this history
                beyond = [problem.path for problem in found.problems]
                beyond += [str(ref) for ref in found.records if ref.seq > count]
                if beyond:
                    raise StaleWrite([(path, "transcript page changed since the plan") for path in sorted(beyond)])
            if self.verified_images:
                library = ImageLibrary(store, self.handle, owner=self.owner)
                checked_blobs = {}
                for ref, expected in self.verified_images.items():
                    if self.targets[_path_of(ref)].outcome != WRITE and (
                            self._held_encoding(library, ref, expected, checked_blobs) is None):
                        raise StaleWrite([(_path_of(ref), "reviewed image bytes are no longer available")])
            phase("Committing V1 transaction", len(self._preview), "staged paths")
            etags = prepared.etags if prepared is not None else {p: etag(b) for p, b in self._preview.items()}
            digest = review_digest(etags)
            if import_operation is None:
                import_operation = ImportOperation("h-" + digest[7:], digest, self.archive_id, str(self.receipt))
            elif (import_operation.digest != digest or import_operation.archive_id != self.archive_id
                  or import_operation.receipt != str(self.receipt)):
                raise StaleWrite([("receipt", "approved import differs from this plan")])
            committed = self._batch.commit(approvals, import_operation=import_operation,  # type: ignore[union-attr]
                                           prepared=prepared)
            self._committed = True
        phase("V1 transaction committed", len(committed.etags), "paths")
        return ImportResult(committed.etags, self.receipt, review)


@contextmanager
def _no_unstorable() -> Iterator[None]:
    """The mapper leaves out every address no library could store; one it missed refuses the run, never escapes."""
    try:
        yield
    except UnstorableIdentifier as error:
        raise ImportRefused(str(error), "unstorable_id") from None


def plan_import(store: LibraryStore, source, manifest: Mapping, *, handle: object, owner: str,
                selection: Selection | None = None, clock: Callable[[], str] | None = None,
                environ: Mapping[str, str] | None = None, home=None, _options=None) -> ImportPlan:
    """Plan importing a reviewed 011 ``manifest`` of the V1 library at ``source`` into ``store``.

    The source is first proven to hold exactly what the manifest reviewed (``open_verified``);
    every byte the plan uses is read from it then, and it is walked again before the plan is
    returned. Nothing is written until ``apply``. No model is called and nothing is fetched.
    """
    with open_verified(source, manifest, destination=store.root, environ=environ, home=home,
                       _options=_options) as verified:
        chosen = selection if selection is not None else Selection.proposed(manifest)
        if selection is None:
            prior = read_receipts(store, manifest["archive_id"])
            chosen = replace(chosen, skip=frozenset(prior.report.get("selection_skip", prior.report.get("skipped", ()))))
        from .catalog import Catalog, origin
        from grimoire.migrate_v1 import migration_roots
        from ._catalog_files import identity
        src, _ = migration_roots(source, store.root, environ=environ, home=home)
        key = identity(src)
        catalog = Catalog(store, home=home, environ=environ)
        def guard():
            return catalog.check_origin(manifest["archive_id"], src, key)
        guard()
        selected_manifest = {**manifest, "artwork_whole_library": selection is None, "reviewed_whole_library": selection is None}
        from ._response_lengths import EVIDENCE, capture_catalog, review_inputs, selected_catalog

        def response_inputs(snapshot, source_manifest):
            private = {**source_manifest, EVIDENCE: capture_catalog(snapshot, source_manifest)}
            reviewed = selected_catalog(private, set(chosen.campaigns), selection is None)
            return review_inputs(snapshot, reviewed)

        return plan_verified(store, selected_manifest, verified.read, chosen, handle=handle, owner=owner, clock=clock,
                             source_origin=origin(src, key), guard=guard, instruction_origin=(src, key),
                             response_inputs=verified._catalog_inputs(response_inputs))


def plan_verified(store, manifest, read, chosen, *, handle, owner, clock=None, reviewed_scope=None,
                  source_origin=None, guard=None, scope_evidence=None, expected_receipts=None, instruction_origin=None,
                  reviewed_visits=None, response_inputs=None):
    phase("Mapping verified V1 records")
    from .tracker_history_view import prior_play_witnesses

    mapper = map_verified(manifest, chosen, read, owner, prior_tracker=partial(prior_play_witnesses, store, owner))
    desired = mapper.out
    from ._instruction_closure import extend
    extend(desired, manifest, read, *(instruction_origin or (None, None)))
    if manifest.get("preserve_sources"):
        from .source_editions import check_instructions
        check_instructions(mapper)
    at = (clock or _now)()
    archive = manifest["archive_id"]
    with store.read_pass(), _no_unstorable():
        receipts = read_receipts(store, archive)
        if receipts.run and store.read_source(receipt_source(archive)).manifest.owner != owner:
            raise ImportRefused("This import archive belongs to a different owner.", "receipt_owner_mismatch")
        if expected_receipts is not None and (receipts.manifest_etag, receipts.head_etag) != expected_receipts:
            raise ImportRefused("Another import changed this archive. Preview the selection again.", "stale_receipt")
        if receipts.report.get("source_origin") not in (None, source_origin):
            raise ImportRefused("Another source owns this archive ID. Choose another archive ID.", "archive_source_conflict")
        if receipts.run and not receipts.report.get("source_origin") and not reviewed_scope and (
                receipts.report.get("source_fingerprint") != manifest["source_fingerprint"] and not (guard and guard())):
            raise ImportRefused("This legacy receipt identifies another snapshot. Reconcile the archive in the Import page.",
                                "reconciliation_required")
        plan = ImportPlan(store, handle, owner, at, archive, manifest["source_fingerprint"], chosen, desired,
                          receipts, reviewed_scope, source_origin, guard, scope_evidence or {})
        for trackers in mapper.tracker_history_inputs.values():
            for tracker in trackers:
                if tracker.prior_play:
                    plan.tracker_prior_witnesses[tracker.scene.ref] = tracker.prior_play
        plan.source_components = thaw(receipts.report.get("source_components", {}))
        library = ImageLibrary(store, handle, owner=owner)
        plan.select_collection_images(library)
        response_scenes = {campaign.campaign_id: tuple(campaign.scenes) for campaign in desired.campaigns}
        plan.plan_records(mapper, library)
        if instruction_origin is not None:
            from .tracker_layer_input import approval_guard as layer_approval_guard
            from .tracker_history_inputs import approval_guard as history_approval_guard

            whole = (reviewed_scope or {}).get("whole_library", manifest.get("reviewed_whole_library", False))
            plan.tracker_source_guard = layer_approval_guard(mapper, *instruction_origin, whole=whole)
            plan.tracker_history_guard = history_approval_guard(
                mapper, *instruction_origin, reviewed_lifetimes=plan.tracker_history_mapping, reviewed_visits=reviewed_visits)
        if response_inputs is not None:
            from ._response_lengths_publish import publish
            publish(plan, response_inputs, response_scenes)
        from ._mechanics import plan_packs
        plan_packs(plan, manifest, read)
        phase("Planning V1 images and placements", len(desired.placings), "total placements")
        plan.plan_placements()
        phase("Staging V1 paths for review")
        plan.plan_art_originals()
        plan.finish(manifest)
        phase("V1 paths staged for review", len(plan._preview), "paths")
    return plan


__all__ = ["ImportPlan", "ImportResult", "RECEIPT_SCHEMA", "Receipts", "legacy_map", "plan_import", "read_receipts",
           "receipt_source"]


def _follows(text: str) -> bool:
    """Whether a stored ``source`` names an entity without a revision (it follows the head)."""
    try:
        return not SourceRef.parse(text).pinned
    except ValueError:
        return False
