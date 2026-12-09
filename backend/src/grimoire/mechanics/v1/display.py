"""Pure layout expansion and theme validation from the 0.2.1 sheet reader."""
from __future__ import annotations

import re

from .fields import assembled_fields

NODE_FORMS = ("row", "column", "group", "fields", "derived", "use")
MAX_DEPTH = 32
MAX_NODES = 1000

COLOR_KEYS = ("bg", "ink", "muted", "accent", "rule")
FONT_KEYS = ("display", "body")
FONT_STACKS = ("display", "body", "mono", "serif", "sans")
DOT_SHAPES = ("circle", "square", "diamond")
CORNER_STYLES = ("sharp", "rounded")
_HEX = re.compile(r"#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})\Z")


def _entry(source: str, sheet_type: str | None, message: str) -> dict:
    return {"source": source, "sheet_type": sheet_type, "message": message}


_MISSING = object()


class _LayoutError(Exception):
    """Internal: aborts one tree's expansion; caught in load_display."""


def _type_scope(sheets: dict, tid: str) -> dict:
    """Names a layout may reference for a sheet type: its group ids (with
    their field keys, for duplicate detection), assembled field keys, and
    reachable derived names."""
    st = sheets.get("sheet_types", {}).get(tid)
    if not isinstance(st, dict):
        st = {}
    groups = sheets.get("groups", {})
    if not isinstance(groups, dict):
        groups = {}
    gids = [g for g in (st.get("groups") or []) if isinstance(g, str)]
    group_fields: dict[str, list[str]] = {}
    derived: set[str] = set()
    for gid in gids:
        g = groups.get(gid)
        if not isinstance(g, dict):
            continue
        gf = g.get("fields") if isinstance(g.get("fields"), list) else []
        group_fields[gid] = [f["key"] for f in gf
                             if isinstance(f, dict) and isinstance(f.get("key"), str)]
        if isinstance(g.get("derived"), dict):
            derived |= set(g["derived"])
    if isinstance(st.get("derived"), dict):
        derived |= set(st["derived"])
    fields = {f["key"] for f in assembled_fields(sheets, tid)
              if isinstance(f.get("key"), str)}
    return {"group_fields": group_fields, "fields": fields,
            "derived": derived, "group_desc": "this sheet type's groups"}


def _union_scope(sheets: dict) -> dict:
    """Best-effort scope for standalone fragment checks: every group defined
    in sheets.json, the union of all sheet types' assembled field keys, and
    every group-/type-level derived name. Any name valid for at least one
    sheet type passes; a name that exists nowhere errors."""
    groups = sheets.get("groups", {})
    if not isinstance(groups, dict):
        groups = {}
    group_fields: dict[str, list[str]] = {}
    derived: set[str] = set()
    for gid, g in groups.items():
        if not isinstance(g, dict):
            continue
        gf = g.get("fields") if isinstance(g.get("fields"), list) else []
        group_fields[gid] = [f["key"] for f in gf
                             if isinstance(f, dict) and isinstance(f.get("key"), str)]
        if isinstance(g.get("derived"), dict):
            derived |= set(g["derived"])
    fields: set[str] = set()
    sheet_types = sheets.get("sheet_types", {})
    if not isinstance(sheet_types, dict):
        sheet_types = {}
    for tid, st in sheet_types.items():
        if isinstance(st, dict) and isinstance(st.get("derived"), dict):
            derived |= set(st["derived"])
        fields |= {f["key"] for f in assembled_fields(sheets, tid)
                   if isinstance(f.get("key"), str)}
    return {"group_fields": group_fields, "fields": fields,
            "derived": derived, "group_desc": "the groups defined in sheets.json"}


