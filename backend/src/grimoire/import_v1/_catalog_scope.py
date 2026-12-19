"""Compute the live filesystem lookups that can affect one reviewed import selection."""
from __future__ import annotations

import unicodedata
from collections import defaultdict
from collections.abc import Mapping

from grimoire.core.identity import SourceRef
from grimoire.migrate_v1 import _layout, _text
from grimoire.migrate_v1._fs import calendar_plugin_lookup
from grimoire.migrate_v1._sampling import DIRECTORY as SAMPLER_DIRECTORY, scoped_lookups

from ._art_collections import collection_members, foreign_greeting_collections, greeting_collection_keys
from ._catalog_files import digest, encoded
from ._map import ImportRefused, Selection, revision_of
from ._response_lengths import PRESETS, selected_catalog


def fold(path: str) -> str:
    return unicodedata.normalize("NFC", path).casefold()


class Witness:
    """Exact locations (including absent names), complete subtrees, and their ancestors."""
    def __init__(self):
        self.exact = set()
        self.trees = set()
        self.ancestors = set()
        self.actor_dirs = set()
        self.unbounded = False

    def add(self, path: str, *, tree=False):
        parts = path.split("/")
        if any(p in ("", ".", "..") or "\\" in p or "\x00" in p for p in parts):
            self.unbounded = True
            return
        key = fold(path)
        (self.trees if tree else self.exact).add(key)
        self.ancestors.update(fold("/".join(parts[:i])) for i in range(1, len(parts)))

    def contains(self, path: str) -> bool:
        key = fold(path)
        if key in self.exact or key in self.trees:
            return True
        parts = key.split("/")
        if key.rpartition("/")[0] in self.actor_dirs:
            if _layout.classify(tuple(parts), False).family in {"actor_meta", "actor_sidecar", "card", "persona"}:
                return True
        return any("/".join(parts[:i]) in self.trees for i in range(1, len(parts)))

    def visits(self, parts) -> bool:
        path = "/".join(parts)
        return fold(path) in self.ancestors or self.contains(path)


def _picks(raw, key, inventory):
    value = raw.get(key, [])
    if not isinstance(value, list) or any(type(v) is not str for v in value):
        raise ImportRefused(f"Choose {key} by inventory ID.", "invalid_selection")
    ids = set(value)
    if len(ids) != len(value) or ids - inventory.keys():
        raise ImportRefused(f"Unknown or repeated {key} in this inventory.", "invalid_selection")
    return ids


def standalone_members(manifest):
    from grimoire.migrate_v1._layout import standalone_header
    from grimoire.migrate_v1._text import safe_id

    return {r["path"].rpartition("/")[0]: r["path"] for r in manifest["entries"]
            if r["kind"] == "file" and standalone_header(r["path"]) and safe_id(r["path"].split("/")[1])}


