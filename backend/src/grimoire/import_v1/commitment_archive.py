"""Typed commitment source editions, lineages and independently approved originals."""
from __future__ import annotations

from bisect import bisect_left
from dataclasses import replace
from hashlib import sha256

from grimoire.core.identity import ScopeRef, SourceRef
from grimoire.history_original import OriginalUnavailable
from grimoire.scene_material import SourceFile, file_descriptors, file_page, read_file
from grimoire.store import SourceManifest, StoredDefinition, StoreError
from grimoire.store.envelope import parse_record
from grimoire.store.jsonfmt import etag, parse_strict, render
from grimoire.store.layout import definition_parts, manifest_parts

from ._instruction_sources import COMMITMENTS
from .chronicle_records import _token, custody, revision
from .chronicle_view import _document, _scope, held
from .commitment_input import RESOLVED


MARKER = "v1_commitment"
INDEX, DOCUMENT, APPROVAL, MEMBER, BEATS, LINEAGE, CORRECTION = (
    f"grimoire.v1-commitment-{item}/1" for item in ("index", "document", "approval", "member", "beats", "lineage", "correction")
)
PROBLEMS = "grimoire.v1-commitment-problems/1"
PROBLEMS_PER_PAGE = 256
MEMBER_PAGE = "grimoire.v1-commitment-members/1"
INDEX_PAGE = "grimoire.v1-commitment-index-page/1"
PAGE_BYTES = 512 * 1024
FAILURES = (KeyError, OSError, StoreError, TypeError, ValueError)


def coordinates(archive, scope, campaign):
    return {"archive": archive, "scope": str(scope), "campaign": campaign}


def _key(value):
    return _token(sha256(render(value)).digest())


def address(coords):
    return SourceRef("import:cmt:" + _key(coords), "index", "current")


def manifest_path(ref):
    return "/".join(manifest_parts(ref.source))


def lineage_address(index, identity):
    return SourceRef(index.source, "lineage", "l-" + _key(identity))


def correction_address(index, lifetime):
    return SourceRef(index.source, "correction", "c-" + lifetime)


def lifetime_id(member):
    return _key(member)


def _problem_label(identity):
    label_limit = 96
    label = identity[:label_limit].encode("utf-8", "backslashreplace").decode()
    if len(identity) > label_limit or len(label) > label_limit:
        return label[:label_limit] + "…"
    return label


def _bounded_pages(items):
    page = []
    size = 0
    for item in items:
        width = len(render({"item": item}))
        if page and size + width > PAGE_BYTES:
            yield page
            page = []
            size = 0
        page.append(item)
        size += width
    if page:
        yield page


def _member_digest(identity):
    return sha256(identity.encode("utf-8", "surrogatepass")).hexdigest()


def _pack_members(index, key, owner, members):
    pages = list(_bounded_pages(sorted(members.items(), key=lambda item: _member_digest(item[0]))))
    if len(pages) <= 1:
        return {"members": members}, ()
    records, refs = [], []
    for number, items in enumerate(pages, 1):
        ref = SourceRef(index.source, "members", f"m-{key}-{number}")
        record = revision(ref, MEMBER_PAGE, owner, {"document": key, "page": number, "members": dict(items)})
        refs.append({"last": _member_digest(items[-1][0]), "ref": str(record.address), "count": len(items)})
        records.append(record)
    return {"member_pages": refs}, records


def pack_index(index, owner, state):
    data = dict(state)
    records = []
    for field in ("lineages", "unverified"):
        pages = list(_bounded_pages(data.get(field, ())))
        if len(pages) <= 1:
            continue
        del data[field]
        refs = []
        for number, identities in enumerate(pages, 1):
            ref = SourceRef(index.source, "index-page", f"{field}-{number}")
            record = revision(ref, INDEX_PAGE, owner, {"coordinates": state["coordinates"], "field": field,
                                                       "page": number, "ids": identities})
            refs.append(str(record.address))
            records.append(record)
        data[f"{field}_pages"] = refs
    return revision(index, INDEX, owner, data), records