class _Expander:
    """Validates and splices one tree. The standalone fragment pass uses the
    union scope with ``check_placement=False``: refs are best-effort checked
    against every sheet type at once, but duplicate-placement is a per-type
    property (groups sharing a field key across types would false-positive),
    so it is only enforced during per-type expansion. ``scope=None`` still
    means a purely structural pass (no ref/duplicate checks)."""

    def __init__(self, fragments: dict, scope: dict | None,
                 bad_fragments: set[str] | None = None,
                 check_placement: bool = True):
        self.fragments = fragments
        self.scope = scope
        self.check_placement = check_placement
        self.bad_fragments = bad_fragments or set()
        self.placed_fields: set[str] = set()
        self.placed_derived: set[str] = set()
        self.nodes = 0
        self.stack: list[str] = []

    def _str_list(self, value, where: str) -> list[str]:
        if not isinstance(value, list) or not all(
                isinstance(v, str) and v for v in value):
            raise _LayoutError(f"{where}: must be an array of names")
        return value

    def _place_fields(self, keys: list[str], where: str) -> None:
        if not self.check_placement:
            return
        for k in keys:
            if k in self.placed_fields:
                raise _LayoutError(f"{where}: field {k!r} placed more than once")
            self.placed_fields.add(k)

    def expand(self, node, path: str, depth: int) -> dict:
        if depth > MAX_DEPTH:
            raise _LayoutError(f"{path}: exceeds depth cap {MAX_DEPTH}")
        self.nodes += 1
        if self.nodes > MAX_NODES:
            raise _LayoutError(f"{path}: exceeds node cap {MAX_NODES}")
        if not isinstance(node, dict):
            raise _LayoutError(f"{path}: node must be an object")
        forms = [k for k in NODE_FORMS if k in node]
        if len(forms) != 1:
            raise _LayoutError(
                f"{path}: node needs exactly one of {', '.join(NODE_FORMS)}")
        form = forms[0]
        extras = set(node) - {form, "title", "grid"}
        if extras:
            raise _LayoutError(f"{path}: unknown keys {sorted(extras)}")
        if "title" in node and not isinstance(node["title"], str):
            raise _LayoutError(f"{path}: title must be a string")
        if "grid" in node:
            if form not in ("group", "fields"):
                raise _LayoutError(f"{path}: grid only applies to group/fields")
            if not isinstance(node["grid"], bool):
                raise _LayoutError(f"{path}: grid must be a boolean")
        value = node[form]
        if form in ("row", "column"):
            if not isinstance(value, list):
                raise _LayoutError(f"{path}.{form}: must be an array of nodes")
            out: dict = {form: [self.expand(c, f"{path}.{form}[{i}]", depth + 1)
                                for i, c in enumerate(value)]}
        elif form == "use":
            if not isinstance(value, str) or not value:
                raise _LayoutError(f"{path}.use: must be a fragment id")
            if value in self.bad_fragments:
                raise _LayoutError(f"{path}.use: fragment {value!r} is invalid")
            if value in self.stack:
                raise _LayoutError(f"{path}.use: fragment cycle through {value!r}")
            frag = self.fragments.get(value)
            if frag is None:
                raise _LayoutError(f"{path}.use: unknown fragment {value!r}")
            self.stack.append(value)
            out = self.expand(frag, f"{path}.use({value})", depth + 1)
            self.stack.pop()
        elif form == "group":
            if not isinstance(value, str) or not value:
                raise _LayoutError(f"{path}.group: must be a group id")
            if self.scope is not None:
                if value not in self.scope["group_fields"]:
                    raise _LayoutError(
                        f"{path}.group: {value!r} is not one of "
                        f"{self.scope['group_desc']}")
                self._place_fields(self.scope["group_fields"][value], f"{path}.group")
            out = {form: value}
        elif form == "fields":
            keys = self._str_list(value, f"{path}.fields")
            if self.scope is not None:
                unknown = [k for k in keys if k not in self.scope["fields"]]
                if unknown:
                    raise _LayoutError(f"{path}.fields: unknown keys {unknown}")
                self._place_fields(keys, f"{path}.fields")
            out = {form: keys}
        else:  # derived
            names = self._str_list(value, f"{path}.derived")
            if self.scope is not None:
                unknown = [n for n in names if n not in self.scope["derived"]]
                if unknown:
                    raise _LayoutError(f"{path}.derived: unknown names {unknown}")
                if self.check_placement:
                    for n in names:
                        if n in self.placed_derived:
                            raise _LayoutError(
                                f"{path}.derived: {n!r} placed more than once")
                        self.placed_derived.add(n)
            out = {form: names}
        if "title" in node:
            out["title"] = node["title"]
        if "grid" in node:
            out["grid"] = node["grid"]
        return out


def _load_theme(raw, errors: list[dict]) -> dict:
    if raw is _MISSING:
        return {}
    if not isinstance(raw, dict):
        errors.append(_entry("theme", None, "theme.json: must be an object"))
        return {}
    theme: dict = {}
    for key, value in raw.items():
        if key == "colors":
            if not isinstance(value, dict):
                errors.append(_entry("theme", None, "theme.json: colors must be an object"))
                continue
            colors: dict = {}
            for ck, cv in value.items():
                if ck not in COLOR_KEYS:
                    errors.append(_entry("theme", None,
                                         f"theme.json: unknown color {ck!r}"))
                elif not isinstance(cv, str) or not _HEX.match(cv):
                    errors.append(_entry("theme", None,
                                         f"theme.json: {ck} must be a hex color"))
                else:
                    colors[ck] = cv
            if ("bg" in colors) != ("ink" in colors):
                errors.append(_entry("theme", None,
                                     "theme.json: bg and ink must be set together"))
                colors.pop("bg", None)
                colors.pop("ink", None)
            if colors:
                theme["colors"] = colors
        elif key == "fonts":
            if not isinstance(value, dict):
                errors.append(_entry("theme", None, "theme.json: fonts must be an object"))
                continue
            fonts: dict = {}
            for fk, fv in value.items():
                if fk not in FONT_KEYS:
                    errors.append(_entry("theme", None,
                                         f"theme.json: unknown font slot {fk!r}"))
                elif fv not in FONT_STACKS:
                    errors.append(_entry("theme", None,
                                         f"theme.json: unknown font {fv!r}"))
                else:
                    fonts[fk] = fv
            if fonts:
                theme["fonts"] = fonts
        elif key == "dots":
            if value in DOT_SHAPES:
                theme["dots"] = value
            else:
                errors.append(_entry("theme", None,
                                     f"theme.json: unknown dots shape {value!r}"))
        elif key == "corners":
            if value in CORNER_STYLES:
                theme["corners"] = value
            else:
                errors.append(_entry("theme", None,
                                     f"theme.json: unknown corners style {value!r}"))
        else:
            errors.append(_entry("theme", None, f"theme.json: unknown key {key!r}"))
    return theme


