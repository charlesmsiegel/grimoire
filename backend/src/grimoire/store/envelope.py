"""Facet-neutral record envelopes and source manifests.

The store reads and writes these documents without interpreting a record's
payload: it never decides whether a record is a character, a PC or an item.
Unknown top-level fields are preserved losslessly in ``extra``. Reference
fields are kept as the exact text written, so an unresolvable or unparsable
reference stays visible instead of being rebound or dropped.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from grimoire.core.identity import (
    AcceptedRef, BookmarkRef, ChatRef, ContinuityRef, HoldingsRef, ImageRef, InstanceRef, KnowledgeRef, PlacementRef, RelationRef, ScopeRef,
    SourceRef, TranscriptRef, TurnRef, WrapUpRef, parse_ref, validate_segment, validate_source_id,
)
from grimoire.core.index import DIRECTED_RELATIONS, SYMMETRIC_RELATIONS

from .errors import InvalidEnvelope
from .jsonfmt import MAX_DEPTH, check_writable, depth_exceeds, freeze, is_etag, thaw

RECORD_FORMAT = "grimoire.record/1"
SOURCE_FORMAT = "grimoire.source/1"
PORTRAYAL_SOURCE_FORMAT = "grimoire.portrayal-source/1"
SCOPE_RECORD_FORMAT = "grimoire.scope-record/1"
KNOWLEDGE_RECORD_FORMAT = "grimoire.knowledge-record/1"
ASSET_RECORD_FORMAT = "grimoire.asset-record/1"
SCHEMA_MAX = 128

_RECORD_FIELDS = frozenset({"format", "address", "payload", "name", "owner", "derived_from", "base",
                            "base_etag", "previous"})
_INSTANCE_ONLY = ("derived_from", "base", "base_etag")
_SOURCE_FIELDS = frozenset({"format", "source", "owner", "title", "heads", "links", "previous"})
_LINK_FIELDS = frozenset({"subject", "relation", "object"})
_SCOPE_RECORD_FIELDS = frozenset({"format", "address", "schema", "owner", "payload", "previous"})
_KNOWLEDGE_RECORD_FIELDS = frozenset({"format", "address", "schema", "owner", "payload", "previous"})
_ASSET_RECORD_FIELDS = _SCOPE_RECORD_FIELDS
RELATIONS = SYMMETRIC_RELATIONS | DIRECTED_RELATIONS

Address = SourceRef | InstanceRef


class EnvelopeError(ValueError):
    """A stored document is not a readable envelope; ``code`` is the load problem code."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


def _empty() -> Mapping[str, object]:
    return MappingProxyType({})


def _frozen_extra(extra: object, known: frozenset[str]) -> Mapping[str, object]:
    if not isinstance(extra, Mapping) or not all(type(key) is str for key in extra):
        raise InvalidEnvelope("extra must be a mapping with text keys")
    clash = sorted(set(extra) & known)
    if clash:
        raise InvalidEnvelope(f"extra may not contain envelope fields: {clash}")
    return _freeze(extra)  # type: ignore[return-value]


def _freeze(value: object) -> object:
    """A payload or top-level field sits one level inside its document."""
    if depth_exceeds(value, MAX_DEPTH - 1):
        raise InvalidEnvelope(f"nested more than {MAX_DEPTH - 1} levels deep")
    return freeze(value)  # type: ignore[return-value]


def _optional_text(value: object, label: str, *, nonempty: bool = False) -> None:
    if value is not None and (type(value) is not str or (nonempty and not value.strip())):
        raise InvalidEnvelope(f"{label} must be {'nonempty ' if nonempty else ''}text")


def _schema(value: object) -> None:
    """Opaque schema metadata follows one policy across the scoped record families."""
    if type(value) is not str or not value.strip() or len(value) > SCHEMA_MAX:
        raise InvalidEnvelope(f"schema must be nonempty text of at most {SCHEMA_MAX} characters")


