"""Reviewed V1 decisions about access to historical scene text."""
from __future__ import annotations

import base64
import re
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field

from grimoire.chats.schemas import KNOWLEDGE_BINDING as POLICY
from grimoire.chats.schemas import knowledge_protected
from grimoire.core.identity import ChatRef, LegacyId, ScopeRef, SourceRef
from grimoire.history_original import OriginalUnavailable
from grimoire.migrate_v1._text import safe_id
from grimoire.scene_material import SourceFile, read_file
from grimoire.store import StoredDefinition, StoreError
from grimoire.store.jsonfmt import parse_strict, thaw
from grimoire.store.layout import address_parts, manifest_parts

_ENTRY = re.compile(r"k-[0-9a-f]{8}\Z")
_SCENE = re.compile(r"[0-9a-f]{32}\Z")
_KEY = re.compile(r"[rp]-[0-9A-Za-z_-]{1,128}\Z")
_POST_DIGEST = re.compile(r"[0-9a-f]{16}\Z")
_SCENE_DIGEST = re.compile(r"[0-9a-f]{64}\Z")


@dataclass(frozen=True)
class Entries:
    entries: dict
    intact: bool
    invalid: dict[str, str] = field(default_factory=dict)


def _matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _subject(raw):
    if not isinstance(raw, dict) or not _matches(_SCENE, raw.get("scene")):
        raise ValueError("Invalid V1 knowledge scene.")
    kind, scene = raw.get("kind"), raw["scene"]
    if kind == "scene":
        digest = raw.get("digest")
        if not _matches(_SCENE_DIGEST, digest):
            raise ValueError("Invalid V1 whole scene fingerprint.")
        return {"kind": kind, "scene": scene, "digest": digest}
    posts = raw.get("posts")
    if kind != "posts" or not isinstance(posts, list) or not posts:
        raise ValueError("V1 knowledge needs a scene or posts subject.")
    ranked = {}
    for post in posts:
        if not isinstance(post, dict) or not _matches(_KEY, post.get("key")) or not _matches(_POST_DIGEST, post.get("digest")):
            raise ValueError("Invalid V1 post fingerprint.")
        part, variant = post.get("part", ""), post.get("variant", "")
        if not isinstance(part, str) or not isinstance(variant, str) or (post["key"], part) in ranked:
            raise ValueError("Invalid or repeated V1 post selector.")
        ranked[post["key"], part] = {"key": post["key"], "part": part, "variant": variant, "digest": post["digest"]}
    return {"kind": kind, "scene": scene, "posts": list(ranked.values())}


def _entry(raw):
    if not isinstance(raw, dict) or not isinstance(raw.get("audience"), str):
        raise TypeError("Invalid V1 knowledge audience.")
    audience = raw["audience"]
    audience_name = ""
    if audience != "*":
        kind, _, actor = audience.partition(":")
        label = raw.get("audience_name")
        if kind not in ("characters", "groups") or not safe_id(actor) or not isinstance(label, str) or not label.strip():
            raise ValueError("Invalid named V1 knowledge audience.")
        audience_name = label.strip()
    status, source, note = raw.get("status"), raw.get("source", "manual"), raw.get("note", "")
    if status not in ("knows", "suspects", "unaware") or source not in ("manual", "accepted") or not isinstance(note, str):
        raise ValueError("Invalid V1 knowledge status or provenance.")
    return {"audience": audience, "audience_name": audience_name, "status": status, "subject": _subject(raw.get("subject")),
            "note": note, "source": source, **{key: raw[key] for key in ("created", "updated")
                                               if isinstance(raw.get(key), str) and raw[key]}}


def read_entries(raw: bytes | None) -> Entries:
    """Keep readable statements and separately state whether the tagged reader could trust them as complete."""
    if raw is None:
        return Entries({}, True)
    try:
        doc = thaw(parse_strict(raw))
    except (UnicodeError, ValueError, RecursionError):
        return Entries({}, False, {"document": "unreadable_document"})
    if not isinstance(doc, dict) or doc.get("version", 1) != 1 or not isinstance(doc.get("entries"), dict):
        return Entries({}, False, {"document": "unsupported_document"})
    entries = {}
    invalid = {}
    for key, row in doc["entries"].items():
        if not _matches(_ENTRY, key):
            invalid[key] = "invalid_entry_id"
            continue
        try:
            entries[key] = _entry(row)
        except (TypeError, ValueError):
            invalid[key] = "unreadable_entry"
    return Entries(entries, not invalid, invalid)


