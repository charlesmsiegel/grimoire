"""Saved private V1 inventories and scoped import proposals."""
from __future__ import annotations

import json
import os
import re
import unicodedata
import uuid
from collections import Counter
from pathlib import Path

from grimoire.core.identity import validate_segment
from grimoire.migrate_v1 import (
    Options, SourceChanged, _interpret, migration_roots, scan,
)
from grimoire.migrate_v1._context import Context
from grimoire.migrate_v1._fs import Snapshot, difference_diagnostic
from grimoire.progress import phase
from grimoire.store.diskops import _sync_directory, is_link

from ._catalog_files import CatalogFiles, digest, encoded, identity
from ._catalog_scope import Scope, compact, standalone_members
from ._map import ImportRefused
from ._plan import _now, plan_verified, read_receipts
from ._response_lengths import EVIDENCE, capture_catalog, matches_catalog, review_inputs

FORMAT = "grimoire.v1-catalog/1"
RULES = "0.2.1-scanner/3"
_PRE_RESPONSE_RULES = "0.2.1-scanner/2"


def _changed():
    return ImportRefused("The selected V1 evidence changed. Refresh the inventory and preview again.", "source_changed")


def _entry_changes(before, after):
    fields = ("type", "disposition", "size",
              "digest availability" if before[3] is None or after[3] is None else "content", "flat record spelling")
    return [field for field, old, new in zip(fields, before, after, strict=True) if old != new]


def _group_evidence(campaigns, selected):
    return {r["id"]: r["group_identity"] for r in campaigns if r["id"] in selected and "group_identity" in r}


def _bad():
    return ImportRefused("The inventory is missing, damaged or outdated. Refresh it before importing.", "catalog_invalid")


def origin(path, key):
    return digest(encoded([os.path.normcase(str(path)), list(key)]))


def _summary(m):
    actors = Counter((r["scope"], r["scope_id"]) for r in m["actors"])
    scenes = Counter(r["campaign"] for r in m["scenes"])
    return {"worlds": [{"id": r["id"], "name": r["name"], "actors": actors["world", r["id"]]} for r in m["worlds"]],
            "campaigns": [{"id": r["id"], "name": r["name"], "world": r["world"], "world_status": r["world_status"],
                           "semantics": r["semantics"], "actors": actors["campaign", r["id"]],
                           "scenes": scenes[r["id"]]} for r in m["campaigns"]],
            "standalone": [{"id": k} for k in sorted(standalone_members(m))],
            "packs": [{"id": p["id"], "name": p["name"], "members": len(p["members"])}
                      for p in m.get("mechanics_packs", ())],
            "counts": m["counts"], "findings": m["findings"], "losses": m["losses"], "unresolved": m["unresolved"]}


