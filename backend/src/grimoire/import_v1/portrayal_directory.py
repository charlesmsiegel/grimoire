"""The imported world's two-tier cast directory is a private input to the scene director."""
from collections import defaultdict
from collections.abc import Mapping
import json
import re

from grimoire.core import DIRECTOR
from grimoire.core.identity import InstanceRef, LegacyId, SourceRef
from grimoire.memory import PLAY_COLLECTION
from grimoire.play.scene import NOW
from grimoire.store import StoredDefinition
from grimoire.textapi import ApiRefused

from ._map import MARKER
from .authored_scope import _scope
from .campaign_dossiers import offstage
from .portrayal_sidecars import Coordinate, FieldEvidence, guidance, policy_for_scope, scene_original_pin


def offstage_dossiers(runner, context, receipts):
    if runner.memory is None:
        return []
    scene = context.scene
    active = []
    for row in receipts.mapping.get("actors", ()):
        actor = InstanceRef.parse(row["ref"])
        if (actor.campaign_id != scene.chat.campaign_id or actor in scene.on_stage or
                not row["v1_ref"].startswith("characters/") or scene.controller(actor) != DIRECTOR):
            continue
        memory = runner.memory.dossier(actor, PLAY_COLLECTION, as_of=NOW, requested_by=DIRECTOR)
        paragraphs = [entry.text for entry in memory.standing()]
        if paragraphs:
            head = runner.store.check_definition(SourceRef.parse(row["derives_from"]))
            if isinstance(head, StoredDefinition):
                active.append({"name": head.name, "dossier": "\n".join(paragraphs), "ref": str(actor)})
    return active


def _suggested(context, known, dismissed):
    fragments = []
    for actor in context.scene.on_stage:
        try:
            instance = context.captured.snapshot.instance(actor)
            if instance.source is None:
                continue
            definition = context.captured.snapshot.definition(instance.source)
            v1 = definition.extras.get("v1")
            if not isinstance(v1, Mapping) or v1.get("format") == "persona_md":
                continue
            data = json.loads(v1["text"])["data"]
            fragments.extend(data[k] for k in ("description", "personality", "scenario", "first_mes", "mes_example")
                             if isinstance(data.get(k), str))
        except (LookupError, TypeError, ValueError, AttributeError, RecursionError):
            return set()
    scan = "\n".join(fragments)
    return {r["id"] for r in known if r["id"] not in dismissed and
            re.search(r"\b" + re.escape(r["name"]) + r"\b", scan, re.IGNORECASE)}


def _known(runner, context, archive, cast, overlay, evidence):
    scene = context.scene
    _, pins, originals = evidence.archive(archive)
    skipped = set(overlay["appearance_roster"]) | set(overlay["deleted"])
    for actor, stored in context.view.instances.items():
        if actor.campaign_id == scene.chat.campaign_id:
            v1 = stored.envelope.payload.get("v1", {})
            if isinstance(v1, Mapping):
                skipped.add(v1.get("ref"))
            source = stored.envelope.payload.get("source")
            if isinstance(source, str):
                pin = SourceRef.parse(source)
                head = context.view.index.resolve(pin) if context.view.index.check(pin) is None else None
                if head and head.ref.source in (overlay["parent"], cast):
                    imported = head.envelope.payload.get("v1")
                    if isinstance(imported, Mapping):
                        skipped.add("characters/" + imported.get("record", ""))
    root = LegacyId.parse(overlay["owner"]).path.removesuffix("/campaign.md")
    world = f"worlds/{overlay['v1_parent']}"
    by_actor = defaultdict(lambda: defaultdict(dict))
    for legacy, bare in pins:
        if bare.source not in (overlay["parent"], cast) or bare.kind != "character":
            continue
        path = LegacyId.parse(legacy).path
        owner, separator, relative = path.partition("/characters/")
        if not separator or owner not in (world, root) or relative.count("/") != 1:
            continue
        aid, version = relative.split("/")
        actor = "characters/" + aid
        if actor in skipped or (owner == world and actor in overlay["detached"]):
            continue
        if not version.endswith(".json") or context.view.index.check(bare) is not None:
            continue
        by_actor[aid][owner][version[:-5]] = bare
    result = []
    for aid, roots in sorted(by_actor.items()):
        active = root if root in roots else world
        versions = roots[active]
        representative = versions.get("default") or next(iter(versions.values()))
        local = Coordinate(archive, cast, root + "/characters/" + aid, "tagline")
        base = Coordinate(archive, overlay["parent"], world + "/characters/" + aid, "tagline")
        if all(c.source not in context.view.sources for c in (local, base)):
            continue
        head = context.view.index.resolve(representative)
        try:
            tag = guidance(runner.store, runner.handle, runner.owner, head.ref, "tagline", scene.chat.campaign_id,
                           evidence=evidence)
        except ApiRefused:
            continue
        if tag["effective"]:
            provenance = originals.get(local.legacy) or originals.get(base.legacy) or {}
            result.append({"id": aid, "name": provenance.get("family_name") or head.name or aid,
                           "tagline": tag["effective"], "versions": sorted(versions)})
    return result


def cast_directory(runner, context):
    with runner.store.read_pass():
        scope = _scope(runner.store, context.scene.chat.campaign_id)
        marker = scope.extras.get(MARKER)
        if not isinstance(marker, Mapping):
            return (), ()
        archive = marker["archive_id"]
        evidence = FieldEvidence(runner.store)
        scoped = evidence.campaign(archive, context.scene.chat.campaign_id)
        if not scoped or not scoped[1].get("verified") or "appearance_roster" not in scoped[1]:
            return (), ()
        cast, overlay = scoped
        active = offstage(runner.store, runner.owner, context.scene, evidence)
        active.extend(offstage_dossiers(runner, context, evidence.archive(archive)[0]))
        known = _known(runner, context, archive, cast, overlay, evidence)
        limit = policy_for_scope(scope, runner.portrayal_policy).offscene_known_limit
        if limit and len(known) > limit:
            original = scene_original_pin(runner.store, context.scene.chat, archive, runner.owner)
            dismissed = overlay.get("dismissed_suggestions", {}).get(original, ())
            mentioned = _suggested(context, known, dismissed)
            selected = {r["id"] for r in sorted(known, key=lambda r: r["id"] not in mentioned)[:limit]}
            known = [r for r in known if r["id"] in selected]
        sections = []
        if active:
            sections.append("Elsewhere in this campaign:\n" + "\n".join(f"{r['name']}: {r['dossier']}" for r in active))
        if known:
            sections.append("Other characters in this world:\n" + "\n".join(
                f"{r['name']} ({', '.join(r['versions'])}): {r['tagline']}" for r in known))
        return tuple(sections), tuple(row["dossier"] for row in active)
