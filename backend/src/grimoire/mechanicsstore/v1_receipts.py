"""One guarded, independently synchronizable receipt per named roll or sheet action."""
from collections.abc import Mapping

from grimoire.core.identity import SourceRef
from grimoire.store import SourceManifest, StoreError

from .v1_pack import _read, _record, _witness, stage_immutable, witnessed


def _prefix(archive_source, kind):
    return archive_source.removesuffix(":mechanics") + ":receipt-" + kind + "-"


def _address(base):
    return SourceRef(_prefix(base.source, base.kind) + base.entity_id, "rules-receipt", "result")


def read_receipt(store, manifest, base, owner):
    if manifest.owner != owner or manifest.source != base.source:
        raise ValueError("The action belongs to another rules archive or owner.")
    legacy = manifest.heads.get(f"{base.kind}/{base.entity_id}")
    if legacy is not None:
        return _read(store, base.at(legacy), base, owner)
    if store.check_definition(base) != "missing_entity":
        raise ValueError("The recorded action has no valid head.")
    ref = _address(base)
    current = store.check_source(ref.source)
    known = witnessed(store, base, owner)
    if current == "missing_source":
        if known:
            raise ValueError("The previously recorded result is missing.")
        return None
    if (not known or isinstance(current, str) or current.manifest.owner != owner
            or current.manifest.extra.get("rules_receipt") != str(base)):
        raise ValueError("The recorded action belongs to another owner or request.")
    revision = current.manifest.heads.get("rules-receipt/result")
    if not revision:
        raise ValueError("The recorded action has no current result.")
    payload = _read(store, ref.at(revision), ref, owner)
    if payload["subject"] != str(base) or not isinstance(payload["value"], Mapping):
        raise ValueError("The recorded result belongs to another action.")
    return payload["value"]


def stage_receipt(store, txn, base, data, owner):
    ref = _address(base)
    item = _record(ref, {"subject": str(base), "value": data}, owner)
    stage_immutable(store, txn, _witness(base, owner), owner)
    txn.put(item, None)
    txn.put(SourceManifest(ref.source, owner, "Rules action", {"rules-receipt/result": item.address.revision},
                           extra={"rules_receipt": str(base)}), None)


def list_receipts(store, manifest, kind, owner, problems):
    bases = {base for base in manifest.head_refs() if base.kind == kind}
    prefix = f"w-{kind}-"
    for family, ident in store.source_entities(manifest.source):
        if family == "rules-witness" and ident.startswith(prefix):
            bases.add(SourceRef(manifest.source, kind, ident[len(prefix):]))
    for base in sorted(bases, key=str):
        try:
            result = read_receipt(store, manifest, base, owner)
        except (ValueError, KeyError, TypeError, StoreError):
            problems.append("A previously recorded rules result could not be verified.")
            continue
        if result is not None:
            yield result
