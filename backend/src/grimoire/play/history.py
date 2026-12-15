"""A chat's imported history as the runner reads it (035 M2): its 036/026 transcript pages, before turn 1.

The pages say who wrote each post, never who heard it. The rule for who heard it is ``grimoire.scene``'s
(``imported_history``); this module finds the cast it applies to and refuses to apply it to a history that
cannot all be read. See docs/SCENES.md, "Who heard what".
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace

from grimoire.archaeologystore import read_transcript
from grimoire.core.identity import ChatRef, InstanceRef
from grimoire.import_v1.history_knowledge import dispatch_guard, guard_basis
from grimoire.import_v1.replay_safety import dispatch_basis as replay_basis
from grimoire.scene import ImportedHistory, imported_history
from grimoire.scene.transcript import imported_table
from grimoire.store import LibraryStore, StoreError
from .historical_pages import story_pages


def chat_history(store: LibraryStore, chat: ChatRef, record, snapshot
                 ) -> tuple[ImportedHistory | None, list[tuple[str, str]]]:
    """The chat's imported history (``None`` when it has none, or when it cannot all be read) and problems.

    A damaged page, a gap in the numbering, or a page 1 that says its import wrote more pages than there
    are, is ``imported_history_unreadable``, and then nobody heard any of it: a listener would otherwise hear
    part of the history, unmarked. A problem with the campaign's transcripts folder rather than this chat's
    pages (a link, a look-alike folder) makes this chat's own pages unreadable too, but a chat with no pages
    is only told about it (``transcripts``): it has no history to lose.
    """
    with store.read_pass():
        pages, problems, recovered = _history_pages(store, chat, "prompt")
        basis = guard_basis(store, chat) if recovered and not problems else None
        replay = replay_basis(store, chat)
    visibility = (basis, tuple(pages) if basis is not None and basis[1] is True else None, replay)
    if basis is not None and basis[1] is False:
        problems.append(("imported_visibility_unavailable", "Repair the reviewed V1 visibility file to use its history in play."))
    if replay is not None and replay.projection_problem:
        message = ("Review the original scene and Replay before using its imported history."
                   if replay.projection_problem in ("replay_scene_unreviewed", "replay_scope_unverified")
                   else "The selected response or rendering rules have no approved replay projection.")
        problems.append((replay.projection_problem, message))
    if not pages:
        protected_replay = replay is not None and replay.accepted is not None
        return (ImportedHistory(frozenset(), (), (), 0, visibility_basis=visibility)
                if basis is not None or protected_replay else None), problems
    names = _imported_names(snapshot, record)
    history = imported_history(pages, imported_cast(record), names, player=_imported_player(record, names))
    return replace(history, visibility_basis=visibility), problems


def chat_transcript(store: LibraryStore, chat: ChatRef, record, snapshot
                    ) -> tuple[tuple[tuple[str, str], ...] | None, list[tuple[str, str]]]:
    """The whole imported history as the table saw it (``imported_table``), unwindowed and unclipped, for a
    reader that shows it (044); ``None`` exactly when ``chat_history`` gives none, with the same problems."""
    pages, problems, _ = _history_pages(store, chat, "display")
    if not pages:
        return None, problems
    names = _imported_names(snapshot, record)
    return imported_table(pages, names, player=_imported_player(record, names)), problems


def generation_guard(store, scene):
    visibility = scene.imported.visibility_basis if scene.imported is not None else None
    if visibility is None:
        return {}
    basis, projected, replay = visibility
    return {"send_guard": dispatch_guard(store, scene.chat, basis, projected=projected, replay=replay)}


def history_pages(store: LibraryStore, chat: ChatRef) -> tuple[list, list[tuple[str, str]]]:
    """The chat's pages, or none when any of them cannot be read (with why), and the other problems. 084's copy
    reads a history by this same rule, so it never copies part of one the runner would refuse to hear."""
    pages, problems, _ = _history_pages(store, chat)
    return pages, problems


def _history_pages(store, chat, phase="stored"):
    try:
        with store.read_pass():
            projected = story_pages(store, chat, phase)
        if projected is not None:
            return projected, [], True
    except (StoreError, ValueError) as error:
        return [], [("imported_history_unreadable", f"{chat}: {error}")], True
    pages, found = read_transcript(store, chat)
    own = [problem for problem in found if _about_chat(problem, chat)]
    others = [problem for problem in found if not _about_chat(problem, chat)]
    if pages and _missing_pages(pages):
        own.append(f"{pages[0].ref}:missing_pages")
    unreadable = own + (others if pages else [])
    if unreadable:
        return [], [("imported_history_unreadable", _problem_text(problem)) for problem in unreadable], False
    return list(pages), [("transcripts", _problem_text(problem)) for problem in others], False


def imported_cast(record) -> tuple[InstanceRef, ...]:
    """The actors a chat was imported with: on its roster from its start (sequence 0).

    An importer starts a chat with its whole cast and never rebinds it; an actor attached later was not
    there. 026 may write the pages of a chat it imported before 036 existed on a later run, after the chat
    was played, but that chat's sequence-0 roster is still the V0.2.1 scene's cast."""
    return tuple(entry.actor for entry in record.roster if entry.introduced_seq == 0)


def imported_voices(record, snapshot) -> tuple[dict[InstanceRef, str], str | None]:
    """The names the runner reads a chat's imported posts by: its imported cast's (``imported_history``'s
    ``names``) and its imported persona's (``player``). 084's copy names a post's speaker by them."""
    names = _imported_names(snapshot, record)
    return names, _imported_player(record, names)


def _imported_names(snapshot, record) -> dict[InstanceRef, str]:
    """Names for the imported cast, present or not; an actor 022 cannot name keeps its post's own label."""
    names = {}
    for actor in imported_cast(record):
        try:
            names[actor] = snapshot.entity(actor).name
        except Exception:  # 022's refusals: the post's label stands
            continue
    return names


def _imported_player(record, names: Mapping[InstanceRef, str]) -> str | None:
    """The name of the persona the chat was imported with: who wrote a player post that names no one."""
    entry = next((entry for entry in record.roster if entry.introduced_seq == 0 and entry.role == "persona"), None)
    return None if entry is None else names.get(entry.actor)


def _about_chat(problem: object, chat: ChatRef) -> bool:
    """Whether a transcript problem can hide this chat's pages: one about its own pages or folder, or about
    the campaign's ``transcripts`` folder itself (a link, a file, an unlistable folder), behind which nobody
    can tell whether the chat has pages. A look-alike sibling (``Transcripts``) hides none of them."""
    text = _problem_text(problem)
    if any(text.startswith(f"campaigns/{chat.campaign_id}{folder}:") for folder in ("", "/transcripts")):
        return True
    return any(f"{prefix}{chat.chat_id}{end}" in text
               for prefix in ("transcripts/", "#transcript/") for end in ("/", ":"))


def _missing_pages(pages: Sequence) -> bool:
    """Whether a page 1 that says how many pages its import wrote (036's SillyTavern import) lost some.

    026's V0.2.1 pages record no count, so a lost last page of theirs goes unnoticed (docs/SCENES.md)."""
    count = pages[0].origin.get("pages")
    return type(count) is int and len(pages) < count


def _problem_text(problem: object) -> str:
    """One readable detail for a transcript problem: a store problem's path and code, or a page's reason."""
    path, code = getattr(problem, "path", None), getattr(problem, "code", None)
    if path is not None and code is not None:
        return f"{path}:{code}"
    if isinstance(problem, tuple) and len(problem) == 2:
        return f"{problem[0]}:{problem[1]}"
    return str(problem)[:200]