def pack_document(index, coords, source, owner, ledger):
    """Build one independently pinned member digest per exact physical ID."""
    raw = custody(source)
    key = _key(raw)
    documents, approved = [], {}
    for identity, row in ledger.rows.items():
        member_id = _key([raw, identity])
        page_rows, pages = [], []
        size = 0
        for beat in row.beats:
            bytes_needed = len(render(beat))
            if page_rows and bytes_needed + size > 256 * 1024:
                pages.append(page_rows)
                page_rows, size = [], 0
            page_rows.append(beat)
            size += bytes_needed
        if page_rows:
            pages.append(page_rows)
        pinned_pages = [revision(SourceRef(index.source, "beats", f"b-{member_id}-{number}"), BEATS, owner,
                                 {"member": member_id, "page": number, "rows": page})
                        for number, page in enumerate(pages, 1)]
        member = revision(SourceRef(index.source, "member", "m-" + member_id), MEMBER, owner,
                          {"document": key, "digest": row.digest, "original": row.original,
                           "problems": row.problems, "count": len(row.beats),
                           "pages": [str(page.address) for page in pinned_pages]})
        documents.extend((*pinned_pages, member))
        approved[identity] = {"ref": str(member.address), "digest": row.digest}
    problems = [{"id": _problem_label(identity),
                 "id_digest": sha256(identity.encode("utf-8", "surrogatepass")).hexdigest(), "reason": reason}
                for identity, reason in ledger.problems.items()]
    pages = []
    for offset in range(PROBLEMS_PER_PAGE, len(problems), PROBLEMS_PER_PAGE):
        number = offset // PROBLEMS_PER_PAGE + 1
        page = revision(SourceRef(index.source, "problems", f"p-{key}-{number}"), PROBLEMS, owner,
                        {"document": key, "page": number, "rows": problems[offset:offset + PROBLEMS_PER_PAGE]})
        documents.append(page)
        pages.append(str(page.address))
    membership, member_pages = _pack_members(index, key, owner, approved)
    documents.extend(member_pages)
    body = {"coordinates": coords, "source": raw, **membership, "problems": problems[:PROBLEMS_PER_PAGE],
            "problem_count": len(problems), "problem_pages": pages}
    document = revision(SourceRef(index.source, "document", "e-" + key), DOCUMENT, owner, body)
    proof = revision(SourceRef(index.source, "approval", "a-" + key), APPROVAL, owner,
                     {"coordinates": coords, "document": str(document.address), "source": raw})
    edition = {"edition": str(document.address), "approval": str(proof.address), "source": raw}
    return edition, (*documents, document, proof), approved, problems


def head(store, manifest, ref, schema, owner):
    tag = manifest.heads.get(f"{ref.kind}/{ref.entity_id}")
    return _document(store, ref.at(tag), schema, owner) if tag else None


def load_index(store, coords, owner):
    index, opened = load_manifest(store, coords, owner)
    if opened is None:
        return index, None, None
    body = head(store, opened.manifest, index, INDEX, owner)
    if body is None or body["coordinates"] != coords:
        raise OriginalUnavailable("Commitment source has no approved index.")
    for field in ("lineages", "unverified"):
        pages = body.pop(f"{field}_pages", ())
        for number, raw in enumerate(pages, 1):
            pin = SourceRef.parse(raw)
            if pin.unpinned() != SourceRef(index.source, "index-page", f"{field}-{number}"):
                raise OriginalUnavailable("The commitment index page names different evidence.")
            witnesses_of(store, (pin,))
            page = _document(store, pin, INDEX_PAGE, owner)
            if (page["coordinates"], page["field"], page["page"]) != (coords, field, number):
                raise OriginalUnavailable("The commitment index page differs from its review.")
            body.setdefault(field, []).extend(page["ids"])
    return index, opened, body


def index_witnesses(store, index, opened, owner):
    pin = index.at(opened.manifest.heads["index/current"])
    current = _document(store, pin, INDEX, owner)
    pages = (SourceRef.parse(raw) for name in ("lineages_pages", "unverified_pages") for raw in current.get(name, ()))
    return witnesses_of(store, (pin, *pages))


def load_manifest(store, coords, owner):
    index = address(coords)
    location = manifest_path(index)
    if store.read_exact(location) is None:
        return index, None
    opened = store.read_source(index.source)
    if opened.manifest.owner != owner or opened.manifest.extra.get(MARKER) != coords:
        raise OriginalUnavailable("Commitment source has a different campaign or owner.")
    return index, opened


