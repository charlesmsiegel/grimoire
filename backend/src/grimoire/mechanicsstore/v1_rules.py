"""Compile a pinned V1 rules pack through native reads with independent sheet and roll operations."""
from __future__ import annotations

import json
import re

from grimoire.mechanics.v1 import dice, display, expressions, outcomes, sheet, validation
from grimoire.migrate_v1._text import decode, parse_frontmatter

from .v1_pack import read_member


def rule_body(store, pack, path, *, owner):
    if pack.members[path][0] != "rule":
        raise ValueError("select a rules document")
    return parse_frontmatter(decode(read_member(store, pack, path, owner=owner)))[1]


def compile_pack(store, pack, *, owner):
    return compile_members(pack, lambda path: read_member(store, pack, path, owner=owner))


def compile_members(pack, get_bytes):
    """Keep declarative definitions and activation headers. Large rule bodies are opened on demand."""
    errors, display_errors = list(pack.load_errors), []
    def text(path):
        return decode(get_bytes(path))

    def document(path, *, optional=False):
        target = errors
        if path not in pack.members:
            if not optional:
                target.append(f"{path}: missing")
            return {}
        try:
            body = json.loads(text(path))
            if not isinstance(body, dict):
                raise ValueError("expected an object")
            return body
        except (UnicodeError, ValueError, RecursionError) as error:
            target.append(f"{path}: {error}")
            return {}

    try:
        meta, notes = parse_frontmatter(text("module.md"))
    except (UnicodeError, ValueError) as error:
        errors.append(f"module.md: {error}")
        meta, notes = {}, ""
    validation._validate_manifest(meta, errors)
    sheets = document("sheets.json")
    if not all(isinstance(sheets.get(key, {}), dict) for key in ("groups", "sheet_types")):
        errors.append("sheets.json: groups and sheet_types must be maps")
        sheets = {}
    validation._validate_sheets(sheets, errors)
    types = sheets.get("sheet_types", {})
    rules, content = [], []
    for path, (role, _) in pack.members.items():
        if role not in ("rule", "content"):
            continue
        try:
            fields, _ = parse_frontmatter(text(path))
        except (ValueError, UnicodeError) as error:
            errors.append(f"{path}: {error}")
            continue
        ident = path.rpartition("/")[2][:-3]
        if role == "rule":
            def split(name):
                return [key.strip() for key in fields.get(name, "").split(",") if key.strip()]
            sheet_types = split("sheet_types")
            errors.extend(f"{path}: unknown sheet type {tid!r}" for tid in sheet_types if tid not in types)
            rules.append({"id": ident, "path": path, "keys": split("keys"), "always": fields.get("always") == "true",
                          "on_roll": fields.get("on_roll") == "true", "sheet_types": sheet_types})
        else:
            kind = path.split("/")[1]
            target = {"id": ident, "path": path, "kind": kind, "name": fields.get("name", ident), "sheet_type": None}
            sidecar = path[:-3] + ".sheet.json"
            if sidecar in pack.members:
                values = document(sidecar)
                tid = values.get("sheet_type")
                errors.extend(f"{sidecar}: {error}" for error in
                              sheet._validate_instance(sheets, kind, tid, values.get("fields", {})))
                if isinstance(tid, str) and tid in types:
                    target["sheet_type"] = tid
            content.append(target)
    checks = document("checks.json", optional=True)
    defaults = checks.get("_defaults")
    if defaults is not None:
        if not isinstance(defaults, dict):
            errors.append("checks.json: _defaults must be an object")
        else:
            if "difficulty" in defaults and defaults["difficulty"] is not None and type(defaults["difficulty"]) is not int:
                errors.append("checks.json: _defaults.difficulty must be an integer")
            if "outcomes" in defaults:
                validation._validate_outcomes(defaults["outcomes"], "checks.json: _defaults", errors)
    validation._validate_checks(checks, sheets, {r["id"] for r in rules}, errors)
    presentation = {}
    for path in ("layout.json", "theme.json"):
        if path not in pack.members:
            continue
        try:
            presentation[path] = json.loads(text(path))
        except (UnicodeError, ValueError, RecursionError) as error:
            display_errors.append({"source": path[:-5], "sheet_type": "*" if path == "layout.json" else None,
                                   "message": f"{path}: {error}"})
    layout, theme, problems = display.normalize(sheets, presentation, has_css=pack.has_css)
    display_errors.extend(problems)
    return {"manifest": {**meta, "notes": notes}, "sheets": sheets, "checks": checks, "rules": rules,
            "content": content, "layout": layout, "theme": theme, "errors": errors, "display_errors": display_errors}


def effective_sheet(rules, kind, raw):
    if not isinstance(raw, dict):
        return {"sheet_type": None, "fields": {}, "derived": {}, "gen": None, "creation": False,
                "errors": ["sheet file must be an object"]}
    tid = raw.get("sheet_type")
    values = raw["fields"] if isinstance(raw.get("fields"), dict) else {}
    schema = rules["sheets"]
    errors = list(rules["errors"])
    errors.extend(sheet._validate_instance(schema, kind, tid, values))
    derived = sheet._compute_derived(schema, tid, values, errors) if isinstance(tid, str) else {}
    return {"sheet_type": tid, "fields": values, "derived": derived, "gen": raw.get("gen"),
            "creation": raw.get("creation") is True, "errors": errors}


def check_inputs(rules, name, actor_sheet, *, modifier=0, difficulty=None):
    if rules["errors"] or actor_sheet["errors"]:
        raise ValueError("the pack or the actor sheet is invalid")
    check = rules["checks"].get(name)
    if name == "_defaults" or not isinstance(check, dict):
        raise ValueError("unknown check")
    schema = rules["sheets"]
    groups = schema["sheet_types"][actor_sheet["sheet_type"]].get("groups") or []
    if set(check.get("requires") or []) - set(groups):
        raise ValueError("this sheet lacks a group required by the check")
    defaults = rules["checks"].get("_defaults", {})
    if difficulty is None:
        difficulty = check.get("difficulty", defaults.get("difficulty"))
    scope = sheet.expression_scope(actor_sheet, schema)
    scope["modifier"] = modifier if type(modifier) is int else 0
    if type(difficulty) is int:
        scope["difficulty"] = difficulty
    notation = re.sub(r"\{([^{}]+)\}", lambda m: str(int(expressions.evaluate(m.group(1), scope))), check["roll"])
    dice.parse(notation)
    return notation, difficulty, scope["modifier"]


def grade(rules, name, actor_sheet, *, modifier=0, difficulty=None, faces):
    notation, difficulty, modifier = check_inputs(rules, name, actor_sheet, modifier=modifier, difficulty=difficulty)
    draws = iter(faces)
    def face(sides):
        try:
            return next(draws)
        except StopIteration:
            raise ValueError("not enough recorded faces") from None
    result = dice.resolve(notation, face)
    if next(draws, None) is not None:
        raise ValueError("too many recorded faces")
    tier, warnings = outcomes.evaluate_tier(rules["checks"][name], rules["checks"].get("_defaults", {}),
                                            outcomes.roll_scope(result))
    return {"notation": notation, "difficulty": difficulty, "modifier": modifier, "result": result,
            "outcome": tier or result["outcome"], "tier": tier, "warnings": warnings}
