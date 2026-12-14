"""Exact-bytes proposals (110): what a human approves in the review UI, and the digest that binds it.

A proposal is one planned write of a domain service (037's card import, 036's history import, 026's V1
import, 042's rebase or 043's change set) held with its exact preview. Large V1 reviews prepare private
files on the device before approval. The UI shows
every file; approving names the proposal **and** its digest, and the digest is recomputed from the plan's
own preview before the domain service commits. So changed staged bytes never commit under an approval of
other bytes, and a library that moved since is refused by the domain service's own compare-and-swap.

Proposals are not a store: they live only in this process, a bounded few at a time, and a restart or an
eviction before approval means previewing again. A completed V1 review can be located by its operation ID.
"""

from __future__ import annotations

import uuid
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from grimoire.store.import_publication import DIGEST_FORMAT, review_digest
from grimoire.store.jsonfmt import etag

#: proposals held at once; the oldest is dropped (previewed again) past this
MAX_PROPOSALS = 8
#: a file's text is shown when it is UTF-8 and no larger than this; otherwise only its size and hash
MAX_SHOWN_TEXT = 256 * 1024
#: a diff is shown when both sides are text and the diff is no larger than this
MAX_SHOWN_DIFF = 256 * 1024


def preview_digest(kind: str, preview: Mapping[str, bytes]) -> str:
    """``sha256:`` of the proposal's kind and every ``(path, sha256 of its bytes)``, in path order."""
    return review_digest({p: etag(b) for p, b in preview.items()}, kind=kind)


@dataclass
class Proposal:
    """One planned write. ``commit`` writes it (the domain service's own call); ``reject`` ends it without
    writing (``None``: nothing to withdraw). ``view`` is the domain report shown with the files."""

    proposal_id: str
    kind: str
    preview: Callable[[], Mapping[str, bytes]]
    commit: Callable[[], dict]
    view: dict
    digest: str
    files: list[dict]
    reject: Callable[[], None] | None = None
    state: str = "open"  # open | applied | rejected | failed
    page: Callable[[int], list[dict]] | None = None
    total: int = 0
    cleanup: Callable[[], None] | None = None
    v1_file_coverage: dict | None = None
    authorize: Callable[[], None] | None = None

    def describe(self, offset: int = 0) -> dict:
        files = self.files if self.page is None else self.page(offset)
        total = len(self.files) if self.page is None else self.total
        return {"proposal": self.proposal_id, "kind": self.kind, "state": self.state, "digest": self.digest,
                "writes": total, "files": files, "report": self.view,
                **({"offset": offset, "next_offset": offset + len(files) if offset + len(files) < total else None}
                   if self.page is not None else {})}


class Proposals:
    """The bounded in-memory holder of open proposals."""

    def __init__(self, *, limit: int = MAX_PROPOSALS, new_id: Callable[[], str] | None = None) -> None:
        self._limit = limit
        self._new_id = new_id or (lambda: "p-" + uuid.uuid4().hex[:16])
        self._held: OrderedDict[str, Proposal] = OrderedDict()

    def new_id(self) -> str:
        proposal_id = self._new_id()
        while proposal_id in self._held:
            proposal_id = self._new_id()
        return proposal_id

    def add(self, kind: str, *, preview: Callable[[], dict[str, bytes]], commit: Callable[[], dict], view: dict,
            files: list[dict], reject: Callable[[], None] | None = None, authorize: Callable[[], None] | None = None) -> Proposal:
        return self.hold(Proposal(self.new_id(), kind, preview, commit, view, preview_digest(kind, preview()),
                                  files, reject, authorize=authorize))

    def hold(self, proposal: Proposal) -> Proposal:
        while len(self._held) >= self._limit and self._held:
            _, dropped = self._held.popitem(last=False)
            if dropped.cleanup is not None:
                dropped.cleanup()
            if dropped.reject is not None:
                try:
                    dropped.reject()
                except Exception:  # noqa: BLE001 - an evicted review's withdrawal is best effort
                    pass
        self._held[proposal.proposal_id] = proposal
        return proposal

    def get(self, proposal_id: str) -> Proposal | None:
        return self._held.get(proposal_id)

    def drop(self, proposal_id: str) -> None:
        proposal = self._held.pop(proposal_id, None)
        if proposal is not None and proposal.cleanup is not None:
            proposal.cleanup()

    def supersede_v1(self, archive: str) -> None:
        for key, proposal in list(self._held.items()):
            if proposal.kind == "v1" and proposal.view["archive_id"] == archive:
                self.drop(key)

    def __len__(self) -> int:
        return len(self._held)


__all__ = ["DIGEST_FORMAT", "MAX_PROPOSALS", "MAX_SHOWN_DIFF", "MAX_SHOWN_TEXT", "Proposal", "Proposals",
           "preview_digest"]
