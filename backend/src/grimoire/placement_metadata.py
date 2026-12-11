"""Read occurrence metadata from the admitted native subject and image heads."""
import hashlib
from collections.abc import Mapping

from grimoire.core.identity import ImageRef, InstanceRef, LegacyId, OwnerRef, SourceRef
from grimoire.core.index import MissingDefinition

SCHEMA = "grimoire.placement-metadata.v1"


def metadata_ref(source, subject, *, cover=False):
    key = hashlib.sha256(str(subject).encode()).hexdigest()[:24]
    return SourceRef(source, "placement-metadata", ("c-" if cover else "m-") + key)


def local_metadata(view, source, subject, owner, *, cover=False):
    ref = metadata_ref(source, subject, cover=cover)
    try:
        stored = view.index.resolve(ref)
    except MissingDefinition:
        return None
    data = stored.envelope.payload
    if (stored.envelope.owner == owner and stored.envelope.extra.get("schema") == SCHEMA
            and isinstance(data, Mapping) and data.get("subject") == str(subject)):
        return ref, data
    return None


def apply_local(result, found, key):
    if found is None:
        return
    ref, data = found
    result["placement_metadata"] = str(ref)
    descriptions = data.get("descriptions")
    if isinstance(descriptions, Mapping) and isinstance(descriptions.get(key), str):
        result["description"] = descriptions[key]
    subjects = data.get("subjects")
    if isinstance(subjects, Mapping) and key in subjects:
        result["subjects_reviewed"] = True
        if isinstance(subjects[key], (tuple, list)):
            result["subjects"] = [cid for cid in subjects[key] if isinstance(cid, str)]
        else:
            result.pop("subjects", None)


def shared_metadata(view, image, obj):
    from grimoire.mediaapi.views import picture_metadata

    shared = picture_metadata(view, image, obj)
    if not shared:
        return {}
    result = {"shared_metadata": shared}
    if shared["description"] is not None:
        result["description"] = shared["description"]
    payload = view.index.resolve(SourceRef.parse(shared["record"])).envelope.payload
    reviews = payload.get("reviews")
    scopes = reviews.get("subjects") if isinstance(reviews, Mapping) else None
    associations = payload.get("associations")
    if isinstance(scopes, (tuple, list)) and payload.get("v1_scope") in scopes:
        result["subjects_reviewed"] = True
        result["subjects"] = sorted({
            a["id"] for a in associations if isinstance(a, Mapping) and a.get("relation") == "subject"
            and a.get("scope") == payload.get("v1_scope") and a.get("kind") == "character"
            and isinstance(a.get("id"), str)
        }) if isinstance(associations, (list, tuple)) else []
    return result


def describe_slots(view, library, resolution, rows, owner):
    images = {}
    candidates = {}
    for row, raw in zip(rows, resolution.slots):
        if row["state"] != "shown":
            continue
        image = ImageRef.parse(row["image"])
        if image not in images:
            obj, _ = library.read_image(image)
            legacy = (obj.provenance or {}).get("legacy_id")
            try:
                archive = LegacyId.parse(legacy).archive_id if isinstance(legacy, str) else None
            except ValueError:
                archive = None
            images[image] = archive, shared_metadata(view, image, obj)
        archive, shared = images[image]
        row.update(shared)
        origin = resolution.origin(row["slot"])
        layers = resolution.lineage
        if origin and origin.origin not in ("inherited", "adjusted"):
            layers = (resolution.subject,)
        key = (raw.provenance or {}).get("v1_name", row["slot"])
        for subject in layers:
            if isinstance(subject, SourceRef):
                subject = subject.unpinned()
                source = subject.source
            elif isinstance(subject, InstanceRef) or isinstance(subject, OwnerRef) and subject.campaign_id:
                if not archive:
                    continue
                source = f"cast:{archive}:{subject.campaign_id}"
            else:
                source = subject.scope
            cover = isinstance(subject, OwnerRef) and row["slot"] == "cover"
            lookup = source, subject, cover
            if lookup not in candidates:
                candidates[lookup] = local_metadata(view, source, subject, owner, cover=cover)
            apply_local(row, candidates[lookup], key)