class Scope:
    def __init__(self, manifest, raw, receipts):
        fields = {"worlds", "campaigns", "standalone", "packs", "whole_library", "parent_policy", "overrides",
                  "replay_bindings", "preserve_sources"}
        if not isinstance(raw, Mapping) or set(raw) - fields:
            raise ImportRefused("Choose a world, a campaign or the whole library.", "invalid_selection")
        self.archive = manifest["archive_id"]
        worlds = {r["id"]: r for r in manifest["worlds"]}
        campaigns = {r["id"]: r for r in manifest["campaigns"]}
        packs = {r["id"]: r for r in manifest.get("mechanics_packs", ())}
        self.packs = _picks(raw, "packs", packs)
        self.worlds, self.campaigns = _picks(raw, "worlds", worlds), _picks(raw, "campaigns", campaigns)
        self.standalone = _picks(raw, "standalone", standalone_members(manifest))
        self.whole = raw.get("whole_library", False)
        self.preserve_sources = raw.get("preserve_sources", False)
        if type(self.preserve_sources) is not bool or self.preserve_sources and self.whole is not True:
            raise ImportRefused("Source editions require Whole library.", "invalid_selection")
        self.policy = raw.get("parent_policy", "required")
        if (type(self.whole) is not bool or self.policy not in ("required", "whole")
                or self.whole and (self.worlds or self.campaigns or self.standalone or self.packs)):
            raise ImportRefused("Choose individual items or the whole library.", "invalid_selection")
        if self.whole:
            self.worlds, self.campaigns, self.packs = set(worlds), set(campaigns), set(packs)
        if not self.whole and not (self.worlds or self.campaigns or self.standalone or self.packs):
            raise ImportRefused("Select a character, world, campaign or rules pack first.", "empty_selection")
        self.members, self.evidence = Witness(), Witness()
        self.response_lengths = selected_catalog(manifest, self.campaigns, self.whole)
        self.response_paths = {path for _, path in self.response_lengths["lookups"].values() if path}
        self.response_paths.update(row["path"] for row in self.response_lengths["headers"].values() if row.get("path"))
        for root in self.standalone:
            self.members.add(root, tree=True)
        self.evidence.add("config.md")
        sampling = manifest.get("scene_sampling", {})
        self.sampling_paths = set()
        if self.whole:
            self.members.add(SAMPLER_DIRECTORY, tree=True)
        else:
            for path, lookup in scoped_lookups(sampling, self.campaigns).items():
                self.sampling_paths.add(path)
                self.members.add(path)
                if (reached := lookup.get("path")) is not None:
                    self.members.add(reached)
        if self.campaigns:
            for name in ("regex.json", "prompt_layout.json"):
                self.members.add(name)
        self.full_worlds = set(self.worlds)
        self.parents = set()
        self.dependencies = {}
        self.asset_roots = defaultdict(set)
        self.related = defaultdict(set)
        self.related_trees = set()
        self.parent_of = {}
        prior_versions = {r["legacy_id"]: r["ref"] for r in receipts.mapping.get("definitions", ())}
        prior_siblings = {}
        for actor in manifest["actors"]:
            if actor["scope"] != "world":
                continue
            for v in actor["versions"]:
                prior = prior_versions.get(f"v1:{self.archive}:{v['path']}")
                if prior:
                    prior_siblings.setdefault(actor["path"], []).append((v, SourceRef.parse(prior)))
        entry_hashes = {r["path"]: r["sha256"] for r in manifest["entries"]}
        for cid in sorted(self.campaigns):
            campaign = campaigns[cid]
            self.members.add(campaign["path"], tree=True)
            wid = campaign.get("world")
            local_map = campaign["path"] + "/plotmap.json"
            header_path = campaign["path"] + "/campaign.md"
            self._lookup(header_path, local_map)
            for path in campaign.get("group_identity", {}).get("witnesses", ()):
                self._lookup(header_path, path)
            if campaign["world_status"] == "case_variant":
                if not self.whole:
                    raise ImportRefused("The campaign parent has ambiguous spelling.", "unresolved_campaign")
                continue
            if campaign["world_status"] != "resolved":
                continue
            if campaign["semantics"] == "resolved" and local_map not in entry_hashes and "plotmap" not in campaign["deleted"]:
                self._lookup(header_path, f"worlds/{wid}/plotmap.json")
            self.parents.add(wid)
            if campaign["semantics"] == "resolved":
                self.parent_of[cid] = wid
            if self.policy == "whole":
                self.full_worlds.add(wid)
            header = worlds[wid]["path"]
            required = {header}
            for basename in ("default_prompt.md", "regex.json"):
                dependency = f"worlds/{wid}/{basename}"
                self.members.add(dependency)
                self.related[campaign["path"] + "/campaign.md"].add(dependency)
                required.add(dependency)
            self.members.add(header)
            campaign_header = campaign["path"] + "/campaign.md"
            self.related[campaign_header].add(header)
            if campaign["semantics"] != "resolved":
                self.dependencies[cid] = sorted(required)
                continue
            self._lookup(campaign_header, f"worlds/{wid}/tracker.json")
            for a in campaign["appearances"]:
                if not a.get("valid"):
                    continue
                actor, version = a["ref"].partition("/")[2], a["version"]
                base = a["base_kind"]
                if base not in _layout.ACTOR_BASES or not _text.safe_id(actor) or not _text.safe_id(version):
                    continue
                root = f"worlds/{wid}/{base}/{actor}"
                meta, suffix = ("character.md", ".json") if base == "characters" else ("pc.md", ".md")
                if a.get("provenance") == "emergent":
                    self.evidence.add(f"{root}/{meta}")
                    self.evidence.add(f"{root}/{version}{suffix}")
                    continue
                self.members.add(f"{root}/{meta}")
                self.members.add(f"{root}/{version}{suffix}")
                self._version_art(cid, root, version)
                required.update([f"{root}/{meta}", f"{root}/{version}{suffix}"])
                self.related[campaign_header].update([f"{root}/{meta}", f"{root}/{version}{suffix}"])
                self.claim_witnesses(wid, f"{actor}.{version}")
                for other, prior_ref in prior_siblings.get(root, ()):
                    previous = other["path"]
                    if prior_ref.revision == revision_of(entry_hashes[previous]):
                        self.members.add(previous)
                        required.add(previous)
                        self.claim_witnesses(wid, f"{actor}.{other['id']}")
            self.dependencies[cid] = sorted(required)
        for wid in self.full_worlds:
            self.members.add(f"worlds/{wid}", tree=True)
        # A resolved parent depends on the spelling of its world's directory and header.
        for row in campaigns.values():
            if row["id"] in self.campaigns and row.get("world"):
                self.evidence.add(f"worlds/{row['world']}/world.md")
        bindings = [(worlds[wid]["path"], worlds[wid].get("module")) for wid in self.full_worlds]
        for cid in self.campaigns:
            campaign = campaigns[cid]
            wid = campaign.get("world")
            module = campaign.get("meta", {}).get("module") or worlds.get(wid, {}).get("module")
            bindings.append((campaign["path"] + "/campaign.md", module))
        bindings.extend((row["path"], row["module"]) for row in manifest.get("mechanics_sheets", ())
                        if row["scope"] == "world" and row["scope_id"] in self.full_worlds)
        for header, mid in bindings:
            if not mid or mid == "none":
                continue
            if mid in packs:
                self.packs.add(mid)
                self.related[header].update(row["path"] for row in packs[mid]["members"])
                self.related[header].update(row["path"] for row in packs[mid].get("climates", ()))
            elif _text.safe_id(mid):
                self.evidence.add(f"modules/{mid}/module.md")
        for mid in self.packs:
            for path in packs[mid].get("climate_paths", ()):
                self.evidence.add(path)
            for climate in packs[mid].get("climates", ()):
                self.members.add(climate["path"])
            if packs[mid].get("origin", "user") == "user":
                self.members.add(packs[mid]["path"], tree=True)
            else:
                self.evidence.add(f"modules/{mid}/module.md")
        self._parent_visibility(manifest, entry_hashes)
        self._media(manifest)
        # A required art tree includes expression settings and unsupported legacy files as
        # well as placements. Keep their membership visible to the reviewer and the receipt.
        files = {entry["path"] for entry in manifest["entries"] if entry["kind"] == "file"}
        if self.related_trees:
            for path in files:
                ancestor = path.rpartition("/")[0]
                while ancestor:
                    if ancestor in self.related_trees:
                        self.related[ancestor].add(path)
                    ancestor = ancestor.rpartition("/")[0]
        for cid, roots in self.asset_roots.items():
            media = self.related_paths(roots) & files
            self.dependencies[cid] = sorted(set(self.dependencies[cid]) | media)
        proposed = Selection.proposed(manifest)
        overrides = raw.get("overrides", {})
        if not isinstance(overrides, dict) or set(overrides) - {"worlds", "campaigns"}:
            raise ImportRefused("Invalid target ID overrides.", "invalid_selection")
        selected_maps = []
        for key, table, ids, defaults, prior_key, field in (
                ("worlds", worlds, self.full_worlds | self.parents, proposed.worlds, "sources", "source"),
                ("campaigns", campaigns, self.campaigns, proposed.campaigns, "campaigns", "campaign_id")):
            prior = {row["legacy_id"]: row[field] for row in receipts.mapping.get(prior_key, ())}
            values = overrides.get(key, {})
            if not isinstance(values, dict) or set(values) - ids or not all(type(v) is str for v in values.values()):
                raise ImportRefused("An override must name a selected ID.", "invalid_selection")
            result = {}
            for k in ids:
                where = table[k]["path"] + ("/campaign.md" if key == "campaigns" else "")
                target = values.get(k, prior.get(f"v1:{self.archive}:{where}", defaults.get(k)))
                if target:
                    result[k] = target
                elif not self.whole:
                    raise ImportRefused("Choose a valid destination ID for this item.", "missing_target_id")
            selected_maps.append(result)
        declined = receipts.report.get("selection_skip", receipts.report.get("skipped", ()))
        self.selection = Selection(*selected_maps, skip=frozenset(declined),
                                   unproposed=tuple(v for v in proposed.unproposed if self.whole),
                                   standalone=self.whole or bool(self.standalone), packs=frozenset(self.packs),
                                   replay_bindings=raw.get("replay_bindings", ()))

    def _version_art(self, campaign, actor_root, version):
        tree = f"{actor_root}/assets/{version}"
        self.members.add(tree, tree=True)
        self.asset_roots[campaign].add(tree)
        self.related[f"campaigns/{campaign}/campaign.md"].add(tree)
        self.related_trees.add(tree)

    def claim_witnesses(self, wid, entity):
        root = f"worlds/{wid}"
        for base in _layout.FLAT_KINDS:
            self.evidence.add(f"{root}/{base}/{entity}.md")
        for cut, char in enumerate(entity):
            if char != ".":
                continue
            aid, vid = entity[:cut], entity[cut + 1:]
            for base, meta, ext in (("characters", "character.md", ".json"), ("pcs", "pc.md", ".md")):
                self.evidence.add(f"{root}/{base}/{aid}/{meta}")
                self.evidence.add(f"{root}/{base}/{aid}/{vid}{ext}")

    def _lookup(self, source, path, *, tree=False):
        self.evidence.add(path, tree=tree)
        self.related[source].add(path)
        if tree:
            self.related_trees.add(path)

    def related_paths(self, roots):
        paths = set(roots)
        pending = list(paths)
        while pending:
            extra = self.related.get(pending.pop(), set()) - paths
            paths.update(extra)
            pending.extend(extra)
        return paths

    def _parent_visibility(self, manifest, entry_hashes):
        """Campaign-local definitions and references resolve against the actual parent, even without an appearance."""
        parents = self.parent_of
        campaigns = {r["id"]: r for r in manifest["campaigns"]}
        dependencies = defaultdict(set)
        flat = {r["path"]: r for r in manifest["records"]}
        for entry in manifest["entries"]:
            if entry["family"] != "campaign_group_state":
                continue
            _, cid, _, group, _ = entry["path"].split("/")
            if cid in parents and _text.safe_id(group):
                self._lookup(entry["path"], f"worlds/{parents[cid]}/groups/{group}.md")
        for row in manifest["records"]:
            if row["scope"] != "campaign" or row["scope_id"] not in parents:
                continue
            root = f"worlds/{parents[row['scope_id']]}"
            source = row["path"]
            self._lookup(source, f"{root}/{row['kind']}/{row['id']}.md")
            for ref in row["refs"]:
                kind, _, rid = ref["target"].partition(":")
                if ref["status"] == "malformed":
                    continue
                if ref["field"] == "version":
                    rid, _, version = rid.partition("/")
                    if _text.safe_id(rid) and _text.safe_id(version):
                        cid = row["scope_id"]
                        coord = f"characters/{rid}"
                        header = f"{root}/{coord}/character.md"
                        locked = f"{root}/{coord}/{version}.json"
                        self._lookup(source, locked)
                        if (ref["status"] == "resolved" and f"campaigns/{cid}/{coord}/character.md" not in entry_hashes
                                and coord not in campaigns[cid]["deleted"] and coord not in campaigns[cid]["detached"]
                                and header in entry_hashes and locked in entry_hashes):
                            for path in (header, locked):
                                self.members.add(path)
                                dependencies[cid].add(path)
                            self.claim_witnesses(parents[cid], f"{rid}.{version}")
                    else:
                        self.evidence.unbounded = True
                if not _text.safe_id(rid):
                    self.evidence.unbounded = True
                    continue
                if kind in _layout.ACTOR_BASES:
                    meta = "character.md" if kind == "characters" else "pc.md"
                    self._lookup(source, f"{root}/{kind}/{rid}/{meta}")
                elif kind in _layout.FLAT_KINDS:
                    cid = row["scope_id"]
                    coord = f"{kind}/{rid}"
                    target = f"{root}/{coord}.md"
                    self._lookup(source, target)
                    if (ref["status"] == "resolved" and f"campaigns/{cid}/{coord}.md" not in entry_hashes
                            and coord not in campaigns[cid]["deleted"] and coord not in campaigns[cid]["detached"]
                            and target in flat):
                        self.members.add(target)
                        dependencies[cid].add(target)
                        # Reproduce the parent row's own symbolic reference statuses for the review.
                        for member in flat[target]["refs"]:
                            family, _, key = member["target"].partition(":")
                            if member["field"] == "version":
                                actor, _, version = key.partition("/")
                                if _text.safe_id(actor) and _text.safe_id(version):
                                    self._lookup(target, f"{root}/characters/{actor}/{version}.json")
                            elif _text.safe_id(key):
                                if family in _layout.FLAT_KINDS:
                                    self._lookup(target, f"{root}/{family}/{key}.md")
                                elif family in _layout.ACTOR_BASES:
                                    name = "pc.md" if family == "pcs" else "character.md"
                                    self._lookup(target, f"{root}/{family}/{key}/{name}")
        for cid, paths in dependencies.items():
            self.dependencies[cid] = sorted(paths.union(self.dependencies[cid]))
        actors = {r["path"]: r for r in manifest["actors"]}
        detached = {c["id"]: set(c["detached"]) for c in manifest["campaigns"] if c["id"] in parents}
        copies = defaultdict(set)
        for actor in actors.values():
            if actor["scope"] != "campaign" or actor["scope_id"] not in parents or not actor["meta_path"]:
                continue
            root = f"worlds/{parents[actor['scope_id']]}/{actor['base']}/{actor['id']}"
            header = "character.md" if actor["base"] == "characters" else "pc.md"
            self._lookup(actor["meta_path"], f"{root}/{header}")
            parent = actors.get(root)
            cid = actor["scope_id"]
            if parent and parent["meta_path"] and f"{actor['base']}/{actor['id']}" not in detached[cid]:
                for version in actor["versions"]:
                    local = version["path"]
                    parent_version = root + "/" + local.rsplit("/", 1)[1]
                    self._lookup(local, parent_version)
                    if entry_hashes.get(local) and entry_hashes[local] == entry_hashes.get(parent_version):
                        self.members.add(parent["meta_path"])
                        self.members.add(parent_version)
                        self._version_art(cid, root, version["id"])
                        self.claim_witnesses(parents[cid], f"{actor['id']}.{version['id']}")
                        copies[cid].update((parent["meta_path"], parent_version))
            if parent:
                # Even a version or sidecar without metadata creates an actor identity for copy classification.
                proof = parent["meta_path"] or next((v["path"] for v in parent["versions"]), None)
                self._lookup(actor["meta_path"], proof or f"{root}/{parent['sidecars'][0]}")
            else:
                self.evidence.add(root)
                self.evidence.actor_dirs.add(fold(root))
        for cid, paths in copies.items():
            self.dependencies[cid] = sorted(paths.union(self.dependencies[cid]))
            self.related[f"campaigns/{cid}/campaign.md"].update(paths)

    def _media(self, manifest):
        images = manifest["images"]
        for layer in images["expression_layers"]:
            o = layer["owner"]
            if o["scope"] == "campaign" and o["scope_id"] in self.parent_of:
                parent = self.parent_of[o["scope_id"]]
                root = f"worlds/{parent}/{o['base']}/{o['record']}/assets/{o['version']}/expressions"
                self._lookup(layer["path"], root, tree=True)
        for p in images["placements"]:
            owner = p["owner"]
            if (owner["scope"] == "campaign" and owner["scope_id"] in self.parent_of and
                    p["area"] == "record" and owner["base"] not in ("cover", "library")):
                rest = p["path"].split("/", 2)[2]
                self._lookup(p["path"], f"worlds/{self.parent_of[owner['scope_id']]}/{rest}")
        # A selected Markdown URL can refer to art elsewhere. Include precisely the named owner slots.
        for row in images["references"]:
            if self.members.contains(row["source"]) and row["kind"] == "local":
                slot = row["slot"]
                if slot["base"] == "collection":
                    if ("/greetings/" in row["source"] and row["source"].startswith("worlds/")
                            and slot["scope"] == "world" and _text.safe_id(slot["scope_id"])
                            and _text.HEX32.fullmatch(slot["record"])):
                        self._lookup(row["source"], f"worlds/{slot['scope_id']}/assets/image-collections/{slot['record']}.json")
                    continue
                if "/greetings/" in row["source"] and row["source"].startswith("worlds/"):
                    from ._placement_metadata import greeting_target_files
                    for path in greeting_target_files(row):
                        self._lookup(row["source"], path)
                if row["resolved_through"] == "campaign_overlay":
                    cid = row["source"].split("/")[1]
                    owners = [f"campaigns/{cid}"]
                    if cid in self.parent_of:
                        owners.append(f"worlds/{self.parent_of[cid]}")
                else:
                    owners = [f"{slot['scope']}s/{slot['scope_id']}"]
                for owner in owners:
                    root = (f"{owner}/assets/images" if slot["base"] == "library" else
                            f"{owner}/{slot['base']}/{slot['record']}/assets/{slot['version']}")
                    for name in _text.decoded_names(slot["name"]):
                        self._lookup(row["source"], f"{root}/image-refs/{name}.json")
                        for ext in _layout.IMAGE_EXTS:
                            self._lookup(row["source"], f"{root}/{name}.{ext}")
        uses = defaultdict(set)
        for _, collection, positions, _ in foreign_greeting_collections(images, self.members.contains):
            for i in positions:
                member = collection["members"][i]["member"]
                if collection["format"] == 2:
                    uses[member].add(collection["path"])
                else:
                    root = f"worlds/{collection['world']}/assets/images"
                    self._lookup(collection["path"], f"{root}/image-refs/{member}.json")
                    for ext in _layout.IMAGE_EXTS:
                        self._lookup(collection["path"], f"{root}/{member}.{ext}")
        for p in images["placements"]:
            if p.get("image") and (self.members.contains(p["path"]) or self.evidence.contains(p["path"])):
                uses[p["image"]].add(p["path"])
        for collection in images["collections"]:
            if collection["format"] == 2 and self.members.contains(collection["path"]):
                for member in collection_members(collection) or ():
                    uses[member].add(collection["path"])
        for obj, referring in uses.items():
            if not _text.IMAGE_ID.fullmatch(obj):
                continue
            path = f"assets/image-store/objects/{obj[4:6]}/{obj}.json"
            self.evidence.add(path)
            for source in referring:
                self.related[source].add(path)
        for row in images["objects"]:
            if row["id"] in uses and row.get("addressable") and row.get("blob_sha256"):
                sha = row["blob_sha256"]
                for ext in _layout.IMAGE_EXTS:
                    self._lookup(row["path"], f"assets/image-store/blobs/{sha[:2]}/{sha}.{ext}")

    def coverage(self, observed):
        """Evidence for each named scope, independent of unrelated siblings selected in the same review."""
        owned = defaultdict(set)
        for path in observed:
            parts = path.split("/", 2)
            if len(parts) == 3:
                owned[tuple(parts[:2])].add(path)
        result = {}
        for family, ids in (("worlds", self.full_worlds | self.parents), ("campaigns", self.campaigns), ("modules", self.packs)):
            for key in ids:
                if family == "worlds" and key not in self.full_worlds:
                    roots = {f"worlds/{key}/world.md"}
                else:
                    roots = owned[family, key]
                paths = self.related_paths(roots)
                result[family, key] = paths, digest(encoded([(p, observed.get(p)) for p in sorted(paths)]))
        return result

    def visits(self, parts):
        preset_root = len(parts) == 1 and fold(parts[0]) == PRESETS and self.response_lengths["lookups"]
        return bool(preset_root) or self.compares(parts)

    def compares(self, parts):
        return (self.members.visits(parts) or self.evidence.visits(parts) or "/".join(parts) in self.response_paths
                or bool(self.campaigns) and calendar_plugin_lookup(parts))

    def describe(self):
        return {"worlds": sorted(self.worlds), "campaigns": sorted(self.campaigns), "packs": sorted(self.packs),
                "whole_library": self.whole,
                **({"preserve_sources": True} if self.preserve_sources else {}),
                **({"standalone": sorted(self.standalone)} if self.standalone else {}),
                **({"replay_bindings": list(self.selection.replay_bindings)} if self.selection.replay_bindings else {}),
                "parent_policy": self.policy, "dependencies": self.dependencies, "full_worlds": sorted(self.full_worlds)}

    def proof(self, projected):
        """Committed semantic fields for selected rows; unrelated reverse indexes never enter a proposal."""
        ii, images = projected["identity_candidates"], projected["images"]
        claimants = ii["definitions"]
        keys = {r["legacy_id"] for r in claimants}
        candidates = {r["candidate"]["text"] for r in claimants if r.get("candidate")}
        result = {k: projected[k] for k in ("worlds", "campaigns", "actors", "scenes", "records",
                                            "unresolved", "losses")}
        result["greeting_collection_keys"] = projected.get("greeting_collection_keys", {})
        result["mechanics_sheets"] = projected.get("mechanics_sheets", [])
        result["mechanics_packs"] = projected.get("mechanics_packs", [])
        result["tracker_settings"] = projected.get("tracker_settings", {})
        result["warnings"] = [r for r in projected["findings"] if r["severity"] != "info"]
        result.update(definitions=claimants, instances=ii["instances"],
                      links=[r for r in ii["proposed_links"] if {r["subject"], r["object"]} <= candidates],
                      groups=[[r["path"], sorted(v for v in r["members"] if v in keys)]
                              for r in ii["portrayal_groups"] if any(v in keys for v in r["members"])])
        for k in ("placements", "legacy_images", "expression_layers", "campaign_layering", "references"):
            result[k] = images[k]
        # Older scanners attempted to resolve individual members of malformed collections.
        # Their statuses can differ when that unowned media is absent from a scoped verification.
        # The manifest file's bytes are verified in full in either case.
        result["collections"] = [r if collection_members(r) is not None else {**r, "members": []}
                                 for r in images["collections"]]
        result["objects"] = [r for r in images["objects"] if self.evidence.contains(r["path"])]
        result["blobs"] = [{k: v for k, v in r.items() if k != "objects"} for r in images["blobs"]
                           if self.evidence.contains(r["path"])]
        return result

    def projection(self, manifest):
        """Keep exactly the fields the mapper consumes. Witnesses can withhold a candidate but never become one."""
        if self.whole:
            return {**manifest, "artwork_whole_library": True, "preserve_sources": self.preserve_sources}
        m = dict(manifest)
        m["artwork_full_worlds"] = self.full_worlds
        owned = self.members.contains
        m["entries"] = [r for r in m["entries"] if not r["path"].startswith(("characters/", "pcs/")) or owned(r["path"])]
        m["greeting_collection_keys"] = greeting_collection_keys(manifest["images"], owned)
        m["reviewed_placement_sidecars"] = {r["path"] for r in m["entries"]
                                           if r["family"] == "asset_sidecar" and owned(r["path"])}
        m["worlds"] = [r for r in m["worlds"] if r["id"] in self.parents | self.full_worlds]
        m["campaigns"] = [{**r, "inheritance": [], "appearances": r["appearances"] if r["id"] in self.parent_of else []}
                          for r in m["campaigns"] if r["id"] in self.campaigns]
        if "tracker_settings" in m:
            settings = m["tracker_settings"]
            m["tracker_settings"] = {**settings, "campaigns": {cid: row for cid, row in settings["campaigns"].items()
                                                              if cid in self.campaigns}}
        m["reviewed_full_worlds"] = sorted(self.full_worlds)
        m["mechanics_sheets"] = [r for r in m.get("mechanics_sheets", ()) if owned(r["path"])]
        m["mechanics_packs"] = [r for r in m.get("mechanics_packs", ()) if r["id"] in self.packs]
        m["scenes"] = [r for r in m["scenes"] if r["campaign"] in self.campaigns]
        m["records"] = [r for r in m["records"] if owned(r["path"])]
        m["actors"] = [{**r, "versions": [v for v in r["versions"] if owned(v["path"])],
                        "sidecars": [s for s in r["sidecars"] if owned(r["path"] + "/" + s)]}
                       for r in m["actors"] if r.get("meta_path") and owned(r["meta_path"])]
        ii = dict(m["identity_candidates"])
        # Keep all verified definition claimants through derive() for manually renamed worlds.
        ii["definitions"] = [r for r in ii["definitions"] if owned(r["path"]) or self.evidence.contains(r["path"])]
        ii["instances"] = [r for r in ii["instances"] if r["campaign"] in self.parent_of]
        m["identity_candidates"] = ii
        m["reviewed_definition_paths"] = {r["path"] for r in ii["definitions"] if owned(r["path"])}
        m["reviewed_definition_paths"].update(r["path"] for r in m["records"])
        images = dict(m["images"])
        for key in ("placements", "expression_layers", "legacy_images", "collections"):
            images[key] = [r for r in images[key] if owned(r["path"])]
        images["campaign_layering"] = [r for r in images["campaign_layering"] if r["campaign"] in self.campaigns and
                                       (owned(r["world_placement"]) or
                                        r.get("campaign_placement") and owned(r["campaign_placement"]))]
        images["references"] = [r for r in images["references"] if owned(r["source"])]
        m["images"] = images
        def reviewed(path):
            return owned(path) or path.startswith("assets/image-store/") and self.evidence.contains(path)
        m["unresolved"] = [r for r in m["unresolved"] if reviewed(r["path"])]
        m["losses"] = [r for r in m["losses"] if reviewed(r["path"])]
        m["findings"] = [r for r in m["findings"] if any(reviewed(p) for p in r["paths"])]
        return m


def compact(manifest):
    """Store a commitment to each scene's metadata instead of the per-post rows; its source is reread at preview."""
    return {**manifest, "scenes": [{**r, "posts": digest(encoded(r["posts"])), "post_count": len(r["posts"])}
                                  for r in manifest["scenes"]]}
