"""Resolve a campaign's imported mechanics for one scene and one recipient."""
from collections.abc import Mapping
import re

from grimoire.chats.codec import chat_from_payload, scope_from_payload
from grimoire.context.model import Origin
from grimoire.context.pack import Candidate
from grimoire.core.identity import SourceRef
from grimoire.import_v1 import read_receipts
from grimoire.import_v1._plan import receipt_source
from grimoire.import_v1.authored_scope import campaign_authored_records
from grimoire.play.historical_pages import history_record
from grimoire.store import StoreError, StoredSource

from .v1_pack import current_revision, open_pack
from .v1_rules import rule_body
from .v1_sheets import authorize_actor_sheet, binding_ref, compiled_rules, read_sheet, resolve_binding, sheet_ref


def _selected(docs, types, text):
    always, typed, keyed = [], [], []
    for doc in docs:
        if doc["always"]:
            always.append(doc)
        elif types.intersection(doc["sheet_types"]):
            typed.append(doc)
        elif len(keyed) < 6 and any(re.search(rf"\b{re.escape(key)}\b", text, re.IGNORECASE) for key in doc["keys"]):
            keyed.append(doc)
    return always + typed + keyed


def eligible_checks(rules, sheet):
    groups = set(rules["sheets"]["sheet_types"][sheet["sheet_type"]].get("groups") or ())
    return [[name, check.get("label", name)] for name, check in rules["checks"].items()
            if name != "_defaults" and set(check.get("requires") or ()) <= groups]


def _summary(detail):
    sheet = detail["sheet"]
    if sheet["errors"]:
        return ["(sheet invalid)"]
    values = {**detail["defaults"], **sheet["fields"]}
    entries = []
    for field in detail["field_definitions"]:
        name = field["key"]
        value = values.get(name)
        if field.get("type") == "resource" and isinstance(value, dict):
            value = f"{value.get('current')}/{value.get('max')}"
        entries.append(f"{name} {value}")
    entries.extend(f"{name} {value}" for name, value in sheet["derived"].items())
    return [" · ".join(entries[i:i + 4]) for i in range(0, len(entries), 4)]


def _location(store, chat, latest, owner, director):
    if not latest:
        return None
    # The campaign's native overlay handles detached, deleted and missing locations.
    for row in campaign_authored_records(store, chat.campaign_id):
        if row["family"] != "locations" or row["id"] != latest:
            continue
        found = store.check_definition(SourceRef.parse(row["ref"]))
        if isinstance(found, str) or found.envelope.owner != owner:
            return None
        policy = found.envelope.payload.get("v1_access", {})
        if director or (policy.get("audience") == "common" and policy.get("activation") == "none"
                        and not policy.get("gates")):
            return "locations", latest, row["name"], None
    return None


def _scene_context(store, record, chat, archive, owner):
    history = history_record(record, chat)
    if history is not None and history.source.archive_id == archive:
        source = store.check_source(receipt_source(archive))
        if isinstance(source, StoredSource) and source.manifest.owner == owner:
            pin = str(history.source.original_ref(chat))
            context = read_receipts(store, archive).report.get("scene_mechanics", {}).get(pin)
            if isinstance(context, Mapping):
                return context.get("location"), context.get("scan_depth", 8)
        return None, 8
    origin = chat_from_payload(chat, record.schema, record.payload).extras.get("v1_import")
    if not isinstance(origin, Mapping):
        return None, 8
    return origin.get("current_location"), origin.get("mechanics_scan_depth", 8)


def scene_rules(store, scene, captured, owner, *, actor, heard, seed=None):
    """Private sheet values go only to their actor or the director. Each keyword window uses what they heard."""
    if captured.scope is None or not captured.scope.extras.get("v1_import"):
        return ()
    with store.read_pass():
        try:
            return _scene_rules(store, scene, owner, actor, heard, seed)
        except (KeyError, TypeError, ValueError, StoreError):
            # A damaged binding cannot grant access to a different module. The Rules page diagnoses it.
            return ()


def _scene_rules(store, scene, owner, actor, heard, seed):
    chat = scene.chat
    scope = store.read(chat.scope).record
    marker = scope_from_payload(chat.scope, scope.schema, scope.payload).extras.get("v1_import")
    if scope.owner != owner or not isinstance(marker, Mapping):
        return ()
    archive = marker["archive_id"]
    binding = binding_ref(archive, str(chat.scope))
    source = store.check_source(binding.source)
    if isinstance(source, str) or f"{binding.kind}/{binding.entity_id}" not in source.manifest.heads:
        return ()
    cache = {}
    pin = resolve_binding(store, archive, str(chat.scope), owner=owner, cache=cache)["pack"]
    if not pin:
        return ()
    pack = open_pack(store, SourceRef.parse(pin), owner=owner)
    rules = compiled_rules(store, pin, owner, cache)
    record = store.read(chat).record
    if record.owner != owner:
        return ()
    location, depth = _scene_context(store, record, chat, archive, owner)
    holders = []
    for who in scene.on_stage:
        if actor is not None and who != actor:
            continue
        source_ref = store.read(who).envelope.payload.get("v1", {}).get("ref")
        if isinstance(source_ref, str) and source_ref.count("/") == 1:
            kind, ident = source_ref.split("/")
            holders.append((kind, ident, scene.names.get(who) or ident, who))
    place = _location(store, chat, location, owner, actor is None)
    if place and (actor is None or actor in scene.on_stage):
        holders.append(place)

    summaries, types = [], set()
    for kind, ident, name, who in holders:
        base = sheet_ref(archive, str(chat.scope), kind, ident, None)
        head = current_revision(store, source.manifest, base, owner)
        if not head:
            continue
        ref = base.at(head)
        try:
            detail = (authorize_actor_sheet(store, ref, who, owner=owner, cache=cache, allow_invalid=True)
                      if who else read_sheet(store, ref, owner=owner, cache=cache))
        except (KeyError, TypeError, ValueError, StoreError):
            continue
        if detail["pack"] != pin or detail["scope"] != str(chat.scope):
            continue
        sheet = detail["sheet"]
        valid = not sheet["errors"]
        if valid:
            types.add(sheet["sheet_type"])
        sheet_origin = Origin("sheet", ref, actor=who, name=f"{kind}:{ident}")
        for line in _summary(detail):
            summaries.append((f"{name}: {line}", sheet_origin))
        if valid:
            options = eligible_checks(rules, sheet)
            if options:
                summaries.append((f"Available checks for {name}: " + ", ".join(label for _, label in options), sheet_origin))

    recent = [line.text for line in heard[-depth:]] if type(depth) is int and depth > 0 else []
    if seed:
        recent.append(seed)
    text = "\n".join(recent)
    selected = [(rule_body(store, pack, doc["path"], owner=owner).strip(), Origin("rule", pack.ref, name=doc["id"]))
                for doc in _selected(rules["rules"], types, text)]
    audience = "common" if actor else "director"
    return tuple(Candidate("lore", (-1, n), line, origin, audience=audience)
                 for n, (line, origin) in enumerate(selected + summaries) if line)