def _load_layout(raw, sheets: dict, errors: list[dict]) -> dict:
    layout: dict = {"sheet_types": {}}
    if raw is _MISSING:
        return layout
    if not isinstance(raw, dict):
        errors.append(_entry("layout", "*", "layout.json: must be an object"))
        return layout
    extras = set(raw) - {"fragments", "sheet_types"}
    if extras:
        errors.append(_entry("layout", None,
                             f"layout.json: unknown keys {sorted(extras)}"))
    fragments = raw.get("fragments", {})
    if not isinstance(fragments, dict):
        errors.append(_entry("layout", None, "layout.json: fragments must be an object"))
        fragments = {}
    trees = raw.get("sheet_types", {})
    if not isinstance(trees, dict):
        errors.append(_entry("layout", "*", "layout.json: sheet_types must be an object"))
        trees = {}
    # Standalone pass over every fragment: an unused-but-broken fragment is
    # reported once (sheet_type None) and drops nothing by itself. Refs are
    # checked against the union scope (any name valid for at least one sheet
    # type passes); per-type expansion re-validates against the actual scope.
    bad_fragments: set[str] = set()
    union = _union_scope(sheets) if fragments else None
    for fid, frag in fragments.items():
        ex = _Expander(fragments, union, check_placement=False)
        ex.stack.append(str(fid))
        try:
            ex.expand(frag, f"fragments.{fid}", 0)
        except _LayoutError as e:
            bad_fragments.add(fid)
            errors.append(_entry("layout", None, str(e)))
    known = sheets.get("sheet_types", {})
    if not isinstance(known, dict):
        known = {}
    for tid, tree in trees.items():
        if tid not in known:
            errors.append(_entry("layout", None,
                                 f"sheet_types.{tid}: unknown sheet type"))
            continue
        ex = _Expander(fragments, _type_scope(sheets, tid), bad_fragments)
        try:
            layout["sheet_types"][tid] = ex.expand(tree, f"sheet_types.{tid}", 0)
        except _LayoutError as e:
            errors.append(_entry("layout", tid, str(e)))
    return layout


def normalize(sheets, values, *, has_css=False):
    """Apply the tagged presentation grammar to already-read values. CSS input is never executed."""
    errors = []
    layout = _load_layout(values.get("layout.json", _MISSING), sheets, errors)
    theme = _load_theme(values.get("theme.json", _MISSING), errors)
    if has_css:
        errors.append(_entry("theme", None, "theme.css is not supported; use theme.json"))
    return layout, theme, errors

def sheet_presentation(rules, tid):
    """Group membership and normalized presentation for a single opened sheet type."""
    sheets = rules["sheets"]
    schema = sheets.get("sheet_types", {}).get(tid, {}) if isinstance(tid, str) else {}
    # Invalid or missing schemas keep their owner-visible import diagnostics.
    schema = schema if isinstance(schema, dict) else {}
    groups = {}
    default_nodes = []
    for gid in schema.get("groups") or ():
        group = sheets.get("groups", {}).get(gid) if isinstance(gid, str) else None
        if isinstance(group, dict):
            groups[gid] = [field["key"] for field in group.get("fields") or ()
                           if isinstance(field, dict) and isinstance(field.get("key"), str)]
            default_nodes.append({"group": gid, "title": group.get("label") or gid})
    own = [field["key"] for field in schema.get("fields") or ()
           if isinstance(field, dict) and isinstance(field.get("key"), str)]
    if own:
        default_nodes.append({"fields": own, "title": "Details"})
    layouts = rules.get("layout", {}).get("sheet_types", {})
    tree = layouts.get(tid) if isinstance(tid, str) else None
    warnings = [row["message"] for row in rules.get("display_errors", ())
                if row["sheet_type"] in (None, "*", tid)]
    return {"groups": groups, "layout": tree or {"column": default_nodes},
            "theme": rules.get("theme", {}), "warnings": warnings}
