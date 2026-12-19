"""The portable parts of continuity_candidates.json, never current verdicts."""
from __future__ import annotations

import json
import math

_PAIRS = {"possible_duplicate": ({"thread"}, {"commitment"}),
          "possible_relation": ({"thread", "commitment"}, {"commitment", "event"})}
_SINGLE = {"possible_thread_closure": "thread", "possible_commitment_resolution": "commitment"}
_PROPOSAL = {"decision", "from", "to", "relation", "status", "reason"}
_SIGNAL = {"reason", "days_since", "in_days", "via", "event", "title_exact", "slug_equal", "lexical",
           "cosine", "shared_actors", "shared_scenes", "shared_anchors"}
_TRACE = {"run", "mode", "task", "model", "started", "outcome", "limit"}
_COUNTS = {"model_turns", "tool_calls", "decisions", "unpriced_calls"}
_COST = {"cost_usd", "estimated_usd", "modelled_usd"}
# 0.2.1 investigation/tools.py records reads. routes/investigation.py adds
# decisions and terminal steps, keeping the validated prose in final only.
_ARGS = {
    "search_history": {"query", "max"},
    "get_scene_summary": {"scene"},
    "get_scene_excerpt": {"scene", "query", "max_posts"},
    "read_scene_window": {"scene", "before", "limit"},
    "get_timeline": {"from", "to"},
    "get_pressure": set(),
    "decide": {"question", "options"},
    "propose": {"decision", "from", "to", "relation", "status", "evidence_scenes"},
    "finish_no_change": set(),
    "finish_insufficient_evidence": set(),
    **{name: {"ref"} for name in ("get_record", "get_record_history", "get_related", "get_actor", "get_group")},
}


def _strings(items):
    return isinstance(items, list) and all(isinstance(v, str) for v in items)


def _refs(kind, refs):
    if not _strings(refs) or not isinstance(kind, str):
        return False
    parts = [ref.partition(":") for ref in refs]
    if not all(prefix and key for prefix, _, key in parts):
        return False
    prefixes = [p for p, _, _ in parts]
    if kind in _SINGLE:
        return prefixes == [_SINGLE[kind]]
    return len(set(refs)) == len(refs) == 2 and set(prefixes) in _PAIRS.get(kind, ())


def _count(value):
    return type(value) is int and value >= 0


def _amount(value):
    return value is None or type(value) is int or type(value) is float and math.isfinite(value)


def _argument(tool, name, value):
    if name in {"options", "evidence_scenes"}:
        return _strings(value)
    if name in {"max", "max_posts", "before", "limit"}:
        return value is None or type(value) is int
    return isinstance(value, str) or value is None and tool == "get_timeline"


def _final(payload):
    if payload is None:
        return True
    return (isinstance(payload, dict) and not payload.keys() - _PROPOSAL - {"evidence_scenes"}
            and all(isinstance(payload[k], str) for k in _PROPOSAL.intersection(payload))
            and _strings(payload.get("evidence_scenes", [])))


def _step(step):
    if (not isinstance(step, dict) or set(step) != {"turn", "tool", "args", "result"}
            or not _count(step["turn"]) or not isinstance(step["tool"], str)
            or not isinstance(step["args"], dict) or step["tool"] not in _ARGS
            or step["args"].keys() - _ARGS[step["tool"]]
            or not all(_argument(step["tool"], k, v) for k, v in step["args"].items())):
        return False
    result = step["result"]
    return (isinstance(result, dict) and not result.keys() - {"ok", "refs", "chars", "truncated", "error"}
            and type(result.get("ok")) is bool and _strings(result.get("refs")) and _count(result.get("chars"))
            and type(result.get("truncated")) is bool and isinstance(result.get("error", ""), str))


