"""Configuration of the row-level BOQ agent: four versioned rulesets (ConfigRuleSet, latest active version wins).

    agent_settings()                 ruleset copilot_boq_agent          budgets, loops, fields, critic, retrieval
    query_settings(discipline)       ruleset copilot_boq_queries_<d>    Q1..Q10 category templates, section profiles,
                                                                        spec-token patterns (electrical seeded)
    validation_settings(discipline)  ruleset copilot_boq_validation_<d> deterministic field rules
    commercial_settings()            ruleset copilot_commercial_sources which documents may supply prices

The code holds the same defaults as config/seed/copilot/boq_agent.yaml (tests/copilot_boq_agent checks they agree),
so the agent works before the seed is loaded. Nothing here is a value of the pack: templates are filled from the
BOQ row (its description, parents, size / rating tokens) and section profiles only add search vocabulary.

    candidate({ruleset_key: (rules, version)})   context manager used by the offline benchmark: while it is open,
                                                 those rulesets are read from the given (inactive, staged) rules
                                                 instead of the active version - process-wide, nothing is activated
"""

from __future__ import annotations

import copy
import logging
import threading
from contextlib import contextmanager

log = logging.getLogger(__name__)

_CANDIDATE: dict[str, tuple[list[dict], int | None]] = {}
_CANDIDATE_LOCK = threading.Lock()


@contextmanager
def candidate(rulesets: dict[str, tuple[list[dict], int | None]]):
    """Read the given rulesets from `rules` (version recorded as given) until the block ends."""
    with _CANDIDATE_LOCK:
        prev = dict(_CANDIDATE)
        _CANDIDATE.update(rulesets or {})
    try:
        yield
    finally:
        with _CANDIDATE_LOCK:
            _CANDIDATE.clear()
            _CANDIDATE.update(prev)


def merge_rules(defaults: dict, rules: list[dict]) -> dict:
    """defaults < the `then` blocks of `rules` by priority (the same merge as caches.ruleset_config)."""
    from eidos.index.config import deep_merge

    cfg = copy.deepcopy(defaults)
    for r in sorted(rules or [], key=lambda r: r.get("priority", 100)):
        cfg = deep_merge(cfg, dict(r.get("then") or {}))
    return cfg

AGENT_RULESET = "copilot_boq_agent"
QUERIES_RULESET = "copilot_boq_queries_{discipline}"
VALIDATION_RULESET = "copilot_boq_validation_{discipline}"
COMMERCIAL_RULESET = "copilot_commercial_sources"

FIELD_STATUSES = ("FOUND", "CALCULATED", "NOT_FOUND", "AMBIGUOUS", "CONFLICTING", "NEEDS_REVIEW", "NOT_APPLICABLE")