def reviewed_documents(store, index, opened, coords, owner):
    """Discover immutable admission heads without relying on the current index."""
    approved = []
    for slot, version in opened.manifest.heads.items():
        if not slot.startswith("approval/a-"):
            continue
        pin = SourceRef(index.source, "approval", slot.removeprefix("approval/"), version)
        try:
            proof = _document(store, pin, APPROVAL, owner)
            if proof["coordinates"] == coords and slot == "approval/a-" + _key(proof["source"]):
                approved.append({"edition": proof["document"], "approval": str(pin), "source": proof["source"]})
        except FAILURES:
            continue
    return approved


def scope_coordinates(store, campaign, owner):
    scope = ScopeRef(campaign)
    origin = _scope(store, owner, scope)
    return coordinates(origin[0], scope, origin[1]) if origin else None


def load_document(store, index, coords, edition, owner):
    pin, approval = (SourceRef.parse(edition[name]) for name in ("edition", "approval"))
    key = _key(edition["source"])
    if (pin.unpinned() != SourceRef(index.source, "document", "e-" + key)
            or approval.unpinned() != SourceRef(index.source, "approval", "a-" + key)):
        raise OriginalUnavailable("The commitment document proof names a different source.")
    witnesses_of(store, (pin, approval))
    proof = _document(store, approval, APPROVAL, owner)
    document = _document(store, pin, DOCUMENT, owner)
    if (proof != {"coordinates": coords, "document": edition["edition"], "source": edition["source"]}
            or document["coordinates"] != coords or document["source"] != edition["source"]):
        raise OriginalUnavailable("The commitment document differs from its approval.")
    return document


def _member_page(store, index, document, owner, number, descriptor):
    key = _key(document["source"])
    pin = SourceRef.parse(descriptor["ref"])
    if pin.unpinned() != SourceRef(index.source, "members", f"m-{key}-{number}"):
        raise OriginalUnavailable("The commitment members page names a different edition.")
    witnesses_of(store, (pin,))
    page = _document(store, pin, MEMBER_PAGE, owner)
    members = page["members"]
    if (page["document"], page["page"], len(members)) != (key, number, descriptor["count"]):
        raise OriginalUnavailable("The commitment members page differs from its approval.")
    return members


def document_members(store, index, document, owner):
    if "members" in document:
        return document["members"], 0
    members = {}
    missing = 0
    for number, descriptor in enumerate(document["member_pages"], 1):
        try:
            members.update(_member_page(store, index, document, owner, number, descriptor))
        except FAILURES:
            missing += descriptor["count"]
    return members, missing


def load_member(store, index, coords, document, identity, owner, page=None, *, dependencies=None):
    found = load_document(store, index, coords, document, owner)
    if "members" in found:
        members = found["members"]
    else:
        pages = found["member_pages"]
        location = bisect_left(pages, _member_digest(identity), key=lambda item: item["last"])
        if location == len(pages):
            raise OriginalUnavailable("The commitment is outside the approved members.")
        members = _member_page(store, index, found, owner, location + 1, pages[location])
        if dependencies is not None:
            dependencies.append(SourceRef.parse(pages[location]["ref"]))
    approved = members[identity]
    pin = SourceRef.parse(approved["ref"])
    key = _key([document["source"], identity])
    if pin.unpinned() != SourceRef(index.source, "member", "m-" + key):
        raise OriginalUnavailable("The commitment member names a different ledger row.")
    if held(store, "/".join(definition_parts(pin))):
        raise OriginalUnavailable("The commitment member has a held version.")
    member = _document(store, pin, MEMBER, owner)
    if (member["document"] != _key(document["source"]) or member["digest"] != approved["digest"]
            or member["original"]["id"] != identity):
        raise OriginalUnavailable("The commitment member differs from its approval.")
    if dependencies is not None:
        dependencies.append(pin)
    if page is not None:
        member["beats"] = _beat_page(store, index, member, key, owner, page)
    return member


def _beat_page(store, index, member, key, owner, page):
    if not 1 <= page <= len(member["pages"]):
        raise OriginalUnavailable("Choose an existing commitment beat page.")
    pin = SourceRef.parse(member["pages"][page - 1])
    if pin.unpinned() != SourceRef(index.source, "beats", f"b-{key}-{page}"):
        raise OriginalUnavailable("This beat page names a different commitment.")
    witnesses_of(store, (pin,))
    body = _document(store, pin, BEATS, owner)
    if body["member"] != key or body["page"] != page:
        raise OriginalUnavailable("This beat page differs from its approved version.")
    return body["rows"]


