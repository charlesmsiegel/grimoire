"""Render only Tracker values that one admitted actor may read."""

from dataclasses import dataclass

from grimoire.context.model import safe_text
from grimoire.evals.text import contains_normalized_phrase, normalize
from grimoire.generation.brief import tracker_field_line


@dataclass(frozen=True, slots=True)
class TrackerValue:
    subject: str
    label: str
    value: str
    restricted: tuple[str, ...]


def prompt_lines(projection, brief, secrets):
    markers = [(marker, normalize(marker)) for secret in secrets for marker in secret.markers]
    lines, restricted = [], []
    for row in projection:
        line = tracker_field_line(brief, row.subject, row.label, row.value)
        if line is not None:
            lines.append(line)
            restricted.extend(row.restricted)
            if markers:
                normalized = normalize(line)
                restricted.extend(marker for marker, phrase in markers if contains_normalized_phrase(normalized, phrase))
    return tuple(lines), tuple(dict.fromkeys(restricted))


def witnessed_fields(witness, fields):
    historical = {row["key"]: row for row in witness["fields"]}
    return [row for row in fields if not row.get("off") and row["key"] in historical
            and row.get("identity") and all(row[part] == historical[row["key"]][part] for part in ("type", "identity"))]



def _drawable_value(field, saved):
    if saved is None or not safe_text(field["label"], 200):
        return None
    value = saved["value"]
    parts = (value.strip(),) if isinstance(value, str) else tuple(part for part in value if part.strip())
    text = ", ".join(parts)
    return (text, parts) if safe_text(text, 2_000) else None


def actor_lines(snapshot, witness, fields, *, viewer, roster, perceived, excluded, limit):
    eligible = witnessed_fields(witness, fields)
    order = [viewer, *(ref for ref in witness["order"] if ref != viewer)]
    lines = []
    left = limit
    for ref in order:
        subject = snapshot.get(ref)
        if (subject is None or subject.get("present") is not True or ref not in witness["present"]
                or ref not in roster or ref in excluded):
            continue
        name = roster[ref]
        if not safe_text(name, 200):
            continue
        for field in eligible:
            saved = subject["fields"].get(field["key"])
            drawable = _drawable_value(field, saved)
            if drawable is None:
                continue
            awareness = saved["aware"]
            shared_presence = awareness == "present" and viewer in witness["present"] and ref in perceived
            named_witness = isinstance(awareness, (list, tuple)) and viewer in awareness
            if viewer != ref and not (shared_presence or named_witness):
                continue
            value, parts = drawable
            line = f"{name} / {field['label']}: {value}"
            if len(line) + 1 > left:
                continue
            left -= len(line) + 1
            lines.append(TrackerValue(name, field["label"], value, parts))
    return tuple(lines)