# ---------------------------------------------------------------------------------------------- copilot_boq_agent
AGENT_DEFAULTS: dict = {
    "enabled": True,
    # BOQ fields in column order. `header` patterns map a template column to its field when the workflow is applied
    # (eidos.copilot.boq_agent.schema.apply_workflow); `kind` decides how the answer agent computes it.
    "fields": [
        {"field": "qty", "role": "quantity", "kind": "quantity", "header": [r"\bqty\b", r"quantity"]},
        {"field": "scope_of_supply", "role": "attribute", "attribute": "scope_of_supply", "kind": "text",
         "header": [r"scope\s*of\s*supply", r"\bscope\b"]},
        {"field": "unit_rate_words", "role": "rate", "kind": "commercial", "header": [r"in\s*words"]},
        {"field": "unit_rate", "role": "rate", "kind": "commercial",
         "header": [r"unit\s*rate", r"\brate\b", r"unit\s*price"]},
        {"field": "total_amount", "role": "amount", "kind": "commercial", "header": [r"total\s*amount", r"\bamount\b"]},
        {"field": "contingency", "role": "contingency", "kind": "commercial", "header": [r"contingency"]},
        {"field": "remarks", "role": "remarks", "kind": "text", "header": [r"remark"]},
    ],
    # field -> the fields it is computed from (recomputing a field recomputes its dependents too)
    "dependencies": {"total_amount": ["qty", "unit_rate"], "unit_rate_words": ["unit_rate"],
                     "contingency": ["total_amount"]},
    # hierarchy settings written into the approved sheet schema (eidos.copilot.workbook.profiler.Layout)
    "hierarchy": {"section_label_scope": "first_group", "unitless_context_headings": True,
                  "include_unitless_items": True},
    "queries": {"min": 5, "max": 10, "refine_with_model": True, "max_model_queries": 2, "max_text_chars": 240},
    "budgets": {
        "max_queries_per_row": 14,       # initial plan + targeted queries
        "max_retrieval_rounds": 2,       # targeted retrieval rounds after the first pass
        "max_recompute_per_field": 2,    # answer recomputations of one field
        "max_llm_calls_per_row": 16,
        "max_vlm_calls_per_row": 2,
        "max_seconds_per_row": 420,
        "max_tokens_per_row": 160000,
    },
    "retrieval": {
        "per_query_top_k": 8,
        "max_evidence": 48,              # merged bundle size
        "concurrency": 4,                # parallel queries inside one worker
        "overrides": {"doc_number": {"max_candidates": 3}},  # the doc_number stage never fills a query's slots
        "dependency_documents": 2,
    },
    "coverage": {
        # evidence kinds a field needs before answering is worth a model call (any one of them)
        "required": {"qty": ["table_row", "table", "text", "drawing_view", "page_image"],
                     "scope_of_supply": ["text", "table_row", "table"],
                     "remarks": ["text", "table_row", "table"],
                     "unit_rate": ["commercial"], "unit_rate_words": ["commercial"], "total_amount": ["commercial"],
                     "contingency": ["commercial"]},
        "min_identity_items": 1,         # bundle items that name the row's item (subject word + spec tokens)
    },
    "answer": {
        "max_evidence_for_text_fields": 10,
        "max_evidence_chars": 700,
        "investigate": True,             # VLM on drawing / page evidence when the text gives no value
    },
    "critic": {
        "enabled": True,
        "provider_role": "verifier",     # Admin role -> provider verifier_llm (EIDOS_VERIFIER_*)
        "fallback_provider": "default_llm",
        "max_items": 8,
        "max_item_chars": 600,
        "fields": ["qty", "scope_of_supply", "remarks", "unit_rate", "total_amount", "contingency"],
    },
    "absence_probe": {"enabled": True, "keep_spec_tokens": True, "parent_terms_when_empty": True,
                      "max_spec_tokens": 3},
    "persist": {"store_trace_chars": 20000},
    # LangGraph PostgresSaver per row (thread run_id:boq_item_id) when the row runs inside a fill run: a resumed
    # run continues an interrupted row at its last completed node; finished rows' checkpoints are deleted
    "checkpoint": {"enabled": True},
}

