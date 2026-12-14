"""Admit authored quick-reply sets and verified empty layers in the import transaction."""
from grimoire.core.identity import ScopeRef
from grimoire.store import StoreError
from grimoire.store.jsonfmt import DocumentTooLarge, etag
from grimoire.store.layout import address_parts, manifest_parts

from .quick_reply_records import FAMILY, address, manifest, read_set, revision
from .quick_reply_view import held, open_layer


def publish_quick_replies(plan, mapper, admitted):
    full_worlds = mapper.m.get("reviewed_full_worlds", mapper.sel.worlds)
    scopes = [(f"worlds/{wid}", target, False) for wid, target in mapper.sel.worlds.items()
              if wid in full_worlds and plan._source_usable(target)]
    scopes.extend((f"campaigns/{campaign.v1_id}", str(ScopeRef(cid)), True)
                  for cid, (campaign, _) in admitted.items())
    source_files = {str(source.pin): (source, raw) for source, raw, _ in plan.desired.instruction_files
                    if source.family == FAMILY}
    with plan.store.read_pass():
        for root, scope, campaign in scopes:
            _publish_layer(plan, mapper, root, scope, campaign, source_files)


def _publish_layer(plan, mapper, root, scope, campaign, files):
    from ._plan import KEPT, PRESENT, WRITE

    path = f"{root}/quick_replies.json"
    observed = [row["path"] for name, row in mapper.entries.items() if name.casefold() == path.casefold()]
    legacy = mapper.legacy(path)
    target = address(plan.archive_id, scope)
    location = "/".join(manifest_parts(target.source))
    if mapper.skipped(legacy) or any(mapper.skipped(mapper.legacy(name)) for name in observed):
        return
    if held(plan.store, location):
        plan._unresolve(legacy, "quick_replies_conflict")
        return
    reports = [row for row in plan.instruction_mapping if row["family"] == FAMILY and row["scope"] == scope]
    payload = {"archive": plan.archive_id, "scope": scope, "state": "empty", "complete": False,
               "source": None, "replies": [], "pending": {}}
    unread_alias = (len(observed) == 1 and observed[0] != path
                    and not mapper.entries[observed[0]].get("flat_lower_alias"))
    if unread_alias:
        plan._unresolve(legacy, "quick_replies_spelling_not_read", observed[0])
    if (not observed or unread_alias) and location in plan.receipts.written:
        try:
            previous, _, _ = open_layer(plan.store, plan.owner, plan.archive_id, scope)
        except (KeyError, OSError, ValueError, TypeError, StoreError):
            plan._unresolve(legacy, "quick_replies_source_unavailable")
            return
        if previous and previous.get("source"):
            plan._unresolve(legacy, "quick_replies_source_removed")
        return
    if len(observed) > 1:
        plan._unresolve(legacy, "quick_replies_path_ambiguous", ", ".join(sorted(observed)))
        payload["state"] = "unavailable"
    elif observed and not unread_alias and len(reports) != 1:
        plan._unresolve(legacy, "quick_replies_source_unavailable", observed[0])
        payload["state"] = "unavailable"
    elif reports and not unread_alias:
        report, = reports
        source, raw = files[report["ref"]]
        replies, pending, complete, reserved, masks = read_set(raw, campaign=campaign)
        payload.update(state="unavailable" if "document" in pending else "admitted",
                       complete=complete, replies=replies, pending=pending, reserved=reserved, masks=masks,
                       source={"path": source.path, "family": source.family, "sha256": source.sha256, "size": source.size})
        _report_pending(plan, legacy, replies, pending, [*reserved, *masks])
    try:
        record = revision(target, payload, plan.owner)
    except (DocumentTooLarge, ValueError):
        plan._unresolve(legacy, "quick_replies_too_large")
        return
    revision_path = "/".join(address_parts(record.address))
    try:
        fits = plan.store.definition_fits(record.address)
    except (StoreError, ValueError, OSError) as error:
        plan._unresolve(legacy, "quick_replies_unreadable", f"{revision_path}: {type(error).__name__}")
        return
    if not fits:
        plan._unresolve(legacy, "quick_replies_path_unstorable", revision_path)
        return
    header = manifest(record)
    data = plan._rendered(location, FAMILY, legacy, header)
    if data is None:
        return
    head = plan._decide(location, FAMILY, legacy, data, header, etag(data), changed=lambda _: (WRITE, ""))
    if head.outcome == KEPT:
        return
    if head.outcome not in (PRESENT, WRITE):
        return
    data = plan._rendered(revision_path, FAMILY, legacy, record)
    if data is None:
        if head.outcome == WRITE:
            plan.targets.pop(location)
        return
    value = plan._decide(revision_path, FAMILY, legacy, data, record, etag(data))
    if value.outcome not in (PRESENT, WRITE) or value.etag != etag(data):
        if head.outcome == WRITE:
            plan.targets.pop(location)
        return
    if head.outcome == WRITE:
        plan.source_expected[location] = plan.receipts.written.get(location)
    plan.quick_reply_heads.add(location)
    plan._put(value)
    plan._put(head)
    if len(reports) == 1 and payload["state"] == "admitted":
        reports[0]["native_projection"] = True


def _report_pending(plan, legacy, replies, pending, reserved):
    for position, reason in pending.items():
        plan._unresolve(legacy, reason, "Entry " + position)
    deferred = [row["id"] for row in replies if not row.get("hidden") and row.get("kind") != "send"] + reserved
    if deferred:
        plan.desired.not_imported.append({"legacy_id": legacy, "family": FAMILY,
                                          "reason": "quick_reply_actions_pending", "entries": deferred})
