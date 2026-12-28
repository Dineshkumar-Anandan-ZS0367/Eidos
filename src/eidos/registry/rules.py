"""Safe declarative rule interpreter (no eval / code execution).

A ruleset is a list of rules, evaluated in order. Each rule:
    {"id": "pid_by_title", "when": <condition>, "then": {...outputs...}, "stop": true, "priority": 10}

Conditions (composable):
    {"all": [c1, c2]} | {"any": [c1, c2]} | {"not": c}
    {"field": "title", "regex": "P\\s*&\\s*ID", "flags": "i"}
    {"field": "doc_number", "startswith": "B224-020-81"}
    {"field": "page_family", "in": ["drawing", "datasheet"]}
    {"field": "width_pt", "gte": 1100}   (also gt, lt, lte, eq, ne)
    {"field": "text_chars", "exists": true}
    {"field": "title", "contains_any": ["DATA SHEET", "DATASHEET"], "case": "insensitive"}
Field paths may be dotted ("triage.image_coverage").
"then" values may reference regex named groups as "{group}".
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Any

_MISSING = object()


def _get(data: dict, path: str) -> Any:
    cur: Any = data
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return _MISSING
    return cur


@lru_cache(maxsize=2048)
def _rx(pattern: str, flags: str) -> re.Pattern:
    f = 0
    if "i" in flags:
        f |= re.IGNORECASE
    if "m" in flags:
        f |= re.MULTILINE
    if "s" in flags:
        f |= re.DOTALL
    return re.compile(pattern, f)


def matches(cond: dict | None, data: dict, groups: dict | None = None) -> bool:
    if not cond:
        return True
    if "all" in cond:
        return all(matches(c, data, groups) for c in cond["all"])
    if "any" in cond:
        return any(matches(c, data, groups) for c in cond["any"])
    if "not" in cond:
        return not matches(cond["not"], data, groups)
    val = _get(data, cond["field"])
    if "exists" in cond:
        return (val is not _MISSING and val not in (None, "")) == bool(cond["exists"])
    if val is _MISSING or val is None:
        return False
    if "regex" in cond:
        m = _rx(cond["regex"], cond.get("flags", "")).search(str(val))
        if m and groups is not None:
            groups.update({k: v for k, v in m.groupdict().items() if v is not None})
        return bool(m)
    ci = cond.get("case") == "insensitive"
    sval = str(val).upper() if ci else str(val)
    if "startswith" in cond:
        opts = cond["startswith"] if isinstance(cond["startswith"], list) else [cond["startswith"]]
        return any(sval.startswith(o.upper() if ci else o) for o in opts)
    if "contains_any" in cond:
        return any((o.upper() if ci else o) in sval for o in cond["contains_any"])
    if "in" in cond:
        return val in cond["in"]
    for op, fn in (("eq", lambda a, b: a == b), ("ne", lambda a, b: a != b), ("gt", lambda a, b: a > b),
                   ("gte", lambda a, b: a >= b), ("lt", lambda a, b: a < b), ("lte", lambda a, b: a <= b)):
        if op in cond:
            try:
                return fn(val, cond[op])
            except TypeError:
                return False
    raise ValueError(f"unsupported condition: {cond}")


def _fill(value: Any, groups: dict) -> Any:
    if isinstance(value, str) and "{" in value:
        try:
            return value.format(**groups)
        except (KeyError, IndexError, ValueError):
            return value
    if isinstance(value, dict):
        return {k: _fill(v, groups) for k, v in value.items()}
    if isinstance(value, list):
        return [_fill(v, groups) for v in value]
    return value


def evaluate(rules: list[dict], data: dict, first_only: bool = False) -> list[dict]:
    """Return outputs of matching rules (ordered by priority asc, then list order). Each output includes
    '_rule' = rule id for provenance. Stops after a rule with "stop": true (or first match if first_only)."""
    out: list[dict] = []
    ordered = sorted(enumerate(rules), key=lambda t: (t[1].get("priority", 100), t[0]))
    for _, r in ordered:
        groups: dict = {}
        if matches(r.get("when"), data, groups):
            out.append({**_fill(r.get("then", {}), groups), "_rule": r.get("id")})
            if first_only or r.get("stop"):
                break
    return out


def evaluate_first(rules: list[dict], data: dict) -> dict | None:
    res = evaluate(rules, data, first_only=True)
    return res[0] if res else None
