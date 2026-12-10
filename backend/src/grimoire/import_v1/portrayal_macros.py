"""Expand tagged prompt-only macros before submitting imported text to generation."""
import calendar
from datetime import date
import random
import re

from grimoire.calendars.providers import CalendarDefinition, CalendarError
from grimoire.mechanics.v1 import dice


def scene_datetime(provider, native):
    if not isinstance(native, str) or not native or provider not in ("gregorian", "hebrew"):
        return {}
    timing = re.search(r"T(\d{1,2}:\d{1,2})$", native)
    day = native[:timing.start()] if timing else native
    definition = CalendarDefinition(provider)
    try:
        fixed = definition.parse(day)
        current = date.fromordinal(fixed)
    except (CalendarError, ValueError, OverflowError):
        return {}
    weekday = calendar.day_name[current.weekday()]
    if provider == "gregorian":
        friendly = f"{current.day} {calendar.month_name[current.month]} {current.year}"
    else:
        year, month, number = definition.format(fixed).split("-")
        month = {"Adar1": "Adar I", "Adar2": "Adar II"}.get(month, month)
        friendly = f"{int(number)} {month} {year}"
        if current.weekday() == 5:
            weekday = "Shabbat"
    return {"date": friendly, "weekday": weekday, "time": timing[1] if timing else ""}


def expand(text, players, datetime_values):
    if "{{" not in text:
        return text
    values = {"user": players, **datetime_values}
    for key, value in values.items():
        if value:
            text = re.sub(re.escape("{{" + key + "}}"), lambda _: value, text, flags=re.IGNORECASE)

    def choice(match):
        options = [option.strip() for option in match[1].split(",") if option.strip()]
        return random.choice(options) if options else ""

    def roll(match):
        try:
            result = dice.resolve(match[1].strip(), lambda sides: random.randint(1, sides))
        except dice.DiceError:
            return ""
        return str(result["total"] if result["total"] is not None else result["successes"])

    text = re.sub(r"\{\{random:([^{}]*)\}\}", choice, text, flags=re.IGNORECASE)
    text = re.sub(r"\{\{roll:([^{}]*)\}\}", roll, text, flags=re.IGNORECASE)
    return re.sub(r"\{\{[^{}]*\}\}", lambda m: m[0] if m[0].lower() in ("{{user}}", "{{char}}") else "", text)
