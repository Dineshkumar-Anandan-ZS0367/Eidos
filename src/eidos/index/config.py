"""Area settings = seed defaults ruleset `<area>_defaults` < processing profile `<area>` block < call overrides.

Nothing tunable lives in code: defaults come from config/seed/index|query/*.yaml (DB rulesets), the processing
profile can override any key, and callers (tests, UI) may pass per-call overrides.
"""

from __future__ import annotations

import copy
import re
import uuid
from functools import lru_cache

from sqlalchemy.orm import Session

from eidos.db.models import DocumentVersion, ProcessingProfile
from eidos.registry import get_profile, get_ruleset

DEFAULT_PROFILE = "generic"


def deep_merge(base: dict, over: dict | None) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def ruleset_defaults(key: str, s: Session | None = None) -> dict:
    """Merge the `then` blocks of all rules in a defaults ruleset (priority order)."""
    rules = get_ruleset(key, s)
    merged: dict = {}
    for r in sorted(rules, key=lambda r: r.get("priority", 100)):
        merged = deep_merge(merged, r.get("then") or {})
    return merged


def profile_key_for_version(version_id: uuid.UUID | None, s: Session) -> str:
    if version_id is None:
        return DEFAULT_PROFILE
    v = s.get(DocumentVersion, version_id)
    if v is not None and v.processing_profile_id:
        p = s.get(ProcessingProfile, v.processing_profile_id)
        if p is not None:
            return p.profile_key
    return DEFAULT_PROFILE


def area_settings(area: str, s: Session, *, version_id: uuid.UUID | None = None,
                  overrides: dict | None = None) -> dict:
    defaults = ruleset_defaults(f"{area}_defaults", s)
    profile = get_profile(profile_key_for_version(version_id, s), s)
    return deep_merge(deep_merge(defaults, profile.get(area) or {}), overrides or {})


def ruleset_words(keys: tuple[str, ...], s: Session) -> frozenset[str]:
    words: set[str] = set()
    for k in keys:
        for r in get_ruleset(k, s):
            words.update(str(w).lower() for w in (r.get("then") or {}).get("words", []))
    return frozenset(words)


# ---------------------------------------------------------------------------------------- identifiers
@lru_cache(maxsize=512)
def _compile(pattern: str, flags: str) -> re.Pattern:
    f = re.IGNORECASE if "i" in (flags or "") else 0
    return re.compile(pattern, f)


def identifier_patterns(s: Session, key: str = "identifier_patterns") -> list[tuple[str, str, re.Pattern]]:
    out = []
    for r in get_ruleset(key, s):
        t = r.get("then") or {}
        if t.get("pattern"):
            out.append((r.get("id") or "", t.get("kind", "identifier"), _compile(t["pattern"], t.get("flags", ""))))
    return out


def find_identifiers(text: str, patterns: list[tuple[str, str, re.Pattern]]) -> list[dict]:
    """All identifier matches (longest match wins on overlaps)."""
    hits: list[tuple[int, int, str, str]] = []
    for rule_id, kind, rx in patterns:
        for m in rx.finditer(text or ""):
            hits.append((m.start(), m.end(), kind, rule_id))
    hits.sort(key=lambda h: (h[0], -(h[1] - h[0])))
    out, last_end, seen = [], -1, set()
    for a, b, kind, rule_id in hits:
        if a < last_end:
            continue
        val = text[a:b]
        norm = normalize_identifier(val)
        if norm and norm not in seen:
            seen.add(norm)
            out.append({"text": val, "normalized": norm, "kind": kind, "rule": rule_id})
        last_end = b
    return out


def normalize_identifier(value: str | None) -> str:
    return re.sub(r"[^A-Z0-9]", "", (value or "").upper())