# ---------------------------------------------------------------------------------------------- query categories
# Q1..Q10 of docs/Accuracy-Enrich/Electrical/electrical-agent.md §5. `fields` = the target fields the category
# serves ("*" = every field: identity is needed by all). A category is planned only when it serves a requested
# field; otherwise it is recorded as not applicable with the reason. `workers` = retrieval workers that run it.
# Slots: {item} {spec} {label} {parent} {section} {section_terms} {evidence_types} {drawing_terms} {identifiers}
#        {unit} {field_terms}
CATEGORY_DEFAULTS: list[dict] = [
    {"category": "Q1", "name": "identity", "fields": ["*"], "workers": ["exact", "semantic"],
     "text": "{label} {item} {spec} {identifiers}",
     "evidence_types": ["equipment list", "schedule", "specification"]},
    {"category": "Q2", "name": "technical_attributes", "fields": ["qty", "scope_of_supply", "remarks"],
     "workers": ["semantic", "table"], "text": "{item} {spec} {section_terms} specification rating",
     "evidence_types": ["data sheet", "specification"]},
    {"category": "Q3", "name": "schedule_quantity", "fields": ["qty"], "workers": ["table", "semantic"],
     "text": "{item} {spec} {evidence_types} quantity", "evidence_types": ["schedule", "bill of materials"]},
    {"category": "Q4", "name": "scope_of_supply", "fields": ["scope_of_supply", "remarks"], "workers": ["semantic"],
     "text": "{item} scope of supply including accessories hardware exclusions",
     "evidence_types": ["scope of work", "specification"]},
    {"category": "Q5", "name": "drawing_visual", "fields": ["qty", "scope_of_supply"], "workers": ["visual"],
     "text": "{item} {spec} {drawing_terms}", "evidence_types": ["drawing", "layout", "schematic"]},
    {"category": "Q6", "name": "parent_requirements", "fields": ["qty", "scope_of_supply", "remarks"],
     "workers": ["parent"], "text": "{parent} {section}",
     "evidence_types": ["scope of work", "general specification"]},
    {"category": "Q7", "name": "cross_reference", "fields": ["*"], "workers": ["tag_ref"],
     "text": "{identifiers} {label} {item} {spec} drawing schedule reference",
     "evidence_types": ["drawing reference", "schedule reference"]},
    {"category": "Q8", "name": "commercial_pricing", "fields": ["unit_rate", "unit_rate_words", "total_amount"],
     "workers": ["commercial"], "text": "{item} {spec} unit rate price amount", "evidence_types": ["price schedule"]},
    {"category": "Q9", "name": "contingency_notes", "fields": ["contingency"], "workers": ["commercial"],
     "text": "{item} contingency pricing basis commercial notes", "evidence_types": ["commercial notes"]},
    {"category": "Q10", "name": "remarks_unresolved", "fields": ["remarks"], "workers": ["semantic"],
     "text": "{item} {spec} note exclusion clarification", "evidence_types": ["notes", "clarifications"]},
]

# extra queries when de-duplication leaves fewer than queries.min (still description-specific)
FALLBACK_TEMPLATES: list[dict] = [
    {"category": "Q1", "name": "identity_with_section", "workers": ["semantic"], "text": "{item} {section}",
     "fields": ["*"]},
    {"category": "Q2", "name": "attributes_with_parent", "workers": ["semantic"], "text": "{parent} {spec}",
     "fields": ["qty", "scope_of_supply", "remarks"]},
    {"category": "Q3", "name": "quantity_schedule_section", "workers": ["table"],
     "text": "{section} {evidence_types}", "fields": ["qty"]},
]

# retrieval worker -> retrieval modes of eidos.copilot.retrieval (PlannedQuery.retrieval)
WORKER_DEFAULTS: dict = {
    "exact": {"retrieval": ["identifier", "lexical"], "evidence": "exact text and identifiers"},
    "semantic": {"retrieval": ["lexical", "text"], "evidence": "semantic text"},
    "table": {"retrieval": ["lexical", "text", "table"], "prefer": ["table_row", "table"],
              "evidence": "tables and schedules"},
    "visual": {"retrieval": ["visual"], "evidence": "drawings and page images"},
    "tag_ref": {"retrieval": ["identifier", "lexical", "text", "graph"], "evidence": "tags and drawing references"},
    "parent": {"retrieval": ["lexical", "text"], "scope": "parent", "evidence": "parent section requirements"},
    "commercial": {"retrieval": ["lexical", "text", "table"], "commercial_only": True,
                   "evidence": "approved commercial sources"},
}