def original_posts(raw):
    from grimoire.migrate_v1 import decode_v1_text, parse_frontmatter
    from grimoire.migrate_v1._scenes import parse_posts

    _, body = parse_frontmatter(decode_v1_text(raw))
    return parse_posts(body, [])[0]


def denial_address(post):
    response = post.response.get("response_id")
    part = post.response.get("response_part") or ""
    key = f"r-{response}" if isinstance(response, str) and response else f"p-{post.post_id}" if post.post_id else ""
    return key, part if isinstance(part, str) else ""


def policy_for(store, record, history):
    """A compatible protected chat cannot fall back to presence when its ledger becomes unavailable."""
    binding = record.extra.get(POLICY)
    try:
        if binding is None and not knowledge_protected(record.schema):
            return None if _conflict_free(store, record.address) else Entries({}, False)
        if (not knowledge_protected(record.schema) or not isinstance(binding, Mapping)
                or binding.get("archive") != history.source.archive_id
                or binding.get("campaign") != history.source.campaign or binding.get("pending") is not None):
            return Entries({}, False)
        pin = SourceRef.parse(binding["file"])
        source, definition = _reviewed_file(store, pin, record.owner, history.source.archive_id,
                                            history.ref.scope, f"campaigns/{history.source.campaign}/knowledge.json")
        if not _conflict_free(store, record.address, pin, definition):
            return Entries({}, False)
        return read_entries(read_file(store, source.pin, record.owner))
    except (KeyError, ValueError, TypeError, OSError, StoreError, OriginalUnavailable):
        return Entries({}, False)


def _reviewed_file(store, pin, owner, archive, scope, path, *, owner_custody=False):
    from ._receipts import reviewed_head

    definition = store.check_definition(pin)
    if not isinstance(definition, StoredDefinition) or definition.envelope.owner != owner:
        raise OriginalUnavailable("The imported visibility file is unavailable.")
    source = SourceFile(**definition.envelope.payload["source"])
    if (source.pin, source.archive, source.scope, source.path, source.family) != (
        pin, archive, str(scope), path, "history_knowledge"
    ):
        raise OriginalUnavailable("The imported visibility file has a different owner scope.")
    receipt, _ = reviewed_head(store, source.archive, owner, owner_custody=owner_custody)
    if not any(row.get("family") == source.family and row.get("ref") == str(pin)
               and row.get("scope") == source.scope and row.get("path") == source.path
               for row in receipt["mapping"].get("instruction_sources", ())):
        raise OriginalUnavailable("No review receipt covers this visibility file.")
    return source, definition


def campaign_ledger(store, owner, scope, *, actor_entries=None):
    """Owner inspection of the latest reviewed campaign file, without opening V1."""
    from ._map import MARKER
    from ._plan import read_receipts

    with store.read_pass():
        campaign = store.read(scope).record
        marker = campaign.payload.get(MARKER)
        if campaign.owner != owner or not isinstance(marker, Mapping):
            return None
        origin = LegacyId.parse(marker["legacy_id"])
        if origin.archive_id != marker["archive_id"] or not origin.path.endswith("/campaign.md"):
            raise ValueError("Campaign origin could not be verified.")
        path = origin.path.removesuffix("campaign.md") + "knowledge.json"
        receipt = read_receipts(store, origin.archive_id)
        versions = [row for row in receipt.mapping.get("instruction_sources", ())
                    if row.get("scope") == str(scope) and row.get("path", "").casefold() == path.casefold()
                    and row.get("family") == "history_knowledge"]
        if not versions:
            return None
        latest = versions[-1]
        current, ledger = _inspect_edition(store, owner, origin.archive_id, scope, latest)
        usable = (_projected_entry_ids(store, owner, scope, origin, receipt, ledger, latest["ref"], actor_entries)
                  if (actor_entries is not None and ledger.intact and current["path"] == path
                      and not latest.get("ambiguous_paths")) else set())
        alternatives = []
        for alternate in latest.get("ambiguous_paths", ()):
            if alternate == current["path"]:
                continue
            row = next((item for item in reversed(versions) if item["path"] == alternate), None)
            if row is not None:
                other, _ = _inspect_edition(store, owner, origin.archive_id, scope, row)
                alternatives.append(other)
        rows = []
        for key, row in sorted(ledger.entries.items()):
            reason = latest.get("pending_entries", {}).get(key)
            if not ledger.intact or current["path"] != path or latest.get("ambiguous_paths"):
                reason = "source_unverified"
            if key in usable:
                applicability, reason = "actor_context", None
            elif row["status"] != "unaware":
                applicability, reason = "pending", reason or "knowledge_post_projection_unverified"
            else:
                applicability = "pending" if reason else "withholding"
            rows.append({"id": key, **row, "applicability": applicability, "reason": reason})
        return {**current, "intact": ledger.intact, "rows": rows, "invalid": ledger.invalid, "alternatives": alternatives}