def _trace(trace):
    if (not isinstance(trace, dict) or type(trace.get("version")) is not int or trace["version"] != 1
            or trace.keys() - _TRACE - {"version", "steps", "inspected", "final", "usage"}
            or not all(isinstance(trace.get(k), str) for k in _TRACE)
            or not isinstance(trace.get("steps"), list) or not all(map(_step, trace["steps"]))
            or not _strings(trace.get("inspected"))
            or not _final(trace.get("final"))):
        return False
    usage = trace.get("usage")
    return (isinstance(usage, dict) and not usage.keys() - _COUNTS - {"seconds", "cost"}
            and all(_count(usage.get(k)) for k in _COUNTS) and _amount(usage.get("seconds"))
            and isinstance(usage.get("cost"), dict) and usage["cost"].keys() == _COST
            and all(map(_amount, usage["cost"].values())))


def _proposal(raw, unsafe):
    if raw is None:
        return None, False
    if not isinstance(raw, dict) or raw.duplicates:
        return None, True
    proposal = {k: raw.get(k, "") for k in sorted(_PROPOSAL)}
    scenes = raw.get("evidence_scenes", [])
    if not all(isinstance(v, str) for v in proposal.values()) or not _strings(scenes):
        return None, True
    proposal["evidence_scenes"] = scenes
    trace = raw.get("investigation")
    if trace is not None:
        if unsafe(trace) or not _trace(trace):
            return proposal, True
        proposal["investigation"] = trace
    return proposal, bool(raw.keys() - _PROPOSAL - {"evidence_scenes", "investigation"})


def _record(ident, raw, unsafe):
    if (not isinstance(raw, dict) or raw.duplicates or not _refs(raw.get("kind"), raw.get("refs"))
            or not isinstance(raw.get("fingerprint"), str)):
        raise ValueError
    proposal, bad = _proposal(raw.get("proposal"), unsafe)
    signals = raw.get("signals", {})
    portable = {}
    if not isinstance(signals, dict):
        bad = True
    else:
        for k, v in signals.items():
            if (k not in _SIGNAL or k in signals.duplicates or isinstance(v, dict)
                    or isinstance(v, list) and not _strings(v) or unsafe(v)):
                bad = True
                continue
            portable[k] = v
    row = {"id": ident, "kind": raw["kind"], "refs": raw["refs"], "fingerprint": raw["fingerprint"],
           "signals": portable, "proposal": proposal, "created": ""}
    for k in ("created", "dismissed"):
        if not isinstance(raw.get(k, ""), str):
            bad = True
        elif raw.get(k):
            row[k] = raw[k]
    return row, bad or bool(raw.keys() - {"kind", "refs", "fingerprint", "signals", "proposal", "created", "dismissed"})


def project(doc, unsafe):
    records = doc.get("records")
    if not isinstance(records, dict) or "records" in doc.duplicates or len(records) > 100_000:
        raise ValueError
    issues, rows = [], []
    context = {"questions": 1, "generated": "", "generation": ""}
    if (doc.keys() - context.keys() - {"records", "version", "basis"} or doc.duplicates
            or type(doc.get("version", 1)) is not int or doc.get("version", 1) != 1):
        issues.append("cache fields")
    for k in context:
        value = doc.get(k, context[k])
        if k in doc.duplicates or type(value) is not type(context[k]) or k == "questions" and value < 1:
            issues.append(k)
        else:
            context[k] = value
    for pos, key in enumerate(sorted(records), 1):
        try:
            if key in records.duplicates:
                raise ValueError
            record, bad = _record(key, records[key], unsafe)
            json.dumps(record, ensure_ascii=False, allow_nan=False).encode()
            rows.append(record)
            if not bad:
                continue
        except (ValueError, RecursionError):
            pass
        issues.append(f"finding {pos}")
    return rows, issues, context


def display(record):
    touched = record["signals"].get("reason") == "touched"
    temporal = record["kind"] == "possible_relation" and any(r.startswith("event:") for r in record["refs"])
    proposal = record["proposal"] or {}
    decision = proposal.get("decision")
    settled = (touched and decision in ("keep_open", "uncertain") or temporal and decision in ("unrelated", "uncertain"))
    return {"id": record["id"], "kind": record["kind"], "refs": record["refs"],
            "model_only": touched or temporal, "settled": settled, "reason": proposal.get("reason"),
            "status": "dismissed" if record.get("dismissed") else "settled" if settled else "recorded",
            "detail": json.dumps(record, ensure_ascii=False)}