@dataclass(frozen=True)
class RecordEnvelope:
    """One definition revision (pinned ``SourceRef``) or campaign instance (``InstanceRef``)."""

    address: Address
    payload: object = None
    name: str | None = None
    owner: str | None = None
    derived_from: str | None = None
    base: str | None = None
    base_etag: str | None = None
    extra: Mapping[str, object] = field(default_factory=_empty)

    def __post_init__(self) -> None:
        if isinstance(self.address, SourceRef):
            if not self.address.pinned:
                raise InvalidEnvelope(f"a definition record is one pinned revision, not {self.address}")
            present = [label for label in _INSTANCE_ONLY if getattr(self, label) is not None]
            if present:
                raise InvalidEnvelope(f"only campaign instances carry {present}")
        elif not isinstance(self.address, InstanceRef):
            raise InvalidEnvelope("address must be a SourceRef or InstanceRef")
        for label in ("derived_from", "base"):  # accept refs, keep text
            value = getattr(self, label)
            if isinstance(value, SourceRef):
                object.__setattr__(self, label, str(value))
        _optional_text(self.name, "name")
        _optional_text(self.owner, "owner", nonempty=True)
        for label in ("derived_from", "base", "base_etag"):
            _optional_text(getattr(self, label), label)
        if self.base_etag is not None and self.base is None:
            raise InvalidEnvelope("base_etag needs a base")
        object.__setattr__(self, "payload", _freeze(self.payload))
        object.__setattr__(self, "extra", _frozen_extra(self.extra, _RECORD_FIELDS))

    @property
    def is_definition(self) -> bool:
        return isinstance(self.address, SourceRef)

    def check_writable(self) -> None:
        """What only a write must prove: references parse and values read back."""
        if self.derived_from is not None:
            _parse_source_ref(self.derived_from, "derived_from")
        if self.base is not None and not _parse_source_ref(self.base, "base").pinned:
            raise InvalidEnvelope(f"base must be a pinned revision: {self.base}")
        if self.base_etag is not None and not is_etag(self.base_etag):
            raise InvalidEnvelope("base_etag must be 'sha256:' and 64 lowercase hex digits")
        check_writable(self.payload)
        check_writable(self.extra)


def _parse_source_ref(text: str, label: str) -> SourceRef:
    try:
        return SourceRef.parse(text)
    except ValueError as error:
        raise InvalidEnvelope(f"{label}: {error}") from None


ScopeAddress = (ScopeRef | ChatRef | RelationRef | AcceptedRef | WrapUpRef | HoldingsRef | TranscriptRef | TurnRef
                | BookmarkRef | ContinuityRef)
_SCOPE_ADDRESSES = (ScopeRef, ChatRef, RelationRef, AcceptedRef, WrapUpRef, HoldingsRef, TranscriptRef, TurnRef,
                    BookmarkRef, ContinuityRef)


@dataclass(frozen=True)
class ScopeRecord:
    """A campaign-scoped record with an opaque payload: the play scope (``ScopeRef``), a chat
    (``ChatRef``, 107), a relation (``RelationRef``, 017), an accepted event (``AcceptedRef``, 021), a
    scene wrap-up (``WrapUpRef``, 021), one holder's holdings (``HoldingsRef``, 023), one page of a
    chat's transcript (``TranscriptRef``, 036; create-only), one played chat turn (``TurnRef``, 035) or one
    bookmark on a chat's turn (``BookmarkRef``), or an immutable continuity archive/declaration
    (``ContinuityRef``).

    The envelope owns the address and the payload's schema id; the store never
    interprets either payload. Unknown top-level fields are preserved in ``extra``.
    """

    address: ScopeAddress
    schema: str
    payload: object = None
    owner: str | None = None
    extra: Mapping[str, object] = field(default_factory=_empty)

    def __post_init__(self) -> None:
        if not isinstance(self.address, _SCOPE_ADDRESSES):
            raise InvalidEnvelope("a scope record's address must be a ScopeRef, ChatRef, RelationRef, AcceptedRef, "
                                  "WrapUpRef, HoldingsRef, TranscriptRef, TurnRef, BookmarkRef or ContinuityRef")
        _schema(self.schema)
        _optional_text(self.owner, "owner", nonempty=True)
        object.__setattr__(self, "payload", _freeze(self.payload))
        object.__setattr__(self, "extra", _frozen_extra(self.extra, _SCOPE_RECORD_FIELDS))

    def check_writable(self) -> None:
        check_writable(self.payload)
        check_writable(self.extra)


