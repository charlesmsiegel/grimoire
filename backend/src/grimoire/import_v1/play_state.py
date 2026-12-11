"""The standing state V1 carried for one campaign actor between scenes (``state.md``).

V1 rewrote this prose snapshot at each end-of-scene save and showed it to the model for every
present NPC. Here it stays what it was, carried prose and not evidence: the owner reads and edits
it, a speaking NPC receives only its own, and the director receives the on-stage NPCs' under the
audience rule in ``director_states``. Nothing in this module calls a provider.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from grimoire.core import DIRECTOR
from grimoire.core.authority import AuthorityError
from grimoire.core.identity import InstanceRef
from grimoire.migrate_v1 import parse_frontmatter
from grimoire.store import StoreError
from grimoire.textapi.errors import ApiRefused

from .portrayal_sidecars import FieldEvidence, _encoded, _stage_setting, _state

_HEADERS = {"current state": "current_state", "knows": "knows", "suspects": "suspects"}
_FIELDS = ("current_state", "knows", "suspects")
SECTION_CHARS = 1500
DIRECTOR_CHARS = 6000
_FAILURES = (ApiRefused, AuthorityError, KeyError, TypeError, ValueError, StoreError, OSError)


def _header(line):
    stripped = line.strip()
    if stripped.startswith("## "):
        return _HEADERS.get(stripped[3:].strip().lower())
    return None


def parse_body(body):
    """0.2.1 ``playstate.parse_body``: structured only when the first non-empty line is a known header."""
    fields = dict.fromkeys(_FIELDS, "")
    lines = body.splitlines()
    first = next((line for line in lines if line.strip()), "")
    if _header(first) is None:
        fields["current_state"] = body.strip()
        return fields
    current, buffer = None, []
    for line in lines:
        head = _header(line)
        if head is None:
            buffer.append(line)
            continue
        if current is not None:
            fields[current] = "\n".join(buffer).strip()
        current, buffer = head, []
    if current is not None:
        fields[current] = "\n".join(buffer).strip()
    return fields


@dataclass(frozen=True)
class Sections:
    current_state: str = ""
    knows: str = ""
    suspects: str = ""
    use_in_play: bool = True
    updated: str = ""

    @property
    def blank(self):
        return not (self.current_state or self.knows or self.suspects)

    @property
    def stored(self):
        return {"current_state": self.current_state, "knows": self.knows, "suspects": self.suspects,
                "use_in_play": self.use_in_play}


def read_original(raw):
    """The sections of V1's file as its reader saw them, or ``None`` when the bytes are not UTF-8."""
    if raw is None:
        return Sections()
    try:
        text = raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    except UnicodeDecodeError:
        return None
    meta, body = parse_frontmatter(text)
    updated = meta.get("updated", "")
    return Sections(**parse_body(body), updated=updated if isinstance(updated, str) else "")


def _authored(setting):
    if (not isinstance(setting, Mapping) or set(setting) != {*_FIELDS, "use_in_play"}
            or not all(isinstance(setting[key], str) for key in _FIELDS)
            or not isinstance(setting["use_in_play"], bool)):
        raise ValueError("Unrecognised stored play state.")
    return Sections(**setting)


def _clip(text):
    text = text.strip()
    return text if len(text) <= SECTION_CHARS else text[:SECTION_CHARS - 1].rstrip() + "…"


def render_speaker(sections):
    parts = [f"{label} {_clip(value)}" for label, value in (
        ("Current state:", sections.current_state), ("What you know:", sections.knows),
        ("What you suspect:", sections.suspects)) if value.strip()]
    return "\n\n".join(["# Your state carried from earlier scenes", *parts]) if parts else ""


def render_director(name, sections, *, suspicions):
    """One actor's entry in V1's line shape. ``suspicions`` is false whenever a player may be present."""
    lines = [f"{name}: {_clip(sections.current_state)}".rstrip()]
    if sections.knows.strip():
        lines.append("  Knows: " + _clip(sections.knows))
    if suspicions and sections.suspects.strip():
        lines.append("  Suspects: " + _clip(sections.suspects))
    return "\n".join(lines) if len(lines) > 1 or sections.current_state.strip() else ""


def fit_director(entries, max_tokens, count, max_chars=DIRECTOR_CHARS):
    """Whole entries in order while the complete block fits both limits; the first misfit ends the block."""
    kept = []
    for entry in entries:
        block = "Character state:\n" + "\n".join((*kept, entry))
        if len(block) > max_chars or count(block) > max_tokens:
            break
        kept.append(entry)
    return ("Character state:\n" + "\n".join(kept), tuple(kept)) if kept else ("", ())


def _located(store, owner, campaign, actor, evidence):
    from .campaign_dossiers import _character, _roster

    if not isinstance(actor, InstanceRef) or actor.campaign_id != campaign:
        raise ValueError("Choose a character from this campaign.")
    archive, folder, actors = _roster(store, owner, campaign, evidence, bases=("characters/", "pcs/"))
    row = actors[actor]
    coord, name = _character(store, owner, campaign, actor, row, archive, folder, evidence, field="state")
    return coord, name, row["v1_ref"].split("/")[0]