ELECTRICAL_SECTIONS: list[dict] = [
    {"section": "lcs", "match": [r"local\s+control\s+station", r"\bLCS\b", r"push\s*button", r"\bESS\b",
                                r"emergency\s+(shut\s*-?\s*down|stop)", r"\bLCP\b"],
     "terms": "local control station push button", "evidence_types": "motor list LCS schedule",
     "drawing_terms": "LCS installation detail motor control schematic"},
    {"section": "earthing", "match": [r"earth", r"lightning", r"\bGI\s+strip", r"air\s+terminal", r"test\s+link"],
     "terms": "earthing earth pit electrode", "evidence_types": "earthing layout earthing schedule",
     "drawing_terms": "earthing layout earth pit detail"},
    {"section": "cable_gland", "match": [r"\bgland"], "terms": "cable gland compression",
     "evidence_types": "cable schedule gland schedule", "drawing_terms": "cable gland termination detail"},
    {"section": "cable_lug", "match": [r"\blugs?\b"], "terms": "cable lug crimping",
     "evidence_types": "cable schedule termination schedule", "drawing_terms": "cable termination detail"},
    {"section": "cable_termination", "match": [r"terminat", r"jointing\s+kit", r"\bjoint"],
     "terms": "cable termination kit", "evidence_types": "cable schedule", "drawing_terms": "termination detail"},
    {"section": "trefoil", "match": [r"trefoil"], "terms": "trefoil clamp single core cable",
     "evidence_types": "cable schedule cable tray layout", "drawing_terms": "trefoil clamp detail"},
    {"section": "fire_block", "match": [r"fire\s*block", r"fire\s*stop", r"\bsealing\b"],
     "terms": "fire block cable trench sealing", "evidence_types": "cable trench layout",
     "drawing_terms": "cable trench section fire block detail"},
    {"section": "cable_tray", "match": [r"\btray", r"\bladder\b", r"perforated", r"\bISMC\b", r"\briser\b",
                                       r"\breducer\b", r"\bbend\b", r"coupler", r"\btee\b", r"\bcross\b"],
     "terms": "cable tray ladder perforated", "evidence_types": "cable tray layout tray schedule",
     "drawing_terms": "cable tray layout tray support detail"},
    {"section": "power_cable", "match": [r"\bXLPE\b", r"A2XFY|A2XWY|2XFY|2XWY|2WFY", r"power\s+cable"],
     "weak": [r"\bcables?\b", r"sq\.?\s*mm"],
     "terms": "XLPE armoured cable", "evidence_types": "cable schedule single line diagram",
     "drawing_terms": "cable layout single line diagram"},
    {"section": "street_lighting", "match": [r"street\s+light", r"\bpole"], "terms": "street light pole",
     "evidence_types": "street lighting layout", "drawing_terms": "street lighting layout pole detail"},
    {"section": "lighting_fixture", "match": [r"\bLED\b", r"\blumin", r"lighting\s+fixture", r"lantern",
                                             r"well\s*glass", r"flood\s*light", r"tube\s+light"],
     "terms": "lighting fixture luminaire", "evidence_types": "lighting layout fixture schedule",
     "drawing_terms": "lighting layout fixture mounting detail"},
    {"section": "socket_switch", "match": [r"socket", r"\bswitch", r"isolator", r"hand\s*lamp"],
     "terms": "socket outlet switch", "evidence_types": "lighting layout socket schedule",
     "drawing_terms": "lighting layout socket detail"},
    {"section": "junction_box", "match": [r"junction\s+box", r"\bJB\b", r"juction"],
     "terms": "lighting junction box", "evidence_types": "lighting layout junction box schedule",
     "drawing_terms": "junction box mounting detail"},
    {"section": "distribution_board", "match": [r"distribution\s+board", r"\bLDB\b", r"\bPDB\b", r"\bELDB\b"],
     "terms": "lighting distribution board", "evidence_types": "single line diagram load schedule",
     "drawing_terms": "distribution board single line diagram"},
    {"section": "safety_statutory", "match": [r"extinguisher", r"caution\s+board", r"gloves", r"rubber\s+mat",
                                             r"first\s+aid", r"shock\s+treatment", r"sand\s+bucket",
                                             r"emergency\s+light(?!ing\s+distribution)", r"single\s+line\s+diagram\s+board"],
     "terms": "safety equipment substation", "evidence_types": "substation equipment list",
     "drawing_terms": "substation layout"},
    {"section": "tools_misc", "match": [r"megger", r"multimeter", r"tong\s+tester", r"discharge\s+rod",
                                       r"hammer", r"allen\s+key", r"tool\s+kit", r"eye\s+shield", r"apron"],
     "terms": "substation accessories tools", "evidence_types": "substation equipment list",
     "drawing_terms": "substation layout"},
]

