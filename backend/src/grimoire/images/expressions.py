"""Tagged V1 outfit-first expression selection over already resolved native slots."""
from collections.abc import Mapping

VISIBLE_MOODS = frozenset("""
admiration amusement anger annoyance approval caring confusion curiosity desire disappointment disapproval
disgust embarrassment excitement fear gratitude grief joy love nervousness neutral optimism pride realization
relief remorse sadness surprise
""".split())


def candidates(outfits, default_outfit, shown_slots, outfit, expression, *, explicit=False):
    mood = expression if explicit or expression in VISIBLE_MOODS else "neutral"
    chosen = outfit if outfit in outfits else default_outfit
    rows = []
    for name in dict.fromkeys((chosen, default_outfit)):
        metadata = outfits.get(name)
        if not isinstance(metadata, Mapping):
            continue
        prefix = f"expr.{name}."
        available = {slot[len(prefix):] for slot in shown_slots if slot.startswith(prefix)}
        labels = (mood, metadata.get("fallback_expression"), "neutral", *sorted(available))
        for label in dict.fromkeys(item for item in labels if isinstance(item, str)):
            if label in available:
                presentation = {"scale": 1.0, "offset_x": 0.0, "offset_y": 0.0, "anchor": "bottom-center"}
                patch = metadata.get("presentation")
                if isinstance(patch, Mapping):
                    presentation.update({k: patch[k] for k in presentation if k in patch})
                rows.append({"slot": prefix + label, "outfit": name, "expression": label,
                             "presentation": presentation})
    if "avatar" in shown_slots:
        rows.append({"slot": "avatar"})
    return [*rows, {"slot": None}]


def stage_outfits(outfits, default, slots, clothing, recorded_outfit, recorded_mood):
    """The clothing fallback and the automatic outfit before manual presentation."""
    names = sorted(outfits)
    if default not in outfits:
        with_sprites = {slot.rsplit(".", 1)[0] for slot in slots if slot.startswith("expr.")}
        default = next((name for name in names if f"expr.{name}" in with_sprites), next(iter(names), None))
    worn = (clothing or "").casefold()
    legacy = next((name for name in names
                   if any(alias and alias.casefold() in worn for alias in outfits[name].get("clothing_aliases", ()))),
                  default)
    exact = f"expr.{recorded_outfit}.{recorded_mood}"
    automatic = recorded_outfit if recorded_outfit in outfits and exact in slots else legacy
    return default, legacy, automatic


def stage_choices(outfits, default, slots, clothing, visible_mood, recorded_outfit, recorded_mood, manual):
    """Order historical, public appearance choices from one proven post and actor revision."""
    if manual.get("hidden") is True:
        return []
    default, legacy, automatic = stage_outfits(outfits, default, slots, clothing, recorded_outfit, recorded_mood)
    exact = f"expr.{recorded_outfit}.{recorded_mood}"
    outfit = manual.get("outfit")
    chosen = outfit if outfit in outfits else automatic
    expression = manual.get("expression")
    manual_exact = f"expr.{chosen}.{expression}" in slots
    ordered = []
    if outfit in outfits or manual_exact:
        ordered.extend(candidates(outfits, default, slots, chosen, expression if manual_exact else visible_mood,
                                  explicit=manual_exact))
    elif automatic == recorded_outfit and exact in slots:
        ordered.extend(row for row in candidates(outfits, default, slots, recorded_outfit, recorded_mood,
                                                explicit=True) if row["slot"] == exact)
    fallback = candidates(outfits, default, slots, legacy, visible_mood)
    sprites = {}
    for row in [*ordered, *fallback]:
        if row["slot"] not in ("avatar", None):
            sprites.setdefault(row["slot"], row)
    return [*sprites.values(), *(row for row in fallback if row["slot"] in ("avatar", None))]
