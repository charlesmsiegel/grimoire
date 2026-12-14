"""Director reads and reviewed corrections for authored V1 commitments."""
from __future__ import annotations

from grimoire.core.identity import ScopeRef, SourceRef
from grimoire.history_original import OriginalUnavailable
from grimoire.store import StaleWrite, StoreError
from grimoire.store.layout import address_parts

from .chronicle_records import revision
from .chronicle_view import held
from .commitment_archive import (
    CORRECTION, FAILURES, LINEAGE, correction_address, current_correction, document_members, head, index_witnesses,
    is_open, lifetime_id,
    lineage_address, lineage_witnesses,
    load_document, load_index, load_manifest, load_member, manifest_path, manifest_with, problem_page, reviewed_documents,
    scope_coordinates, witnesses_of,
)


def _lineage(store, index, opened, coords, owner, identity):
    ref = lineage_address(index, identity)
    found = head(store, opened.manifest, ref, LINEAGE, owner)
    if found is None or found["coordinates"] != coords or found["id"] != identity:
        raise OriginalUnavailable("The commitment does not have a verified lineage in this campaign.")
    return ref, found


def _selected(store, index, opened, coords, owner, lineage):
    lifetime = lineage["current"]
    if lifetime is None:
        return None
    active = lineage["lives"][lifetime]["source"]
    row = load_member(store, index, coords, active["document"], lineage["id"], owner)
    fields, _ = current_correction(store, opened, index, coords, owner, lifetime)
    original = row["original"]
    return {"id": lineage["id"], "lifetime": lifetime, "original": original, "current": {**original, **fields},
            "status": "review_required" if lineage["candidate"] else "verified", "problems": row["problems"],
            "beat_count": row["count"], "beat_pages": len(row["pages"]), "corrections": fields,
            "edition": active["document"]["edition"]}


def _current_member(store, index, coords, owner, state, lineage):
    edition = state.get("current")
    active = lineage["lives"].get(lineage["current"])
    source = lineage["candidate"] or (active["source"] if active else None)
    if edition is None or source is None:
        raise OriginalUnavailable("The current commitment membership is unavailable.")
    dependencies = [SourceRef.parse(edition[key]) for key in ("edition", "approval")]
    member = load_member(store, index, coords, edition, lineage["id"], owner, dependencies=dependencies)
    if member["digest"] != source["digest"]:
        raise OriginalUnavailable("The current edition approves a different commitment row.")
    return witnesses_of(store, dependencies)


def view(store, coords, owner, *, include_resolved=False, offset=0, limit=30, edition=None):
    with store.read_pass():
        index, opened = load_manifest(store, coords, owner)
        if opened is None:
            return {"available": False, "rows": [], "editions": []}
        conflict = held(store, manifest_path(index))
        current_unavailable = False
        missing_rows = []
        missing_members = 0
        state = None
        try:
            _, _, state = load_index(store, coords, owner)
            index_witnesses(store, index, opened, owner)
        except FAILURES:
            state = None
        versions = state["documents"] if state is not None else reviewed_documents(store, index, opened, coords, owner)
        source_findings = None
        if edition is not None:
            selected = next((value for value in versions if value["edition"] == edition), None)
            if selected is None:
                raise OriginalUnavailable("This commitment edition has no approval in the campaign.")
            document = load_document(store, index, coords, selected, owner)
            source_findings = _findings_summary(document, edition)
            rows = []
            members, missing_members = document_members(store, index, document, owner)
            for identity, member in members.items():
                try:
                    row = _archived(store, index, coords, selected, owner, identity)
                except FAILURES:
                    missing_rows.append(identity)
                    continue
                if conflict:
                    row["correction_unavailable"] = True
                else:
                    try:
                        ref, lineage = _lineage(store, index, opened, coords, owner, identity)
                        witnesses_of(store, (ref.at(opened.manifest.heads[f"{ref.kind}/{ref.entity_id}"]),))
                        approved = {"document": selected, "member": member["ref"], "digest": member["digest"]}
                        matches = [name for name, life in lineage["lives"].items() if approved in life["editions"]]
                        if len(matches) == 1:
                            lifetime, = matches
                            fields, correction = current_correction(store, opened, index, coords, owner, lifetime)
                            if correction:
                                witnesses_of(store, (SourceRef.parse(correction),))
                            row.update(lifetime=lifetime, corrections=fields, current={**row["original"], **fields})
                    except FAILURES:
                        row["correction_unavailable"] = True
                rows.append(row)
        elif conflict or state is None:
            return {"available": False, "conflicted": conflict, "rows": [], "editions": versions}
        else:
            current = state.get("current")
            campaign = ScopeRef.parse(coords["scope"])
            campaign_held = held(store, "/".join(address_parts(campaign)))
            if current is not None:
                try:
                    document = load_document(store, index, coords, current, owner)
                    source_findings = _findings_summary(document, current["edition"])
                except FAILURES:
                    current_unavailable = True
            rows = []
            for identity in state["lineages"]:
                try:
                    ref, lineage = _lineage(store, index, opened, coords, owner, identity)
                    lineage_witnesses(store, opened, index, coords, owner, ref, lineage)
                    unverified = campaign_held or state["status"] != "available" or identity in state.get("unverified", ())
                    selected = _selected(store, index, opened, coords, owner, lineage)
                    if not unverified and (selected or lineage["candidate"]):
                        try:
                            _current_member(store, index, coords, owner, state, lineage)
                        except FAILURES:
                            unverified = current_unavailable = True
                    if selected:
                        if unverified:
                            selected["status"] = "source_unverified"
                        rows.append(selected)
                    elif lineage["candidate"]:
                        pending = lineage["candidate"]
                        rows.append({**_archived(store, index, coords, pending["document"], owner, identity),
                                     "status": "source_unverified" if unverified else "identity_review_required"})
                except FAILURES:
                    current_unavailable = True
        rows = [item for item in rows if include_resolved or is_open(item["original"])]
        rows.sort(key=lambda item: (item["original"]["last_scene"], item["id"]))
        return {"available": True, "conflicted": conflict, "status": state["status"] if state else "current_unavailable",
                "rows": rows[offset:offset + limit], "total": len(rows), "editions": versions,
                "current_unavailable": current_unavailable, "missing_rows": missing_rows,
                "source_findings": source_findings, "missing_members": missing_members}