def verify_member_beats(store, index, coords, edition, identity, owner):
    member = load_member(store, index, coords, edition, identity, owner)
    key = _key([edition["source"], identity])
    count = sum(len(_beat_page(store, index, member, key, owner, page))
                for page in range(1, len(member["pages"]) + 1))
    if count != member["count"]:
        raise OriginalUnavailable("The approved commitment's beats are incomplete.")


def problem_page(store, index, document, owner, page):
    rows = document.get("problems", [])
    pages = document.get("problem_pages", [])
    total = document.get("problem_count", len(rows))
    if not 1 <= page <= len(pages) + 1:
        raise OriginalUnavailable("Choose an existing commitment findings page.")
    if page > 1:
        key = _key(document["source"])
        pin = SourceRef.parse(pages[page - 2])
        if pin.unpinned() != SourceRef(index.source, "problems", f"p-{key}-{page}"):
            raise OriginalUnavailable("This findings page names a different commitment edition.")
        witnesses_of(store, (pin,))
        body = _document(store, pin, PROBLEMS, owner)
        if body["document"] != key or body["page"] != page:
            raise OriginalUnavailable("This findings page differs from its approved version.")
        rows = body["rows"]
    return {"page": page, "pages": len(pages) + 1, "total": total, "rows": rows}


def _original_receipts(store, coords, owner):
    from ._map import MARKER as IMPORT_MARKER
    from ._receipts import RECEIPT_ENTITY, RECEIPT_KIND, _identity, resolved_payload

    archive = coords["archive"]
    source = f"import:{archive}"
    manifest = store.read_source(source).manifest
    if manifest.owner != owner or manifest.extra.get(IMPORT_MARKER) != {"archive_id": archive, "receipts": True}:
        raise OriginalUnavailable("The archive has no qualified approval for commitment originals.")
    entity = RECEIPT_KIND, RECEIPT_ENTITY
    head = SourceRef(source, *entity, manifest.heads["/".join(entity)])
    _, limit = _identity(head)
    latest_held = held(store, "/".join(manifest_parts(source)))
    names = store.source_entities(source).get(entity, ())

    def verified(ref):
        path = "/".join(definition_parts(ref))
        data = store.read_exact(path)
        if data is None or held(store, path):
            raise OriginalUnavailable("The commitment original approval is missing or held.")
        envelope, _ = parse_record(parse_strict(data))
        if envelope.address != ref or envelope.owner != owner:
            raise OriginalUnavailable("The commitment original approval has different coordinates.")
        return StoredDefinition(ref, envelope.name, envelope, etag(data))

    revisions = sorted((name for name in names if name.startswith("r") and name[1:].isascii() and name[1:].isdigit()),
                       key=lambda name: int(name[1:]), reverse=True)
    for name in revisions:
        try:
            ref = head.at(name)
            _, run = _identity(ref)
            if run > limit or run == limit and latest_held:
                continue
            receipt = resolved_payload(verified, verified(ref))
            yield receipt, _original_sources(coords, receipt)
        except FAILURES:
            continue


def _original_sources(coords, receipt):
    found = {}
    for row in receipt["mapping"].get("instruction_sources", ()):
        if row.get("family") != COMMITMENTS:
            continue
        scope = ScopeRef.parse(row["scope"])
        source = SourceFile(coords["archive"], str(scope), row["path"], COMMITMENTS, row["sha256"], row["size"])
        if str(scope) == coords["scope"] and source.path.casefold() == f"campaigns/{coords['campaign']}/commitments.json".casefold():
            found[source.path, source.sha256] = {"path": source.path, "sha256": source.sha256, "size": source.size}
    return list(found.values())


def originals(store, coords, owner):
    with store.read_pass():
        found = {}
        for receipt, sources in _original_receipts(store, coords, owner):
            for source in sources:
                key = source["path"], source["sha256"]
                if key not in found and _original_index(store, coords, source, receipt) is not None:
                    found[key] = source
        return list(found.values())


