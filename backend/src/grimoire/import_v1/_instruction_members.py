"""Extract approved JSON members of a campaign-wide sidecar, retaining original value tokens."""
from __future__ import annotations

import json


def _after_space(text, offset):
    while offset < len(text) and text[offset] in " \t\r\n":
        offset += 1
    return offset


def _members(text, *, array=False):
    decoder = json.JSONDecoder()
    opening, closing = ("[", "]") if array else ("{", "}")
    start = _after_space(text, 0)
    if text[start:start + 1] != opening:
        raise ValueError("unreadable shared document")
    pos = _after_space(text, start + 1)
    result = {}
    while text[pos:pos + 1] != closing:
        if array:
            key = str(len(result))
        else:
            key, pos = decoder.raw_decode(text, pos)
            pos = _after_space(text, pos)
            if not isinstance(key, str) or key in result or text[pos:pos + 1] != ":":
                raise ValueError("ambiguous shared member")
            pos = _after_space(text, pos + 1)
        _, end = decoder.raw_decode(text, pos)
        result[key] = text[pos:end]
        pos = _after_space(text, end)
        if text[pos:pos + 1] == closing:
            break
        if text[pos:pos + 1] != ",":
            raise ValueError("unreadable shared document")
        pos = _after_space(text, pos + 1)
        if text[pos:pos + 1] == closing:
            raise ValueError("trailing comma")
    if _after_space(text, pos + 1) != len(text):
        raise ValueError("trailing shared data")
    return result


def _object(rows):
    return "{" + ",".join(json.dumps(key) + ":" + token for key, token in rows.items()) + "}"


def subset(family, data, identities, stems, actors, reduced_cast):
    """Return a valid selected-child document and its parent-relative selectors."""
    text = data.decode("utf-8-sig")
    roots = _members(text, array=family == "roll_witness")
    keys = []
    def take(mapping, selected, prefix):
        kept = {}
        for key, token in mapping.items():
            if key in selected:
                kept[key] = token
                keys.append((*prefix, key))
        return kept

    if family == "roll_witness":
        kept = []
        for index, token in roots.items():
            row = json.loads(token)
            if not isinstance(row, dict):
                raise ValueError("unreadable roll witness")
            if row.get("scene") in stems:
                keys.append((index,))
                kept.append(token)
        output = "[" + ",".join(kept) + "]"
    elif family == "proposal_witness":
        output = _object(take(roots, stems, ()))
    elif family == "authors_notes":
        kept = take(roots, {"campaign"}, ())
        for section, allowed in (("scenes", identities), ("characters", actors)):
            if section in roots:
                kept[section] = _object(take(_members(roots[section]), allowed, (section,)))
        output = _object(kept)
    elif family == "responses":
        scenes = _members(roots.get("scenes", "{}"))
        if not reduced_cast:
            kept = take(scenes, identities, ("scenes",))
        else:
            kept = {}
            for sid in scenes.keys() & identities:
                fields = _members(scenes[sid])
                records = _members(fields.get("responses", "{}"))
                selected = {}
                for rid, token in records.items():
                    row = json.loads(token)
                    if isinstance(row, dict) and row.get("actor_ref") in actors | {"grimoire"}:
                        selected[rid] = token
                        keys.append(("scenes", sid, "responses", rid))
                kept[sid] = _object({"responses": _object(selected), "rounds_unverified": "true"})
        output = _object({"scenes": _object(kept)})
    else:
        raise ValueError("unsupported shared document")
    return output.encode("utf-8"), tuple(sorted(keys))