class Catalog:
    def __init__(self, store, *, home=None, environ=None, clock=None):
        self.store, self.environ = store, environ
        self.home, self.clock = Path(home or Path.home()), clock or _now
        self.files = CatalogFiles(self.home, store.root, environ)

    def _binding(self, archive):
        validate_segment(archive, "archive_id")
        path = self.files.folder(trusted=True) / (digest(encoded(archive)) + ".json")
        try:
            b = json.loads(self.files.read(path))
        except FileNotFoundError:
            return None
        except (OSError, UnicodeError, ValueError) as error:
            raise _bad() from error
        if (not isinstance(b, dict) or b.get("archive_id") != archive or b.get("destination") != str(self.store.root)
                or b.get("destination_key") != list(identity(self.store.root)) or type(b.get("source")) is not str
                or not isinstance(b.get("source_key"), list) or not re.fullmatch("[a-f0-9]{32}", str(b.get("generation")))):
            raise _bad()
        return b

    def _data(self, b, key):
        if (b.get("format"), b.get("rules"), b.get("unicode")) != (FORMAT, RULES, unicodedata.unidata_version):
            raise _bad()
        path = self.files.folder(trusted=False) / (b["generation"] + "-" + key + ".json")
        try:
            raw = self.files.read(path)
            if digest(raw) != b.get(key):
                raise _bad()
            return json.loads(raw)
        except (OSError, UnicodeError, ValueError) as error:
            raise _bad() from error

    def check_current(self, archive, generation):
        b = self._binding(archive)
        if not b or generation != b["generation"]:
            raise ImportRefused("The inventory was refreshed or removed. Preview this selection again.", "stale_catalog")
        if b["status"] != "ready_for_review":
            raise ImportRefused("The inventory is blocked. Fix the source and refresh.", "blocked")
        return b

    def _approve(self, archive, generation):
        """Check local evidence under the approval lock. The frozen V1 folder may be offline."""
        b = self.check_current(archive, generation)
        for part in ("summary", "evidence"):
            self._data(b, part)

    def check_origin(self, archive, source, source_key):
        binding = self._binding(archive)
        if binding and (binding["source"], binding["source_key"]) != (str(source), list(source_key)):
            raise ImportRefused("Another source owns this archive ID. Choose another archive ID.", "archive_source_conflict")
        return binding

    def refresh(self, source, archive_id, *, expected_generation=None, reconciliation=None):
        src, dst = migration_roots(source, self.store.root, home=self.home, environ=self.environ)
        # Resolving an explicitly supplied symlink would turn its target into a permanently trusted identity.
        raw = Path(source).expanduser().absolute()
        if any(is_link(p) for p in (raw, *raw.parents)):
            raise ImportRefused("Choose the real source directory to register an archive.", "unsafe_paths")
        source_key, dest_key = identity(src), identity(dst)
        with self.store.lock:
            prev = self.check_origin(archive_id, src, source_key)
            observed = prev["generation"] if prev else None
            if expected_generation is not None and expected_generation != observed:
                raise ImportRefused("The inventory was refreshed. Open its current generation.", "stale_catalog")
            receipts = read_receipts(self.store, archive_id)
        for trusted in (False, True):
            self.files.folder(trusted=trusted, source=src)
        catalog_evidence = {}

        def capture(snapshot, manifest):
            catalog_evidence[EVIDENCE] = capture_catalog(snapshot, manifest)

        try:
            manifest = scan(source, archive_id=archive_id, destination=dst, home=self.home, environ=self.environ,
                            _capture_catalog=capture).manifest
        except SourceChanged as error:
            phase(f"source_changed - {error.diagnostic}")
            raise
        fingerprint = manifest["source_fingerprint"]
        if receipts.report.get("source_origin") not in (None, origin(src, source_key)):
            raise ImportRefused("Another source owns this archive ID. Choose another archive ID.", "archive_source_conflict")
        if not prev and receipts.run and (receipts.report.get("source_fingerprint") != fingerprint and
                                          receipts.report.get("source_origin") != origin(src, source_key)):
            token = digest(encoded([str(src), source_key, fingerprint, receipts.head_etag, archive_id, dest_key]))
            if reconciliation != token:
                error = ImportRefused("Confirm reconciliation of the previous receipt with this full scan, or choose another archive ID.",
                                      "reconciliation_required")
                error.details = {"confirmation": token, "run": receipts.run, "previous": receipts.report.get("source_fingerprint"),
                                 "scanned": fingerprint, "archive_id": archive_id}
                raise error
        phase("Saving V1 inventory", len(manifest["entries"]), "entries")
        generation = uuid.uuid4().hex
        b = {"format": FORMAT, "rules": RULES, "unicode": unicodedata.unidata_version, "archive_id": archive_id,
             "source": str(src), "source_key": list(source_key), "destination": str(dst),
             "destination_key": list(dest_key), "generation": generation, "scanned_at": self.clock(),
             "source_fingerprint": fingerprint, "status": manifest["status"]}
        folder = self.files.folder(trusted=False, source=src, create=True)
        binding_attempted = False
        try:
            for key, value in (("summary", _summary(manifest)), ("evidence", {**compact(manifest), **catalog_evidence})):
                data = encoded(value)
                b[key] = digest(data)
                self.files.publish(folder / f"{generation}-{key}.json", data, trusted=False, source=src)
            with self.store.lock:
                if identity(src) != source_key or identity(dst) != dest_key:
                    phase("source_changed - catalog binding check: source or destination root identity changed")
                    raise _changed()
                if (self.check_origin(archive_id, src, source_key) != prev
                        or read_receipts(self.store, archive_id).head_etag != receipts.head_etag):
                    raise ImportRefused("The archive changed during registration. Refresh again.", "stale_catalog")
                state = self.files.folder(trusted=True, source=src, create=True)
                binding_attempted = True
                self.files.publish(state / (digest(encoded(archive_id)) + ".json"), encoded(b), trusted=True, source=src)
                if observed:
                    self._discard_generation(folder, observed, src)
        except BaseException:
            if binding_attempted:
                self._discard_after_binding_error(archive_id, folder, src, generation, observed)
            else:
                self._discard_generation(folder, generation, src)
            raise
        return self.open(archive_id)

    def _discard_generation(self, folder, generation, source):
        for part in ("summary", "evidence"):
            self.files.discard(folder / f"{generation}-{part}.json", source=source)

    def _discard_after_binding_error(self, archive_id, folder, source, candidate, previous):
        # replace() can fail while syncing an already-replaced pointer. Another refresh can
        # also win before cleanup acquires the lock. Only remove files known to be inactive.
        with self.store.lock:
            try:
                binding = self._binding(archive_id)
                active = binding["generation"] if binding else None
                if previous and not active:
                    return
                if previous and active and active != previous:
                    _sync_directory(self.files.folder(trusted=True, source=source))
            except (OSError, ImportRefused):
                return  # Keep uncertain generations and propagate the original publication error.
            for generation in (candidate, previous):
                if generation and generation != active:
                    self._discard_generation(folder, generation, source)

    def open(self, archive_id):
        with self.store.lock:
            b = self._binding(archive_id)
            if not b:
                raise ImportRefused("No saved inventory with this archive name. Scan its V1 folder.", "no_catalog")
            view = self._data(b, "summary")
            receipts = read_receipts(self.store, archive_id)
        for family in ("worlds", "campaigns"):
            prior = {r.get("legacy_id"): r.get("source" if family == "worlds" else "campaign_id")
                     for r in receipts.mapping.get("sources" if family == "worlds" else "campaigns", ())}
            for row in view[family]:
                row["last_import"] = receipts.report.get("scope_history", {}).get(family, {}).get(row["id"])
                name = "world.md" if family == "worlds" else "campaign.md"
                row["previous_mapping"] = prior.get(f"v1:{archive_id}:{family}/{row['id']}/{name}")
        return {**{k: b[k] for k in ("archive_id", "generation", "source", "source_fingerprint", "scanned_at", "status")},
                **view, "provider_calls": 0}

    def plan(self, archive_id, generation, selection, *, handle, owner, verification="scoped"):
        with self.store.lock:
            b = self.check_current(archive_id, generation)
            if b.get("format") == FORMAT and b.get("rules") == _PRE_RESPONSE_RULES:
                phase("source_changed - V1 Preview inventory requires a refresh for response preferences")
                raise _changed()
            original = self._data(b, "evidence")
            receipts = read_receipts(self.store, archive_id)
        if EVIDENCE not in original:
            phase("source_changed - V1 Preview inventory requires a refresh for response preferences")
            raise _changed()
        src, dst = migration_roots(b["source"], self.store.root, home=self.home, environ=self.environ)
        if list(identity(src)) != b["source_key"]:
            phase("archive_source_conflict - V1 Preview binding: registered source root identity changed")
            raise ImportRefused("This source changed identity. Choose the registered archive or another ID.", "archive_source_conflict")
        scope = Scope(original, selection, receipts)
        if verification not in ("scoped", "full"):
            raise ImportRefused("Choose scoped or full verification.", "invalid_selection")
        full = scope.whole or verification == "full"
        if not full and (scope.members.unbounded or scope.evidence.unbounded):
            raise ImportRefused("This selection has an unbounded source lookup. Choose explicit full verification.",
                                "full_verification_required")
        options = Options(includes=None if full else scope.visits, cache_reads=True)
        phase("Verifying full V1 inventory" if full else "Verifying selected V1 inventory")
        snap = None
        try:
            snap = Snapshot.take(str(src), options, phase_label="Hashing reviewed V1 inputs")
            expected = {r["path"]: (r["kind"], r["disposition"], r["size"], r["sha256"], r.get("flat_lower_alias", False))
                        for r in original["entries"]
                        if full or scope.compares(r["path"].split("/"))}
            observed = {p: (e.kind, e.disposition, e.size, e.sha256) for p, e in snap.entries.items()
                        if full or scope.compares(p.split("/"))}
            named = {p: (*value, snap.entries[p].flat_lower_alias) for p, value in observed.items()}
            root_changed = list(snap._root_identity) != b["source_key"]
            if named != expected or root_changed:
                detail = difference_diagnostic(expected, named, _entry_changes,
                                               stage="V1 Preview inventory comparison", root_changed=root_changed)
                phase(f"source_changed - {detail}")
                raise _changed()
            if not matches_catalog(snap, scope.response_lengths):
                raise _changed()
            manifest = _interpret(Context(snap, archive_id))
            if manifest["status"] == "blocked":
                phase("source_changed - V1 Preview interpretation: source interpretation became blocked")
                raise _changed()
            manifest.update(archive_id=archive_id, source_fingerprint=b["source_fingerprint"])
            projected = scope.projection(manifest)
            recorded_samplers = original.get("scene_sampling", {})
            live_samplers = projected.get("scene_sampling", {})
            if full and "catalog" in recorded_samplers and recorded_samplers["catalog"] != live_samplers.get("catalog"):
                raise _changed()
            recorded_sampling = recorded_samplers.get("lookups", {})
            live_sampling = live_samplers.get("lookups", {})
            sampling_paths = recorded_sampling.keys() | live_sampling.keys() if full else scope.sampling_paths
            if any(recorded_sampling.get(path) != live_sampling.get(path) for path in sampling_paths):
                raise _changed()
            if _group_evidence(projected["campaigns"], scope.campaigns) != _group_evidence(original["campaigns"], scope.campaigns):
                phase("source_changed - V1 Preview scope: selected campaign group identity changed")
                raise _changed()
            if not full:
                prior = scope.projection(original)
                # Partial interpretation can issue a warning about an intentionally unselected version.
                # Keep only findings reproduced from the authoritative inventory.
                registered = {encoded(row) for row in prior["findings"]}
                projected["findings"] = [row for row in projected["findings"] if encoded(row) in registered]
                # Cross-check all fields of each selected actor/campaign/scene (including casts and post hashes).
                # Other scopes may supply supporting metadata; missing evidence must surface before review.
                current_facts, original_facts = scope.proof(compact(projected)), scope.proof(prior)
                for key, value in current_facts.items():
                    if encoded(value) != encoded(original_facts[key]):
                        raise ImportRefused(f"Selected {key} depend on additional evidence. Choose explicit full verification.",
                                            "full_verification_required")
            phase("Planning selected V1 items", len(scope.worlds) + len(scope.campaigns), "items")
            description = scope.describe()
            description["scope_digest"] = digest(encoded([description, sorted(named.items())]))
            plan = plan_verified(self.store, projected, snap.read, scope.selection, handle=handle, owner=owner,
                                 clock=self.clock, reviewed_scope=description, source_origin=origin(src, b["source_key"]),
                                 instruction_origin=(src, b["source_key"]),
                                 expected_receipts=(receipts.manifest_etag, receipts.head_etag),
                                 scope_evidence=scope.coverage(observed),
                                 reviewed_visits=options.includes,
                                 response_inputs=review_inputs(snap, scope.response_lengths),
                                 guard=lambda: self._approve(archive_id, generation))
            snap.verify_unchanged()
            self.check_current(archive_id, generation)
            return plan
        except SourceChanged as error:
            phase(f"source_changed - V1 Preview scanner: {error.diagnostic}")
            raise _changed() from error
        finally:
            if snap is not None:
                snap.close()