AssetAddress = ImageRef | PlacementRef


@dataclass(frozen=True)
class AssetRecord:
    """An image object (``ImageRef``) or placement (``PlacementRef``) record with an opaque payload.

    Like ``ScopeRecord``: the envelope owns the address and the payload's schema id, and the store
    never interprets the payload. Image records are create-only. Unknown top-level fields are
    preserved in ``extra``.
    """

    address: AssetAddress
    schema: str
    payload: object = None
    owner: str | None = None
    extra: Mapping[str, object] = field(default_factory=_empty)

    def __post_init__(self) -> None:
        if not isinstance(self.address, (ImageRef, PlacementRef)):
            raise InvalidEnvelope("an asset record's address must be an ImageRef or PlacementRef")
        _schema(self.schema)
        _optional_text(self.owner, "owner", nonempty=True)
        object.__setattr__(self, "payload", _freeze(self.payload))
        object.__setattr__(self, "extra", _frozen_extra(self.extra, _ASSET_RECORD_FIELDS))

    @property
    def is_image(self) -> bool:
        return isinstance(self.address, ImageRef)

    def check_writable(self) -> None:
        check_writable(self.payload)
        check_writable(self.extra)


@dataclass(frozen=True)
class KnowledgeRecord:
    """One create-only event/evidence record or knowledge-log batch (020), with an opaque payload.

    The store never interprets the payload (``grimoire.evidence`` does) and never replaces the
    file: ``previous`` is always ``null``. Unknown top-level fields are preserved in ``extra``.
    """

    address: KnowledgeRef
    schema: str
    payload: object = None
    owner: str | None = None
    extra: Mapping[str, object] = field(default_factory=_empty)

    def __post_init__(self) -> None:
        if not isinstance(self.address, KnowledgeRef):
            raise InvalidEnvelope("a knowledge record's address must be a KnowledgeRef")
        _schema(self.schema)
        _optional_text(self.owner, "owner", nonempty=True)
        object.__setattr__(self, "payload", _freeze(self.payload))
        object.__setattr__(self, "extra", _frozen_extra(self.extra, _KNOWLEDGE_RECORD_FIELDS))

    def check_writable(self) -> None:
        check_writable(self.payload)
        check_writable(self.extra)


@dataclass(frozen=True)
class LinkSpec:
    """A link as a manifest states it; ``declared_by`` is the manifest's own source."""

    subject: str
    relation: str
    object: str
    extra: Mapping[str, object] = field(default_factory=_empty)

    def __post_init__(self) -> None:
        for label in ("subject", "relation", "object"):
            value = getattr(self, label)
            if isinstance(value, SourceRef):
                object.__setattr__(self, label, str(value))
            elif type(getattr(self, label)) is not str:
                raise InvalidEnvelope(f"link {label} must be text")
        object.__setattr__(self, "extra", _frozen_extra(self.extra, _LINK_FIELDS))