def _projected_entry_ids(store, owner, scope, origin, receipt, ledger, pin, actor_entries):
    from grimoire.play.historical_pages import history_record

    interests = {row["subject"]["scene"] for row in ledger.entries.values() if row["status"] in ("knows", "suspects")
                 and row["audience"].startswith("characters:") and row["subject"]["kind"] == "posts"}
    if not interests:
        return set()
    selected = {}
    for row in receipt.mapping.get("scenes", ()):
        chat = ChatRef.parse(row["chat"])
        if chat.campaign_id != scope.campaign_id:
            continue
        try:
            saved = store.read(chat).record
            history = history_record(saved, chat)
            source = history.source if history is not None else None
            if (source is not None and saved.owner == owner and source.scene_id in interests
                    and source.archive_id == origin.archive_id and source.path == LegacyId.parse(row["legacy_id"]).path):
                selected.setdefault(source.scene_id, set()).add(chat)
        except (StoreError, ValueError):
            continue
    result = set()
    for chats in selected.values():
        if len(chats) != 1:
            continue
        (chat,) = chats
        try:
            policy = store.read(chat).record.extra.get(POLICY)
            if isinstance(policy, Mapping) and policy.get("file") == pin:
                result.update(actor_entries(chat))
        except (StoreError, ValueError, OSError):
            continue
    return result


def _inspect_edition(store, owner, archive, scope, row):
    item = {"path": row["path"], "sha256": row["sha256"], "original": None}
    try:
        source, _ = _reviewed_file(store, SourceRef.parse(row["ref"]), owner, archive, scope, row["path"],
                                   owner_custody=True)
        data = read_file(store, source.pin, owner)
        if source.sha256 != row["sha256"]:
            raise OriginalUnavailable("The reviewed source differs from its receipt.")
    except (KeyError, TypeError, ValueError, OSError, StoreError):
        return item, Entries({}, False)
    item["original"] = base64.b64encode(data).decode("ascii")
    return item, read_entries(data)


def response_author_evidence(store, chat, record, history):
    from grimoire.scene_responses.library import pinned_files

    try:
        files = pinned_files(store, history, record, record.owner)
        pin = files[f"campaigns/{history.source.campaign}/responses.json"][0]
        definition = store.check_definition(pin)
        return isinstance(definition, StoredDefinition) and _conflict_free(store, chat, pin, definition)
    except (KeyError, ValueError, OSError, StoreError):
        return False


def _conflict_free(store, chat, pin=None, definition=None):
    from grimoire.peersync.pairing import pairing_ended
    from grimoire.scene_material import file_descriptors
    from grimoire.sync.turns import open_conflicts

    anchor = "/".join(address_parts(chat))
    paths = () if pin is None else (
        "/".join(manifest_parts(pin.source)), "/".join(address_parts(pin)),
        *("/".join(address_parts(SourceRef.parse(item["ref"]))) for item in file_descriptors(pin, definition.envelope)),
    )
    conflicts, complete = open_conflicts(store, anchor, (anchor,), additional_paths=paths,
                                         ended=lambda peer: pairing_ended(store, peer))
    return complete and not conflicts


