"""Typed V1 source evidence. Neither a historical appearance nor a line grants a play binding."""
from __future__ import annotations

from grimoire.scene_responses.schemas import base_schema

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields

from grimoire.core.identity import ChatRef, LegacyId, SourceRef, TranscriptRef
from grimoire.core.json_value import JsonObject, thaw
from grimoire.transcripts.model import MAX_POSTS_PER_PAGE, opaque

RECOVERED_CHAT_SCHEMA = "grimoire.v1-recovered-chat/1"
HISTORY_PAGE_SCHEMA = "grimoire.v1-history-page/1"
_DIGEST = re.compile("[a-f0-9]{64}")
_REASON = re.compile("[a-z][a-z0-9_]{0,95}")


def chat_id_of(campaign_legacy_id: str, scene_identity: str) -> str:
    """The canonical V2 owner for one identified scene of an imported V1 campaign."""
    coordinate = f"{campaign_legacy_id}#{scene_identity}".encode("utf-8")
    return "v1-" + hashlib.sha256(coordinate).hexdigest()[:16]


def file_chat_id(legacy_id: str) -> str:
    """Stable owner for a physical scene file when an identity has more than one claimant."""
    return "file-" + hashlib.sha256(legacy_id.encode("utf-8")).hexdigest()[:48]


def _text(value: object, name: str, *, optional: bool = False) -> None:
    if optional and value is None:
        return
    if type(value) is not str:
        raise ValueError(f"{name} must be text")


def _digest(value: object) -> None:
    if type(value) is not str or not _DIGEST.fullmatch(value):
        raise ValueError("invalid original SHA-256 digest")


def _nonnegative(value: object, name: str) -> None:
    if type(value) is not int or value < 0:
        raise ValueError(f"{name} must be a nonnegative integer")


def _reason(value: object, label: str) -> None:
    if type(value) is not str or not _REASON.fullmatch(value):
        raise ValueError(f"invalid {label} reason")


def _object(raw: object, keys: set[str]) -> dict:
    if not isinstance(raw, Mapping) or set(raw) != keys:
        raise ValueError("historical record has missing or unexpected fields")
    return dict(raw)


def _fields(cls) -> set[str]:
    return {f.name for f in fields(cls)}


def _array(value: object, label: str) -> tuple:
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{label} must be an array")
    return tuple(value)


@dataclass(frozen=True, slots=True)
class HistorySource:
    archive_id: str
    campaign: str
    path: str
    sha256: str
    size: int
    scene_id: str | None

    def __post_init__(self) -> None:
        LegacyId(self.archive_id, self.path)
        parts = self.path.split("/")
        if (len(parts) != 4 or parts[:3] != ["campaigns", self.campaign, "scenes"]
                or not parts[3].endswith(".md") or parts[3] == ".md"
                or re.search(r"[\\:\x00-\x1f]", self.path)):
            raise ValueError("invalid V1 scene path or campaign")
        _digest(self.sha256)
        _nonnegative(self.size, "source size")
        _text(self.scene_id, "V1 scene identity", optional=True)

    def original_ref(self, ref: ChatRef) -> SourceRef:
        # Different physical files claiming one scene identity, and different destination
        # campaigns importing the same archive, cannot share or replace one attachment.
        coordinate = json.dumps([str(ref), self.path, self.sha256], separators=(",", ":")).encode()
        key = hashlib.sha256(coordinate).hexdigest()[:32]
        return SourceRef(f"import:{self.archive_id}", "scene-file", "f-" + key, "r1")


@dataclass(frozen=True, slots=True)
class Presence:
    start: int
    end: int | None

    def __post_init__(self) -> None:
        _nonnegative(self.start, "presence start")
        if self.end is not None:
            _nonnegative(self.end, "presence end")
            if self.end < self.start:
                raise ValueError("presence ends before it starts")


@dataclass(frozen=True, slots=True)
class HistoricalAppearance:
    ref: str
    role: str | None
    version: str | None
    base_sha256: str | None
    member: bool
    presence: tuple[Presence, ...]
    availability: str

    def __post_init__(self) -> None:
        _text(self.ref, "V1 appearance reference")
        _text(self.role, "V1 appearance role", optional=True)
        _text(self.version, "V1 appearance version", optional=True)
        _text(self.base_sha256, "recorded V1 base", optional=True)
        # A missing or historically malformed base is evidence, not a verified content pin.
        _reason(self.availability, "appearance availability")
        intervals = _array(self.presence, "presence")
        if type(self.member) is not bool or not all(isinstance(v, Presence) for v in intervals):
            raise ValueError("invalid historical membership or presence")
        object.__setattr__(self, "presence", intervals)


@dataclass(frozen=True, slots=True)
class RecoveredChat:
    ref: ChatRef
    label: str
    source: HistorySource
    appearances: tuple[HistoricalAppearance, ...]
    status: str
    # The future-play reader owns and validates this explicit decision before any play.
    future: JsonObject | None = None
    page_count: int = 0
    first_page: int = 1

    def __post_init__(self) -> None:
        if not isinstance(self.ref, ChatRef) or not isinstance(self.source, HistorySource):
            raise ValueError("history requires a chat and a V1 source")
        _text(self.label, "chat label")
        _nonnegative(self.page_count, "transcript page count")
        if type(self.first_page) is not int or not 1 <= self.first_page < 10**10:
            raise ValueError("invalid first transcript page number")
        if self.first_page + self.page_count > 10**10:
            raise ValueError("history exceeds the native transcript page range")
        _reason(self.status, "history")
        cast = _array(self.appearances, "appearances")
        if not all(isinstance(a, HistoricalAppearance) for a in cast) or len({a.ref for a in cast}) != len(cast):
            raise ValueError("invalid or repeated historical appearance")
        object.__setattr__(self, "appearances", cast)
        if self.future is not None:
            object.__setattr__(self, "future", opaque(self.future, "future decision"))