def _read(store, owner, coord, evidence):
    source, data, raw, _ = _state(store, coord, owner, evidence)
    original = read_original(raw)
    if data is not None and data["setting"] is not None:
        sections = _authored(data["setting"])
    elif original is None:
        raise ApiRefused("malformed", "The original character state is not readable text.")
    else:
        sections = original
    return source, data, raw, sections, original


def directory(store, owner, campaign):
    """Every verified imported cast member, with whether its stored state can be read."""
    with store.read_pass():
        evidence = FieldEvidence(store)
        from .campaign_dossiers import _character, _roster

        archive, folder, actors = _roster(store, owner, campaign, evidence, bases=("characters/", "pcs/"))
        rows = []
        for actor, row in sorted(actors.items(), key=lambda item: item[1]["v1_ref"]):
            try:
                coord, name = _character(store, owner, campaign, actor, row, archive, folder, evidence, field="state")
            except _FAILURES:
                continue
            status = "ok"
            try:
                _read(store, owner, coord, evidence)
            except ApiRefused as refused:
                status = "unavailable:" + refused.reason
            except _FAILURES:
                status = "unavailable:unverified"
            rows.append({"actor": str(actor), "name": name, "kind": row["v1_ref"].split("/")[0], "status": status})
        return rows


def view(store, handle, owner, campaign, actor, *, edit=None):
    """The owner's reading of one actor's state, or the same after appending ``edit`` as a new revision."""
    try:
        with store.read_pass():
            evidence = FieldEvidence(store)
            coord, name, kind = _located(store, owner, campaign, actor, evidence)
            source, data, raw, sections, original = _read(store, owner, coord, evidence)
            etag = source.etag if source else None
            if edit is not None:
                expected, fields = edit
                if expected != etag:
                    raise ApiRefused("changed", "The character state changed. Reopen the editor.")
                proposed = _authored(fields)
                proposed = Sections(*(getattr(proposed, key).replace("\r\n", "\n").replace("\r", "\n").strip()
                                      for key in _FIELDS), proposed.use_in_play)
                if proposed.stored != sections.stored:
                    tx = store.transaction()
                    _stage_setting(store, tx, owner, coord, source, data, proposed.stored)
                    tx.commit(handle)
                return view(store, handle, owner, campaign, actor)
            edited = bool(data and data["setting"] is not None)
            return {**sections.stored, "name": name, "kind": kind, "edited": edited,
                    "updated": "" if edited or original is None else original.updated,
                    "original": _encoded(raw) if raw is not None else None, "path": coord.path, "etag": etag}
    except ApiRefused:
        raise
    except (AuthorityError, KeyError, TypeError, ValueError) as error:
        raise ApiRefused("guidance_unavailable", "The character state or its source cannot be verified.") from error


def _play_sections(store, owner, scene, actor, evidence):
    """The state this actor's own call, or the director's, may read now; ``None`` on any doubt."""
    try:
        if actor not in scene.on_stage or scene.controller(actor) != DIRECTOR:
            return None
        coord, name, kind = _located(store, owner, scene.chat.campaign_id, actor, evidence)
        if kind != "characters":
            return None
        sections = _read(store, owner, coord, evidence)[3]
    except _FAILURES:
        return None
    return (name, sections) if sections.use_in_play and not sections.blank else None


def _source(sections):
    """Everything the stored state says, unclipped, for the hidden-fact screen."""
    return "\n".join((sections.current_state, sections.knows, sections.suspects))


def _marked_suspicion(sections):
    """V1 keeps a ``## Suspects`` line inside the other sections when the body did not open with a header."""
    return any(_header(line) == "suspects" for text in (sections.current_state, sections.knows)
               for line in text.splitlines())


def speaker_state(store, owner, scene, actor):
    """``(rendered section, unclipped source)`` for this speaker's own call, or two empty strings."""
    with store.read_pass():
        found = _play_sections(store, owner, scene, actor, FieldEvidence(store))
    return (render_speaker(found[1]), _source(found[1])) if found else ("", "")


def director_states(store, owner, scene):
    """``(entry, unclipped source)`` for each on-stage director-controlled NPC.

    Suspicions are included only when nobody else is on stage. Beside a player, a state whose other sections
    carry a ``## Suspects`` line of their own is withheld whole: its suspicion cannot be told apart.
    """
    suspicions = all(scene.controller(actor) == DIRECTOR for actor in scene.on_stage)
    entries = []
    with store.read_pass():
        evidence = FieldEvidence(store)
        for actor in scene.on_stage:
            found = _play_sections(store, owner, scene, actor, evidence)
            if not found or (not suspicions and _marked_suspicion(found[1])):
                continue
            if entry := render_director(scene.names.get(actor) or found[0], found[1], suspicions=suspicions):
                entries.append((entry, _source(found[1])))
    return tuple(entries)


__all__ = ["Sections", "directory", "director_states", "fit_director", "parse_body", "read_original",
           "render_director", "render_speaker", "speaker_state", "view"]