def projection_proof(store, record, history):
    """Bind the shared approved source reads and the transcript before using an actor projection."""
    from grimoire.history_original import descriptors
    from grimoire.scene_material import file_descriptors
    from grimoire.scene_responses.library import pinned_files
    from grimoire.scene_responses.selection import read_state
    from ._receipts import reviewed_head

    receipt, proof = reviewed_head(store, history.source.archive_id, record.owner)
    written = receipt["written"]
    paths = dict(proof)
    scope = ScopeRef(history.ref.campaign_id)
    for ref in (scope, history.ref):
        current = store.read(ref)
        if current.record.owner != record.owner:
            raise OriginalUnavailable("The imported history has different campaign ownership.")
        paths["/".join(address_parts(ref))] = current.etag
    opened = store.chat_transcript(history.ref)
    if opened.problems:
        raise OriginalUnavailable("The imported transcript has unverified files.")
    for ref, current in opened.records.items():
        path = "/".join(address_parts(ref))
        if written.get(path) != current.etag:
            raise OriginalUnavailable("The transcript differs from its approved import.")
        paths[path] = current.etag
    original = history.source.original_ref(history.ref)
    exact = _definition_proof(store, original, record.owner, paths)
    for item in descriptors(original, exact.envelope.payload, history.ref, history.source):
        _definition_proof(store, SourceRef.parse(item["ref"]), record.owner, paths)
    files = {SourceRef.parse(record.extra[POLICY]["file"])}
    files.update(pin for pin, _ in pinned_files(store, history, record, record.owner).values())
    for pin in files:
        checked = _definition_proof(store, pin, record.owner, paths)
        for item in file_descriptors(pin, checked.envelope):
            _definition_proof(store, SourceRef.parse(item["ref"]), record.owner, paths)
    if record.extra.get("response_state"):
        from dataclasses import replace

        selection, visited = record.extra["response_state"], set()
        while selection is not None:
            if selection in visited:
                raise OriginalUnavailable("The response selection ancestry repeats a revision.")
            visited.add(selection)
            _definition_proof(store, SourceRef.parse(selection), record.owner, paths)
            state = read_state(store, history, replace(record, extra={**record.extra, "response_state": selection}))
            selection = state["previous"]
    origin = history.source
    admitted = receipt.get("scene_identities", {}).get(str(history.ref), {})
    identity_ok = (admitted.get("unique") is True and admitted.get("identity") == origin.scene_id
                   and admitted.get("campaign") == origin.campaign and admitted.get("sha256") == origin.sha256
                   and admitted.get("legacy_id") == str(LegacyId(origin.archive_id, origin.path)))
    return _visible_proof(store, history.ref, paths), identity_ok, receipt


def _definition_proof(store, pin, owner, paths):
    source = store.read_source(pin.source)
    definition = store.check_definition(pin)
    if (source.manifest.owner != owner or not isinstance(definition, StoredDefinition)
            or definition.envelope.owner != owner):
        raise OriginalUnavailable("An actor history dependency has no verified owner.")
    paths["/".join(manifest_parts(pin.source))] = source.etag
    paths["/".join(address_parts(pin))] = definition.etag
    return definition


def _visible_proof(store, chat, paths):
    from grimoire.peersync.pairing import pairing_ended
    from grimoire.sync.turns import open_conflicts

    anchor = "/".join(address_parts(chat))
    conflicts, complete = open_conflicts(store, anchor, (anchor,), additional_paths=paths, require_kept=True,
                                         ended=lambda peer: pairing_ended(store, peer))
    if conflicts or not complete:
        raise OriginalUnavailable("An actor history dependency has a held version.")
    return tuple(sorted(paths.items()))


def actor_proof(store, chat, actor, pin, owner, etag):
    paths = {"/".join(address_parts(actor)): etag}
    pending = [pin]
    visited = set()
    while pending:
        ref = pending.pop()
        if ref in visited:
            continue
        visited.add(ref)
        definition = _definition_proof(store, ref, owner, paths)
        derivative = definition.envelope.payload.get("derivation", definition.envelope.extra.get("derivation"))
        if isinstance(derivative, Mapping) and isinstance(derivative.get("base"), str):
            pending.append(SourceRef.parse(derivative["base"]))
    return _visible_proof(store, chat, paths)


def guard_basis(store, chat):
    from grimoire.play.historical_pages import history_record
    from grimoire.store import RecordNotFound

    with store.read_pass():
        try:
            stored = store.read(chat)
        except RecordNotFound:
            return None
        try:
            history = history_record(stored.record, chat)
        except ValueError:
            return stored.etag, False
        if history is None:
            return None
        policy = policy_for(store, stored.record, history)
        return stored.etag, policy.intact if policy is not None else None