@dataclass(frozen=True)
class SourceManifest:
    """A source's owner, declared heads and links. Heads are keyed ``<kind>/<entity_id>``."""

    source: str
    owner: str
    title: str | None = None
    heads: Mapping[str, str] = field(default_factory=_empty)
    links: tuple[LinkSpec, ...] = ()
    extra: Mapping[str, object] = field(default_factory=_empty)

    def __post_init__(self) -> None:
        try:
            validate_source_id(self.source)
        except ValueError as error:
            raise InvalidEnvelope(str(error)) from None
        _optional_text(self.owner, "owner", nonempty=True)
        if self.owner is None:
            raise InvalidEnvelope("a source needs an owner")
        _optional_text(self.title, "title")
        if not isinstance(self.heads, Mapping) or not all(
                type(key) is str and type(value) is str for key, value in self.heads.items()):
            raise InvalidEnvelope("heads must map '<kind>/<entity_id>' text to revision text")
        object.__setattr__(self, "heads", MappingProxyType(dict(self.heads)))
        object.__setattr__(self, "links", tuple(self.links))
        if not all(isinstance(link, LinkSpec) for link in self.links):
            raise InvalidEnvelope("links must be LinkSpec values")
        object.__setattr__(self, "extra", _frozen_extra(self.extra, _SOURCE_FIELDS))

    def head_refs(self) -> dict[SourceRef, str]:
        """Heads as unpinned refs of this source; raises ``ValueError`` for a bad key."""
        heads = {}
        for key, revision in self.heads.items():
            kind, separator, entity_id = key.partition("/")
            if not separator:
                raise ValueError(f"head key must be '<kind>/<entity_id>': {key!r}")
            validate_segment(revision, "head revision")
            heads[SourceRef(self.source, kind, entity_id)] = revision
        return heads

    def check_writable(self) -> None:
        try:
            self.head_refs()
        except ValueError as error:
            raise InvalidEnvelope(str(error)) from None
        for link in self.links:
            problem = link_problem(link, self.source)
            if problem is not None:
                raise InvalidEnvelope(problem[1])
            check_writable(link.extra)
        check_writable(self.extra)


def link_problem(link: LinkSpec, declared_by: str) -> tuple[str, str] | None:
    """``(code, detail)`` when a link is unusable: ``ownership`` or ``bad_link``."""
    if "declared_by" in link.extra:
        return "ownership", "a link may not name its declarer; it is the manifest's own source"
    try:
        subject, obj = SourceRef.parse(link.subject), SourceRef.parse(link.object)
    except ValueError as error:
        return "bad_link", f"unparsable link endpoint: {error}"
    if subject.source != declared_by:
        return "ownership", f"{declared_by} may only declare links whose subject is its own: {subject}"
    if link.relation not in RELATIONS:
        return "bad_link", f"unknown relation {link.relation!r}"
    if subject.entity_key == obj.entity_key:
        return "bad_link", f"a definition cannot be linked to itself: {subject}"
    if link.relation in DIRECTED_RELATIONS and not (subject.pinned and obj.pinned):
        return "bad_link", f"{link.relation} must pin both revisions"
    return None


# -- documents ---------------------------------------------------------------

def record_document(envelope: RecordEnvelope, previous: str | None) -> dict[str, object]:
    document: dict[str, object] = dict(thaw(envelope.extra))  # type: ignore[arg-type]
    document.update(format=RECORD_FORMAT, address=str(envelope.address), payload=thaw(envelope.payload),
                    previous=previous)
    for label in ("name", "owner", "derived_from", "base", "base_etag"):
        value = getattr(envelope, label)
        if value is not None:
            document[label] = value
    return document


def scope_record_document(record: ScopeRecord, previous: str | None) -> dict[str, object]:
    document: dict[str, object] = dict(thaw(record.extra))  # type: ignore[arg-type]
    document.update(format=SCOPE_RECORD_FORMAT, address=str(record.address), schema=record.schema,
                    payload=thaw(record.payload), previous=previous)
    if record.owner is not None:
        document["owner"] = record.owner
    return document


def knowledge_record_document(record: KnowledgeRecord) -> dict[str, object]:
    document: dict[str, object] = dict(thaw(record.extra))  # type: ignore[arg-type]
    document.update(format=KNOWLEDGE_RECORD_FORMAT, address=str(record.address), schema=record.schema,
                    payload=thaw(record.payload), previous=None)
    if record.owner is not None:
        document["owner"] = record.owner
    return document


