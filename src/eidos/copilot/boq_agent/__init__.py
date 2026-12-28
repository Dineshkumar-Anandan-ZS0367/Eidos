"""Row-level BOQ agent (docs/Accuracy-Enrich/Electrical/electrical-agent.md): one LangGraph run per BOQ row fills
every requested field of the row (qty, scope of supply, rate, rate in words, amount, contingency, remarks) from an
evidence bundle gathered by 5-10 description-specific queries, with an independent evaluator / optimizer loop.

Opt-in per sheet (`SheetSchema.workflow == "boq_agent"`, set by `eidos copilot-approve WB --workflow boq_agent`);
other sheets keep the per-cell copilot graph (eidos.copilot.graph).

    config          rulesets copilot_boq_agent / copilot_boq_queries_<discipline> / copilot_boq_validation_<d> /
                    copilot_commercial_sources (seed: config/seed/copilot/boq_agent.yaml)
    state           RowState and its pydantic models
    rows            requirements -> BoqRow (one row, its fields, its parent chain)
    query_plan      Agent A: Q1..Q10 category queries per row
    workers         Agent B: retrieval workers
    evidence_bundle merged, deduplicated, identity-checked evidence of a row
    validators      Agent E: deterministic checks
    schema          proposal -> boq_agent sheet schema
"""