@dataclass(frozen=True, slots=True)
class HistoricalPost:
    ordinal: int
    original_id: str | None
    label: str
    role: str
    kind: str
    text: str
    excluded: bool = False
    stamp: str | None = None

    def __post_init__(self) -> None:
        _nonnegative(self.ordinal, "original post ordinal")
        _text(self.label, "original speaker")
        _text(self.original_id, "original post ID", optional=True)
        _text(self.stamp, "original speaker stamp", optional=True)
        _text(self.text, "historical text")
        if self.role not in ("user", "assistant", "system", "character", "narrator", "unresolved"):
            raise ValueError("invalid historical speaker role")
        if self.kind not in ("text", "transition", "roll", "note", "comment") or type(self.excluded) is not bool:
            raise ValueError("invalid historical line kind or exclusion")


@dataclass(frozen=True, slots=True)
class HistoryPage:
    ref: TranscriptRef
    source_sha256: str
    posts: tuple[HistoricalPost, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.ref, TranscriptRef):
            raise ValueError("historical page must have a transcript address")
        _digest(self.source_sha256)
        posts = _array(self.posts, "posts")
        if not 1 <= len(posts) <= MAX_POSTS_PER_PAGE or not all(isinstance(p, HistoricalPost) for p in posts):
            raise ValueError("invalid historical page contents")
        if any(p.ordinal != posts[0].ordinal + i for i, p in enumerate(posts)):
            raise ValueError("historical post ordinals must be consecutive")
        object.__setattr__(self, "posts", posts)


def recovered_chat_to_payload(chat: RecoveredChat) -> dict:
    return {"label": chat.label, "source": asdict(chat.source), "original": str(chat.source.original_ref(chat.ref)),
            "appearances": [asdict(a) for a in chat.appearances], "status": chat.status,
            "future": thaw(chat.future), "page_count": chat.page_count, "first_page": chat.first_page}


def recovered_chat_from_payload(ref: ChatRef, schema: object, payload: object) -> RecoveredChat:
    if base_schema(schema) != RECOVERED_CHAT_SCHEMA:
        raise ValueError("unsupported recovered chat schema")
    row = _object(payload, {"label", "source", "original", "appearances", "status", "future", "page_count", "first_page"})
    source = HistorySource(**_object(row["source"], _fields(HistorySource)))
    if row["original"] != str(source.original_ref(ref)):
        raise ValueError("original-file pin does not belong to this chat")
    appearances = []
    for item in _array(row["appearances"], "appearances"):
        data = _object(item, _fields(HistoricalAppearance))
        data["presence"] = tuple(Presence(**_object(v, _fields(Presence))) for v in _array(data["presence"], "presence"))
        appearances.append(HistoricalAppearance(**data))
    return RecoveredChat(ref, row["label"], source, tuple(appearances),
                         row["status"], row["future"], row["page_count"], row["first_page"])


def history_page_to_payload(page: HistoryPage) -> dict:
    return {"source_sha256": page.source_sha256, "audience": "unknown", "posts": [asdict(p) for p in page.posts]}


def history_page_from_payload(ref: TranscriptRef, schema: object, payload: object) -> HistoryPage:
    if schema != HISTORY_PAGE_SCHEMA:
        raise ValueError("unsupported historical page schema")
    row = _object(payload, {"source_sha256", "audience", "posts"})
    if row["audience"] != "unknown":
        raise ValueError("a V1 source cannot establish an actor audience")
    posts = tuple(HistoricalPost(**_object(p, _fields(HistoricalPost))) for p in _array(row["posts"], "posts"))
    return HistoryPage(ref, row["source_sha256"], posts)


def page_set_gap(history, refs):
    """Identify the first missing or surplus physical page without expanding a claimed page range."""
    limit = history.first_page - 1 + history.page_count
    seq = 0
    for seq, ref in enumerate(sorted(refs, key=lambda r: r.seq), 1):
        if ref.seq != seq or seq > limit:
            return TranscriptRef(history.ref.campaign_id, history.ref.chat_id, seq)
    if seq != limit:
        return TranscriptRef(history.ref.campaign_id, history.ref.chat_id, seq + 1)
    return None


def verified_page(history, owner, ref, page, next_ordinal):
    """Check the immutable legacy prefix or return a native page in the verified post sequence."""
    if page.address != ref or page.owner != owner:
        raise ValueError("historical page owner or address differs")
    if ref.seq < history.first_page:
        from grimoire.transcripts import page_from_payload
        old = page_from_payload(ref, page.schema, page.payload)
        if (old.origin.get("sha256") != history.source.sha256 or
                old.origin.get("legacy_id") != str(LegacyId(history.source.archive_id, history.source.path))):
            raise ValueError("legacy transcript page provenance differs")
        return None
    posts = history_page_from_payload(ref, page.schema, page.payload)
    if posts.source_sha256 != history.source.sha256 or posts.posts[0].ordinal != next_ordinal:
        raise ValueError("historical page provenance or ordering differs")
    return posts
