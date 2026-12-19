"""Historical Director planning material. Derive each view from one approved original."""
from __future__ import annotations

import json

from grimoire.core.identity import SourceRef
from grimoire.history_original import OriginalUnavailable
from grimoire.migrate_v1._layout import ROLL_FILES, STORY_FILES
from grimoire.scene_material import SourceFile, file_descriptors, read_file
from grimoire.store.layout import address_parts

from ._receipts import reviewed_head
from .chronicle_view import _scope, held
from . import audit_history, campaign_marks, continuity, review_history, roll_history, weather_history

FILES = {**STORY_FILES, **ROLL_FILES}
FILTERS = {"plot": ("open", "closed"), "ideas": ("used", "active", "dismissed"), **roll_history.FILTERS,
           "continuity": continuity.SECTIONS, **campaign_marks.FILTERS, **audit_history.FILTERS,
           **weather_history.FILTERS, **review_history.FILTERS}
KINDS = {kind: "scene_ideas.json" if kind == "ideas" else kind + ".json" for kind in FILTERS}
KIND_BY_FAMILY = {FILES[name]: kind for kind, name in KINDS.items()}
LIVE = {**roll_history.LIVE, **review_history.LIVE,
        "plot_threads": "advance_plot_threads", "scene_ideas": "use_and_edit_scene_ideas",
        "continuity_decisions": "apply_live_continuity_decisions",
        campaign_marks.PROGRESS: "apply_greeting_availability",
        campaign_marks.NOTICES: "apply_notice_acknowledgements",
        campaign_marks.RULES: "apply_context_rules",
        campaign_marks.HOLDS: "apply_world_update_holds", **audit_history.LIVE, **weather_history.LIVE}
_BREAKS = str.maketrans({c: " " for c in "\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029"})


def _object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Repeated story key")
    return result


def _text(record, key, fallback=""):
    value = record.get(key, fallback)
    return value.strip() if isinstance(value, str) else fallback


def _link(value, keys):
    return (isinstance(value, dict) and all(isinstance(value.get(k), str) for k in keys)
            and _text(value, "ref"))


def _idea(key, record):
    fields = ("title", "premise", "focus", "location", "date", "created", "used_scene", "source", "status")
    row = {k: _text(record, k, key if k == "title" else "") for k in fields}
    row["focus"] = row["focus"].translate(_BREAKS)
    bad = any(k in record and not isinstance(record[k], str) for k in fields)
    status = row["status"].lower()
    if status not in ("active", "used", "dismissed"):
        bad |= "status" in record
        status = "active"
    if row["source"] not in ("user", "llm"):
        bad |= "source" in record
        row["source"] = "user"
    cast = record.get("cast", [])
    drivers = record.get("drivers", [])
    anchor = record.get("time_anchor")
    if not isinstance(cast, list):
        bad, cast = True, []
    if not isinstance(drivers, list):
        bad, drivers = True, []
    refs = [v.strip() for v in cast if isinstance(v, str) and v.strip()]
    links = [{"ref": d["ref"], "action": d["action"]} for d in drivers if _link(d, ("ref", "action"))]
    bad |= len(refs) != len(cast) or len(links) != len(drivers) or not isinstance(record.get("pcless", False), bool)
    if anchor is not None:
        keys = ("ref", "relation", "native")
        anchor = {k: anchor[k] for k in keys} if _link(anchor, keys) else None
        bad |= anchor is None
    row.update(id=key, status=status, cast=refs, pcless=bool(record.get("pcless")), drivers=links, time_anchor=anchor)
    return row, bad


