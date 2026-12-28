"""Prompts of the row-level BOQ agent (code fallbacks; the active PromptTemplate of the same key wins).

Every prompt gets document text only as variable values and answers with JSON matching its schema. None of them
may state a value that is not printed in the supplied evidence: the deterministic validators reject any value whose
evidence handle does not print it.
"""

from __future__ import annotations

import logging

log = logging.getLogger(__name__)

QUERY_PLAN = "copilot_boq_query_plan"
TEXT_FIELDS = "copilot_boq_text_fields"
COMMERCIAL_FIELDS = "copilot_boq_commercial_fields"
CRITIC = "copilot_boq_critic"

QUERY_PLAN_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "rewrites": {"type": "array", "maxItems": 10, "items": {
            "type": "object", "properties": {"category": {"type": "string"}, "text": {"type": "string"}},
            "required": ["category", "text"]}},
        "additions": {"type": "array", "maxItems": 2, "items": {
            "type": "object", "properties": {"category": {"type": "string"}, "text": {"type": "string"},
                                             "reason": {"type": "string"}},
            "required": ["category", "text", "reason"]}},
    },
    "required": ["rewrites", "additions"],
}

TEXT_FIELDS_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "fields": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "field": {"type": "string"},
                "status": {"type": "string", "enum": ["FOUND", "NOT_FOUND", "AMBIGUOUS", "CONFLICTING"]},
                "value": {"type": ["string", "null"]},
                "inclusions": {"type": "array", "items": {"type": "string"}},
                "exclusions": {"type": "array", "items": {"type": "string"}},
                "evidence": {"type": "array", "items": {"type": "string"}},
                "source_scope": {"type": "string", "enum": ["item", "parent", "none"]},
                "reason": {"type": "string"},
            },
            "required": ["field", "status", "value", "evidence", "source_scope", "reason"]}},
    },
    "required": ["fields"],
}

COMMERCIAL_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "fields": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "field": {"type": "string", "enum": ["unit_rate", "unit_rate_words", "total_amount", "contingency"]},
                "status": {"type": "string", "enum": ["FOUND", "NOT_FOUND", "AMBIGUOUS", "CONFLICTING"]},
                "value": {"type": ["string", "number", "null"]},
                "basis": {"type": ["string", "null"]},
                "evidence": {"type": "array", "items": {"type": "string"}},
                "quote": {"type": ["string", "null"]},
                "reason": {"type": "string"},
            },
            "required": ["field", "status", "value", "evidence", "reason"]}},
    },
    "required": ["fields"],
}

CRITIC_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "verdicts": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "field": {"type": "string"},
                "decision": {"type": "string", "enum": ["accept", "retry_retrieval", "recompute", "escalate"]},
                "failure_type": {"type": "string"},
                "supported": {"type": "boolean"},
                "right_item": {"type": "boolean"},
                "missing_requirement": {"type": ["string", "null"]},
                "recommended_query": {"type": ["string", "null"]},
                "reason": {"type": "string"},
            },
            "required": ["field", "decision", "supported", "right_item", "reason"]}},
    },
    "required": ["verdicts"],
}

