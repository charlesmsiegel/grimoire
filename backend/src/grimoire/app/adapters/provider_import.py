"""Device-only provider review. The browser approves an opaque handle to a registered archive."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from pathlib import Path

from grimoire.import_v1 import ImportRefused
from grimoire.import_v1.catalog import origin
from grimoire.import_v1.provider_connections import read_connections
from grimoire.library import LibraryPathError
from grimoire.migrate_v1 import migration_roots
from grimoire.textapi import ApiRefused

from . import providers


@dataclass(frozen=True)
class ProviderReview:
    token: str
    archive: str
    generation: str
    include_keys: bool
    source_origin: str
    fingerprint: str
    revision: str | None
    destination: tuple[Path, int, int]


def _inputs(catalog, profiles, archive: str, generation: str):
    try:
        binding = catalog.check_current(archive, generation)
        source = Path(binding["source"])
        src, dst = migration_roots(source, catalog.store.root, home=catalog.home, environ=catalog.environ)
        if src != source or dst != catalog.store.root:
            raise ApiRefused("source_changed", "the registered archive or destination moved")
        profiles.check_paths(source)
        key = tuple(binding["source_key"])
        return source, origin(source, key), read_connections(source, key)
    except ApiRefused:
        raise
    except ImportRefused as error:
        raise ApiRefused(error.reason, str(error)) from None
    except (LibraryPathError, OSError, ValueError):
        raise ApiRefused("provider_source", "reconnect the registered V1 archive and check its location") from None


def preview(ctx, args, review_api):
    if (set(args) != {"archive_id", "generation", "include_keys"} or type(args["include_keys"]) is not bool
            or not isinstance(args["archive_id"], str) or not isinstance(args["generation"], str)):
        raise ApiRefused("invalid_field", "choose a saved inventory and whether to include its saved keys")
    profiles = providers.table(ctx.api).profiles
    with ctx.store.lock:
        review_api.provider_review = None
        _, src_origin, evidence = _inputs(review_api.catalog, profiles, args["archive_id"], args["generation"])
        _, revision = profiles.snapshot()
        pending = ProviderReview(secrets.token_urlsafe(24), args["archive_id"], args["generation"],
                                 args["include_keys"], src_origin, evidence.fingerprint, revision,
                                 profiles.destination_key())
        review_api.provider_review = pending
    return {"review_id": pending.token, "include_keys": pending.include_keys, "skipped": list(evidence.skipped),
            "connections": [{"name": c.name, "kind": c.kind, "protocol": c.protocol, "base_url": c.base_url,
                             "models": list(c.models), "primary": c.primary, "has_key": c.key is not None,
                             "vision": c.vision, "picture_wire": "supported" if c.protocol == "openai_chat" else "text_only"}
                            for c in evidence.connections]}


def apply(ctx, args, review_api):
    profiles = providers.table(ctx.api).profiles
    with ctx.store.lock:
        pending = getattr(review_api, "provider_review", None)
        if set(args) != {"review_id"} or pending is None or pending.token != args["review_id"]:
            raise ApiRefused("stale_approval", "review the providers again before importing")
        source, src_origin, evidence = _inputs(review_api.catalog, profiles, pending.archive, pending.generation)
        if src_origin != pending.source_origin or evidence.fingerprint != pending.fingerprint:
            raise ApiRefused("source_changed", "the V1 provider settings changed. Review them again")
        result = profiles.import_connections((pending.archive, src_origin), evidence.connections,
                                             pending.include_keys, pending.revision, source,
                                             expected_destination=pending.destination)
        review_api.provider_review = None
        return result