def _thread(key, record):
    beats = record.get("beats", [])
    bad = any(k in record and not isinstance(record[k], str) for k in ("title", "status", "last_scene"))
    if not isinstance(beats, list):
        bad, beats = True, []
    ordered = []
    for beat in beats:
        if not isinstance(beat, dict):
            bad = True
            continue
        bad |= any(not isinstance(beat.get(k), str) for k in ("scene", "text"))
        ordered.append({"scene": _text(beat, "scene"), "text": _text(beat, "text")})
    last = beats[-1] if beats else None
    status = _text(record, "status", "open")
    bad |= status.lower() not in ("open", "advanced", "closed")
    return {"id": key, "title": _text(record, "title", key), "status": status,
            "last_scene": _text(record, "last_scene"), "beats": ordered,
            "latest_beat": _text(last, "text") if isinstance(last, dict) else ""}, bad


def decode(family, data, *, portable=False):
    try:
        if family in review_history.LIVE:
            return review_history.decode(family, data, portable)
        if family in roll_history.LIVE:
            return roll_history.project(family, roll_history.parse(data))
        marks = family in campaign_marks.FAMILIES
        hook = _object if family in ("plot_threads", "scene_ideas") else continuity.DecisionObject
        doc = json.loads(data.decode("utf-8"), object_pairs_hook=hook)
        if marks:
            return campaign_marks.project(family, doc)
        if not isinstance(doc, dict):
            raise ValueError
        if family in weather_history.LIVE:
            return weather_history.project(family, doc)
        if family in audit_history.LIVE:
            return audit_history.project(family, doc)
        if family == "continuity_decisions":
            return continuity.project(doc)
        # Reject unpaired Unicode escapes and non-finite numbers before building an API response.
        json.dumps(doc, allow_nan=False, ensure_ascii=False).encode()
    except (ValueError, RecursionError) as error:
        raise ValueError("Unreadable planning ledger") from error
    rows, issues = [], []
    plot = family == "plot_threads"
    for ordinal, (key, record) in enumerate(doc.items(), 1):
        if not isinstance(record, dict):
            issues.append(ordinal)
            continue
        row, malformed = (_thread if plot else _idea)(key, record)
        if malformed or not key.strip():
            issues.append(ordinal)
        rows.append(row)
    field = "last_scene" if plot else "created"
    rows.sort(key=lambda r: (r[field], r["id"]), reverse=not plot)
    return rows, issues


def describe(row, data):
    portable = bool(row.get("parent_sha256"))
    row["consumers"] = ["chronicle.imported_story_portable" if portable else "chronicle.imported_story_original"]
    row["pending_consumers"] = [LIVE[row["family"]]]
    try:
        _, issues = decode(row["family"], data, portable=portable)
    except ValueError:
        row["pending"] = "unreadable_story_ledger"
        return False
    row["consumers"].append("chronicle.imported_story")
    if issues:
        field = "continuity_review" if row["family"] == "continuity_decisions" else "malformed_record_positions"
        if row["family"] in campaign_marks.FAMILIES:
            field = "campaign_choice_review"
        if row["family"] in audit_history.LIVE:
            field = "campaign_evidence_review"
        if row["family"] in weather_history.LIVE:
            field = "weather_review"
        if row["family"] in roll_history.LIVE:
            field = "roll_history_review"
        if row["family"] in review_history.LIVE:
            field = "review_history_issues"
        row["limitations"] = {field: issues}
    return not issues