def asset_record_document(record: AssetRecord, previous: str | None) -> dict[str, object]:
    document: dict[str, object] = dict(thaw(record.extra))  # type: ignore[arg-type]
    document.update(format=ASSET_RECORD_FORMAT, address=str(record.address), schema=record.schema,
                    payload=thaw(record.payload), previous=previous)
    if record.owner is not None:
        document["owner"] = record.owner
    return document


def source_document(manifest: SourceManifest, previous: str | None) -> dict[str, object]:
    document: dict[str, object] = dict(thaw(manifest.extra))  # type: ignore[arg-type]
    document.update(
        format=_source_format(manifest.source, manifest.extra), source=manifest.source, owner=manifest.owner, heads=dict(manifest.heads),
        links=[{**thaw(link.extra), "subject": link.subject, "relation": link.relation,  # type: ignore[dict-item]
                "object": link.object} for link in manifest.links],
        previous=previous)
    if manifest.title is not None:
        document["title"] = manifest.title
    return document


def _format(document: Mapping[str, object], expected: str) -> None:
    value = document.get("format")
    if type(value) is not str:
        raise EnvelopeError("malformed", "missing format")
    if value != expected:
        raise EnvelopeError("unsupported_format", f"format {value!r} is not {expected!r}")


def _previous(document: Mapping[str, object]) -> str | None:
    previous = document.get("previous")
    if previous is not None and not is_etag(previous):
        raise EnvelopeError("malformed", "previous must be null or an etag")
    return previous


def parse_record(document: Mapping[str, object]) -> tuple[RecordEnvelope, str | None]:
    _format(document, RECORD_FORMAT)
    address_text = document.get("address")
    try:
        address = parse_ref(address_text)
    except ValueError as error:
        raise EnvelopeError("malformed", f"address: {error}") from None
    if not isinstance(address, (SourceRef, InstanceRef)):
        raise EnvelopeError("malformed", "a legacy V1 id is not a record address")
    if "payload" not in document:
        raise EnvelopeError("malformed", "missing payload")
    fields = {label: document[label] for label in ("name", "owner", "derived_from", "base", "base_etag")
              if label in document}
    extra = {key: value for key, value in document.items() if key not in _RECORD_FIELDS}
    try:
        envelope = RecordEnvelope(address, document["payload"], extra=extra, **fields)  # type: ignore[arg-type]
    except InvalidEnvelope as error:
        raise EnvelopeError("malformed", str(error)) from None
    return envelope, _previous(document)


def _source_format(source: object, fields: Mapping) -> str:
    # Earlier clients must exclude the entire source, even when given a private field's exact pin.
    if isinstance(source, str) and source.startswith("guidance:") and "portrayal" in fields:
        return PORTRAYAL_SOURCE_FORMAT
    return SOURCE_FORMAT


def parse_source(document: Mapping[str, object]) -> tuple[SourceManifest, str | None]:
    _format(document, _source_format(document.get("source"), document))
    raw_links = document.get("links", ())
    if not isinstance(raw_links, (list, tuple)):
        raise EnvelopeError("malformed", "links must be an array")
    links = []
    for raw in raw_links:
        if not isinstance(raw, Mapping) or not all(type(raw.get(key)) is str for key in _LINK_FIELDS):
            raise EnvelopeError("malformed", "a link needs text subject, relation and object")
        links.append(LinkSpec(raw["subject"], raw["relation"], raw["object"],
                              extra={key: value for key, value in raw.items() if key not in _LINK_FIELDS}))
    heads = document.get("heads", {})
    if not isinstance(heads, Mapping):
        raise EnvelopeError("malformed", "heads must be an object")
    try:
        manifest = SourceManifest(
            document.get("source"), document.get("owner"), document.get("title"), heads,  # type: ignore[arg-type]
            tuple(links), extra={key: value for key, value in document.items() if key not in _SOURCE_FIELDS})
    except InvalidEnvelope as error:
        raise EnvelopeError("malformed", str(error)) from None
    return manifest, _previous(document)


