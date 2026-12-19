"""What a reviewed V0.2.1 manifest asks for, as V2 records: the importer's desired state (026).

Pure mapping: it reads the verified manifest rows and the verified bytes the caller hands it,
and decides nothing about the destination library. World candidates come from the scanner's
``identity_candidates`` or, for a manually renamed world, from the scanner's ``definition_candidate`` rule.
Campaign-origin and detached portrayals get separate, campaign-qualified identities from their exact
V1 coordinates. Appearance identities always come from the scanner. Whatever has no V2 form in
this slice is reported, never guessed: ``unresolved`` rows name a reason, ``not_imported`` rows
name a family this slice does not carry yet.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from functools import cached_property
from typing import TypeVar

from grimoire.core.entity import EntityDefinition
from grimoire.core.facets import Agent, FacetSet
from grimoire.core.identity import (
    ChatRef, ImageRef, InstanceRef, LegacyId, OwnerRef, PlacementRef, ScopeRef, SourceRef, validate_segment, validate_source_id,
)
from grimoire.images import Expression, Focus, ImageModelError, Placement, slot_role, validate_placement
from grimoire.migrate_v1 import _text, decode_v1_text, definition_candidate, parse_frontmatter, world_source
from grimoire.recovered_history import HistoricalPost, RecoveredChat, chat_id_of
from grimoire.store.errors import UnstorableIdentifier
from grimoire.store.layout import address_parts, manifest_parts
from grimoire.art_original import Original, decoded_extension
from ._art_capture import ArtCapture, CapturedBytes

#: The marker an imported source manifest and play scope carry, so a later run knows them as its own.
MARKER = "v1_import"
#: Families this slice carries as definitions; everything else a world holds is listed, not imported.
ACTOR_FAMILIES = ("characters", "pcs")
RESERVED_SOURCE = "import"  # first segment of the receipt source, ``import:<archive>``
NAME_LIMIT = 200
#: why a V1 picture that belongs in a slot is missing, as its ``unresolved`` placement's note says it
#: (038: a missing picture stays an explicit missing slot, never the picture it replaced)
MISSING_NOTES = {
    "dangling_object": "a V1 picture whose image record is not in the V1 library",
    "image_bytes_unavailable": "a V1 picture whose bytes did not arrive or do not match",
    "unarrived_blob": "a V1 picture whose bytes did not arrive or do not match",
    "too_large": "a V1 picture too large to read",
    "legacy_image_ambiguous": "several loose files claim this V1 picture",
    "unsupported_media": "the V1 file does not contain a supported picture",
}
#: the note of the ``unresolved`` slot a V1 campaign's own sprite over a world sprite leaves on its actors
CAMPAIGN_SPRITE_NOTE = "a V1 campaign sprite this import does not carry"
_T = TypeVar("_T")


class _Refused(Exception):
    """A V1 path that has no legacy id (011 reported it as ``legacy_id_refused``): its record is left out."""

    def __init__(self, path: str) -> None:
        super().__init__(path)
        self.path = path


class ImportRefused(ValueError):
    """The import cannot be planned at all; ``reason`` is machine-readable. Nothing was written."""

    def __init__(self, message: str, reason: str) -> None:
        super().__init__(message)
        self.reason = reason

    def __reduce__(self) -> tuple[object, ...]:
        return (type(self), (str(self), self.reason))


def storable(address: str | SourceRef | InstanceRef | ScopeRef | PlacementRef) -> bool:
    """Whether a library on every platform can hold ``address`` (``con`` and ``nul`` are device names on Windows)."""
    try:
        manifest_parts(address) if isinstance(address, str) else address_parts(address)
    except (UnstorableIdentifier, ValueError):
        return False
    return True


@dataclass(frozen=True)
class Selection:
    """The reviewer's decisions: which worlds and campaigns to import, under which V2 ids, and
    which legacy ids to leave out. Anything not selected is not imported (and not reported as lost).

    ``worlds`` maps a V1 world id to the V2 source id it becomes; ``campaigns`` maps a V1 campaign
    id to its V2 campaign id; ``skip`` holds ``LegacyId`` texts declined in review (a world, a
    portrayal, a scene, an image object or a placement), whose dependents are skipped with them.
    """

    worlds: Mapping[str, str]
    campaigns: Mapping[str, str] = field(default_factory=dict)
    skip: frozenset[str] = frozenset()
    unproposed: tuple[tuple[str, str], ...] = ()  # ("world" | "campaign", V1 id) no V2 id could be proposed for
    standalone: bool = False
    packs: frozenset[str] = frozenset()
    replay_bindings: tuple[Mapping[str, str], ...] = ()

    def __post_init__(self):
        from ._replay_binding import selection_bindings

        object.__setattr__(self, "replay_bindings", selection_bindings(self.replay_bindings, self.campaigns))

    @classmethod
    def proposed(cls, manifest: Mapping) -> Selection:
        """Every readable world as its proposed ``world:<id>`` source and every campaign under its own id.

        A V1 id that is no valid V2 id (``Old_Coast``) is not proposed but reported (``no_id_candidate``):
        the reviewer maps it to an id of their choosing."""
        worlds, campaigns, left = {}, {}, []
        for row in manifest["worlds"]:
            if row.get("readable"):
                try:
                    validate_source_id(f"world:{row['id']}")
                    if not storable(f"world:{row['id']}"):
                        raise ValueError("no library can store it")
                    worlds[row["id"]] = f"world:{row['id']}"
                except ValueError:
                    left.append(("world", row["id"]))
        for row in manifest["campaigns"]:
            try:
                validate_segment(row["id"], "campaign_id")
                if not storable(ScopeRef(row["id"])):
                    raise ValueError("no library can store it")
                campaigns[row["id"]] = row["id"]
            except ValueError:
                left.append(("campaign", row["id"]))
        return cls(worlds, campaigns, frozenset(), tuple(left), standalone=True,
                   packs=frozenset(row["id"] for row in manifest.get("mechanics_packs", ())))

    def describe(self) -> dict:
        return {"worlds": dict(sorted(self.worlds.items())), "campaigns": dict(sorted(self.campaigns.items())),
                "skip": sorted(self.skip), "unproposed": [list(row) for row in self.unproposed],
                "standalone": self.standalone, **({"packs": sorted(self.packs)} if self.packs else {}),
                **({"replay_bindings": list(self.replay_bindings)} if self.replay_bindings else {})}


@dataclass
class Definition:
    ref: SourceRef  # pinned
    legacy_id: str
    envelope_parts: dict  # name and payload for the RecordEnvelope


@dataclass
class Actor:
    ref: InstanceRef
    definition: SourceRef  # pinned
    extras: dict
    control: str
    role: str


@dataclass
class Scene:
    ref: ChatRef
    legacy_id: str
    label: str | None
    cast: list[InstanceRef]
    extras: dict
    history: RecoveredChat
    historical_posts: tuple[HistoricalPost, ...]
    original: bytes
    current_time: str = ""
    pcless: bool = False
    dismissed: tuple[str, ...] = ()
    stage_tokens: dict[int, str | None] = field(default_factory=dict)
    response_players: list[str] | None = None
    stage_location: str | None = None
    stage_players: tuple[str, ...] = ()
    mechanics_location: str | None = None


@dataclass
class Campaign:
    v1_id: str
    campaign_id: str
    legacy_id: str
    title: str | None
    world: str | None  # V2 source id, if bound
    actors: list[Actor] = field(default_factory=list)
    scenes: list[Scene] = field(default_factory=list)
    mechanics_scan_depth: int = 8
    group_activation: str = "group_policy_unverified"


@dataclass
class Picture:
    ref: ImageRef
    legacy_id: str
    data: CapturedBytes
    provenance: dict
    metadata: dict = field(default_factory=dict)
    metadata_scope: str | None = None
    metadata_ref: SourceRef | None = None


@dataclass
class Placing:
    subject: SourceRef | InstanceRef | OwnerRef
    slot: str
    placement: Placement
    legacy_id: str
    needs: tuple[object, ...]  # the definitions, actors and pictures it relies on
    #: for a campaign actor's placement over world art: the world portrayal the actor must still derive
    #: from as stored (a V2 edit may have re-sourced it), checked by the planner
    derives_from: SourceRef | None = None
    collection_blob_sha256: str | None = None  # reviewed format-2 sidecar's expected encoding


@dataclass
class Desired:
    """Everything the manifest asks for under one selection, before the destination is consulted."""
    art_capture: ArtCapture = field(default_factory=ArtCapture)

    post_image_settings: dict | None = None
    sources: dict[str, dict] = field(default_factory=dict)  # source id -> title, legacy_id, links
    definitions: dict[SourceRef, Definition] = field(default_factory=dict)
    campaigns: list[Campaign] = field(default_factory=list)
    pictures: dict[ImageRef, Picture] = field(default_factory=dict)
    originals: dict[tuple[str, str], Original] = field(default_factory=dict)
    placings: list[Placing] = field(default_factory=list)
    unresolved: list[dict] = field(default_factory=list)
    instruction_files: list[tuple] = field(default_factory=list)
    local_files: set[str] = field(default_factory=set)
    prompt_layout: dict = field(default_factory=dict)
    not_imported: list[dict] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    flags: list[dict] = field(default_factory=list)


def _sha(data: bytes | str) -> str:
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode("utf-8")).hexdigest()


def revision_of(v1_sha256: str) -> str:
    """The revision a V1 file becomes: fixed by its exact bytes, so a re-run mints the same one."""
    return f"v1-{v1_sha256[:16]}"


def image_id_of(v1_object_id: str) -> str:
    """A short, deterministic V2 image id for a V1 object id (kept verbatim in provenance)."""
    return f"v1-{_sha(v1_object_id)[:24]}"


_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _display(value: object, fallback: str) -> str:
    """A name or title as V2 can show it: control characters (pasted escapes, say) become spaces."""
    text = _CONTROL.sub(" ", value) if isinstance(value, str) else ""
    return (text if text.strip() else fallback)[:NAME_LIMIT]


def _persona_body(text: str) -> str:
    """The Markdown body of a V1 persona file, as V1 reads it: after the front matter, or all of an unfenced file."""
    return parse_frontmatter(text)[1].strip()


def _card_description(text: str) -> str:
    try:
        data = json.loads(text).get("data")
    except (ValueError, AttributeError):
        return ""
    value = data.get("description") if isinstance(data, Mapping) else None
    return value if isinstance(value, str) else ""


def _focus(value: object) -> Focus | None:
    if type(value) is int and 0 <= value <= 100:
        return Focus(5000, value * 100)
    return None


class _Mapper:
    def __init__(self, manifest: Mapping, selection: Selection, read: Callable[[str], bytes], owner: str) -> None:
        self.m = manifest
        self.archive = manifest["archive_id"]
        self.sel = selection
        from .source_editions import declined_paths
        self.declined_paths = declined_paths(selection, self.archive) if manifest.get("preserve_sources") else set()
        self.read = read
        self.owner = owner
        self.out = Desired()
        self.scene_sampling = manifest.get("scene_sampling", {})
        #: (world, base, record, version) -> pinned definition ref
        self.portrayals: dict[tuple[str, str, str, str], SourceRef] = {}
        #: (V1 campaign, family/actor, version) -> independently authored campaign portrayal
        self.campaign_portrayals: dict[tuple[str, str, str], SourceRef] = {}
        self.declined_campaign_versions: set[tuple[str, str, str]] = set()
        self.campaign_actors: dict[str, dict[str, Mapping]] = defaultdict(dict)
        for actor in manifest["actors"]:
            if actor["scope"] == "campaign" and actor["base"] in ACTOR_FAMILIES:
                self.campaign_actors[actor["scope_id"]][f"{actor['base']}/{actor['id']}"] = actor
        #: candidate text (unpinned, scanner's, or a derived key) -> pinned definition ref
        self.candidates: dict[str, SourceRef] = {}
        self.flat_art_subjects = {}
        #: legacy id -> candidate derived for a selected world 011 could not spell (see ``derive``)
        self.derived: dict[str, dict] = {}
        #: legacy id -> entity id two records of one source would share (withheld from both, by 011 or by ``derive``)
        self.collisions: dict[str, str] = {}
        #: (world, base, record, version) of the portrayals the selection declines, and the (campaign,
        #: appearance) built on them
        self.declined: set[tuple[str, str, str, str]] = set()
        self.declined_appearances: set[tuple[str, str]] = set()
        self.metadata_reported: set[tuple[str, tuple[str, ...]]] = set()
        full_worlds = manifest.get("artwork_full_worlds", selection.worlds)
        self.artwork_scopes = {native: f"world:{wid}" for wid, native in selection.worlds.items() if wid in full_worlds}
        self.artwork_scopes.update({f"campaign:{native}": f"campaign:{cid}" for cid, native in selection.campaigns.items()})
        #: V1 path -> legacy id of every text imported verbatim (a portrayal or a campaign's own copy)
        self.imported_texts: dict[str, str] = {}
        self.refused_paths: set[str] = set()
        self.entries = {row["path"]: row for row in manifest["entries"]}
        self.checkpoints_by_folder = defaultdict(list)
        self.stage_tracker_folders = set()
        for path in self.entries:
            if "/scene-history/" in path:
                folder, _, name = path.rpartition("/")
                if re.fullmatch(r"[0-9a-f]{64}\.json", name):
                    self.checkpoints_by_folder[folder].append(path)
            if re.fullmatch(r"campaigns/[^/]+/tracker/[0-9a-f]{32}/[pr]-[0-9a-f-]+\.json", path):
                self.stage_tracker_folders.add(path.rpartition("/")[0])

    def allow_original(self, path, raw):
        """Native records containing the entire source must respect projection decisions."""
        from .source_editions import native_safe

        if self.m.get("preserve_sources") and (self.skipped(self.legacy(path)) or not native_safe(path, raw)):
            self.unresolved(self.legacy(path), "native_original_withheld")
            return False
        return True

    def legacy(self, path: str) -> str:
        try:
            return str(LegacyId(self.archive, path))
        except ValueError:  # a backslash or a control character: 011 reported it, and the record stays out
            raise _Refused(path) from None

    def legacy_of(self, row: Mapping) -> str:
        """The legacy id 011 gave a row (``None`` when it refused the row's path)."""
        if not isinstance(row.get("legacy_id"), str):
            raise _Refused(row["path"])
        return row["legacy_id"]

    def guarded(self, step: Callable[..., _T], *args: object) -> _T | None:
        """Run one record's step; a path with no legacy id leaves that record out, reported, not the run."""
        try:
            return step(*args)
        except _Refused as refused:
            if refused.path not in self.refused_paths:
                self.refused_paths.add(refused.path)
                self.out.unresolved.append({"path": refused.path, "reason": "legacy_id_refused"})
            return None

    def unresolved(self, legacy_id: str, reason: str, detail: str | None = None) -> None:
        row = {"legacy_id": legacy_id, "reason": reason}
        if detail is not None:
            row["detail"] = detail
        self.out.unresolved.append(row)

    def skipped(self, legacy_id: str) -> bool:
        from .source_editions import declined
        if legacy_id in self.sel.skip or (self.declined_paths and
                declined(legacy_id.removeprefix(f"v1:{self.archive}:"), self.declined_paths)):
            if legacy_id not in self.out.skipped:
                self.out.skipped.append(legacy_id)
            return True
        return False

    # -- selection --------------------------------------------------------------------------
    def check_selection(self) -> None:
        from grimoire.historical_stage import stage_archive_source

        worlds = {row["id"]: row for row in self.m["worlds"]}
        campaigns = {row["id"] for row in self.m["campaigns"]}
        targets: set[str] = set()
        for v1_id, source in self.sel.worlds.items():
            if v1_id not in worlds:
                raise ImportRefused(f"the manifest has no world {v1_id!r}", "unknown_world")
            try:
                validate_source_id(source)
            except ValueError as error:
                raise ImportRefused(str(error), "invalid_source_id") from None
            if not storable(source):
                raise ImportRefused(f"{source} cannot be stored on every platform", "unstorable_id")
            if source.split(":", 1)[0] == RESERVED_SOURCE:
                raise ImportRefused(f"{source}: the {RESERVED_SOURCE}: scheme holds import receipts", "reserved_source")
            if source in targets:
                raise ImportRefused(f"two worlds would both become {source}", "duplicate_target")
            targets.add(source)
        ids: set[str] = set()
        for v1_id, campaign_id in self.sel.campaigns.items():
            if v1_id not in campaigns:
                raise ImportRefused(f"the manifest has no campaign {v1_id!r}", "unknown_campaign")
            try:
                validate_segment(campaign_id, "campaign_id")
            except ValueError as error:
                raise ImportRefused(str(error), "invalid_campaign_id") from None
            if not storable(ScopeRef(campaign_id)):
                raise ImportRefused(f"{campaign_id} cannot be stored on every platform", "unstorable_id")
            if campaign_id in ids:
                raise ImportRefused(f"two campaigns would both become {campaign_id}", "duplicate_target")
            if f"overlay:{self.archive}:{campaign_id}" in targets:
                raise ImportRefused("A selected world would occupy a campaign overlay source.", "duplicate_target")
            if self.cast_source(campaign_id) in targets:
                raise ImportRefused(f"a world and a campaign cast would both use {self.cast_source(campaign_id)}",
                                    "duplicate_target")
            if stage_archive_source(self.archive, campaign_id) in targets:
                raise ImportRefused("A selected world would occupy a historical stage source.", "duplicate_target")
            ids.add(campaign_id)
        rows = {(kind, row["id"]): row for kind, family in (("world", "worlds"), ("campaign", "campaigns"))
                for row in self.m[family]}
        mapped = {("world", v1_id) for v1_id in self.sel.worlds} | {("campaign", v1_id) for v1_id in self.sel.campaigns}
        for key in self.sel.unproposed:
            row = rows.get(tuple(key))
            if row is not None and tuple(key) not in mapped:  # the reviewer has mapped it since
                self.guarded(lambda row=row, v1_id=key[1]: self.unresolved(self.legacy(row["path"]),
                                                                          "no_id_candidate", v1_id))

    # -- worlds and portrayals -------------------------------------------------------------
    def worlds(self) -> None:
        for row in self.m["worlds"]:
            self.guarded(self.world, row)

    def world(self, row: Mapping) -> None:
        source = self.sel.worlds.get(row["id"])
        if source is None:
            return
        legacy = self.legacy(row["path"])
        if self.skipped(legacy):
            return
        if not row.get("readable"):
            self.unresolved(legacy, "unreadable_world")
            return
        self.out.sources[source] = {"title": _display(row.get("name"), row["id"]), "legacy_id": legacy,
                                    "world": row["id"], "links": []}

    def derive(self) -> None:
        """Candidates for each selected world whose V1 id has no V2 spelling, by 011's own rule.

        011 proposes ``world:<id>/<kind>/<entity>`` only when ``world:<id>`` is a valid source, so a world
        like ``Old_Coast`` gets no candidate for anything in it. Once the reviewer has mapped it, each of
        its records gets the identity 011 would have given it under that source, and two records that would
        share an entity id both lose it, as in 011. The ids depend only on the reviewed source, the V1
        record and version ids, so a re-run derives the same ones. Keys are ``world:<V1 id>/...`` texts,
        which no 011 candidate can equal (the V1 id is outside the grammar).
        """
        unspelled = {wid: source for wid, source in self.sel.worlds.items()
                     if world_source(wid) is None and source in self.out.sources}
        claims: dict[tuple[str, str], list[tuple[str, dict]]] = {}
        for row in self.m["identity_candidates"]["definitions"]:
            v1 = row.get("v1") or {}
            wid, legacy = v1.get("world"), row.get("legacy_id")
            if (wid not in unspelled or row.get("family") == "world" or row.get("status") != "no_id_candidate"
                    or not isinstance(legacy, str)):
                continue
            ref = definition_candidate(unspelled[wid], row["family"], v1.get("record"), v1.get("version"))
            if ref is None:
                continue  # the record or version id itself has no V2 spelling: still no candidate
            candidate = {"text": f"world:{wid}/{ref.kind}/{ref.entity_id}", "source": ref.source,
                         "kind": ref.kind, "entity_id": ref.entity_id}
            claims.setdefault((wid, ref.entity_id), []).append((legacy, candidate))
        for (wid, entity_id), claimants in sorted(claims.items()):
            if len(claimants) > 1:  # entity ids are unique within a source across kinds
                for legacy, _ in claimants:
                    self.collisions[legacy] = entity_id
                continue
            legacy, candidate = claimants[0]
            self.derived[legacy] = candidate
        for wid, source in sorted(unspelled.items()):
            self.out.flags.append({"code": "ids_derived", "world": wid, "source": source})

    def derived_key(self, wid: object, entity_id: str) -> str | None:
        """The key a portrayal derived for selected, unspelled world ``wid`` has in ``candidates``."""
        if not isinstance(wid, str) or world_source(wid) is not None or wid not in self.sel.worlds:
            return None
        return f"world:{wid}/character/{entity_id}"

    def portrayal_rows(self) -> None:
        by_legacy = {row["legacy_id"]: row for row in self.m["identity_candidates"]["definitions"]}
        for actor in self.m["actors"]:
            if actor["scope"] != "world" or actor["base"] not in ACTOR_FAMILIES:
                continue
            source = self.sel.worlds.get(actor["scope_id"])
            if source is None or source not in self.out.sources:
                continue
            for version in actor["versions"]:
                self.guarded(self.version_row, by_legacy, source, actor, version)

    def version_row(self, by_legacy: Mapping, source: str, actor: Mapping, version: Mapping) -> None:
        legacy = self.legacy(version["path"])
        scanned = by_legacy.get(legacy) or {}
        candidate = scanned.get("candidate") or self.derived.get(legacy)
        if scanned.get("status") == "collision" and isinstance(scanned.get("withheld"), str):
            self.collisions.setdefault(legacy, scanned["withheld"].rsplit("/", 1)[-1])
        if self.skipped(legacy):  # declined by the portrayal itself, whatever id it had (or had none)
            self.declined.add((actor["scope_id"], actor["base"], actor["id"], version["id"]))
            return
        if legacy in self.collisions and not version.get("malformed"):
            self.unresolved(legacy, "id_candidate_collision", self.collisions[legacy])
            return
        if version.get("malformed") or not isinstance(candidate, Mapping):
            self.unresolved(legacy, "malformed_portrayal" if version.get("malformed") else "no_candidate")
            return
        ref = self.portrayal(SourceRef(source, candidate["kind"], candidate["entity_id"]), actor, version, legacy)
        if ref is not None:
            self.portrayals[(actor["scope_id"], actor["base"], actor["id"], version["id"])] = ref
            self.candidates[candidate["text"]] = ref

    def portrayal(self, identity: SourceRef, actor: Mapping, version: Mapping, legacy: str,
                  metadata: Mapping | None = None, *, data: bytes | None = None) -> SourceRef | None:
        entry = self.entries.get(version["path"]) or {}
        digest = entry.get("sha256")
        try:
            if data is None:
                data = self.read(version["path"])
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            self.unresolved(legacy, "not_utf8")
            return None
        except (ValueError, KeyError) as error:
            self.unresolved(legacy, "too_large", type(error).__name__)
            return None
        # V1 hashes the newline-normalized text (a card saved on Windows has CRLF); the bytes name the revision
        if _sha(data) != digest or _sha(text.replace("\r\n", "\n").replace("\r", "\n")) != version.get("v1_hash"):
            self.unresolved(legacy, "unhashed_portrayal")
            return None
        if not self.allow_original(version["path"], data):
            return None
        ref = identity.at(revision_of(digest))
        if not storable(ref):  # e.g. a character called con: map it to another id, or skip it
            self.unresolved(legacy, "unstorable_id", str(ref))
            return None
        if actor["base"] == "pcs":
            fmt, description = "persona_md", _persona_body(text)
        else:
            fmt, description = version.get("card_spec") or "card_json", _card_description(text)
        name = _display(version.get("display_name"), _display(actor.get("name"), actor["id"]))
        v1 = {"legacy_id": legacy, "sha256": digest, "format": fmt, "label": version.get("label"),
              "record": actor["id"], "version": version["id"], "text": text}
        if metadata:
            v1.update(metadata)
        definition = EntityDefinition(ref, name, "individual", FacetSet([Agent()]), description, {"v1": v1})
        self.out.definitions[ref] = Definition(ref, legacy, {"name": name, "definition": definition})
        self.imported_texts[version["path"]] = legacy
        return ref

    def links(self) -> None:
        for link in [*self.m["identity_candidates"].get("proposed_links", ()), *self.derived_links()]:
            subject, obj = self.candidates.get(link["subject"]), self.candidates.get(link["object"])
            if subject is None or obj is None:
                continue  # one side was not imported; the other side's report says why
            if link["relation"] != "alternate_portrayal" or subject.source != obj.source:
                self.out.flags.append({"code": "link_not_carried", "subject": str(subject), "object": str(obj)})
                continue
            self.out.sources[subject.source]["links"].append((str(subject), link["relation"], str(obj)))

    def derived_links(self) -> list[dict]:
        """011's ``alternate_portrayal`` links between the derived portrayals of one V1 record."""
        links = []
        for group in self.m["identity_candidates"].get("portrayal_groups", ()):
            members = [self.derived[m]["text"] for m in group.get("members", ()) if m in self.derived]
            for i, subject in enumerate(members):
                links.extend({"relation": "alternate_portrayal", "subject": subject, "object": obj}
                             for obj in members[i + 1:])
        return sorted(links, key=lambda link: (link["subject"], link["object"]))

    def not_imported(self) -> None:
        from ._authored_records import KINDS

        for row in self.m["identity_candidates"]["definitions"]:
            if row["family"] in KINDS:
                continue
            if "reviewed_definition_paths" in self.m and row["path"] not in self.m["reviewed_definition_paths"]:
                continue
            if row["family"] in (*ACTOR_FAMILIES, "world") or row.get("status") == "campaign_copy":
                continue
            v1 = row.get("v1") or {}
            if v1.get("world") in self.sel.worlds or v1.get("campaign") in self.sel.campaigns:  # a campaign's own too
                self.guarded(lambda row=row: self.out.not_imported.append(
                    {"legacy_id": self.legacy_of(row), "family": row["family"]}))
        # The scanner lists sidecars per actor. Report files lacking a native consumer here.
        for actor in self.m["actors"]:
            if not (self.sel.worlds.get(actor["scope_id"]) if actor["scope"] == "world"
                    else self.sel.campaigns.get(actor["scope_id"])):
                continue
            for name in actor.get("sidecars", ()):
                if actor["base"] == "characters" and (name in ("tagline.md", "voice_anchor.md")
                        or (actor["scope"] == "campaign" and name == "voice_drift.md")):
                    continue
                self.guarded(lambda path=f"{actor['path']}/{name}": self.out.not_imported.append(
                    {"legacy_id": self.legacy(path), "family": "actor_sidecar"}))

    # -- campaigns -------------------------------------------------------------------------
    def campaigns(self) -> None:
        instances = {(row["campaign"], row["v1_ref"]): row for row in self.m["identity_candidates"]["instances"]}
        scenes: dict[str, list[Mapping]] = {}
        for row in self.m["scenes"]:
            scenes.setdefault(row["campaign"], []).append(row)
        for row in self.m["campaigns"]:
            self.guarded(self.campaign, row, instances, scenes)
        from ._authored_overlay import map_overlays
        map_overlays(self)

    @cached_property
    def global_scan_depth(self) -> int:
        """The released keyword window. Only this one count is copied from the verified config."""
        config = self.entries.get("config.md")
        if config:
            try:
                raw = self.read("config.md")
                if _sha(raw) == config["sha256"]:
                    meta, _ = parse_frontmatter(decode_v1_text(raw))
                    return max(0, int(meta.get("context_scan_depth", "8").strip()))
            except (KeyError, ValueError):
                pass
        return 8

    def group_activation(self, campaign: Campaign) -> str:
        if campaign.mechanics_scan_depth != 8:
            return "group_scan_depth_pending"
        pin_path = f"campaigns/{campaign.v1_id}/pins.json".casefold()
        if any(path.casefold() == pin_path for path in self.entries):
            return "group_pins_pending"
        config = self.entries.get("config.md")
        if config:
            try:
                raw = self.read("config.md")
                if _sha(raw) != config["sha256"]:
                    return "group_policy_unverified"
                text = decode_v1_text(raw)
                meta, body = parse_frontmatter(text)
                if text.lstrip().startswith("---") and body == text:
                    return "group_policy_unverified"
            except (KeyError, TypeError, ValueError):
                return "group_policy_unverified"
            if meta.get("lore_recursion_depth", "0") not in ("", "0"):
                return "group_recursion_pending"
        return "direct_keywords"

    def campaign(self, row: Mapping, instances: Mapping, scenes: Mapping) -> None:
        campaign_id = self.sel.campaigns.get(row["id"])
        if campaign_id is None:
            return
        legacy = self.legacy(f"{row['path']}/campaign.md")
        if self.skipped(legacy):
            return
        header = f"{row['path']}/campaign.md"
        try:
            data = self.read(header)
            _text.decode(data)
            if _sha(data) != self.entries[header]["sha256"]:
                raise ValueError
        except (KeyError, ValueError):
            self.unresolved(legacy, "campaign_header_unverified")
            return
        source = self.sel.worlds.get(row.get("world") or "")
        status = row.get("world_status")
        if status not in ("none", "not_found", "resolved") or (
                status == "resolved" and source not in self.out.sources):
            self.unresolved(legacy, "campaign_world", "its world is not resolved or not imported")
            return
        campaign = Campaign(row["id"], campaign_id, legacy, _display(row.get("name"), row["id"]), source)
        override = parse_frontmatter(decode_v1_text(data))[0].get("context_scan_depth", "")
        if re.fullmatch(r"[0-9]{1,10}", override) and int(override) <= 2147483647:
            campaign.mechanics_scan_depth = int(override)
        else:
            campaign.mechanics_scan_depth = self.global_scan_depth
        campaign.group_activation = self.group_activation(campaign)
        self.out.campaigns.append(campaign)
        if row.get("semantics") != "resolved" or status != "resolved":
            self.unresolved(legacy, "campaign_semantics", "Play bindings require a verified parent and campaign overlay.")
            if row.get("semantics") != "resolved":
                for record in self.m["records"]:
                    if record["scope"] == "campaign" and record["scope_id"] == row["id"]:
                        self.unresolved(self.legacy(record["path"]), "overlay_pending", "Campaign inheritance is unverified.")
        else:
            self.campaign_versions(campaign, row)
            for appearance in row["appearances"]:
                self.guarded(self.appearance, campaign, row, appearance, instances.get((row["id"], appearance["ref"])))
        from ._scene_history import appearance_ledger, map_scene
        ledger = appearance_ledger(self, row)
        siblings = scenes.get(row["id"], ())
        claims = Counter(scene.get("identity") for scene in siblings)
        for scene in sorted(siblings, key=lambda s: s["order"]):
            self.guarded(map_scene, self, campaign, row, scene, ledger, claims)

    def cast_source(self, campaign_id: str) -> str:
        return f"cast:{self.archive}:{campaign_id}"

    def campaign_versions(self, campaign: Campaign, row: Mapping) -> None:
        from ._campaign_versions import map_versions

        map_versions(self, campaign, row)

    def appearance(self, campaign: Campaign, row: Mapping, appearance: Mapping, candidate: Mapping | None) -> None:
        where = f"{row['path']}/appearances.json#{appearance['ref']}"
        legacy = self.legacy(f"{row['path']}/appearances.json")
        if not appearance.get("valid") or candidate is None or candidate.get("status") != "proposed":
            self.unresolved(legacy, "appearance_unmapped", appearance["ref"])
            return
        local_actor = self.campaign_actors[campaign.v1_id].get(appearance["ref"], {})
        if appearance["ref"] in row.get("deleted", ()) and not local_actor.get("meta_path"):
            # A tombstone prevents world fallback, even if stale local version bytes remain.
            self.unresolved(legacy, "appearance_base_not_imported", appearance["ref"])
            return
        derives_from = candidate.get("derives_from")
        from_world = derives_from is not None or bool(candidate.get("derives_from_unresolved"))
        key = campaign.v1_id, appearance["ref"], appearance["version"]
        # These keys include the V1 family. A same-slug PC and NPC can share the scanner's world
        # candidate text, while only the campaign holds the locked version of this particular actor.
        if key in self.campaign_portrayals or key in self.declined_campaign_versions:
            base = self.campaign_portrayals.get(key)
            declined = key in self.declined_campaign_versions
        else:
            record = appearance["ref"].partition("/")[2]
            if derives_from is None and candidate.get("derives_from_unresolved"):
                # The scanner found the locked world portrayal but could not spell its world's id.
                derives_from = self.derived_key(row.get("world"), f"{record}.{appearance['version']}")
            base = self.candidates.get(derives_from or "")
            own = (row.get("world"), appearance.get("base_kind"), record, appearance["version"])
            declined = from_world and own in self.declined
            if base is not None and not declined and self.portrayals.get(own) != base:
                # A candidate with the same record and version can belong to another family.
                self.unresolved(legacy, "appearance_base_mismatch", appearance["ref"])
                return
        if declined:
            self.declined_appearances.add((campaign.v1_id, appearance["ref"]))
        if base is None or declined:
            self.unresolved(legacy, "appearance_base_not_imported", appearance["ref"])
            return
        try:
            ref = InstanceRef.parse(candidate["candidate"])
            ref = InstanceRef(campaign.campaign_id, ref.kind, ref.instance_id)
        except ValueError as error:
            self.unresolved(legacy, "appearance_unmapped", str(error))
            return
        if not storable(ref):
            self.unresolved(legacy, "unstorable_id", str(ref))
            return
        v1 = {"legacy_id": legacy, "ref": appearance["ref"], "control": appearance.get("control"),
              "role": appearance.get("role"), "provenance": appearance.get("provenance"),
              "sync": appearance.get("sync"), "base_sha256": appearance.get("base")}
        changed_world_base = from_world and appearance.get("sync") not in (None, "current")
        if appearance.get("provenance") == "override" or changed_world_base:
            # the campaign plays its own copy (an override, or a lock at a card the world has changed since):
            # the copy is kept verbatim, never replaced by the world's current text
            version = next((v for v in local_actor.get("versions", ()) if v["id"] == appearance["version"]), None)
            if version is not None and self.skipped(self.legacy(version["path"])):
                self.declined_appearances.add((campaign.v1_id, appearance["ref"]))
                self.unresolved(legacy, "appearance_base_not_imported", appearance["ref"])
                return
            found = self.campaign_copy(version)
            if found is None:
                self.unresolved(legacy, "campaign_copy_unreadable", appearance["ref"])
                return
            v1["campaign_copy"], copy_path = found
            self.imported_texts[copy_path] = v1["campaign_copy"]["legacy_id"]
            self.out.flags.append({"code": "campaign_copy_preserved", "instance": str(ref), "where": where})
        if changed_world_base:
            self.out.flags.append({"code": f"appearance_{appearance.get('sync')}", "instance": str(ref),
                                   "where": where})
        campaign.actors.append(Actor(ref, base, {"v1": v1}, str(appearance.get("control")),
                                     str(appearance.get("role"))))

    def campaign_copy(self, version: Mapping | None) -> tuple[dict, str] | None:
        """The campaign's own copy of an overridden portrayal, verbatim (``None`` if it cannot be read)."""
        if version is None or version.get("malformed"):
            return None
        path = version["path"]
        try:
            data = self.read(path)
            text = data.decode("utf-8")
        except (ValueError, KeyError):
            return None
        digest = _sha(data)
        if digest != self.entries.get(path, {}).get("sha256") or (
                _sha(text.replace("\r\n", "\n").replace("\r", "\n")) != version.get("v1_hash")):
            return None
        if not self.allow_original(path, data):
            return None
        return {"legacy_id": self.legacy(path), "sha256": digest, "text": text}, path

    # -- pictures --------------------------------------------------------------------------
    def pictures(self) -> None:
        from ._art_collections import map_collections
        from ._scope_art import actor_layers, map_outfit_library, scope_placement, with_loose_files

        images = self.m["images"]
        # 011 lists a sidecar in the wrong shard too, but V1 only ever reads the addressable one
        objects = {row["id"]: row for row in images["objects"] if row.get("addressable", True)}
        blobs = {(row["sha256"], row["ext"]): row for row in images["blobs"]}
        world_rows: dict[str, tuple[Placing | None, ImageRef | None]] = {}
        placements = with_loose_files(self, images, objects)
        layers, layered = actor_layers(self, placements, images["campaign_layering"])
        by_path = {row["path"]: row for row in placements}
        selected = {campaign.v1_id: campaign for campaign in self.out.campaigns}
        actors_by_subject = defaultdict(list)
        for cid, campaign in selected.items():
            for actor in campaign.actors:
                actors_by_subject[cid, actor.definition.unpinned()].append(actor)
        library_slots = {}
        for row in placements:
            if row["owner"]["base"] in ("cover", "library"):
                self.guarded(scope_placement, self, row, selected, objects, blobs, library_slots)
            else:
                self.guarded(self.placement_row, row, layered, selected, actors_by_subject, world_rows, objects, blobs)
        map_collections(self, images, objects, blobs, library_slots)
        for layer in images.get("expression_layers", ()):
            owner = layer.get("owner") or {}
            if owner.get("scope") == "world" and self.sel.worlds.get(owner.get("scope_id")) in self.out.sources:
                self.guarded(map_outfit_library, self, layer)
            elif owner.get("scope") == "campaign" and owner.get("scope_id") in selected:
                # a campaign's expression settings are listed like a world's; what it hides or replaces
                # is carried
                self.guarded(map_outfit_library, self, layer, selected[owner["scope_id"]])
                self.guarded(self.campaign_expressions, layer, images.get("expression_layers", ()), world_rows,
                             images["placements"], objects, blobs)
        for layer in layers:
            if layer["campaign"] in selected and layer["slot"] != "library":
                self.guarded(self.layering, selected[layer["campaign"]], layer, world_rows, actors_by_subject,
                             objects, blobs, by_path)
        self.references(images.get("references", ()))

    def placement_row(self, row: Mapping, layered: set, selected: dict, actors_by_subject: Mapping,
                      world_rows: dict, objects: Mapping, blobs: Mapping) -> None:
        owner = row["owner"]
        flat = self.flat_art_subjects.get((owner["scope"], owner["scope_id"], owner["base"], owner["record"]))
        if flat is not None and owner.get("version") == "default":
            if not self.declined_placement(row, objects, blobs):
                mapped = self.world_placement(row, flat.source, flat, objects, blobs)
                if owner["scope"] == "world":
                    world_rows[row["path"]] = mapped
            return
        if owner["scope"] != "world":
            if owner["scope"] == "campaign" and owner.get("scope_id") in selected and row["path"] not in layered:
                if self._campaign_sprite_over_world(row):
                    return  # campaign_expressions applies hides before verified replacements
                if row["area"] == "expression":
                    layer = self._campaign_layer(owner) or {}
                    outfit, name = row.get("outfit"), row.get("name")
                    if outfit in layer.get("hidden_outfits", ()) or name in layer.get("hidden_expressions", {}).get(outfit, ()):
                        return
                    self.campaign_slot(row, selected[owner["scope_id"]], actors_by_subject, objects, blobs)
                elif row["area"] == "record" and row["slot"] in ("gallery", "avatar"):
                    self.campaign_slot(row, selected[owner["scope_id"]], actors_by_subject, objects, blobs)
                else:  # a campaign's own slot over no world art: not carried by this slice, and said so
                    self.unresolved(self.legacy_of(row), "campaign_only_placement", row["path"])
            return
        source = self.sel.worlds.get(owner["scope_id"])
        subject_pinned = self.portrayals.get((owner["scope_id"], owner["base"], owner["record"],
                                              owner.get("version")))
        if source is None or source not in self.out.sources:
            return
        world_rows[row["path"]] = (None, None)  # until it is placed: what builds on it waits
        legacy = self.legacy_of(row)
        if self.declined_placement(row, objects, blobs):
            return
        if subject_pinned is None:
            self.unresolved(legacy, "placement_subject_not_imported")
            return
        world_rows[row["path"]] = self.world_placement(row, source, subject_pinned, objects, blobs)

    def campaign_slot(self, row: Mapping, campaign: Campaign, actors_by_subject: Mapping,
                      objects: Mapping, blobs: Mapping) -> None:
        owner, legacy = row["owner"], self.legacy_of(row)
        if self.declined_placement(row, objects, blobs):
            return
        record = f"{owner['base']}/{owner['record']}"
        if campaign.world is None:
            self.unresolved(legacy, "placement_subject_not_imported", record)
            return
        world = self.out.sources[campaign.world]["world"]
        base = self.portrayals.get((world, owner["base"], owner["record"], owner["version"]))
        actors = actors_by_subject.get((campaign.v1_id, base.unpinned()), ()) if base is not None else ()
        actor = next((a for a in actors if a.definition == base and a.extras["v1"]["ref"] == record), None)
        if actor is None:
            self.unresolved(legacy, "placement_subject_not_imported", record)
            return
        self.world_placement(row, f"campaign:{campaign.campaign_id}", actor.definition, objects, blobs, actor=actor)

    def _campaign_layer(self, owner: object) -> Mapping | None:
        """011's expression layer of ``owner`` (a campaign's actor version), if it lists one."""
        return next((layer for layer in self.m["images"].get("expression_layers", ())
                     if isinstance(layer, Mapping) and layer.get("owner") == owner), None)

    def _campaign_sprite_over_world(self, row: Mapping) -> bool:
        """Whether ``row`` is a campaign layer's own live sprite over a world sprite (011's ``overrides``)."""
        if row.get("area") != "expression" or not row.get("live"):
            return False
        layer = self._campaign_layer(row.get("owner"))
        overrides = layer.get("overrides") if layer is not None else None
        return isinstance(overrides, list) and f"{row.get('outfit')}/{row.get('name')}" in overrides

    def _object_legacy(self, objects: Mapping, object_id: object) -> str | None:
        """The legacy id of the image object ``object_id`` names, or ``None`` (unknown, or a refused path)."""
        obj = objects.get(object_id) if isinstance(object_id, str) else None
        if obj is None:
            return None
        try:
            return self.legacy(obj["path"])
        except _Refused:
            return None

    def campaign_expressions(self, layer: Mapping, layers: object, world_rows: Mapping, placements: list,
                             objects: Mapping, blobs: Mapping) -> None:
        """Apply campaign hides and verified replacements to actors playing the reviewed world portrayal."""
        if layer.get("over") is None:
            return
        campaign = next((c for c in self.out.campaigns if c.v1_id == (layer.get("owner") or {}).get("scope_id")), None)
        world_layer = next((w for w in layers if isinstance(w, Mapping) and w.get("path") == layer["over"]), None)
        if campaign is None or world_layer is None:
            return
        legacy = self.legacy(layer["path"])
        hidden = {hide for hide in layer.get("hides") or () if isinstance(hide, str)}
        replaced = {sprite for sprite in layer.get("overrides") or () if isinstance(sprite, str)}
        if hidden and self.skipped(legacy):  # the reviewer declined the layer: none of its hides is written
            hidden = set()
        if not hidden and not replaced:
            return
        own = {f"{row.get('outfit')}/{row.get('name')}": row for row in placements
               if row.get("area") == "expression" and row.get("owner") == layer.get("owner") and row.get("live")
               and isinstance(row.get("legacy_id"), str)}
        declined: set[str] = set()  # campaign sprites the reviewer declined, each reported skipped once
        for row in placements:
            if row.get("area") != "expression" or row.get("owner") != world_layer.get("owner"):
                continue
            sprite = f"{row.get('outfit')}/{row.get('name')}"
            hide = bool({sprite, f"{row.get('outfit')}/*"} & hidden)
            if not hide and sprite not in replaced:
                continue
            placing = (world_rows.get(row["path"]) or (None, None))[0]
            if placing is None:  # the world sprite was not placed (and was reported): nothing shows
                continue
            if hide:
                placement, source = Placement("hide", provenance={"legacy_id": legacy}), legacy
            else:
                own_row = own.get(sprite)
                source = own_row["legacy_id"] if own_row is not None else legacy
                picture = self._object_legacy(objects, own_row.get("image")) if own_row is not None else None
                # declined in review, the sprite or the picture it names, like any placement: nothing is
                # written (``picture`` and ``world_placement`` honour a declined picture the same way)
                if source in declined or picture in declined:
                    continue
                if source != legacy and self.skipped(source):
                    declined.add(source)
                    continue
                if picture is not None and self.skipped(picture):
                    declined.add(picture)
                    continue
                placement = Placement("unresolved", "expression", expression=placing.placement.expression,
                                      provenance={"legacy_id": source, "note": CAMPAIGN_SPRITE_NOTE})
            for actor in campaign.actors:
                if actor.definition.unpinned() != placing.subject:
                    continue
                if not hide and own_row is not None and layer.get("status") == "available":
                    if self.declined_placement(own_row, objects, blobs):
                        continue
                    mapped, _ = self.world_placement(own_row, f"campaign:{campaign.campaign_id}",
                                                     actor.definition, objects, blobs, actor=actor)
                    if mapped is not None:
                        continue
                if not storable(PlacementRef(actor.ref, placing.slot)):
                    self.unresolved(source, "unstorable_id", placing.slot)
                    continue
                self.out.placings.append(Placing(actor.ref, placing.slot, placement, source, (actor.ref, placing),
                                                 actor.definition))

    def references(self, rows: object) -> None:
        """Markdown image references inside imported text keep their V1 URLs: reported, never rewritten."""
        counts: dict[str, int] = {}
        for row in rows if isinstance(rows, list) else ():
            legacy = self.imported_texts.get(row.get("source")) if isinstance(row, Mapping) else None
            if legacy is not None:
                counts[legacy] = counts.get(legacy, 0) + 1
        for legacy, count in sorted(counts.items()):
            self.unresolved(legacy, "image_reference_not_translated", f"{count} reference(s)")

    def declined_placement(self, row: Mapping, objects: Mapping, blobs: Mapping) -> bool:
        """The reference, the object it names, its blob and any loose fallback are separate review inputs."""
        return (self.skipped(self.legacy_of(row))
                or self.declined_picture(row.get("fallback_for") or row.get("image"), objects, blobs)
                or any(self.skipped(self.legacy(path)) for path in row.get("loose_files", ())))

    def legacy_avatar_focus(self, directory: str) -> dict | None:
        """A reviewed legacy crop file owns avatar focus even when its value means centered."""
        path = directory + "/focus.json"
        entry = self.entries.get(path)
        if not entry or entry["family"] != "asset_sidecar" or not entry["sha256"]:
            return None
        legacy = entry["legacy_id"]
        if not legacy or self.skipped(legacy):
            return None
        try:
            value, _ = _text.load_json(self.read(path))
        except ValueError:  # the scanner reported an unreadable or oversized sidecar
            return None
        number = value.get("avatar") if isinstance(value, dict) else None
        focus = None
        if type(number) is int or type(number) is float and math.isfinite(number):
            focus = int(max(0, min(100, number)))
        return {"path": path, "legacy_id": legacy, "focus": focus}

    def placement_focus(self, row: Mapping) -> Focus | None:
        if "legacy_focus_directory" in row:
            crop = self.legacy_avatar_focus(row["legacy_focus_directory"])
            return _focus(crop["focus"]) if crop else None
        return _focus(row.get("focus"))

    def declined_picture(self, object_id: str | None, objects: Mapping, blobs: Mapping) -> bool:
        if not self.sel.skip:
            return False
        obj = objects.get(object_id)
        if obj is None:
            # Even if the file has not arrived, a reviewed px1 id names exactly one V1 object path.
            return (isinstance(object_id, str) and bool(_text.IMAGE_ID.fullmatch(object_id))
                    and self.skipped(self.legacy(f"assets/image-store/objects/{object_id[4:6]}/{object_id}.json")))
        if self.skipped(self.legacy(obj["path"])):
            return True
        if not obj.get("valid"):  # no verified blob coordinates, or a loose file, checked above
            return False
        digest, ext = obj["blob_sha256"], obj["ext"]
        blob = blobs.get((digest, ext))
        path = blob["path"] if blob else f"assets/image-store/blobs/{digest[:2]}/{digest}.{ext}"
        return self.skipped(self.legacy(path))

    def picture(self, scope: str, object_id: str | None, objects: Mapping, blobs: Mapping,
                legacy: str) -> tuple[ImageRef | None, str | None]:
        """The image object this V1 object becomes in ``scope``, staged once. When it cannot be,
        ``(None, why)`` (reported): ``why`` is a key of ``MISSING_NOTES`` when the picture is missing,
        so its slot gets an ``unresolved`` placement, or ``None`` when the reviewer skipped it."""
        if self.declined_picture(object_id, objects, blobs):
            return None, None
        obj = objects.get(object_id) if object_id is not None else None
        if obj is None:
            self.unresolved(legacy, "dangling_object", object_id)
            return None, "dangling_object"
        obj_legacy = self.legacy(obj["path"])
        ref = ImageRef(scope, image_id_of(obj["id"]))
        if ref in self.out.pictures:
            return ref, None
        loose = "loose_sha256" in obj
        digest = obj["loose_sha256"] if loose else obj.get("blob_sha256")
        blob = obj if loose else blobs.get((digest, obj.get("ext")))
        if not loose and not (obj.get("valid") and obj.get("blob") == "present" and blob is not None
                              and blob.get("intact") and blob["size"] == obj["size"]):
            self.unresolved(obj_legacy, "image_bytes_unavailable", str(obj.get("blob")))
            return None, "image_bytes_unavailable"
        entry = self.entries.get(blob["path"]) or {}
        if entry.get("sha256") != digest:
            self.unresolved(obj_legacy, "image_bytes_unavailable", "hash_mismatch")
            return None, "image_bytes_unavailable"
        try:
            data = self.out.art_capture.file(blob["path"], self.read)
        except ValueError as error:
            self.unresolved(obj_legacy, "too_large", type(error).__name__)
            return None, "too_large"
        if data.sha256 != digest:  # the reader verified the walk's digest; this is the object's
            self.unresolved(obj_legacy, "image_bytes_unavailable", "hash_mismatch")
            return None, "image_bytes_unavailable"
        formats = self.out.art_capture.formats
        if digest not in formats:
            formats[digest] = decoded_extension(data.read())
        ext = formats[digest]
        displayable = ext is not None and (loose or ext == obj["ext"])
        original = Original(self.archive, scope, blob["path"], digest, data, ref if displayable else None)
        self.out.originals[scope, original.path] = original
        if not displayable:
            self.unresolved(obj_legacy, "unsupported_media")
            return None, "unsupported_media"
        provenance = {"legacy_id": obj_legacy, "v1_blob": self.legacy(blob["path"])}
        if not loose:
            provenance["v1_object"] = obj["id"]
        metadata = {}
        metadata_scope = self.artwork_scopes.get(scope)
        if not loose and metadata_scope:
            from ._scope_art import project_object
            try:
                raw, _ = _text.load_json(self.read(obj["path"]))
            except ValueError:
                raw = None
            if isinstance(raw, dict):
                metadata = project_object(raw, metadata_scope)
        omitted = [name for name, present in (
            ("description", obj.get("has_description") and "description" not in metadata),
            ("sources", obj.get("sources")), ("subjects", obj.get("subjects") and not metadata_scope),
            ("unknown_fields", obj.get("unknown_fields")),
        ) if present]
        report_key = obj_legacy, tuple(omitted)
        if omitted and report_key not in self.metadata_reported:
            self.metadata_reported.add(report_key)
            self.unresolved(obj_legacy, "image_metadata_not_carried", ", ".join(omitted))
        self.out.pictures[ref] = Picture(ref, obj_legacy, data, provenance, metadata, metadata_scope)
        return ref, None

    def world_placement(self, row: Mapping, source: str, pinned: SourceRef, objects: Mapping,
                        blobs: Mapping, *, actor: Actor | None = None) -> tuple[Placing | None, ImageRef | None]:
        legacy = self.legacy_of(row)
        missing = None
        if row.get("status") != "resolved":
            picture = self._object_legacy(objects, row.get("image"))
            if row.get("status") in MISSING_NOTES and picture is not None and self.skipped(picture):
                return None, None  # the reviewer declined the picture: no missing slot either, as in picture()
            self.unresolved(legacy, str(row.get("status")), row.get("image"))
            if row.get("status") not in MISSING_NOTES:  # malformed, or no picture named: nothing to place
                return None, None
            missing = row["status"]  # V1 names a picture that is not here: its slot stays missing (038)
        if row["area"] == "expression":
            if not row.get("live"):
                self.unresolved(legacy, "stale_expression")
                return None, None
            layer = next((layer for layer in self.m["images"].get("expression_layers", ())
                          if layer.get("owner") == row["owner"]), None)
            if layer is None or layer.get("status") != "available":  # 011 left the whole layer unresolved
                self.unresolved(legacy, "expression_layer_unavailable", (layer or {}).get("reason"))
                return None, None
            slot = f"expr.{row.get('outfit')}.{row['name']}"
        elif row["area"] == "record" and row.get("slot") in ("avatar", "gallery"):
            slot = row["name"]
        else:
            self.unresolved(legacy, "slot_unsupported", str(row.get("slot")))
            return None, None
        subject = actor.ref if actor else pinned.unpinned()
        try:
            role = slot_role(slot)
            expected_role = "expression" if row["area"] == "expression" else row["slot"]
            if role != expected_role:
                self.unresolved(legacy, "role_slot_mismatch", slot)
                return None, None
            image = None
            if missing is None:
                image, missing = self.picture(source, row.get("image"), objects, blobs, legacy)
            if image is None and missing is None:
                return None, None
            expression = Expression(row["outfit"], row["name"]) if role == "expression" else None
            if image is None:  # the picture belongs here but is missing: an explicit missing slot (038)
                placement = Placement("unresolved", role, expression=expression,
                                      provenance={"legacy_id": legacy, "note": MISSING_NOTES[missing]})
            else:
                placement = Placement("set", role, image, focus=self.placement_focus(row), expression=expression,
                                      provenance={"legacy_id": legacy})
        except (ImageModelError, ValueError) as error:
            self.unresolved(legacy, "invalid_placement", str(error))
            return None, None
        problem = validate_placement(subject, slot, placement)
        if problem is not None:
            self.unresolved(legacy, problem[0], problem[1])
            return None, None
        if not storable(PlacementRef(subject, slot)):  # a picture called con, say
            self.unresolved(legacy, "unstorable_id", slot)
            return None, None
        need = actor.ref if actor else pinned
        placing = Placing(subject, slot, placement, legacy, (need,) if image is None else (need, image),
                          actor.definition if actor else None)
        self.out.placings.append(placing)
        return placing, image

    def layering(self, campaign: Campaign, layer: Mapping, world_rows: Mapping, actors_by_subject: Mapping,
                 objects: Mapping, blobs: Mapping, by_path: Mapping) -> None:
        if layer["state"] == "inherited":  # inherited art needs no campaign placement
            return
        world = world_rows.get(layer["world_placement"])
        legacy = self.legacy(layer.get("campaign_placement") or layer["world_placement"])
        if world is None or world[0] is None:
            self.unresolved(legacy, "layering_base_not_imported", layer["state"])
            return
        campaign_row = by_path.get(layer.get("campaign_placement"))
        declined = (self.skipped(legacy) if campaign_row is None
                    else self.declined_placement(campaign_row, objects, blobs))
        if declined:
            return
        placing, image = world
        actors = actors_by_subject.get((campaign.v1_id, placing.subject), ())
        if not actors:
            self.unresolved(legacy, "layering_no_actor", layer["state"])
            return
        for actor in actors:
            needs: tuple[object, ...] = (actor.ref,)
            if layer["state"] == "hidden":  # hides the world's art only while that art is what was reviewed
                placement = Placement("hide", provenance={"legacy_id": legacy})
                needs += (placing,)
            elif layer["state"] == "focus_override" and campaign_row is not None and image is None:
                # the world's picture is missing, so there is nothing to re-crop: the actor inherits
                # the world's ``unresolved`` slot, and the campaign's focus is reported, not dropped
                self.unresolved(legacy, "layering_base_unresolved", layer["state"])
                continue
            elif layer["state"] == "focus_override" and campaign_row is not None:
                focus = _focus(campaign_row.get("focus"))
                if focus is None:
                    self.unresolved(legacy, "invalid_placement", "focus")
                    continue
                placement = Placement("adjust", image=image, focus=focus, provenance={"legacy_id": legacy})
                needs += (placing.placement.image, placing)
            elif layer["state"] == "overridden" and campaign_row is not None:
                scope = f"campaign:{campaign.campaign_id}"
                if campaign_row["status"] == "legacy_image_ambiguous":
                    own, missing = None, campaign_row["status"]
                    self.unresolved(legacy, missing, campaign_row["name"])
                else:
                    own, missing = self.picture(scope, campaign_row.get("image"), objects, blobs, legacy)
                if own is None and missing is None:
                    continue
                try:
                    if own is None:
                        # the campaign's own picture is missing: an explicit missing slot, never the
                        # world's picture it replaced (038)
                        placement = Placement("unresolved", placing.placement.role,
                                              expression=placing.placement.expression,
                                              provenance={"legacy_id": legacy, "note": MISSING_NOTES[missing]})
                    else:
                        provenance = {"legacy_id": legacy}
                        if image is not None and placing.placement.role in {"avatar", "gallery"}:
                            provenance["world_original"] = {"base": str(actor.definition), "image": str(image),
                                                            "slot": placing.slot}
                        placement = Placement("set", placing.placement.role, own,
                                              focus=self.placement_focus(campaign_row),
                                              expression=placing.placement.expression, provenance=provenance)
                except ImageModelError as error:
                    self.unresolved(legacy, "invalid_placement", str(error))
                    continue
                if own is not None:
                    needs += (own,)
            else:
                self.unresolved(legacy, f"layering_{layer['state']}")
                continue
            if not storable(PlacementRef(actor.ref, placing.slot)):
                self.unresolved(legacy, "unstorable_id", placing.slot)
                continue
            self.out.placings.append(Placing(actor.ref, placing.slot, placement, legacy, needs, actor.definition))


def map_verified(manifest: Mapping, selection: Selection, read: Callable[[str], bytes], owner: str,
                 *, prior_tracker=None) -> _Mapper:
    """Map selected verified files before assigning destination-specific picture metadata heads."""
    mapper = _Mapper(manifest, selection, read, owner)
    mapper.check_selection()
    mapper.worlds()
    mapper.derive()
    mapper.portrayal_rows()
    mapper.links()
    mapper.not_imported()
    mapper.campaigns()
    from ._authored_records import map_records
    map_records(mapper)
    if selection.standalone:
        from ._standalone import map_standalone
        map_standalone(mapper)
    from ._portrayal_sidecars import map_sidecars as map_portrayals
    map_portrayals(mapper)
    from ._instruction_sources import map_files
    map_files(mapper)
    from .tracker_history_inputs import capture as capture_tracker_history
    mapper.tracker_history_inputs = capture_tracker_history(mapper, prior_tracker=prior_tracker)
    from .scene_sampler_records import capture as capture_sampler_presets
    capture_sampler_presets(mapper, manifest)
    mapper.pictures()
    from ._placement_metadata import map_sidecars
    map_sidecars(mapper)
    from ._scope_art import bundle_art_originals
    bundle_art_originals(mapper)
    if manifest.get("artwork_whole_library") and not selection.skip:
        from ._scope_art import global_originals
        global_originals(mapper)
        if "config.md" in mapper.entries:
            from grimoire.providers.post_images import send_limit
            from grimoire.migrate_v1 import decode_v1_text
            config = _text.parse_frontmatter(decode_v1_text(read("config.md")))[0]
            if not _text.newer_format(config.get("inference_format")) and (
                    "send_images" in config or "send_images_limit" in config):
                mapper.out.post_image_settings = {"send_images": "on" if config.get("send_images") == "on" else "off",
                    "send_images_limit": send_limit("on", config.get("send_images_limit", 3))}
    return mapper


def desired_state(manifest: Mapping, selection: Selection, read: Callable[[str], bytes], owner: str) -> Desired:
    """Map verified files without a destination or any previously imported picture identities."""
    from ._scope_art import map_metadata
    mapper = map_verified(manifest, selection, read, owner)
    map_metadata(mapper, mapper.out.pictures.values())
    return mapper.out


__all__ = ["ACTOR_FAMILIES", "MARKER", "Desired", "ImportRefused", "Selection", "chat_id_of", "desired_state",
           "image_id_of", "revision_of", "storable"]