def _original_index(store, coords, source, receipt):
    expected = SourceFile(coords["archive"], coords["scope"], source["path"], COMMITMENTS, source["sha256"], source["size"])
    pin = expected.pin
    approved = store.check_definition(pin)
    index_path = "/".join(definition_parts(pin))
    if (not isinstance(approved, StoredDefinition) or approved.etag != receipt["written"].get(index_path)
            or held(store, index_path)):
        return None
    try:
        if SourceFile(**approved.envelope.payload["source"]) == expected:
            return pin, file_descriptors(pin, approved.envelope)
    except FAILURES:
        return None
    return None


def _approved_original(store, coords, owner, path, digest):
    for receipt, sources in _original_receipts(store, coords, owner):
        source = next((item for item in sources if (item["path"], item["sha256"]) == (path, digest)),
                      None)
        if source is None:
            continue
        found = _original_index(store, coords, source, receipt)
        if found is not None:
            pin, parts = found
            return source, pin, parts
    raise OriginalUnavailable("The reviewed commitment ledger original is unavailable.")


def _check_original_parts(store, parts):
    if any(held(store, "/".join(definition_parts(SourceRef.parse(part["ref"])))) for part in parts):
        raise OriginalUnavailable("A commitment original chunk has a held version.")


def read_original(store, coords, owner, path, digest, page):
    with store.read_pass():
        source, pin, parts = _approved_original(store, coords, owner, path, digest)
        if type(page) is not int or not 1 <= page <= len(parts):
            raise OriginalUnavailable("Choose an existing commitment original page.")
        _check_original_parts(store, (parts[page - 1],))
        data, pages = file_page(store, pin, owner, page)
        return data, pages, source["size"]


def verify_original(store, coords, owner, path, digest):
    with store.read_pass():
        _, pin, parts = _approved_original(store, coords, owner, path, digest)
        _check_original_parts(store, parts)
        read_file(store, pin, owner)


def manifest_with(index, coords, owner, opened, records):
    heads = dict(opened.manifest.heads) if opened else {}
    for record in records:
        pin = record.address
        heads[f"{pin.kind}/{pin.entity_id}"] = pin.revision
    if opened is not None:
        return replace(opened.manifest, heads=heads)
    return SourceManifest(index.source, owner, heads=heads, extra={MARKER: coords})


def current_correction(store, opened, index, coords, owner, lifetime):
    ref = correction_address(index, lifetime)
    body = head(store, opened.manifest, ref, CORRECTION, owner)
    if body is None:
        return {}, None
    if body["coordinates"] != coords or body["lifetime"] != lifetime or set(body["fields"]) - {"title", "due"}:
        raise OriginalUnavailable("The selected commitment correction has a different lifetime.")
    return body["fields"], str(revision(ref, CORRECTION, owner, body).address)


def lineage_witnesses(store, opened, index, coords, owner, ref, lineage):
    """Pin the exact typed leaves a review relies on, including stand-alone holds."""
    pinned = [ref.at(opened.manifest.heads[f"{ref.kind}/{ref.entity_id}"])]
    active = lineage["lives"].get(lineage["current"])
    sources = [lineage["candidate"]]
    if active:
        sources.append(active["source"])
        correction = correction_address(index, lineage["current"])
        version = opened.manifest.heads.get(f"{correction.kind}/{correction.entity_id}")
        if version:
            pinned.append(correction.at(version))
    for item in filter(None, sources):
        source = item["document"]
        member = load_member(store, index, coords, source, lineage["id"], owner, dependencies=pinned)
        pin = SourceRef.parse(item["member"])
        if revision(pin.unpinned(), MEMBER, owner, member).address != pin or member["digest"] != item["digest"]:
            raise OriginalUnavailable("The commitment lineage refers to a different member approval.")
        pinned.extend((SourceRef.parse(source["edition"]), SourceRef.parse(source["approval"])))
    return witnesses_of(store, pinned)


def witnesses_of(store, pinned):
    witnesses = {}
    for pin in pinned:
        path = "/".join(definition_parts(pin))
        data = store.read_exact(path)
        if data is None or held(store, path):
            raise OriginalUnavailable("An existing commitment proof is missing or held.")
        witnesses[path] = etag(data)
    return witnesses


def is_open(original):
    return original["status"].lower() not in RESOLVED
