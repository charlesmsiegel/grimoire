"""Bounded tagged regex projections. Unsupported expressions retain a named failure and original text."""
from __future__ import annotations

import json
import re
from functools import lru_cache
from re import _parser

from grimoire.scene_material import read_file
from grimoire.scene_instructions.standing import _selected


@lru_cache(maxsize=256)
def _pattern(pattern, flags):
    if not isinstance(pattern, str) or not 0 < len(pattern) <= 512 or not isinstance(flags, str) or set(flags) - set("gimsa"):
        raise ValueError("unsupported_pattern")
    bits = sum(value for ch, value in (("i",re.I),("m",re.M),("s",re.S),("a",re.A)) if ch in flags)
    parsed = _parser.parse(pattern, bits)
    # Only a bounded amount of work may be spent at any starting position. The interpreter may
    # backtrack through grouped alternatives and repetitions; account for their combined paths.
    def cost(sequence):
        n = 1
        for op, arg in sequence:
            if op in (_parser.LITERAL, _parser.NOT_LITERAL, _parser.AT, _parser.IN, _parser.ANY):
                continue
            if op == _parser.SUBPATTERN:
                n *= cost(arg[-1])
            elif op == _parser.BRANCH:
                n *= sum(cost(branch) for branch in arg[1])
            elif op in (_parser.MAX_REPEAT, _parser.MIN_REPEAT):
                low, high, body = arg
                if high > 64:
                    raise ValueError("unbounded_pattern")
                n *= (high - low + 1) * cost(body)**high
            else:
                raise ValueError("unsupported_pattern")
            if n > 128:
                raise ValueError("pattern_complexity")
        return n
    cost(parsed)
    if parsed.getwidth()[1] > 1024:
        raise ValueError("pattern_width")
    return re.compile(pattern, bits)


def expand(text, match, trim):
    def token(m):
        raw = m[0]
        if raw == "$$":
            return "$"
        if raw in ("$&", "{{match}}"):
            value = match[0]
            for remove in trim:
                if remove:
                    value = value.replace(remove, "")
            return value
        if raw.startswith("$<"):
            return ((match.groupdict().get(raw[2:-1]) or "") if match.re.groupindex else raw)
        for end in range(len(raw), 1, -1):
            index = int(raw[1:end])
            if 1 <= index <= match.re.groups:
                return (match[index] or "") + raw[end:]
        return raw
    return re.sub(r"\$\$|\$&|\{\{match\}\}|\$<[\w-]+>|\$[0-9]{1,2}", token, text)


def transformed(text, docs, *, role, phase, depth):
    fired, failed = [], []
    for doc, off in docs:
        seen = set()
        for rule in doc.get("rules", []):
            if not isinstance(rule, dict):
                continue
            rid = rule.get("id")
            if not isinstance(rid, str) or rid in seen:
                continue
            seen.add(rid)
            targets = rule.get("targets", ["model"])
            applies = rule.get("applies", ["display", "prompt"])
            if not isinstance(targets, list) or not isinstance(applies, list):
                failed.append(rid)
                continue
            if not rule.get("enabled", True) or rid in off or role not in targets:
                continue
            if phase == "store":
                if not rule.get("rewrite_stored"):
                    continue
            elif (phase not in applies or
                  type(rule.get("min_depth")) is int and depth < rule["min_depth"] or
                  type(rule.get("max_depth")) is int and depth > rule["max_depth"]):
                continue
            try:
                flags = rule.get("flags", "g")
                pattern = _pattern(rule.get("pattern"), flags)
                replacement, trim = rule.get("replacement",""), rule.get("trim", ())
                if not isinstance(replacement, str) or len(replacement) > 2048 or len(text) > 65536:
                    raise ValueError
                if not isinstance(trim, (list, tuple)) or len(trim) > 32 or not all(isinstance(v,str) for v in trim):
                    raise ValueError
                size = len(text)
                def sub(m):
                    nonlocal size
                    out = expand(replacement, m, trim)
                    size += len(out) - len(m[0])
                    if size > min(65536, 4 * len(text) + 4096):
                        raise ValueError
                    return out
                new = pattern.sub(sub, text, count=0 if "g" in flags else 1)
                if phase == "store" and (not new.strip() or len(re.findall(r"\n\s*\n\*\*[^\n]+?:\*\*",new))
                                         > len(re.findall(r"\n\s*\n\*\*[^\n]+?:\*\*",text))):
                    raise ValueError
                if text != new:
                    fired.append(rid)
                    text = new
            except (ValueError, TypeError, re.error, RecursionError, OverflowError):
                failed.append(rid)
    return text, fired, failed


class Rules:
    def __init__(self, store, history, record, owner):
        self.docs = {}
        _, _, pins = _selected(store, history, record, owner, regex=True)
        for key, ref in pins.items():
            try:
                doc = json.loads(read_file(store, ref, owner))
                if isinstance(doc, dict) and isinstance(doc.get("rules",[]),list):
                    self.docs[key] = doc
            except (ValueError, RecursionError):
                continue

    def run(self, post, phase, depth):
        if post.get("kind","text") != "text":
            return post["content"], [], []
        role = {"user":"user","character":"model","assistant":"model","narrator":"model"}.get(post.get("role"))
        if role is None:
            return post["content"], [], []
        world = self.docs.get("world_regex", {})
        campaign = self.docs.get("campaign_regex", {})
        def disabled(doc):
            values = doc.get("off")
            return {v for v in values if isinstance(v,str)} if isinstance(values,list) else set()
        world_off, camp_off = disabled(world), disabled(campaign)
        connection = post.get("connection")
        docs = [(self.docs.get("connection:" + (connection if isinstance(connection,str) else ""),{}), world_off | camp_off),
                (self.docs.get("global_regex",{}), world_off | camp_off), (world, camp_off), (campaign,set())]
        return transformed(post["content"], docs, role=role, phase=phase, depth=depth)

    def project(self, posts, phase):
        return [{**p, "content":self.run(p, phase, len(posts) - 1 - i)[0]} for i,p in enumerate(posts)]


def rule_issues(doc):
    """Report stable rule identifiers and reasons without copying private patterns or replacements."""
    failures = []
    for n, rule in enumerate(doc.get("rules", [])):
        rid = rule.get("id") if isinstance(rule,dict) else None
        if not isinstance(rid,str):
            failures.append({"index":n,"reason":"unidentified_rule"})
            continue
        try:
            _pattern(rule.get("pattern"), rule.get("flags","g"))
            if not isinstance(rule.get("targets",[]),list) or not isinstance(rule.get("applies",[]),list):
                raise ValueError("unsupported_filter")
        except (re.error, ValueError, TypeError, RecursionError, OverflowError) as error:
            reason = str(error)
            if reason not in ("unsupported_pattern","unbounded_pattern","pattern_complexity","pattern_width","unsupported_filter"):
                reason = "unsupported_pattern"
            failures.append({"id":rid,"reason":reason})
    return failures