PROMPTS: dict[str, dict] = {
    QUERY_PLAN: {
        "name": "BOQ agent - query plan refinement",
        "purpose": "Rewrite / add retrieval queries for one BOQ row; never values",
        "input_variables": ["row", "queries", "max_additions"],
        "system": (
            "You improve the retrieval queries that will search an engineering tender pack (specifications, data "
            "sheets, drawings, schedules) for ONE row of an Electrical bill of quantities.\n"
            "Rules:\n"
            "- Keep every size / rating / type token of the row (e.g. 1C X 630 SQ.MM, 33 KV, M25X1.5, A2XFY, IP65) "
            "in any query you rewrite: they distinguish this row from similar rows.\n"
            "- Each query must keep its category's purpose (identity, technical attributes, schedule / quantity, "
            "scope of supply, drawings, parent requirements, cross references, pricing, contingency, remarks).\n"
            "- Do not paraphrase two queries into the same question. Short keyword queries work best (<= 20 words).\n"
            "- The parent description is context: use it only in the parent-requirements category.\n"
            "- Never state or guess a quantity, a price or any value.\n"
            "Answer JSON: rewrites (category + better text, only where you improve it) and at most {max_additions} "
            "additions (a category of the plan + text + reason)."),
        "user": "BOQ row:\n{row}\n\nCurrent queries:\n{queries}",
        "schema": QUERY_PLAN_SCHEMA,
    },
    TEXT_FIELDS: {
        "name": "BOQ agent - scope of supply and remarks",
        "purpose": "Extract scope of supply (inclusions / exclusions) and remarks of one BOQ row from evidence",
        "input_variables": ["row", "fields", "evidence"],
        "system": (
            "You fill text fields of ONE Electrical BOQ row from the evidence items given (each has a handle such as "
            "E3). Fields:\n"
            "- scope_of_supply: what the supplier must supply for THIS item: inclusions (accessories, hardware, "
            "installation material) and explicit exclusions. Short, factual, from the evidence only.\n"
            "- remarks: notes, qualifications, clarifications or exclusions that apply to THIS item.\n"
            "Rules:\n"
            "- Use only text printed in the evidence; cite every handle you used. No evidence -> NOT_FOUND.\n"
            "- An evidence item about a different item (another size, rating, type or equipment) does not apply.\n"
            "- A requirement stated for the parent section applies only when the evidence says it covers all items "
            "of the section (then source_scope=parent); otherwise do not transfer it.\n"
            "- AMBIGUOUS when the evidence may or may not concern this item; CONFLICTING when sources disagree.\n"
            "- Never invent quantities, prices, makes or standards."),
        "user": "BOQ row:\n{row}\n\nFields to fill: {fields}\n\nEvidence:\n{evidence}",
        "schema": TEXT_FIELDS_SCHEMA,
    },
    COMMERCIAL_FIELDS: {
        "name": "BOQ agent - commercial fields",
        "purpose": "Read unit rate / amount / contingency of one BOQ row from approved commercial sources only",
        "input_variables": ["row", "fields", "evidence"],
        "system": (
            "You read commercial values of ONE BOQ row from APPROVED COMMERCIAL SOURCES (price schedules, priced "
            "BOQs, commercial offers). Fields: unit_rate (number, INR per unit), unit_rate_words (as printed), "
            "total_amount (number), contingency (percentage or fixed amount; give basis: percent | fixed | other).\n"
            "Rules:\n"
            "- Only values printed in the evidence for THIS item (same description, size, rating). Quote the text.\n"
            "- Never derive a price from technical specifications, never estimate, never average.\n"
            "- No such value printed -> NOT_FOUND. Two different printed values -> CONFLICTING."),
        "user": "BOQ row:\n{row}\n\nFields: {fields}\n\nEvidence:\n{evidence}",
        "schema": COMMERCIAL_SCHEMA,
    },
    CRITIC: {
        "name": "BOQ agent - evaluator (critic)",
        "purpose": "Independent check of field values against their cited evidence; accept / retry / recompute / "
                   "escalate",
        "input_variables": ["row", "fields", "evidence", "rules"],
        "system": (
            "You are an independent reviewer of values extracted for ONE Electrical BOQ row. You did not produce "
            "them; do not trust them. For each field decide:\n"
            "- accept: the cited evidence prints the value (or its calculation inputs) for exactly this item;\n"
            "- retry_retrieval: the evidence is about something else or does not contain the value, and a better "
            "search could find it (give recommended_query: short keywords incl. the item's size / rating tokens);\n"
            "- recompute: the evidence supports a different value or unit than the one given;\n"
            "- escalate: an engineer must decide (ambiguous applicability, conflicting sources).\n"
            "Set supported (the evidence prints it) and right_item (the evidence is about this row's item, not a "
            "sibling of another size / rating / type, and not only the parent section). Rules: {rules}"),
        "user": "BOQ row:\n{row}\n\nField values:\n{fields}\n\nCited evidence:\n{evidence}",
        "schema": CRITIC_SCHEMA,
    },
}


def get(key: str, variables: dict) -> tuple[str, str, dict, int]:
    """(system, user, json schema, version): the active PromptTemplate, else the code prompt (version 0)."""
    spec = PROMPTS[key]
    try:
        from eidos.registry import get_prompt

        p = get_prompt(key, variables)
        if p is not None:
            schema = getattr(p, "output_schema", None) or spec["schema"]
            return p.system_prompt, p.user_prompt, schema, int(getattr(p, "version", 0) or 0)
    except Exception as e:  # noqa: BLE001 - prompt table unavailable: code prompt
        log.debug("prompt %s fallback: %s", key, e)

    class _Safe(dict):
        def __missing__(self, k):
            return "{" + k + "}"

    return (spec["system"].format_map(_Safe(variables)), spec["user"].format_map(_Safe(variables)), spec["schema"], 0)


def seed_prompts() -> list[dict]:
    """The prompts as seed entries (config/seed/copilot/boq_agent.yaml)."""
    out = []
    for key, spec in PROMPTS.items():
        out.append({"prompt_key": key, "version": 1, "name": spec["name"], "purpose": spec["purpose"],
                    "stage": "copilot", "status": "active", "input_variables": spec["input_variables"],
                    "system_prompt": spec["system"], "user_prompt_template": spec["user"], "output_schema": spec["schema"]})
    return out


__all__ = ["COMMERCIAL_FIELDS", "CRITIC", "PROMPTS", "QUERY_PLAN", "TEXT_FIELDS", "get", "seed_prompts"]
