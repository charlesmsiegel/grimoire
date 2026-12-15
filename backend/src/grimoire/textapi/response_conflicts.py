"""Compare and resolve two competing selections of the same verified historical chat."""
from dataclasses import replace

from grimoire.scene_instructions.conflicts import resolve_versions
from grimoire.scene_instructions.records import InstructionRefused, digest
from grimoire.scene_responses.selection import ChoiceRefused, read_state
from grimoire.store.envelope import parse_scope_record
from grimoire.store.jsonfmt import etag, parse_strict
from grimoire.store.layout import address_parts
from grimoire.sync.turns import open_conflicts
from .errors import ApiRefused
from .recovered import _required


def _basis(record):
    return replace(record, extra={k:v for k,v in record.extra.items() if k != "response_state"})


def inspect(api, chat, history, current):
    path = "/".join(address_parts(chat))
    conflicts, complete = open_conflicts(api.store, path.rsplit("/",1)[0], (path,), require_kept=True)
    if not complete:
        return {"versions":[], "reason":"conflict_unreadable"}
    if path not in conflicts:
        return None
    versions = []
    for data in (api.store.read_exact(path), *conflicts[path]):
        if data is None:
            return {"versions":[], "reason":"scene_deleted"}
        saved, _ = parse_scope_record(parse_strict(data))
        if _basis(saved) != _basis(current.record):
            return {"versions":[], "reason":"scene_basis_changed"}
        try:
            state = read_state(api.store, history, saved)
        except ChoiceRefused as error:
            return {"versions":[], "reason":error.reason}
        versions.append({"etag":etag(data), "choices":state["choices"],
                         **({"retired": state["retired"]} if state.get("retired") else {})})
    return {"versions":versions, "peers":list(api.peers), "expected":digest([path,[v["etag"] for v in versions]])}


def resolve(api, args):
    from grimoire.import_v1.replay_safety import refusal

    chat, history, current = _required(api,args)
    refusal(api.store, current, history)
    def view():
        ref, history, current = _required(api,args)
        refusal(api.store, current, history)
        return inspect(api, ref, history, current)
    try:
        return resolve_versions(api, args, "/".join(address_parts(chat)), view)
    except InstructionRefused as error:
        raise ApiRefused(error.reason,str(error)) from error