ELECTRICAL_SPEC_TOKENS: list[str] = [
    r"\d+(?:\.\d+)?\s*C\s*X\s*\d+(?:\.\d+)?\s*(?:SQ\.?\s*MM|MM2|SQMM)?",     # 1C X 630 sq.mm, 3.5C x 300 Sq.mm
    r"\d+(?:\.\d+)?\s*KV\b",                                                 # 33 kV, 6.6 kV
    r"\b\d{3,5}\s*(?:V|VOLTS?)\b",                                           # 415V, 33000 Volts
    r"\bM\d{2}\s*X\s*\d(?:\.\d+)?\b",                                       # M25X1.5 (gland thread)
    r"\b(?:A2XFY|A2XWY|2XFY|2XWY|2WFY|A2XY|2XY|YWY)\b",                      # cable construction codes
    r"\b\d+\s*\(W\)\s*X\s*\d+\s*\(H\)",                                       # 300(W) x 100(H)
    r"\b\d+\s*X\s*\d+(?:\s*X\s*\d+)?\s*MM\b",                                # 100 X 10 mm, 750 x 75 x 12 mm
    r"\bISMC\s*\d+\b",
    r"\bIP\s?\d{2}\b",
    r"\bEX\s*\(?\s*(?:D|E|NR|N|IA|IB)\s*\)",                                  # Ex (d)
    r"\b\d+(?:\.\d+)?\s*A\b(?!\s*\()",                                       # 63A, 6A
    r"\bTYPE\s*-?\s*[A-Z]\d\b",                                              # Type -E2
    r"\b\d+(?:\.\d+)?\s*KGS?\b",                                             # 4.5 Kg
    r"\b\d+\s*MM\b",                                                         # 300 mm
]

QUERY_DEFAULTS: dict = {
    "categories": CATEGORY_DEFAULTS,
    "fallback_templates": FALLBACK_TEMPLATES,
    "workers": WORKER_DEFAULTS,
    "sections": [],
    "default_section": {"section": "general", "terms": "", "evidence_types": "schedule bill of materials",
                        "drawing_terms": "layout drawing"},
    "spec_token_patterns": [],
    "max_spec_tokens": 4,
    "label_max_chars": 30,             # a short parent ("LED-3:") naming the item below it is its label / type code
    # item slot: the row's own words without size / rating fragments and unit words; fewer than this many -> the
    # parents' head words are added, the nearest short heading first ("1C X 630 sq.mm" is named by "HV POWER CABLE";
    # a parent of more than parent_heading_max_words words is a specification paragraph, used only after headings)
    "parent_words_when_item_below": 3,
    "parent_heading_max_words": 6,
    "unit_words": ["SQ", "MM", "SQMM", "KV", "V", "VOLT", "VOLTS", "MTR", "MTRS", "NOS", "NO", "KG", "MT", "THK", "W",
                   "H", "L", "DIA", "SUITABLE", "TYPE", "FOLLOWING", "CONFORMING", "IS"],
}

ELECTRICAL_QUERY_DEFAULTS: dict = {**QUERY_DEFAULTS, "sections": ELECTRICAL_SECTIONS,
                                   "spec_token_patterns": ELECTRICAL_SPEC_TOKENS}

# ---------------------------------------------------------------------------------------------- validation rules
VALIDATION_DEFAULTS: dict = {
    "count_dimensions": ["count"],     # unit dimensions whose quantities are whole numbers
    "ambiguous_units": {"weight": ["kg", "t"]},  # a unit naming a quantity, not a unit: the evidence must say which
    "words": {"currency": "Rupees", "subunit": "Paise", "suffix": "Only", "tolerance": 0.005},
    "amount": {"abs_tolerance": 0.5, "rel_tolerance": 0.0005, "decimals": 2},
    "contingency": {"bases": ["percent", "fixed", "other"]},
    # voltage_check: evidence printing only voltages other than the row's grade (own text or nearest parent) is
    # another item ("3C X 240 sq.mm A2XFY" exists as 6.6 kV MV and 1.1 kV LV cable)
    "identity": {"require_spec_tokens": True, "min_subject_hits": 1, "voltage_check": True},
    "commercial": {"require_commercial_source": True},
    "text_fields": {"max_chars": 600},
}

ELECTRICAL_VALIDATION_DEFAULTS: dict = copy.deepcopy(VALIDATION_DEFAULTS)

# ---------------------------------------------------------------------------------------------- commercial sources
COMMERCIAL_DEFAULTS: dict = {
    # a document version is an approved commercial source when its metadata carries this flag (set with
    # `eidos copilot-commercial-source VERSION --on`) or its id is listed here
    "metadata_key": "commercial_source",
    "version_ids": [],
}


