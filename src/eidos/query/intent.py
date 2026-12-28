"""Intent classification (ruleset `query_intents`) + identifier/keyword extraction; optional LLM planning."""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass, field

from sqlalchemy.orm import Session

from eidos.index.config import find_identifiers, identifier_patterns, ruleset_words
from eidos.index.text import keywords
from eidos.registry import get_prompt, get_ruleset
from eidos.registry.rules import evaluate_first

log = logging.getLogger(__name__)

INTENTS = ("identifier_lookup", "list_all", "aggregate", "toc_navigation", "semantic_question", "comparison")


@dataclass
class QueryIntent:
    question: str
    intent: str
    identifiers: list[dict] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)
    target: str | None = None
    scope: str | None = None
    rule: str | None = None
    subqueries: list[str] = field(default_factory=list)
    source: str = "rules"

    def to_dict(self) -> dict:
        return asdict(self)


def _clean_group(v) -> str | None:
    if not isinstance(v, str):
        return None
    v = v.strip()
    if not v or (v.startswith("{") and v.endswith("}")):
        return None
    return v


def classify(question: str, s: Session, cfg: dict) -> QueryIntent:
    stop = ruleset_words(("search_stopwords",), s)
    ids = find_identifiers(question, identifier_patterns(s))
    id_words = {w.lower() for i in ids for w in keywords(i["text"], ())}
    kws = [k for k in keywords(question, stop, int(cfg.get("keyword_min_len", 2))) if k not in id_words]
    data = {"question": question, "n_identifiers": len(ids), "n_keywords": len(kws)}
    hit = evaluate_first(get_ruleset("query_intents", s), data) or {}
    intent = hit.get("intent") if hit.get("intent") in INTENTS else "semantic_question"
    qi = QueryIntent(question=question, intent=intent, identifiers=ids, keywords=kws,
                     target=_clean_group(hit.get("target")), scope=_clean_group(hit.get("scope")),
                     rule=hit.get("_rule"))
    if qi.intent in ("list_all", "aggregate") and not qi.target:
        qi.intent = "semantic_question"
    return qi


def llm_plan(qi: QueryIntent, cfg: dict, client) -> QueryIntent:
    """Optional: LLM intent classification + decomposition (DB prompts). Failures keep the rule plan."""
    try:
        p = get_prompt("query_intent_classification", {
            "question": qi.question, "intents": ", ".join(INTENTS), "rule_intent": qi.intent,
            "identifiers": [i["text"] for i in qi.identifiers]})
        if p is not None:
            res = client.chat([{"role": "system", "content": p.system_prompt},
                               {"role": "user", "content": p.user_prompt}],
                              json_schema=p.output_schema or None, schema_name="query_intent")
            d = res.parsed if isinstance(res.parsed, dict) else {}
            if d.get("intent") in INTENTS:
                qi.intent = d["intent"]
                qi.source = "llm"
            if d.get("target") and qi.intent in ("list_all", "aggregate"):
                qi.target = qi.target or str(d["target"])
            for k in d.get("keywords") or []:
                for w in str(k).lower().split():
                    if w not in qi.keywords:
                        qi.keywords.append(w)
        p = get_prompt("query_decomposition", {"question": qi.question, "intent": qi.intent})
        if p is not None and qi.intent in ("semantic_question", "comparison"):
            res = client.chat([{"role": "system", "content": p.system_prompt},
                               {"role": "user", "content": p.user_prompt}],
                              json_schema=p.output_schema or None, schema_name="query_decomposition")
            d = res.parsed if isinstance(res.parsed, dict) else {}
            qi.subqueries = [str(x) for x in (d.get("subqueries") or []) if str(x).strip()][:4]
    except Exception as e:  # noqa: BLE001 - planning is an optional refinement
        log.warning("LLM query planning failed: %s", e)
    if qi.intent in ("list_all", "aggregate") and not qi.target:
        qi.intent = "semantic_question"
    return qi