def parse_scope_record(document: Mapping[str, object]) -> tuple[ScopeRecord, str | None]:
    _format(document, SCOPE_RECORD_FORMAT)
    text = document.get("address")
    address = _scope_address(text)
    if "payload" not in document:
        raise EnvelopeError("malformed", "missing payload")
    extra = {key: value for key, value in document.items() if key not in _SCOPE_RECORD_FIELDS}
    try:
        record = ScopeRecord(address, document.get("schema"), document["payload"],  # type: ignore[arg-type]
                             owner=document.get("owner"), extra=extra)  # type: ignore[arg-type]
    except InvalidEnvelope as error:
        raise EnvelopeError("malformed", str(error)) from None
    return record, _previous(document)


def _scope_address(text: object) -> ScopeAddress:
    """The family named by the address's exact form; the seven grammars are disjoint.

    A non-text address is reported by its type only, never its value; a text address keeps the family's
    own reason (which may quote up to 200 characters of it), as before 023.
    """
    if not isinstance(text, str):
        raise EnvelopeError("malformed", f"address: a reference must be text, not {type(text).__name__}")
    family: (type[ScopeRef] | type[ChatRef] | type[RelationRef] | type[AcceptedRef] | type[WrapUpRef]
             | type[HoldingsRef] | type[TranscriptRef] | type[TurnRef] | type[BookmarkRef] | type[ContinuityRef])
    if text.endswith("#holdings"):
        family = HoldingsRef
    elif "#transcript/" in text:
        family = TranscriptRef
    elif "#relation/" in text:
        family = RelationRef
    elif "#accepted/" in text:
        family = AcceptedRef
    elif "#wrapup/" in text:
        family = WrapUpRef
    elif "#turn/" in text:
        family = TurnRef
    elif "#continuity/" in text:
        family = ContinuityRef
    elif "#bookmark/" in text:
        family = BookmarkRef
    elif "#" in text:
        family = ChatRef
    else:
        family = ScopeRef
    try:
        return family.parse(text)
    except ValueError as error:
        raise EnvelopeError("malformed", f"address: {str(error)[:200]}") from None


def parse_knowledge_record(document: Mapping[str, object]) -> tuple[KnowledgeRecord, None]:
    """A knowledge record; its ``previous`` must be ``null`` (create-only). Details never echo values."""
    _format(document, KNOWLEDGE_RECORD_FORMAT)
    try:
        address = KnowledgeRef.parse(document.get("address"))
    except ValueError:
        raise EnvelopeError("malformed", "address is not a knowledge record reference") from None
    if "payload" not in document:
        raise EnvelopeError("malformed", "missing payload")
    if document.get("previous") is not None:
        raise EnvelopeError("malformed", "a knowledge record is create-only; previous must be null")
    extra = {key: value for key, value in document.items() if key not in _KNOWLEDGE_RECORD_FIELDS}
    try:
        record = KnowledgeRecord(address, document.get("schema"), document["payload"],  # type: ignore[arg-type]
                                 owner=document.get("owner"), extra=extra)  # type: ignore[arg-type]
    except InvalidEnvelope as error:
        raise EnvelopeError("malformed", str(error)) from None
    return record, None


def parse_asset_record(document: Mapping[str, object]) -> tuple[AssetRecord, str | None]:
    _format(document, ASSET_RECORD_FORMAT)
    text = document.get("address")
    address: AssetAddress
    try:
        if isinstance(text, str) and "#placement/" in text:
            address = PlacementRef.parse(text)
        else:
            address = ImageRef.parse(text)
    except ValueError as error:
        raise EnvelopeError("malformed", f"address: {error}") from None
    if "payload" not in document:
        raise EnvelopeError("malformed", "missing payload")
    extra = {key: value for key, value in document.items() if key not in _ASSET_RECORD_FIELDS}
    try:
        record = AssetRecord(address, document.get("schema"), document["payload"],  # type: ignore[arg-type]
                             owner=document.get("owner"), extra=extra)  # type: ignore[arg-type]
    except InvalidEnvelope as error:
        raise EnvelopeError("malformed", str(error)) from None
    return record, _previous(document)
