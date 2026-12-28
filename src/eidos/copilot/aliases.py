"""Location / area label aliases (ruleset `copilot_location_aliases`).

    location_aliases("ADMIN BLDG") -> ["ADMIN BLDG", "ADMIN BUILDING", "ADMINISTRATION BLDG", ...]

The label itself always comes first. Aliases come from explicit synonyms (matched case-insensitively), from
abbreviation expansions applied token by token (both directions), and from spacing / punctuation variants.
Location resolution (package Q) tries them in order and never treats a miss as proof of absence.
"""

from __future__ import annotations

import re

from eidos.copilot.workbook import rule_block


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", str(s or "").strip()).upper()


def _expansions() -> dict[str, str]:
    raw = rule_block("copilot_location_aliases", "abbreviations").get("expansions") or {}
    return {_norm(k): _norm(v) for k, v in raw.items()}


def _synonyms() -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for e in rule_block("copilot_location_aliases", "synonyms").get("entries") or []:
        lab = _norm(e.get("label", ""))
        if lab:
            out.setdefault(lab, []).extend(_norm(a) for a in e.get("aliases") or [] if _norm(a))
    return out


def _expand(label: str, exp: dict[str, str]) -> list[str]:
    out: list[str] = []
    # whole-phrase expansions first ("WARE HOUSE" -> "WAREHOUSE")
    for k, v in exp.items():
        if " " in k and re.search(rf"(?<!\w){re.escape(k)}(?!\w)", label):
            out.append(_norm(re.sub(rf"(?<!\w){re.escape(k)}(?!\w)", v, label)))
    tokens = label.split(" ")
    expanded = [exp.get(t, t) for t in tokens]
    if expanded != tokens:
        out.append(_norm(" ".join(t for t in expanded if t)))
        # one token at a time as well (keeps partially abbreviated spellings)
        for i, t in enumerate(tokens):
            if t in exp:
                out.append(_norm(" ".join([*tokens[:i], exp[t], *tokens[i + 1:]])))
    rev: dict[str, str] = {}
    for k, v in exp.items():
        if v and " " not in k and not k.endswith("."):
            rev.setdefault(v, k)
    contracted = [rev.get(t, t) for t in tokens]
    if contracted != tokens:
        out.append(_norm(" ".join(contracted)))
    return out


def location_aliases(label: str | None, extra: list[str] | None = None) -> list[str]:
    """Aliases of a location / area label, the label first; [] for an empty label."""
    lab = _norm(label or "")
    if not lab:
        return []
    exp = _expansions()
    syn = _synonyms()
    cands: list[str] = [lab, *(_norm(x) for x in extra or [])]
    cands += syn.get(lab, [])
    for k, vals in syn.items():  # reverse lookup: an alias label maps back to its canonical label
        if lab in vals:
            cands += [k, *vals]
    for c in list(cands):
        cands += _expand(c, exp)
    cands += [re.sub(r"[-/]", " ", c) for c in list(cands)]
    cands += [re.sub(r"[^\w ]", "", c) for c in list(cands)]
    out: list[str] = []
    for c in cands:
        c = _norm(c)
        if c and c not in out:
            out.append(c)
    return out


__all__ = ["location_aliases"]
