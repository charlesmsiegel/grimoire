"""Expression choices measured against the tagged 0.2.1 resolver."""
from grimoire.images.expressions import candidates


def test_fallback_exhausts_outfit_and_limits_automatic_moods():
    outfits = {"travel": {"fallback_expression": "grin", "presentation": {"scale": 1.2}},
               "home": {"fallback_expression": "joy"}}
    slots = {"expr.travel.anger", "expr.travel.grin", "expr.travel.neutral", "expr.travel.custom",
             "expr.home.joy", "avatar"}
    rows = candidates(outfits, "home", slots, "travel", "anger")
    assert [row["slot"] for row in rows] == [
        "expr.travel.anger", "expr.travel.grin", "expr.travel.neutral", "expr.travel.custom",
        "expr.home.joy", "avatar", None]
    assert rows[0]["presentation"]["scale"] == 1.2
    assert candidates(outfits, "home", slots, "travel", "custom")[0]["slot"] == "expr.travel.neutral"
    assert candidates(outfits, "home", slots, "travel", "custom", explicit=True)[0]["slot"] == "expr.travel.custom"
