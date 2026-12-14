"""Safe tracker-setting evidence from mixed V1 frontmatter files."""

from . import _layout, _text


def _setting(ctx, index, path, *, default):
    nearby = index[path.casefold()]
    candidates = [entry for entry in nearby if _layout.effective_file_spelling(entry.path, path, entry.flat_lower_alias)]
    if len(candidates) > 1:
        return {"path": path, "status": "unavailable", "value": None}
    if not candidates:
        if any(entry.disposition in (_layout.REFUSED, _layout.UNREADABLE) for entry in nearby):
            return {"path": path, "status": "unavailable", "value": None}
        return {"path": path, "status": "absent", "value": default}
    entry, = candidates
    name = entry.path
    contents = ctx.read_text(entry) if ctx.snap.is_file(name) else None
    if contents is None:
        return {"path": name, "status": "unavailable", "value": None}
    value = _text.parse_frontmatter(contents)[0].get("tracker")
    if value in ("on", "off"):
        return {"path": name, "status": "verified", "value": value}
    return {"path": name, "status": "key_absent" if value is None else "invalid", "value": default}


def settings(ctx, campaigns):
    headers = {cid: f"{campaign.path}/campaign.md" for cid, campaign in sorted(campaigns.items())}
    index = {path.casefold(): [] for path in ("config.md", *headers.values())}
    for name, entry in ctx.snap.entries.items():
        if name.casefold() in index:
            index[name.casefold()].append(entry)
    return {"library": _setting(ctx, index, "config.md", default="on"),
            "campaigns": {cid: _setting(ctx, index, path, default="inherit") for cid, path in headers.items()}}
