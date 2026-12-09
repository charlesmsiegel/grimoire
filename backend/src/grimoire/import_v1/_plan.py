"""Plan a reviewed V0.2.1 import against one V2 library, then apply it as one guarded commit (026).

Every target is decided against the library and the receipts of earlier runs of the same archive:

- ``write``: absent, and no earlier run wrote it;
- ``present``: what an earlier run wrote is still there unchanged, or the exact bytes already are;
- ``kept``: an earlier run wrote it and it has been edited since; the V2 edit wins, nothing is written;
- ``removed``: an earlier run wrote it and it has been deleted since; it is not recreated.

Anything else at a target (a source, campaign, revision, actor, chat, picture or placement this
archive did not write) is ``unresolved``, as is everything that depends on it. A run with nothing to
``write`` writes nothing at all, not even a receipt. A ``present`` target whose V1 content has
changed since it was written is reported (``v1_changed``), never rewritten.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone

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
from grimoire.store.jsonfmt import MAX_FILE_BYTES, render, thaw
from grimoire.transcripts import (
    TRANSCRIPT_SCHEMA, Post, Speaker, TranscriptError, TranscriptPage, Variant, page_to_payload, paginate,
)
from grimoire.store.layout import address_parts, manifest_parts
from grimoire.store.replica import CanonicalRecord

from ._map import MARKER, Campaign, Definition, Desired, ImportRefused, Scene, Selection, desired_state
from .authored_refs import updated_evidence
from ._receipts import (
    PAGE_KIND, PAGE_NAME, RECEIPT_ENTITY, RECEIPT_KIND, RECEIPT_SCHEMA, logical_payload, receipt_records, unavailable,
)

#: the ``format`` a V0.2.1 scene's transcript pages name in their origin (036)
V1_SCENE_FORMAT = "grimoire-v0.2.1-scene"
_PAGE_BUDGET = MAX_FILE_BYTES // 2
WRITE, PRESENT, KEPT, REMOVED = "write", "present", "kept", "removed"
_USABLE = frozenset({WRITE, PRESENT, KEPT})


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


def _measure_post(post: Post) -> int:
    probe = TranscriptPage(TranscriptRef("probe", "probe", 1), (post,))
    return len(render({"post": page_to_payload(probe)["posts"][0]}))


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
    if found.manifest.extra.get(MARKER) != {"archive_id": archive_id, "receipts": True}:
        raise ImportRefused(f"{source} exists but holds no import receipts", "receipt_unavailable")
    declared = found.manifest.heads.get(f"{RECEIPT_KIND}/{RECEIPT_ENTITY}", "")
    if not re.fullmatch(r"r[1-9][0-9]*", declared):
        raise unavailable()
    run = int(declared[1:])
    entities = store.source_entities(source)
    for revision in entities.get((RECEIPT_KIND, RECEIPT_ENTITY), ()):
        if not re.fullmatch(r"r[1-9][0-9]*", revision) or int(revision[1:]) > run:
            raise unavailable()
    for kind, entity in entities:
        if kind == PAGE_KIND:
            match = PAGE_NAME.fullmatch(entity)
            if not match or int(match[1]) > run:
                raise unavailable()
    head = store.check_definition(SourceRef(source, RECEIPT_KIND, RECEIPT_ENTITY, declared))
    if not isinstance(head, StoredDefinition):
        raise ImportRefused(f"the receipts of {archive_id} cannot be read ({head})", "receipt_unavailable")
    fields = logical_payload(store, head)
    return Receipts(run, dict(fields["written"]), found.etag, head.etag, thaw(fields["mapping"]),
                    dict(fields.get("desired", {})), _report_of(fields))


def _report_of(fields: Mapping) -> dict:
    """The newest run's report from its receipt payload: each ``REPORT_KEYS`` list, and when it was applied."""
    report: dict = {"run": fields.get("run")}
    for key in ("source_fingerprint", "source_origin", "scope_history", "source_components", "reviewed_scope", "reference_evidence"):
        if key in fields:
            report[key] = thaw(fields[key])
    if type(fields.get("applied_at")) is str:
        report["applied_at"] = fields["applied_at"]
    unreadable = []
    run_mapping = fields.get("run_mapping", {})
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
    source_components: dict = field(default_factory=dict)
    targets: dict[str, _Target] = field(default_factory=dict)
    unresolved: list[dict] = field(default_factory=list)
    new_authored_sources: set[str] = field(default_factory=set)
    external_link_targets: set[SourceRef] = field(default_factory=set)
    new_campaigns: set[str] = field(default_factory=set)
    new_actors: dict[str, set[str]] = field(default_factory=dict)
    images: list[tuple] = field(default_factory=list)
    places: list[tuple] = field(default_factory=list)
    puts: list[object] = field(default_factory=list)
    receipt: SourceRef | None = None
    digests: dict[str, str] = field(default_factory=dict)  # this run's writes: path -> desired digest
    relied_scopes: dict[str, str] = field(default_factory=dict)  # existing campaign -> scope its writes need
    bound: dict[str, set[InstanceRef]] = field(default_factory=dict)  # campaign -> actors this run's new chats bind
    transcripts: dict[object, int] = field(default_factory=dict)  # chat -> pages this run plans for it (036)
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
                envelope: object = None, desired: str | None = None) -> _Target:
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
            elif prior is not None and self.receipts.desired.get(path, desired) != desired:
                target.v1_changed = True
                self._unresolve(legacy_id, "v1_changed", path)  # what V1 holds now is not what was imported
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
            self.puts.append(target.envelope)

    def plan_records(self) -> None:
        """Finish each dependency before using it in another record's identity or pin."""
        independent = {s: info for s, info in self.desired.sources.items() if "campaign_id" not in info}
        for source, info in independent.items():
            empty = info.get("empty_plot_overlay")
            heads = self.source_components.get(source, {}).get("heads", {})
            if empty is not None and f"{empty.ref.kind}/{empty.ref.entity_id}" in heads:
                self.desired.definitions[empty.ref] = empty
        phase("Planning V1 sources", len(self.desired.sources), "total sources")
        self.plan_sources(independent)
        phase("Planning V1 definitions", len(self.desired.definitions), "total definitions")
        self.plan_definitions(independent)
        overlay_sources = {ref.source for ref in self.desired.definitions if ref.kind == "v1-overlay"}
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
        cast = {s: info for s, info in self.desired.sources.items() if "campaign_id" in info}
        for info in cast.values():
            if info["campaign_id"] not in admitted:
                self._unresolve(info["legacy_id"], "campaign_not_imported", info["campaign_id"])
        self.plan_sources({s: info for s, info in cast.items() if info["campaign_id"] in admitted})
        self.plan_definitions(cast)
        self.extend_sources(cast)
        for campaign, taken in admitted.values():
            for actor in campaign.actors:
                self._plan_actor(campaign, actor, taken)
            self._plan_chats(campaign)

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
                                      extra={MARKER: marker})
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
            if ref.source in sources and self._usable(_path_of(ref)) and (not overlay_only or ref.kind == "v1-overlay"):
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
                if (ref.kind == "v1-overlay" and key in heads and heads[key] == prior["heads"].get(key)
                        and self._usable(_path_of(ref))):
                    heads[key] = prior["heads"][key] = ref.revision
                elif key in prior["heads"] or key in heads:
                    if heads.get(key) != ref.revision:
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

    def plan_definitions(self, sources: Mapping[str, dict]) -> None:
        prior_by_entity = {}
        for path in self.receipts.written:
            prior_by_entity.setdefault(path.rpartition("/")[0], []).append(path)
        # Keep full-length ids from earlier receipts when the retained pin identifies this exact file.
        previous = self._prior("records", "ref")
        for ref, item in tuple(self.desired.definitions.items()):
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
        for ref, item in sorted(self.desired.definitions.items(), key=lambda pair: str(pair[0])):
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
            overlay = ref.kind == "v1-overlay"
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
            if path not in self.receipts.written:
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
                if isinstance(existing, StoredDefinition) and existing.ref != ref and not owned_overlay:
                    # another revision would leave the entity with two and no head: load() drops it
                    self.targets[path] = _Target(path, "definition", item.legacy_id, "conflict")
                    self._unresolve(item.legacy_id, "entity_has_revision", str(existing.ref))
                    continue
                if isinstance(existing, str) and existing not in ("missing_source", "missing_entity",
                                                                  "missing_revision"):
                    self.targets[path] = _Target(path, "definition", item.legacy_id, "conflict")
                    self._unresolve(item.legacy_id, "entity_unavailable", existing)
                    continue
            rendered = self._rendered(path, "definition", item.legacy_id, envelope)
            if rendered is None:
                continue
            self._put(self._decide(path, "definition", item.legacy_id, rendered, envelope, etag(rendered)))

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
        seen: set[InstanceRef] = set()
        actors = {actor.ref: actor for actor in campaign.actors}
        for scene in campaign.scenes:
            bindings, persona, dropped = [], None, []
            # with a usable player the chat has its persona: another player is only ever a second one
            ok = {ref: self._bindable(actors[ref], scene.legacy_id) for ref in scene.cast}
            player = any(actors[ref].role == "player" and ok[ref] for ref in scene.cast)
            for ref in scene.cast:
                actor = actors[ref]
                if not ok[ref]:
                    if actor.role == "player" and player:
                        self._unresolve(scene.legacy_id, "second_persona", str(ref))
                    else:
                        dropped.append(str(ref))
                    continue
                prior = CAMPAIGN_CONTINUITY if ref in seen else NOT_WITNESSED
                # pinned to the revision the campaign plays (the imported one, or what a reviewed rebase took):
                # a later world revision (a 043 change set, say) reaches the chat only through 042's rebase
                plays = self._plays(actor)
                binding = NewBinding(plays, "character", plays.revision, ref, prior)
                if actor.role == "player":
                    if persona is not None:  # V2 chats have one persona: the chat starts with the first
                        self._unresolve(scene.legacy_id, "second_persona", str(ref))
                        continue
                    persona = replace(binding, role="persona")
                    continue
                bindings.append(binding)
            for ref in dropped:
                self._unresolve(scene.legacy_id, "cast_not_imported", ref)
            if dropped and _path_of(scene.ref) not in self.receipts.written:
                continue  # a chat's cast is fixed when it starts: it waits until all of it is imported
            if persona is not None:
                bindings.append(persona)
            seen.update(binding.actor for binding in bindings)
            npc = next((b for b in bindings if b.role == "character"), None)
            launch = (Launch("character", npc.ref) if npc is not None
                      else Launch("premise", premise=scene.label or scene.extras[MARKER]["sid"]))
            try:
                record = replace(ChatRecord.start(scene.ref, launch, self.at, tuple(bindings), scene.label),
                                 extras=scene.extras)
            except ChatModelError as error:
                self._unresolve(scene.legacy_id, "scene_unmapped", getattr(error, "reason", str(error)))
                continue
            envelope = ScopeRecord(scene.ref, CHAT_SCHEMA, chat_to_payload(record), owner=self.owner)
            if self._rendered(_path_of(scene.ref), "chat", scene.legacy_id, envelope) is None:
                continue
            # what the V1 scene holds, never what V2 could bind today, so a V2 change is not a V1 change
            desired = _digest({"label": scene.label, "extras": scene.extras})
            target = self._decide(_path_of(scene.ref), "chat", scene.legacy_id, None, envelope, desired)
            if target.outcome in (PRESENT, KEPT):
                self._cast_bound(scene.ref, scene.legacy_id, [b.actor for b in bindings])
            elif target.outcome == WRITE:
                self.bound.setdefault(campaign.campaign_id, set()).update(b.actor for b in bindings)
            self._put(target)
            path = _path_of(scene.ref)
            # pages only for the scene as the chat was imported: a changed scene is v1_changed, and its
            # rows (and texts) are no longer what the chat records
            imported_as = path not in self.receipts.written or self.receipts.desired.get(path, desired) == desired
            if target.outcome in _USABLE and scene.texts is not None and imported_as:
                self._plan_transcript(scene)

    def _plan_transcript(self, scene: Scene) -> None:
        """The scene's posts as transcript pages (036): exact V1 text, label-only speakers, no audience.

        A page is create-only: a V1 scene that gained posts since it was imported is ``v1_changed`` and its
        pages stay as written (none are added). A chat imported before 036 gets its pages on the next run,
        if its scene is still as imported. Pages are decided per chat, all or none: if any page is neither
        absent nor exactly as this run would write it, or the chat already holds a page past this split or one
        no reader can check, none is written (``transcript_exists``)."""
        marker = scene.extras[MARKER]
        posts = []
        try:
            for number, (row, text) in enumerate(zip(marker["posts"], scene.texts or ()), start=1):
                role = "system" if row["synthetic"] else "user" if row["role"] == "user" else "assistant"
                source = {"v1_index": row["index"], "v1_post_id": row["post_id"],
                          "content_sha256": row["content_sha256"]}
                posts.append(Post(f"p{number:06d}", Speaker(role, None, row["speaker"]),
                                  (Variant(text, None, {"field": "content"}),), 0, source=source))
        except TranscriptError as error:  # a post no page can record exactly (a speaker label too long, say)
            self._unresolve(scene.legacy_id, "transcript_unrepresentable", f"{scene.ref}: {error}")
            return
        if not posts:
            return
        origin = {"format": V1_SCENE_FORMAT, "legacy_id": scene.legacy_id, "sha256": marker["sha256"]}
        try:
            groups = paginate(posts, _measure_post, _PAGE_BUDGET)
        except (TranscriptError, InvalidEnvelope) as error:  # a post past what any page could hold
            self._unresolve(scene.legacy_id, "too_large", f"{scene.ref}: {error}")
            return
        try:  # a page past this split, or one no reader can check, would join the chat's history unreviewed
            existing = self.store.chat_transcript(scene.ref)
        except (StoreError, ValueError, OSError) as error:
            self._unresolve(scene.legacy_id, "transcript_exists", f"{scene.ref}: {type(error).__name__}")
            return
        beyond = [problem.path for problem in existing.problems]
        beyond += [str(ref) for ref in existing.records if ref.seq > len(groups)]
        if beyond:
            self._unresolve(scene.legacy_id, "transcript_exists", min(beyond))
            return
        planned = []
        for seq, group in enumerate(groups, start=1):
            ref = TranscriptRef(scene.ref.campaign_id, scene.ref.chat_id, seq)
            envelope = ScopeRecord(ref, TRANSCRIPT_SCHEMA, page_to_payload(TranscriptPage(ref, group, origin)),
                                   owner=self.owner)
            path = _path_of(ref)
            rendered = self._rendered(path, "transcript", scene.legacy_id, envelope)
            if rendered is None:
                return
            desired = _digest({"origin": origin, "seq": seq, "posts": [p.source for p in group]})
            if not self._page_fits(path, rendered, desired):
                self._unresolve(scene.legacy_id, "transcript_exists", path)
                return
            planned.append((path, rendered, envelope, desired))
        self.transcripts[scene.ref] = len(groups)  # rechecked by apply: no page may join past them
        for path, rendered, envelope, desired in planned:
            self._put(self._decide(path, "transcript", scene.legacy_id, rendered, envelope, desired))

    def _page_fits(self, path: str, rendered: bytes, desired: str) -> bool:
        """Whether a planned page is absent (and never written) or already exactly this run's page."""
        prior = self.receipts.written.get(path)
        try:
            current = self.store.read_exact(path)
        except (StoreError, ValueError, OSError):
            return False
        if prior is not None:
            return current is not None and etag(current) == prior and self.receipts.desired.get(path) == desired
        return current is None or current == rendered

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
            return target is not None and target.outcome in (WRITE, PRESENT) and not target.v1_changed
        if isinstance(need, (SourceRef, InstanceRef)):
            return self._usable(_path_of(need))
        return id(need) in self._placed  # an earlier placement this one adjusts

    def plan_pictures(self, library: ImageLibrary) -> None:
        for ref, picture in self.desired.pictures.items():
            scope_ok = (self._source_usable(ref.scope) if ref.campaign_id is None
                        else self._usable(_path_of(ScopeRef(ref.campaign_id))))
            if not scope_ok:
                self._unresolve(picture.legacy_id, "image_scope_not_imported", ref.scope)
                continue
            path = _path_of(ref)
            desired = _digest({"sha256": hashlib.sha256(picture.data).hexdigest(), "provenance": picture.provenance})
            target = self._decide(path, "image", picture.legacy_id, None, None, desired)
            if target.outcome == "conflict":  # an image object we did not write: the same picture is fine
                try:
                    image, found = library.read_image(ref)
                except (StoreError, ValueError, OSError):
                    continue
                if image.blob.sha256 == hashlib.sha256(picture.data).hexdigest():
                    target.outcome, target.etag = PRESENT, found
                    self.unresolved.pop()
                continue
            if target.outcome == WRITE:
                self.images.append((ref.scope, ref.image_id, picture.data, picture.provenance, target))
        # each image and placement is validated as it would be committed, so none can fail later
        staged, self.images = self.images, []
        probe = self._batch_of()
        for scope, image_id, data, provenance, target in staged:
            try:
                probe.add_image(scope, image_id, data, provenance)
            except (ValueError, StoreError) as error:  # e.g. a damaged blob already in the library
                target.outcome = "conflict"
                self.digests.pop(target.path, None)
                self._unresolve(target.legacy_id, "image_unavailable", f"{target.path}: {error}")
                continue
            self.images.append((scope, image_id, data, provenance))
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
            desired = _digest({"subject": str(placing.subject), "slot": placing.slot,
                               "placement": placement_to_payload(placing.placement)})
            target = self._decide(_path_of(PlacementRef(placing.subject, placing.slot)), "placement",
                                  placing.legacy_id, None, None, desired)
            if target.outcome == "conflict":
                target.outcome = KEPT  # someone else's art choice in this slot wins; nothing is written
                self.unresolved.pop()
            if target.outcome == WRITE:
                try:
                    probe.place(placing.subject, placing.slot, placing.placement, None)
                except (ValueError, StoreError) as error:  # e.g. an adjust whose inherited art changed meanwhile
                    target.outcome = "conflict"
                    self.digests.pop(target.path, None)
                    self._unresolve(placing.legacy_id, "invalid_placement", f"{target.path}: {error}")
                    continue
                self.places.append((placing.subject, placing.slot, placing.placement))
            if target.outcome in (WRITE, PRESENT) and not target.v1_changed:
                self._placed.add(id(placing))
        self._probe = probe

    # -- the batch, the receipt and the review -------------------------------------------------
    def _batch_of(self, receipt: Iterable[tuple[object, str | None]] = ()) -> ImageBatch:
        batch = ImageLibrary(self.store, self.handle, owner=self.owner).change()
        for envelope in self.puts:
            batch.put(envelope, self.source_expected.get(_path_of(envelope)) if isinstance(envelope, SourceManifest) else None)  # type: ignore[arg-type]
        for scope, image_id, data, provenance in self.images:
            batch.add_image(scope, image_id, data, provenance)
        for subject, slot, placement in self.places:
            batch.place(subject, slot, placement, None)
        for envelope, expected in receipt:
            batch.put(envelope, expected)  # type: ignore[arg-type]
        return batch

    def _mapping(self) -> dict:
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
                if usable(_path_of(scene.ref)):
                    scenes.append({"legacy_id": scene.legacy_id, "chat": str(scene.ref),
                                   "sha256": scene.extras[MARKER]["sha256"], "cast": [str(c) for c in scene.cast]})
        images = [{"legacy_id": p.legacy_id, "ref": str(ref)} for ref, p in desired.pictures.items()
                  if usable(_path_of(ref))]
        placements = [{"legacy_id": p.legacy_id, "ref": str(PlacementRef(p.subject, p.slot)),
                       "mode": p.placement.mode} for p in desired.placings
                      if usable(_path_of(PlacementRef(p.subject, p.slot))) and id(p) in self._placed]
        return {"sources": sources, "definitions": definitions, "records": records, "campaigns": campaigns, "actors": actors, "scenes": scenes,
                "images": images, "placements": placements}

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
        self._review = {
            "archive_id": self.archive_id, "source_fingerprint": self.fingerprint, "provider_calls": 0,
            "selection": self.selection.describe(), "writes": writes, "outcomes": outcomes,
            "mapping": self._mapping(), "unresolved": self.desired.unresolved + self.unresolved,
            "not_imported": self.desired.not_imported, "skipped": sorted(self.desired.skipped),
            "flags": self.desired.flags, "manifest_unresolved": list(manifest.get("unresolved", ())),
            "losses": list(manifest.get("losses", ())),
        }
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
        coverage_changed = overlays_changed or evidence != previous
        for source, info in self.desired.sources.items():
            if "plot_sha256" not in info or not self._source_usable(source):
                continue
            prior = self.source_components.setdefault(source, {"heads": {}, "links": []})
            if "plot_sha256" not in prior or prior["plot_sha256"] != info["plot_sha256"]:
                prior["plot_sha256"] = info["plot_sha256"]
                coverage_changed = True
        if self.source_components:
            self._review["source_components"] = self.source_components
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
        if not writes and not coverage_changed:
            self._preview = {}
            return
        rendered = (self._probe or self._batch_of()).preview()  # type: ignore[attr-defined]
        written = dict(self.receipts.written)
        written.update({path: etag(rendered[path]) for path in writes})
        desired = {**self.receipts.desired, **{path: self.digests[path] for path in writes if path in self.digests}}
        mapping = {key: list(rows) for key, rows in self.receipts.mapping.items()}
        for key, rows in self._review["mapping"].items():
            have = {json.dumps(row, sort_keys=True) for row in mapping.setdefault(key, [])}
            mapping[key].extend(row for row in rows if json.dumps(row, sort_keys=True) not in have)
        run = self.receipts.run + 1
        source = receipt_source(self.archive_id)
        self.receipt = SourceRef(source, RECEIPT_KIND, RECEIPT_ENTITY).at(f"r{run}")
        payload = {**self._review, "run": run, "applied_at": self.at, "written": written, "desired": desired,
                   "mapping": mapping, "run_mapping": self._review["mapping"]}
        receipt = RecordEnvelope(self.receipt, json.loads(json.dumps(payload)), name=f"V1 import, run {run}",
                                 owner=self.owner, extra={"schema": RECEIPT_SCHEMA})
        manifest_envelope = SourceManifest(source, self.owner, "V1 import receipts",
                                           {f"{RECEIPT_KIND}/{RECEIPT_ENTITY}": f"r{run}"},
                                           extra={MARKER: {"archive_id": self.archive_id, "receipts": True}})
        records = receipt_records(receipt)
        for record in records:
            if self.store.read_exact(_path_of(record.address)) is not None:
                raise unavailable()
        self._batch = self._batch_of([(manifest_envelope, self.receipts.manifest_etag),
                                      *((record, None) for record in records)])
        self._preview = self._batch.preview(keep_transaction=True)

    # -- the public face -------------------------------------------------------------------------
    def review(self) -> dict:
        """What this import maps, writes and leaves out, JSON-ready: the plan a human reviews."""
        return json.loads(json.dumps(self._review))

    def preview(self) -> dict[str, bytes]:
        """The exact bytes of every target the apply writes, keyed by path: what a human approves."""
        return dict(self._preview)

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
        self.desired.pictures.clear()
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
            if not self._preview:
                phase("No V1 changes to apply", 0, "paths")
                return ImportResult({}, None, review)
            phase("Rechecking V1 destination")
            if self._committed:
                raise StoreError("this import was already applied")
            now = read_receipts(store, self.archive_id)
            if (now.manifest_etag, now.head_etag) != (self.receipts.manifest_etag, self.receipts.head_etag):
                raise StaleWrite([("/".join(manifest_parts(receipt_source(self.archive_id))), "changed")])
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
            for chat, count in sorted(self.transcripts.items(), key=lambda item: str(item[0])):
                found = store.chat_transcript(chat)  # a page added since the plan would join this history
                beyond = [problem.path for problem in found.problems]
                beyond += [str(ref) for ref in found.records if ref.seq > count]
                if beyond:
                    raise StaleWrite([(path, "transcript page changed since the plan") for path in sorted(beyond)])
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
        from .catalog import Catalog, origin
        from grimoire.migrate_v1 import migration_roots
        from ._catalog_files import identity
        src, _ = migration_roots(source, store.root, environ=environ, home=home)
        key = identity(src)
        catalog = Catalog(store, home=home, environ=environ)
        def guard():
            return catalog.check_origin(manifest["archive_id"], src, key)
        guard()
        return plan_verified(store, manifest, verified.read, chosen, handle=handle, owner=owner, clock=clock,
                             source_origin=origin(src, key), guard=guard)


def plan_verified(store, manifest, read, chosen, *, handle, owner, clock=None, reviewed_scope=None,
                  source_origin=None, guard=None, scope_evidence=None, expected_receipts=None):
    phase("Mapping verified V1 records")
    desired = desired_state(manifest, chosen, read, owner)
    at = (clock or _now)()
    archive = manifest["archive_id"]
    with store.read_pass(), _no_unstorable():
        receipts = read_receipts(store, archive)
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
        plan.source_components = thaw(receipts.report.get("source_components", {}))
        plan.plan_records()
        phase("Planning V1 images", len(desired.pictures), "total images")
        plan.plan_pictures(ImageLibrary(store, handle, owner=owner))
        phase("Staging V1 paths for review")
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
