"""Qualified public group state for an explicit Director request."""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

from grimoire.cards.v1_access import policy_matches
from grimoire.context.model import MAX_KEYS, safe_text, valid_key
from grimoire.core.identity import LegacyId, ScopeRef, SourceRef
from grimoire.core.inference import InferenceStage
from grimoire.generation.brief import DirectorBrief, fit_director_group_state, leaks
from grimoire.import_v1._authored_overlay import ENTITY, KIND
from grimoire.import_v1.authored_scope import _scope
from grimoire.import_v1.group_state import LABELS, _bindings, _open
from grimoire.import_v1.portrayal_sidecars import FieldEvidence
from grimoire.migrate_v1._text import split_list
from grimoire.store import StoreError, StoredDefinition
from grimoire.store.layout import definition_parts, manifest_parts, scope_parts
from grimoire.textapi.errors import ApiRefused

from .scene import _table_known

_MAX_POSTS = 8
_FIELDS = tuple(name for name in LABELS if name != "secrets")
_BASIC_CONTROLS = {
    "secondary_keys": "", "key_logic": "and_any", "scan_depth": "", "sticky": "0", "cooldown": "0",
    "recursion": "both", "priority": "100", "keep": "false", "owners": "", "known_by": "",
    "present": "", "presence": "",
}
# Metadata from the released group editor that does not gate its own direct match.
_GROUP_METADATA = frozenset(("name", "keys", "secrecy", "sd_prompt", "group_type", "leader", "members", "headquarters"))
_FAILURES = (ApiRefused, KeyError, TypeError, ValueError, OSError, StoreError)


@dataclass
class GroupContext:
    brief: DirectorBrief
    groups: list[dict]
    pending: list[dict]
    basis: tuple


def _visible_posts(scene, turns):
    players = frozenset(scene.players)
    if not _table_known(scene):
        return None
    body = []
    for turn in turns:
        body.extend(post.text for post in turn.posts if not post.private and players.issubset(post.audience))
        kept = turn.kept
        if kept is None:
            continue
        native_narration = _native_director_lines(turn) if kept.origin == "generated" and turn.origin != "opening" else set()
        visible = [line for line in kept.shown()
                   if line.actor is not None or (line.speaker, line.text, line.audience) in native_narration]
        if kept.on_stage is None:
            body.extend(line.text for line in visible if players.issubset(line.audience))
            continue
        recorded = frozenset(kept.players or ())
        if not recorded or not players.issubset(recorded):
            continue
        for line in visible:
            audible = players.issubset(line.audience) if players else not recorded.isdisjoint(line.audience)
            if audible:
                body.append(line.text)
    return tuple(body[-_MAX_POSTS:])


def _native_director_lines(turn):
    # Compare copies the kept lines, while the accepted calls remain on their source takes.
    return {(line.speaker, line.text, line.audience)
            for take in turn.takes if take.origin == "generated" and take.state in ("proposed", "kept")
            and any(call.phase == "main" and call.stage is InferenceStage.DIRECTOR_GENERATION
                    and call.actor_id is None and call.status == "accepted" for call in take.calls)
            for line in take.shown() if line.actor is None}


def qualified_keys(payload):
    """Only direct keys with released defaults, under a verified public access policy."""
    if not policy_matches(payload) or payload["v1_record"]["family"] != "groups":
        return (), "unverified_group"
    if payload["v1_access"]["audience"] != "common":
        return (), "protected_group"
    meta = payload["v1_record"]["frontmatter"]
    if (meta.keys() - _GROUP_METADATA - _BASIC_CONTROLS.keys()
            or any(meta.get(key, "") not in ("", default) for key, default in _BASIC_CONTROLS.items())):
        return (), "activation_pending"
    keys = split_list(meta.get("keys", ""))
    if not 0 < len(keys) <= MAX_KEYS or not all(valid_key(key) for key in keys):
        return (), "activation_pending"
    return keys, None


def _normalized(text):
    return " ".join(text.casefold().split())


