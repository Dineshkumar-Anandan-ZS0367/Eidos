"""TOC configuration: params (ruleset `toc_params`, overridden by profile toc.*) + every ruleset the TOC
stages use, loaded once per stage run. Nothing domain-specific lives in Python."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from eidos.registry import get_profile, get_ruleset, get_taxonomy
from eidos.registry.rules import evaluate

RULESETS = ("toc_detection", "toc_columns", "toc_entry_flags", "toc_doc_kind", "toc_sections",
            "toc_section_headings", "derived_toc", "toc_nested_detection", "toc_nested_columns")
TAXONOMIES = ("doc_kind", "toc_section", "discipline")


def _deep_merge(a: dict, b: dict) -> dict:
    out = dict(a)
    for k, v in (b or {}).items():
        out[k] = _deep_merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


@dataclass
class TocConfig:
    params: dict
    rules: dict[str, list[dict]]
    taxonomies: dict[str, list[dict]]
    profile: dict = field(default_factory=dict)

    # ------------------------------------------------------------------------------------------------
    def p(self, key: str, default=None):
        return self.params.get(key, default)

    def conf(self, key: str, default: float = 0.5) -> float:
        return float((self.params.get("confidence") or {}).get(key, default))

    def label(self, key: str, **fmt) -> str:
        lab = (self.params.get("labels") or {}).get(key) or key
        try:
            return lab.format(**fmt) if fmt else lab
        except (KeyError, IndexError, ValueError):
            return lab

    def derived(self, key: str, default=None):
        return (self.params.get("derived") or {}).get(key, default)

    def rx(self, key: str, flags: int = re.IGNORECASE) -> re.Pattern | None:
        v = self.params.get(key)
        return re.compile(v, flags) if v else None

    def rx_list(self, key: str) -> list[re.Pattern]:
        return [re.compile(v, re.IGNORECASE) for v in self.params.get(key) or []]

    def taxonomy_label(self, taxonomy: str, key: str | None) -> str | None:
        for t in self.taxonomies.get(taxonomy, []):
            if t["key"] == key:
                return t.get("label") or key
        return key

    def taxonomy_order(self, taxonomy: str, key: str | None) -> int:
        for i, t in enumerate(self.taxonomies.get(taxonomy, [])):
            if t["key"] == key:
                return int(t.get("order", i))
        return 10_000

    def snapshot(self) -> dict:
        """Config snapshot for ExtractionRun (params + ruleset hashes)."""
        def h(o):
            return hashlib.sha256(json.dumps(o, sort_keys=True, default=str).encode()).hexdigest()[:16]
        return {"params": self.params, "profile": {k: self.profile.get(k) for k in ("key", "version", "id")},
                "rulesets": {k: {"n_rules": len(v), "hash": h(v)} for k, v in self.rules.items()}}


def load_config(s: Session | None = None, profile_key: str = "generic", overrides: dict | None = None
                ) -> TocConfig:
    profile = get_profile(profile_key, s) or {}
    params: dict = {}
    for out in evaluate(get_ruleset("toc_params", s), {"profile_key": profile_key}):
        params = _deep_merge(params, {k: v for k, v in out.items() if k != "_rule"})
    params = _deep_merge(params, profile.get("toc") or {})
    dmax = (profile.get("docling") or {}).get("max_pages_per_request")
    if dmax:
        params["docling_max_pages_per_request"] = dmax
    params = _deep_merge(params, overrides or {})
    rules = {k: get_ruleset(k, s) for k in RULESETS}
    tax = {k: get_taxonomy(k, s) for k in TAXONOMIES}
    for v in tax.values():  # stable order for "order" attribute
        v.sort(key=lambda t: (int(t.get("order", 1000)), t["key"]))
    return TocConfig(params=params, rules=rules, taxonomies=tax, profile=profile)