def _editions(store, owner, scope, kind, archive=None):
    origin = _scope(store, owner, scope)
    if not origin:
        return {}, {}
    if (archive is not None and archive != origin[0]) or held(store, "/".join(address_parts(scope))):
        raise OriginalUnavailable("Story campaign origin is unavailable")
    archive, campaign = origin
    receipt, _ = reviewed_head(store, archive, owner)
    if not any(row.get("legacy_id") == f"v1:{archive}:campaigns/{campaign}/campaign.md"
               and row.get("campaign_id") == scope.campaign_id for row in receipt["mapping"].get("campaigns", ())):
        raise OriginalUnavailable("The approved campaign does not match the original")
    sources = {}
    for row in receipt["mapping"].get("instruction_sources", ()):
        if row.get("scope") != str(scope) or row.get("family") != FILES[KINDS[kind]]:
            continue
        if row["family"] in roll_history.LIVE and not roll_history.whole(row):
            continue
        parent = row.get("parent_sha256")
        source = SourceFile(archive, str(scope), row["path"], row["family"], row["sha256"], row["size"],
                            parent, row.get("members", ()))
        if parent and (source.family not in review_history.LIVE or source.members != review_history.MEMBERS
                       or row.get("custody") != "selected_members"):
            raise OriginalUnavailable("Unverified portable history")
        if (source.path.rpartition("/")[0] != f"campaigns/{campaign}"
                or source.path.rpartition("/")[2].casefold() != KINDS[kind]
                or not parent and (source.members or row.get("custody") or source.family == review_history.CANDIDATES)
                or row["ref"] != str(source.pin)
                or row.get("status") != ("selected_members" if parent else "verified_original")):
            raise OriginalUnavailable("Unverified planning edition")
        sources[row["ref"]] = source
    if kind in roll_history.FILTERS:
        sources = roll_history.approved_editions(store, owner, archive, campaign, scope, receipt, sources)
    return sources, receipt["written"]


def read_approved(store, owner, source, written):
    index = store.read(source.pin)
    chunks = file_descriptors(source.pin, index.envelope)
    for ref in (source.pin, *(SourceRef.parse(item["ref"]) for item in chunks)):
        path = "/".join(address_parts(ref))
        if held(store, path) or store.read(ref).etag != written.get(path):
            raise OriginalUnavailable("Unverified planning file")
    return read_file(store, source.pin, owner)


def verified(store, owner, scope, kind, edition, *, archive=None):
    with store.read_pass():
        sources, written = _editions(store, owner, scope, kind, archive)
        if not isinstance(edition, str) or edition not in sources:
            raise OriginalUnavailable("Choose a reviewed planning edition")
        source = sources[edition]
        return source, read_approved(store, owner, source, written)


def _matches(value, needle):
    if isinstance(value, dict):
        return any(_matches(v, needle) for v in value.values())
    if isinstance(value, list):
        return any(_matches(v, needle) for v in value)
    return isinstance(value, str) and needle in value.casefold()


def view(store, owner, scope, kind, edition, query, status, offset, *, scene=None, posts=None, weather=None, send=None):
    with store.read_pass():
        sources, written = _editions(store, owner, scope, kind)
        editions = [{"edition": ref, "path": source.path, "sha256": source.parent_sha256 or source.sha256,
                     **({"portable_sha256": source.sha256} if source.parent_sha256 else {})}
                    for ref, source in sources.items()]
        if edition is None:
            if len(editions) != 1:
                return {"editions": editions, "selected": None}
            edition = editions[0]["edition"]
        source = sources[edition]
        data = read_approved(store, owner, source, written)
    result = {"editions": editions, "selected": edition}
    try:
        rows, issues = decode(source.family, data, portable=bool(source.parent_sha256))
    except ValueError:
        return {**result, "unreadable": True}
    if kind == "pins" and scene is not None:
        campaign_marks.preview(rows, scene, posts)
    if kind == "attempts" and send:
        result["recorded"] = any(row["id"] == ":".join(send) for row in rows)
    if kind == "weather":
        if weather is not None:
            result["weather"] = weather_history.preview(rows, *weather)
        weather_history.for_display(rows)
    if kind == "plot" and status == "open":
        rows = [r for r in rows if r["status"].lower() != "closed"]
    elif status != "all":
        rows = [r for r in rows if r["status"].lower() == status]
    if query:
        needle = query.casefold()
        rows = [r for r in rows if _matches(r, needle)]
    page = rows[offset:offset + 20]
    if kind == "rolls":
        roll_history.display_page(page)
    return {**result, "issues": issues, "rows": page, "total": len(rows), "offset": offset}