def _echoes_secret(fields, name):
    visible = [_normalized(text) for text in (name, *(fields[field] for field in _FIELDS))]
    protected = [_normalized(line) for line in fields["secrets"].splitlines() if line.strip()]
    return any(re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", text)
               for phrase in protected for text in visible)


def _eligible(fields, name, brief):
    values = (name, *fields.values())
    return (_safe_fields(fields, name)
            and not any(leaks(value, brief.hidden, brief.exposed) for value in values))


def _safe_fields(fields, name):
    return (all(not value.strip() or safe_text(value, 20000) for value in (name, *fields.values()))
            and not _echoes_secret(fields, name))


def _matches(keys, posts):
    return any(re.search(r"\b" + re.escape(key) + r"\b", post, re.IGNORECASE) for key in keys for post in posts)


def _uncontested(store, path, dependencies):
    from grimoire.peersync.pairing import pairing_ended
    from grimoire.sync.turns import open_conflicts

    conflicts, complete = open_conflicts(store, path, (path,), ended=lambda peer: pairing_ended(store, peer),
                                         additional_paths=dependencies)
    if conflicts or not complete:
        raise ValueError("The group source has a kept or unverified revision.")


def _definition(store, pin):
    found = store.check_definition(pin)
    if not isinstance(found, StoredDefinition) or not isinstance(found.envelope.payload, Mapping):
        raise ValueError("Group definition unavailable.")
    return found


def _reviewed_policy(receipt, campaign, coordinate):
    expected = str(LegacyId(coordinate.archive, coordinate.folder.split("/groups/", 1)[0] + "/campaign.md"))
    reviewed = receipt.report.get("group_activation", {}).get(campaign)
    if isinstance(reviewed, Mapping) and reviewed.get("legacy_id") == expected:
        status = reviewed.get("policy")
        if status == "direct_keywords":
            return None
        if status in ("group_scan_depth_pending", "group_pins_pending", "group_recursion_pending"):
            return status
    return "group_policy_unverified"


def _premises(store, owner, campaign, world, coordinate, pin, receipt):
    from grimoire.import_v1._receipts import INDEX_SCHEMA, RECEIPT_ENTITY, RECEIPT_KIND

    archive = coordinate.archive
    archive_source = f"import:{archive}"
    overlay = f"overlay:{archive}:{campaign}"
    cast = f"cast:{archive}:{campaign}"
    sources = dict.fromkeys((archive_source, overlay, cast, pin.source))
    if world is not None and pin.source != cast:
        sources[world.source] = None
    manifests = {}
    for name in sources:
        found = store.check_source(name)
        if found == "missing_source" and name == cast and pin.source != cast:
            continue
        if isinstance(found, str) or found.manifest.owner != owner:
            raise ValueError("The group source is unavailable.")
        manifests[name] = found
        sources[name] = found.etag
    if sources[archive_source] != receipt.manifest_etag or receipt.head_etag is None:
        raise ValueError("The group activation receipt is unavailable.")
    receipt_pin = SourceRef(archive_source, RECEIPT_KIND, RECEIPT_ENTITY, f"r{receipt.run}")
    receipt_definition = _definition(store, receipt_pin)
    if receipt_definition.etag != receipt.head_etag:
        raise ValueError("The group activation receipt changed.")
    pages = (receipt_definition.envelope.payload["pages"]
             if receipt_definition.envelope.extra.get("schema") == INDEX_SCHEMA else ())
    overlay_revision = manifests[overlay].manifest.heads.get(f"{KIND}/{ENTITY}")
    if overlay_revision is None:
        raise ValueError("The group overlay is unavailable.")
    overlay_pin = SourceRef(overlay, KIND, ENTITY, overlay_revision)
    overlay_definition = _definition(store, overlay_pin)
    definition = _definition(store, pin)
    dependencies = ["/".join(manifest_parts(name)) for name in sources]
    dependencies.extend("/".join(definition_parts(ref)) for ref in (pin, overlay_pin, receipt_pin))
    dependencies.extend("/".join(definition_parts(SourceRef.parse(page["ref"]))) for page in pages)
    _uncontested(store, "/".join(scope_parts(ScopeRef(campaign))), dependencies)
    return definition.envelope.payload, (tuple(sources.items()), receipt.head_etag, str(overlay_pin),
                                         overlay_definition.etag, definition.etag)