def _findings_summary(document, edition):
    count = document.get("problem_count", len(document.get("problems", ())))
    return {"edition": edition, "count": count} if count else None


def findings(store, coords, owner, edition, page):
    with store.read_pass():
        index, opened = load_manifest(store, coords, owner)
        if opened is None:
            raise OriginalUnavailable("The campaign has no approved commitment history.")
        selected = next((row for row in reviewed_documents(store, index, opened, coords, owner)
                         if row["edition"] == edition), None)
        if selected is None:
            raise OriginalUnavailable("This commitment edition has no approval in the campaign.")
        document = load_document(store, index, coords, selected, owner)
        return problem_page(store, index, document, owner, page)


def _archived(store, index, coords, edition, owner, identity):
    row = load_member(store, index, coords, edition, identity, owner)
    return {"id": identity, "original": row["original"], "status": "archived", "problems": row["problems"],
            "beat_count": row["count"], "beat_pages": len(row["pages"]), "edition": edition["edition"]}


def editable_in_edition(store, coords, owner, identity, document, member):
    with store.read_pass():
        try:
            current = review(store, coords, owner, identity)
            expected = current["expected"]
            if current["pending"] or not current["current"] or expected["source_digest"] != member["digest"]:
                return False
            index, opened, _ = load_index(store, coords, owner)
            _, lineage = _lineage(store, index, opened, coords, owner, identity)
            approved = {"document": document, "member": member["ref"], "digest": member["digest"]}
            return approved in lineage["lives"][expected["lifetime"]]["editions"]
        except FAILURES:
            return False


def beats(store, coords, owner, identity, page, edition=None):
    with store.read_pass():
        index, opened = load_manifest(store, coords, owner)
        if opened is None:
            raise OriginalUnavailable("The campaign has no approved commitment history.")
        if edition is None:
            if held(store, manifest_path(index)):
                raise OriginalUnavailable("The current commitment edition has a held version.")
            _, _, state = load_index(store, coords, owner)
            if state is None or identity not in state["lineages"]:
                raise OriginalUnavailable("The current commitment has no verified selection. Open an approved source edition.")
            ref, lineage = _lineage(store, index, opened, coords, owner, identity)
            index_witnesses(store, index, opened, owner)
            lineage_witnesses(store, opened, index, coords, owner, ref, lineage)
            current = lineage["current"]
            if current is None and lineage["candidate"] is None:
                raise OriginalUnavailable("Open a reviewed source edition to see this ended commitment.")
            _current_member(store, index, coords, owner, state, lineage)
            selected = lineage["lives"][current]["source"]["document"] if current else lineage["candidate"]["document"]
        else:
            editions = reviewed_documents(store, index, opened, coords, owner)
            selected = next((value for value in editions if value["edition"] == edition), None)
            if selected is None:
                raise OriginalUnavailable("This commitment edition has no approval in the campaign.")
        if page < 1:
            raise OriginalUnavailable("Choose an existing commitment beat page.")
        member = load_member(store, index, coords, selected, identity, owner, page)
        return {"edition": selected["edition"], "page": page, "pages": len(member["pages"]), "rows": member["beats"]}


