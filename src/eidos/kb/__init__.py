"""Reusable knowledge base (first cut): legend symbols, abbreviations and defined terms, each backed by its
exact source (document version, page, region, bbox, object) - never a free-floating fact.

    stage.py     background stage 98 `kb_build` (ruleset `kb_rules`)
    lookup.py    kb_lookup(term, version_ids, include_other_versions=False, limit=10)
    commands.py  `eidos kb-list VID [--conflicts]`, `eidos kb-lookup TERM --version VID`

Scope is the document version. Same label + different definitions in one scope -> `conflicting` (all sources
kept, nothing merged). Another version's entries are only ever returned as `candidate_reference`.
"""

import re
import unicodedata


def normalize_label(text: str | None, strip_chars: str = " .:;,-–—") -> str:
    t = unicodedata.normalize("NFKC", text or "").upper()
    t = " ".join(t.split()).strip(strip_chars)
    return t[:256]


def normalize_definition(text: str | None) -> str:
    t = unicodedata.normalize("NFKC", text or "").casefold()
    return " ".join(re.sub(r"[^\w]+", " ", t).split())