def _open_group(store, owner, coordinate, evidence):
    source, data, _, fields, _ = _open(store, owner, coordinate, evidence)
    original = evidence.archive(coordinate.archive)[2][coordinate.legacy]
    refs = [coordinate.ref.at(source.manifest.heads["guidance/current"]), SourceRef.parse(original["ref"])]
    if data.get("previous") is not None:
        refs.append(SourceRef.parse(data["previous"]))
    refs.extend(SourceRef.parse(pin) for pin in data["original"]["chunks"])
    _uncontested(store, "/".join(manifest_parts(coordinate.source)),
                 ["/".join(definition_parts(ref)) for ref in refs])
    return source, fields


def coverage_status(store, owner, campaign, group, source_path):
    evidence = FieldEvidence(store)
    for pin, coordinate, item in _bindings(store, owner, campaign, evidence):
        if pin.unpinned() != group.unpinned() or coordinate.path != source_path:
            continue
        receipt = evidence.archive(coordinate.archive)[0]
        reason = _reviewed_policy(receipt, campaign, coordinate)
        if reason is None:
            definition, _ = _premises(store, owner, campaign, _scope(store, campaign).world, coordinate, pin, receipt)
            _, reason = qualified_keys(definition)
        if reason:
            return {"status": "pending", "reason": reason}
        _, fields = _open_group(store, owner, coordinate, evidence)
        if not _safe_fields(fields, item["name"]):
            return {"status": "pending", "reason": "protected_group_state"}
        outcome = {"status": "supported", "reason": "explicit_director_keyword_activation"}
        if fields["secrets"].strip():
            outcome["withheld_fields"] = ["secrets"]
            if not any(fields[field].strip() for field in _FIELDS):
                outcome.update(status="pending", reason="group_secrets_withheld")
        return outcome
    raise ValueError("The reviewed group is no longer effective in this campaign.")


def context(store, owner, scene, turns, brief, budget, *, response_guidance=None):
    posts = _visible_posts(scene, turns)
    groups, pending, revisions = [], [], []
    campaign = scene.chat.campaign_id
    try:
        evidence = FieldEvidence(store)
        world = _scope(store, campaign).world
        bindings = _bindings(store, owner, campaign, evidence)
    except _FAILURES:
        bindings = []
    for pin, coordinate, item in bindings:
        shown = {"ref": str(pin)}
        try:
            receipt = evidence.archive(coordinate.archive)[0]
            policy = _reviewed_policy(receipt, campaign, coordinate)
            if policy is not None:
                pending.append({**shown, "reason": policy})
                continue
            definition, premises = _premises(store, owner, campaign, world, coordinate, pin, receipt)
            keys, reason = qualified_keys(definition)
            if reason:
                pending.append({**shown, "reason": reason})
                continue
            if posts is None or not posts and scene.imported is not None:
                pending.append({**shown, "reason": "post_window_unavailable"})
                continue
            if not _matches(keys, posts):
                continue
            source, fields = _open_group(store, owner, coordinate, evidence)
        except _FAILURES:
            pending.append({**shown, "reason": "group_state_unavailable"})
            continue
        name = item["name"]
        if not _eligible(fields, name, brief):
            pending.append({**shown, "reason": "protected_group_state"})
            continue
        if fields["secrets"].strip():
            pending.append({**shown, "reason": "group_secrets_withheld"})
        visible = {key: fields[key] for key in _FIELDS if fields[key].strip()}
        if not visible:
            continue
        lines = "\n".join(f"{LABELS[key]}: {text}" for key, text in visible.items())
        candidate = fit_director_group_state(brief, f"Campaign group state:\n{name}\n{lines}", budget.max_tokens,
                                             response_guidance=response_guidance)
        if candidate is None:
            pending.append({**shown, "reason": "group_state_over_budget"})
            continue
        brief = candidate
        groups.append({**shown, "name": name, "fields": visible})
        revisions.append((str(pin), source.etag, premises))
    return GroupContext(brief, groups, pending, (posts, tuple(revisions)))
