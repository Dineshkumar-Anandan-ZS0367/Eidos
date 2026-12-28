"""Small, domain-free text helpers shared by enrichment, indexing and query."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable

_WORD = re.compile(r"[a-z][a-z0-9]*", re.IGNORECASE)
_TOKEN = re.compile(r"[a-z0-9]+", re.IGNORECASE)


def words(text: str | None) -> list[str]:
    """Lower-cased alphabetic-leading words."""
    return [w.lower() for w in _WORD.findall(text or "")]


def tokens(text: str | None) -> list[str]:
    """Lower-cased alphanumeric tokens (numbers included)."""
    return [w.lower() for w in _TOKEN.findall(text or "")]


def keywords(text: str | None, stop: Iterable[str], min_len: int = 2) -> list[str]:
    """Ordered unique significant words."""
    stop = set(stop)
    out: list[str] = []
    for w in words(text):
        if len(w) >= min_len and w not in stop and not w.isdigit() and w not in out:
            out.append(w)
    return out


def normalize_title(text: str | None) -> str:
    return " ".join(tokens(text))


def flatten_structured(value, prefix: str = "", max_items: int = 80) -> list[str]:
    """{"a": {"b": 1}, "c": [..]} -> ["a b: 1", ...] (human readable key: value lines)."""
    lines: list[str] = []

    def rec(v, p):
        if len(lines) >= max_items:
            return
        if isinstance(v, dict):
            for k, x in v.items():
                rec(x, f"{p} {k}".strip() if p else str(k))
        elif isinstance(v, list):
            if all(not isinstance(x, (dict, list)) for x in v):
                vals = ", ".join(str(x) for x in v if x not in (None, ""))
                if vals:
                    lines.append(f"{p}: {vals}" if p else vals)
            else:
                for x in v:
                    rec(x, p)
        elif v not in (None, ""):
            lines.append(f"{p.replace('_', ' ')}: {v}" if p else str(v))

    rec(value, prefix)
    return lines


def content_hash(*parts) -> str:
    h = hashlib.sha256()
    for p in parts:
        h.update((p if isinstance(p, str) else json.dumps(p, sort_keys=True, default=str)).encode())
        h.update(b"\x1f")
    return h.hexdigest()


class SafeDict(dict):
    def __missing__(self, key):
        return ""


def render(template: str, variables: dict) -> str:
    """str.format_map with missing keys -> '' and collapsed blank lines."""
    try:
        out = template.format_map(SafeDict({k: ("" if v is None else v) for k, v in variables.items()}))
    except (ValueError, IndexError):
        out = template
    lines = [ln.rstrip() for ln in out.splitlines()]
    return "\n".join(ln for ln in lines if ln.strip()).strip()


def truncate(text: str | None, n: int) -> str:
    text = text or ""
    return text if len(text) <= n else text[: max(0, n - 1)].rstrip() + "…"
