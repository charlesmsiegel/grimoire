"""Evaluate ordered rules-pack outcome ladders over recorded die faces."""
from . import expressions
from .validation import ROLL_SCOPE_NAMES


def roll_scope(result: dict) -> dict:
    """Expression scope for outcome `when` clauses. Absent values are
    omitted (not None) so a `when` that references them is treated as
    "doesn't apply to this roll shape" rather than evaluated against a
    sentinel."""
    scope: dict = {}
    dice_list = result.get("dice") if isinstance(result.get("dice"), list) else []
    scope["dice"] = len(dice_list)
    raw = [r for d in dice_list if isinstance(d, dict)
           for r in (d.get("rolls") or []) if isinstance(r, int)]
    scope["ones"] = raw.count(1)
    if dice_list and isinstance(dice_list[0], dict):
        first = dice_list[0].get("rolls") or []
        if first and isinstance(first[0], int):
            scope["natural"] = first[0]
    if isinstance(result.get("total"), int):
        scope["total"] = result["total"]
        if isinstance(result.get("vs"), int):
            scope["margin"] = result["total"] - result["vs"]
    if isinstance(result.get("successes"), int):
        scope["successes"] = result["successes"]
    return scope


def evaluate_tier(check_def: dict, defaults: dict, scope: dict) -> tuple[str | None, list[str]]:
    """First matching outcome label, or (None, warnings).

    Fallback semantics: a check-level `outcomes` ladder, if present, is used
    exclusively -- the `_defaults` ladder is only consulted when the check
    defines none of its own. A tier whose `when` references a roll-scope name
    that simply doesn't apply to this roll (e.g. `natural` on a pool roll) is
    silently skipped -- module validation already guarantees every `when`
    only references ``ROLL_SCOPE_NAMES``, so that's an expected,
    per-roll absence, not a bug. A name outside that vocabulary is a genuine
    error and produces a warning instead.
    """
    warnings: list[str] = []
    for source in (check_def.get("outcomes"), (defaults or {}).get("outcomes")):
        if not isinstance(source, list):
            continue
        for tier in source:
            if not isinstance(tier, dict):
                continue
            label, when = tier.get("label"), tier.get("when", "")
            try:
                needed = expressions.names(when)
            except expressions.ExpressionError as e:
                warnings.append(f"{label}: {e}")
                continue
            if not needed <= scope.keys():
                if needed - set(ROLL_SCOPE_NAMES):
                    warnings.append(f"{label}: unknown name(s) in {when!r}")
                continue  # a known roll-scope name absent this roll: skip quietly
            try:
                if expressions.evaluate(when, scope):
                    return label, warnings
            except expressions.ExpressionError as e:
                warnings.append(f"{label}: {e}")
        return None, warnings          # a present ladder that matched nothing
    return None, warnings