def _ruleset(key: str, defaults: dict) -> tuple[dict, int | None]:
    cand = _CANDIDATE.get(key)
    if cand is not None:
        return merge_rules(defaults, cand[0]), cand[1]
    try:
        from eidos.copilot import caches

        cfg, _rules, version = caches.ruleset_config(key, defaults)
        return cfg, version
    except Exception as e:  # noqa: BLE001 - no DB: code defaults
        log.debug("ruleset %s unavailable, code defaults: %s", key, e)
        return copy.deepcopy(defaults), None


def _discipline(discipline: str | None) -> str:
    return (str(discipline or "electrical").strip().lower() or "electrical").replace(" ", "_")


def agent_settings() -> tuple[dict, int | None]:
    return _ruleset(AGENT_RULESET, AGENT_DEFAULTS)


def query_settings(discipline: str | None = None) -> tuple[dict, int | None]:
    d = _discipline(discipline)
    return _ruleset(QUERIES_RULESET.format(discipline=d),
                    ELECTRICAL_QUERY_DEFAULTS if d == "electrical" else QUERY_DEFAULTS)


def validation_settings(discipline: str | None = None) -> tuple[dict, int | None]:
    d = _discipline(discipline)
    return _ruleset(VALIDATION_RULESET.format(discipline=d),
                    ELECTRICAL_VALIDATION_DEFAULTS if d == "electrical" else VALIDATION_DEFAULTS)


def commercial_settings() -> tuple[dict, int | None]:
    return _ruleset(COMMERCIAL_RULESET, COMMERCIAL_DEFAULTS)


def versions(discipline: str | None = None) -> dict:
    """Ruleset versions this run's configuration came from (recorded on plans, answers and reports)."""
    return {"agent": agent_settings()[1], "queries": query_settings(discipline)[1],
            "validation": validation_settings(discipline)[1], "commercial": commercial_settings()[1]}


def field_specs(cfg: dict | None = None) -> dict[str, dict]:
    cfg = cfg if cfg is not None else agent_settings()[0]
    return {f["field"]: f for f in cfg.get("fields") or []}


def field_kind(field: str, cfg: dict | None = None) -> str:
    return str((field_specs(cfg).get(field) or {}).get("kind") or "text")


def dependents(fields: set[str] | list[str], cfg: dict | None = None) -> set[str]:
    """The fields plus every field computed (transitively) from them."""
    cfg = cfg if cfg is not None else agent_settings()[0]
    deps = cfg.get("dependencies") or {}
    out = set(fields)
    changed = True
    while changed:
        changed = False
        for f, needs in deps.items():
            if f not in out and out & set(needs):
                out.add(f)
                changed = True
    return out


SEED_RULESETS = (
    (AGENT_RULESET, "Row-level BOQ agent - budgets, loops, fields, critic, retrieval", AGENT_DEFAULTS),
    (QUERIES_RULESET.format(discipline="electrical"),
     "Row-level BOQ agent - electrical query categories Q1..Q10, section profiles, spec tokens",
     ELECTRICAL_QUERY_DEFAULTS),
    (VALIDATION_RULESET.format(discipline="electrical"),
     "Row-level BOQ agent - electrical deterministic field validation", ELECTRICAL_VALIDATION_DEFAULTS),
    (COMMERCIAL_RULESET, "Approved commercial sources (prices are taken only from these documents)",
     COMMERCIAL_DEFAULTS),
)

__all__ = [
    "AGENT_DEFAULTS",
    "COMMERCIAL_DEFAULTS",
    "ELECTRICAL_QUERY_DEFAULTS",
    "ELECTRICAL_VALIDATION_DEFAULTS",
    "FIELD_STATUSES",
    "QUERY_DEFAULTS",
    "SEED_RULESETS",
    "VALIDATION_DEFAULTS",
    "agent_settings",
    "candidate",
    "commercial_settings",
    "dependents",
    "field_kind",
    "field_specs",
    "merge_rules",
    "query_settings",
    "validation_settings",
    "versions",
]