def review(store, coords, owner, identity):
    with store.read_pass():
        scope = ScopeRef.parse(coords["scope"])
        scope_path = "/".join(address_parts(scope))
        if held(store, scope_path):
            raise OriginalUnavailable("Resolve the held campaign version before changing imported commitments.")
        index, opened, state = load_index(store, coords, owner)
        if state is None or held(store, manifest_path(index)):
            raise OriginalUnavailable("The current campaign's commitment approvals are unavailable or held.")
        if state["status"] != "available" or identity in state.get("unverified", ()):
            raise OriginalUnavailable("Review a readable V1 commitment edition before changing this row.")
        ref, lineage = _lineage(store, index, opened, coords, owner, identity)
        witnesses = lineage_witnesses(store, opened, index, coords, owner, ref, lineage)
        witnesses.update(index_witnesses(store, index, opened, owner))
        witnesses.update(_current_member(store, index, coords, owner, state, lineage))
        current = lineage["current"]
        life = lineage["lives"].get(current)
        candidate = lineage["candidate"]
        correction = None
        if current:
            _, correction = current_correction(store, opened, index, coords, owner, current)
        base = {"campaign_revision": store.read(scope).etag, "selector": opened.etag,
                "lineage": str(revision(ref, LINEAGE, owner, lineage).address),
                "lifetime": current, "source_digest": life["source"]["digest"] if life else None,
                "prior_edition": life["source"]["document"]["edition"] if life else None,
                "prior_member": life["source"]["member"] if life else None,
                "member": candidate["member"] if candidate else None,
                "edition": candidate["document"]["edition"] if candidate else None, "correction": correction,
                "witnesses": witnesses}
        pending = (_archived(store, index, coords, candidate["document"], owner, identity) if candidate else None)
        allowed = (["continue_lifetime"] if current else ["start_new_lifetime"]) if pending else []
        return {"expected": base, "allowed": allowed, "pending": pending,
                "current": _selected(store, index, opened, coords, owner, lineage)}


def require_current_origin(store, coords, owner, *, expected_revision=None):
    scope = ScopeRef.parse(coords["scope"])
    try:
        live = scope_coordinates(store, scope.campaign_id, owner)
        revision_matches = expected_revision is None or store.read(scope).etag == expected_revision
    except (StoreError, ValueError, KeyError):
        live, revision_matches = None, False
    if live != coords or not revision_matches or held(store, "/".join(address_parts(scope))):
        raise StaleWrite([(str(scope), "The imported commitment campaign origin changed after review.")])


def change(store, handle, coords, owner, identity, expected, *, operation, fields=None, apply=False):
    with store.lock:
        require_current_origin(store, coords, owner)
        try:
            shown = review(store, coords, owner, identity)
        except FAILURES:
            raise StaleWrite([(identity, "The reviewed commitment evidence is no longer available.")]) from None
        if shown["expected"] != expected:
            raise StaleWrite([(identity, "The commitment changed after it was reviewed.")])
        index, opened, _ = load_index(store, coords, owner)
        ref, lineage = _lineage(store, index, opened, coords, owner, identity)
        current = lineage["current"]
        if operation == "correct":
            if not current or lineage["candidate"] is not None:
                raise OriginalUnavailable("Resolve the commitment's pending source revision before correcting it.")
            current_fields, _ = current_correction(store, opened, index, coords, owner, current)
            address = correction_address(index, current)
            body = {"coordinates": coords, "lifetime": current, "fields": {**current_fields, **fields},
                    "previous": expected["correction"]}
            record = revision(address, CORRECTION, owner, body)
        else:
            if operation not in shown["allowed"]:
                raise OriginalUnavailable("This identity choice does not apply to the reviewed commitment.")
            candidate = lineage["candidate"]
            updated = lineage["lives"]
            if operation == "start_new_lifetime":
                current = lifetime_id(candidate)
                updated = {**updated, current: {"source": candidate, "editions": [candidate], "ended_by": None}}
            else:
                active = updated[current]
                editions = active["editions"]
                updated = {**updated, current: {**active, "source": candidate,
                                               "editions": editions if candidate in editions else [*editions, candidate]}}
            body = {**lineage, "current": current, "lives": updated, "candidate": None}
            record = revision(ref, LINEAGE, owner, body)
        manifest = manifest_with(index, coords, owner, opened, (record,))
        transaction = store.transaction()
        transaction.put(record, None)
        transaction.put(manifest, opened.etag)
        if apply:
            transaction.commit(handle)
            return review(store, coords, owner, identity)
        return {"operation": operation, "expected": expected, "preview": transaction.preview(),
                "current": shown["current"], "pending": shown["pending"], "fields": fields}
