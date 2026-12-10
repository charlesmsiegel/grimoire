"""Tagged V1 notation and face accounting. RNG is supplied by the recording authority."""
import re

MAX_DICE = 100
MAX_SIDES = 1000
MAX_EXPLOSIONS = 100  # per roll — bounds hostile notations without changing honest ones


class DiceError(ValueError):
    """Unparseable or out-of-range dice notation."""


# Digit groups are capped at 6 characters: comfortably above the widest
# legal value (MAX_SIDES = 1000) but short enough that int() never runs into
# Python's digit-string conversion limit on a hostile/oversized clause — the
# regex itself rejects those before conversion instead of raising a bare
# ValueError that would bypass DiceError's 400 handling.
_GRAMMAR = re.compile(
    r"^(?P<count>\d{0,6})d(?P<sides>\d{1,6})"
    r"(?:\s*(?P<keep>kh|kl|dh|dl)(?P<keep_n>\d{1,6}))?"
    r"(?:\s*(?P<explode>!))?"
    r"(?:\s*(?P<mod_sign>[+-])\s*(?P<mod>\d{1,6}))?"
    r"(?:\s*(?:t(?P<pool>\d{1,6})|vs\s*(?P<vs>\d{1,6})))?$"
)


def parse(notation: str) -> dict:
    m = _GRAMMAR.match(notation.strip().lower())
    if not m:
        raise DiceError(
            f"can't read dice notation {notation.strip()!r} — try 2d6+3, 4d6kh3, 7d10t6, or 5d6!")
    count = int(m["count"] or 1)
    sides = int(m["sides"])
    if not 1 <= count <= MAX_DICE:
        raise DiceError(f"dice count must be 1-{MAX_DICE}")
    if not 2 <= sides <= MAX_SIDES:
        raise DiceError(f"dice must have 2-{MAX_SIDES} sides")
    keep = (m["keep"], int(m["keep_n"])) if m["keep"] else None
    if keep is not None:
        op, n = keep
        if n < 1:
            raise DiceError("keep/drop count must be at least 1")
        if op in ("kh", "kl") and n > count:
            raise DiceError(f"can't keep {n} of {count} dice")
        if op in ("dh", "dl") and n >= count:
            raise DiceError("can't drop every die")
    modifier = int(m["mod"]) * (-1 if m["mod_sign"] == "-" else 1) if m["mod"] else 0
    pool = int(m["pool"]) if m["pool"] else None
    if pool is not None and modifier:
        raise DiceError("pool rolls (tN) don't take a +/- modifier")
    return {"count": count, "sides": sides, "keep": keep, "explode": bool(m["explode"]),
            "modifier": modifier, "pool": pool, "vs": int(m["vs"]) if m["vs"] else None}


def _roll_dice(draw, spec: dict) -> list[dict]:
    """Roll the dice for a parsed spec. Sum explosions chain onto the die that
    exploded (its value is the chain sum); pool explosions append a new die.
    A shared per-roll budget bounds explosion count."""
    sides, explode = spec["sides"], spec["explode"]
    is_pool = spec["pool"] is not None
    budget = MAX_EXPLOSIONS
    dice_out: list[dict] = []
    to_roll = spec["count"]
    while to_roll:
        to_roll -= 1
        chain = [draw(sides)]
        if is_pool:
            if explode and chain[-1] == sides and budget:
                budget -= 1
                to_roll += 1
        else:
            while explode and chain[-1] == sides and budget:
                budget -= 1
                chain.append(draw(sides))
        dice_out.append({"value": sum(chain), "rolls": chain, "kept": True})
    return dice_out


def _apply_keep(dice_out: list[dict], keep: tuple[str, int] | None) -> None:
    if keep is None:
        return
    op, n = keep
    order = sorted(range(len(dice_out)), key=lambda i: dice_out[i]["value"])
    if op == "kh":
        dropped = order[:-n]
    elif op == "kl":
        dropped = order[n:]
    elif op == "dh":
        dropped = order[len(dice_out) - n:]
    else:  # dl
        dropped = order[:n]
    for i in dropped:
        dice_out[i]["kept"] = False


def resolve(notation: str, draw) -> dict:
    """Grade server-supplied die faces under the reviewed V1 notation."""
    spec = parse(notation)
    def checked(sides):
        value = draw(sides)
        if type(value) is not int or not 1 <= value <= sides:
            raise DiceError("die face out of range")
        return value
    dice = _roll_dice(checked, spec)
    _apply_keep(dice, spec["keep"])
    total = successes = outcome = None
    if spec["pool"] is not None:
        successes = sum(1 for d in dice if d["kept"] and d["value"] >= spec["pool"])
    else:
        total = sum(d["value"] for d in dice if d["kept"]) + spec["modifier"]
        if spec["vs"] is not None:
            outcome = "success" if total >= spec["vs"] else "failure"
    return {"notation": notation, "dice": dice, "modifier": spec["modifier"], "pool_target": spec["pool"],
            "vs": spec["vs"], "total": total, "successes": successes, "outcome": outcome}
