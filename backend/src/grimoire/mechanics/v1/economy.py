"""Tagged creation-pool spending and post-raise pricing, evaluated without opening a file or mutating a sheet."""
from . import expressions, sheet, validation
from .fields import assembled_fields


def _pool_floor(field: dict) -> int:
    if field.get("type") == "number":
        m = field.get("min")
        return m if isinstance(m, int) and not isinstance(m, bool) else 0
    return 0  # dots/track floor is always 0


def _pool_group_fields(sheets_def: dict, pool_id: str) -> dict[str, dict]:
    group = sheets_def.get("groups", {}).get(pool_id, {})
    fields = group.get("fields", []) if isinstance(group, dict) else []
    if not isinstance(fields, list):
        return {}
    return {f["key"]: f for f in fields if isinstance(f, dict) and isinstance(f.get("key"), str)}


def _pool_budget(pool: dict) -> int:
    raw = pool.get("budget", 0)
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    return expressions.evaluate(str(raw), {})


def creation(sheets_def, sheet_type, spends):
    """Return the field map resulting from a reviewed creation spend."""
    if sheet_type not in sheets_def.get("sheet_types", {}):
        raise ValueError("unknown sheet type")
    if not isinstance(spends, dict):
        raise ValueError("spends must be an object")
    st = sheets_def["sheet_types"][sheet_type]
    pools = st.get("creation", {}).get("pools", {}) if isinstance(st.get("creation"), dict) else {}
    for pool_id in spends:
        if pool_id not in pools:
            raise ValueError(f"unknown pool {pool_id!r}")
    fields = sheet.default_fields(sheets_def, sheet_type)
    for pool_id, pool in pools.items():
        if not isinstance(pool, dict):
            continue
        costs = pool.get("costs", {})
        group_fields = _pool_group_fields(sheets_def, pool_id)
        pool_spends = spends.get(pool_id, {})
        if not isinstance(pool_spends, dict):
            raise ValueError(f"spends[{pool_id!r}] must be an object")
        for extra in set(pool_spends) - set(costs):
            raise ValueError(f"{extra!r} is not a costed field of pool {pool_id!r}")
        total = 0
        for field_key, cost in costs.items():
            fdef = group_fields.get(field_key, {})
            floor = _pool_floor(fdef)
            value = pool_spends.get(field_key, floor)
            if not isinstance(value, int) or isinstance(value, bool):
                raise ValueError(f"{field_key!r}: expected an integer")
            fmax = fdef.get("max")
            hi = fmax if isinstance(fmax, int) and not isinstance(fmax, bool) else floor
            if not floor <= value <= hi:
                raise ValueError(f"{field_key!r}: outside {floor}..{hi}")
            total += (value - floor) * cost
            fields[field_key] = value
        budget = _pool_budget(pool)
        if total > budget:
            raise ValueError(f"pool {pool_id!r}: spent {total}, budget {budget}")
    errs = validation.validate_sheet_values(sheets_def, sheet_type, fields)
    if errs:
        raise ValueError("; ".join(errs))
    return fields


def _advancement_cost(sheets_def: dict, type_id: str, field_key: str,
                      fields: dict, new: int) -> int:
    """Evaluate an advancement cost against a tentative post-raise scope:
    the raised field is set to `new` before recomputing derived values, so a
    cost formula referencing a derived name sees the post-raise state."""
    tentative = {**fields, field_key: new}
    scope = sheet._numeric_scope(sheets_def, type_id, tentative)
    derived_errors: list[str] = []
    derived = sheet._compute_derived(sheets_def, type_id, tentative, derived_errors)
    st = sheets_def.get("sheet_types", {}).get(type_id, {})
    adv = st.get("advancement", {}) if isinstance(st, dict) else {}
    expr = adv.get("costs", {}).get(field_key) if isinstance(adv, dict) else None
    if not isinstance(expr, str):
        raise ValueError(f"{field_key!r} is not advancement-eligible")
    try:
        cost = expressions.evaluate(expr, {**scope, **derived, "new": new})
    except expressions.ExpressionError as e:
        raise ValueError(f"advancement cost for {field_key!r}: {e}") from e
    if not isinstance(cost, int) or isinstance(cost, bool) or cost <= 0:
        raise ValueError(f"advancement cost for {field_key!r} must be a positive integer, got {cost!r}")
    return cost


def advancement(sheets_def, sheet_type, fields, field_key):
    """Return the changed fields and price as one operation over the original sheet state."""
    st = sheets_def.get("sheet_types", {}).get(sheet_type)
    if not isinstance(st, dict):
        raise ValueError("sheet has no valid sheet type")
    adv = st.get("advancement")
    if not isinstance(adv, dict):
        raise ValueError("this sheet type has no advancement rules")
    pool_key = adv.get("pool")
    costs = adv.get("costs", {})
    if field_key not in costs:
        raise ValueError(f"{field_key!r} is not advancement-eligible")
    field_defs = {f["key"]: f for f in assembled_fields(sheets_def, sheet_type)
                  if isinstance(f, dict) and isinstance(f.get("key"), str)}
    fdef = field_defs.get(field_key, {})
    current = fields.get(field_key, 0)
    current = current if isinstance(current, int) and not isinstance(current, bool) else 0
    fmax = fdef.get("max")
    if isinstance(fmax, int) and not isinstance(fmax, bool) and current >= fmax:
        raise ValueError(f"{field_key!r} is already at its maximum ({fmax})")
    new = current + 1
    cost = _advancement_cost(sheets_def, sheet_type, field_key, fields, new)
    pool_val = fields.get(pool_key)
    balance = pool_val.get("current", 0) if isinstance(pool_val, dict) else 0
    if balance < cost:
        raise ValueError(f"needs {cost} {pool_key}, have {balance}")
    pool_max = pool_val.get("max", balance) if isinstance(pool_val, dict) else 0
    new_fields = {**fields, field_key: new,
                  pool_key: {"current": balance - cost, "max": pool_max}}
    return {"fields": new_fields, "cost": cost, "pool": pool_key, "old": current, "new": new}
