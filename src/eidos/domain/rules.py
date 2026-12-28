"""Ruleset `domain_rules` (config/seed/domain/domain.yaml): unit fields -> domain labels.

Every matching `label` rule contributes (union, priority order). Domains of `weak` rules count only when no
strong rule matched (status `ambiguous`). Labels outside the `engineering_domain` taxonomy are dropped.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from eidos.db.models import DocumentVersion, ProcessingProfile
from eidos.registry import get_profile, get_ruleset, get_taxonomy
from eidos.registry.rules import evaluate

LEVELS = ("toc_node", "page", "region", "object", "entity")

PARAM_DEFAULTS: dict = {
    "taxonomy": "engineering_domain",
    "taxonomy_version": 1,
    "view_region_types": ["view"],
    "object_types": ["finding", "diagram_component"],
    "object_require_tag": True,
    "view_tags_max": 200,
    "store_unclassified_levels": ["toc_node", "page", "region"],
    "toc_node_types": ["section", "document", "subsection"],
    "model_levels": list(LEVELS),
    "model_text_max_chars": 1500,
}
DEFAULT_DOMAINS = ["piping", "instrumentation", "civil", "electrical", "shared", "unknown"]


@dataclass
class DomainRules:
    params: dict
    label_rules: dict[str, list[dict]]  # level -> rules applicable to that level
    allowed: list[str]  # taxonomy keys (incl. shared / unknown)

    @property
    def taxonomy_version(self) -> int:
        return int(self.params.get("taxonomy_version") or 1)

    @property
    def labels(self) -> list[str]:
        """Labels a unit can carry (unknown is the 'no label' marker, never a label)."""
        return [d for d in self.allowed if d != "unknown"]


@dataclass
class RuleOutcome:
    domains: list[str] = field(default_factory=list)
    status: str = "unclassified"  # classified | multi_domain | ambiguous | unclassified
    rule_ids: dict[str, list[str]] = field(default_factory=dict)  # domain -> rule ids
    cues: dict[str, list[str]] = field(default_factory=dict)  # domain -> cues

    @property
    def resolved(self) -> bool:
        return self.status in ("classified", "multi_domain")


def profile_section(s: Session, version_id, key: str, defaults: dict, options: dict | None = None) -> dict:
    """Profile settings `key` for the version (its processing profile, else `generic`), over the code defaults
    (existing profile rows may lack the Evidence RAG keys), under per-run options[key] overrides."""
    prof: dict = {}
    v = s.get(DocumentVersion, version_id)
    if v is not None and v.processing_profile_id:
        p = s.get(ProcessingProfile, v.processing_profile_id)
        prof = dict(p.settings or {}) if p is not None else {}
    if not prof:
        prof = get_profile("generic", s) or {}
    return {**defaults, **(prof.get(key) or {}), **(((options or {}).get(key)) or {})}


def load_rules(s: Session) -> DomainRules:
    rules = get_ruleset("domain_rules", s)
    params = dict(PARAM_DEFAULTS)
    for r in rules:
        if r.get("kind") == "params":
            params.update(r.get("then") or {})
    tax = [t["key"] for t in get_taxonomy(params.get("taxonomy") or "engineering_domain", s)]
    allowed = tax or list(DEFAULT_DOMAINS)
    by_level: dict[str, list[dict]] = {lv: [] for lv in LEVELS}
    for r in rules:
        if r.get("kind") != "label":
            continue
        for lv in r.get("levels") or LEVELS:
            if lv in by_level:
                by_level[lv].append(r)
    return DomainRules(params=params, label_rules=by_level, allowed=allowed)


def status_for(domains: list[str], weak_only: bool) -> str:
    if not domains:
        return "unclassified"
    if weak_only:
        return "ambiguous"
    return "multi_domain" if len([d for d in domains if d != "shared"]) > 1 else "classified"


def classify_unit(rules: DomainRules, level: str, data: dict) -> RuleOutcome:
    """Apply the label rules of `level` to the unit's fields."""
    hits = evaluate(rules.label_rules.get(level, []), {**data, "level": level})
    allowed = set(rules.labels)
    strong: dict[str, list[str]] = {}
    weak: dict[str, list[str]] = {}
    cues: dict[str, list[str]] = {}
    for h in hits:
        target = weak if h.get("weak") else strong
        for d in h.get("domains") or []:
            if d not in allowed:
                continue
            target.setdefault(d, []).append(h.get("_rule"))
            if h.get("cue"):
                cues.setdefault(d, [])
                if h["cue"] not in cues[d]:
                    cues[d].append(h["cue"])
    chosen = strong or weak
    domains = sorted(chosen)
    return RuleOutcome(domains=domains, status=status_for(domains, weak_only=not strong and bool(weak)),
                       rule_ids={d: chosen[d] for d in domains}, cues={d: cues.get(d, []) for d in domains})