def dispatch_guard(store, chat, basis, *, projected=None, replay=None):
    if basis is None and replay is None:
        return None

    @contextmanager
    def check():
        from grimoire.play.historical_pages import story_pages
        from grimoire.import_v1.replay_safety import dispatch_basis
        from grimoire.textapi.errors import ApiRefused

        # Hold the same lock that import and sync use through the request write.
        with store.read_pass():
            knowledge_changed = guard_basis(store, chat) != basis
            used_knowledge = basis is not None and basis[1] is True
            if not (used_knowledge and knowledge_changed) and replay is not None and dispatch_basis(store, chat) != replay:
                raise ApiRefused("replay_changed", "V1 replay evidence changed. Reopen the scene before generation.")
            try:
                fresh = (tuple(story_pages(store, chat, "prompt") or ())
                         if not knowledge_changed and projected is not None else None)
            except (StoreError, ValueError, OSError):
                fresh = None
            if knowledge_changed or fresh != projected:
                raise ApiRefused("knowledge_changed", "Imported history visibility changed. Reopen the scene before generation.")
            yield

    return check


def scene_entries(ledger, scene):
    if not ledger.intact or not _matches(_SCENE, scene):
        return Entries({}, ledger.intact and not ledger.entries)
    return Entries({key: row for key, row in ledger.entries.items() if row["subject"]["scene"] == scene}, True)


def scoped_policy(store, record, history):
    ledger = policy_for(store, record, history)
    return None if ledger is None else scene_entries(ledger, history.source.scene_id)


def post_access(ledger, actor, name, key, part, *, author, fingerprints):
    """The first source decision for this post, before the native prompt's secret screen."""
    return post_access_candidates(ledger, actor, name, key, part, author=author, fingerprints=fingerprints)[0]


def post_access_candidates(ledger, actor, name, key, part, *, author, fingerprints):
    """Rank eligible statements so a positive grant can fail the prompt screen without cancelling its alternatives."""
    if not ledger.intact or (not key and any(row["subject"]["kind"] == "posts" for row in ledger.entries.values())):
        return (("unaware", None),)
    ranked = []
    group_post = group_scene = False
    for entry_id, row in ledger.entries.items():
        subject, audience, status = row["subject"], row["audience"], row["status"]
        exact = subject["kind"] == "posts"
        if exact and (key, part) not in {(post["key"], post["part"]) for post in subject["posts"]}:
            continue
        holds = exact and all(fingerprints.get((p["key"], p["part"])) == (p["variant"], p["digest"])
                              for p in subject["posts"])
        if audience.startswith("groups:"):
            if status == "unaware" or status == "suspects" and (holds or not exact):
                group_post |= exact
                group_scene |= not exact
            continue
        named = audience == actor
        if not named and (audience != "*" or actor == author):
            continue
        if status == "suspects" and not exact:
            status = "unaware"
        if status != "unaware":
            if not holds:
                continue
            if not named or not name or name != row["audience_name"]:
                if status == "suspects" and not named:
                    status = "unaware"  # An unimplemented broad suspicion cannot become a witness.
                else:
                    continue
        ranked.append((not exact, not named, row.get("created", ""), status, entry_id))
    if not ranked:
        return ((("unaware" if group_post or group_scene else None), None),)
    ranked.sort(key=lambda row: (("unaware", "suspects", "knows").index(row[3]), row[4]))
    ranked.sort(key=lambda row: row[2], reverse=True)
    ranked.sort(key=lambda row: row[:2])
    ordered = []
    for whole_scene, broad, _, state, entry_id in ranked:
        if group_post and (whole_scene or broad) or group_scene and whole_scene and broad:
            ordered.append(("unaware", None))
            break
        ordered.append((state, entry_id))
        if state == "unaware":
            break
    return tuple(ordered)


def restrict_witnesses(ledger, key, part, unkeyed, witnesses, actor_refs, *, author=None, fingerprints=None):
    """Restrict existing witnesses. A pending grant or suspicion cannot add a witness."""
    if not ledger.intact:
        return frozenset()
    if not ledger.entries:
        return witnesses
    allowed = set(witnesses)
    for row in ledger.entries.values():
        subject = row["subject"]
        posts = subject["kind"] == "posts"
        if posts and (not key or unkeyed):
            return frozenset()
        if row["status"] == "knows" or posts and not any(
            (p["key"], p["part"]) == (key, part) for p in subject["posts"]
        ):
            continue
        if posts and row["status"] == "suspects" and fingerprints and any(
            (p["key"], p["part"]) in fingerprints
            and fingerprints[p["key"], p["part"]] != (p["variant"], p["digest"]) for p in subject["posts"]
        ):
            continue
        audience = row["audience"]
        if audience.startswith("groups:"):
            return frozenset()
        for actor in witnesses:
            ref = actor_refs.get(actor)
            if ref is None or audience == ref or (audience == "*" and ref != author):
                allowed.discard(actor)
    return frozenset(allowed)
