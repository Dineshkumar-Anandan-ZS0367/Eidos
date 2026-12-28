"""Contracts of the row-level BOQ agent: the LangGraph state (RowState) and the pydantic models it carries.

The graph state holds JSON-able dicts (model_dump of the models below) so a checkpointer can store it; nodes
validate them back into models at their boundaries. Images are never in the state: evidence keeps page / region /
bbox references and the VLM loads a crop when it needs one (eidos.rag.tools.load_image_png).

Stable ids:  boq_item_id = stable_id("boq_item", workbook, sheet, row)
             query_id    = "<boq_item_id[:8]>:<category>.<round>.<n>"
             evidence_id = sha of the evidence key (eidos.copilot.calc.evidence_key)
             feedback_id = sha of (boq_item_id, field, failure_type, round)
"""

from __future__ import annotations

import operator
from typing import Annotated, Any, Literal, TypedDict

from pydantic import BaseModel, Field

FieldStatus = Literal["FOUND", "CALCULATED", "NOT_FOUND", "AMBIGUOUS", "CONFLICTING", "NEEDS_REVIEW",
                      "NOT_APPLICABLE"]
Decision = Literal["accept", "retry_retrieval", "recompute", "escalate"]
FailureType = Literal[
    "missing_evidence", "poor_ranking", "missing_tag", "wrong_revision", "missing_drawing_reference",
    "irrelevant_evidence", "insufficient_visual", "wrong_item", "unsupported_answer", "incorrect_mapping",
    "missing_field", "wrong_unit", "calculation_error", "conflicting_sources", "incorrect_attribution",
    "no_commercial_source", "source_absent", "ambiguous",
]


class CategoryQuery(BaseModel):
    """One retrieval query of a row's plan (Agent A output; executed by the retrieval workers)."""

    query_id: str
    category: str                      # Q1..Q10
    name: str
    text: str
    workers: list[str]
    target_fields: list[str]           # the requested fields this query gathers evidence for ("*" = all)
    evidence_types: list[str] = Field(default_factory=list)
    identifiers: list[str] = Field(default_factory=list)
    applicable: bool = True
    na_reason: str | None = None
    round: int = 0
    source: Literal["template", "fallback", "model", "feedback"] = "template"
    feedback_id: str | None = None


class RowQueryPlan(BaseModel):
    boq_item_id: str
    plan_key: str
    section: str
    target_fields: list[str]
    queries: list[CategoryQuery]
    not_applicable: list[dict] = Field(default_factory=list)  # [{category, name, reason}]
    slots: dict = Field(default_factory=dict)                   # what the templates were filled with
    versions: dict = Field(default_factory=dict)
    refined: dict | None = None                                 # model refinement outcome (or why not)

    @property
    def applicable(self) -> list[CategoryQuery]:
        return [q for q in self.queries if q.applicable]


class BundleItem(BaseModel):
    """One evidence item of the row's evidence bundle (spec §8)."""

    evidence_id: str
    source_document_id: str | None = None      # document version id
    source_document_name: str | None = None
    source_revision: str | None = None
    page_number: int | None = None
    page_id: str | None = None
    drawing_number: str | None = None
    equipment_tag: str | None = None
    evidence_region: dict | None = None         # {region_id, bbox}
    extracted_text: str | None = None
    visual_observation: str | None = None
    source_type: str | None = None
    retrieval_query_id: str | None = None       # the first query that found it
    retrieval_query_ids: list[str] = Field(default_factory=list)
    retrieval_method: str | None = None
    workers: list[str] = Field(default_factory=list)
    relevance_score: float | None = None
    applicable_boq_items: list[str] = Field(default_factory=list)
    applicable_fields: list[str] = Field(default_factory=list)
    confidence: float | None = None
    # names_item: item words + every size / rating token of the row; partial: item words, tokens not printed;
    # wrong_item: a token of the same kind with another value (a sibling row's item); parent_scope: found for the
    # parent description; unrelated: none of the row's words
    validation_status: Literal["unchecked", "names_item", "partial", "parent_scope", "wrong_item",
                               "unrelated"] = "unchecked"
    commercial_source: bool = False
    ref_kind: str | None = None
    ref_id: str | None = None
    item: dict = Field(default_factory=dict)    # the EvidenceItem it came from (model_dump), for reuse


class FieldResult(BaseModel):
    """One BOQ field of the final record (Agent D output, validated by Agent E)."""

    field_name: str
    cell: str | None = None
    requirement_id: str | None = None
    value: Any = None
    normalized_value: Any = None
    unit: str | None = None
    evidence_ids: list[str] = Field(default_factory=list)
    source_references: list[dict] = Field(default_factory=list)  # [{doc, revision, page, region}]
    calculation_details: dict | None = None
    confidence: float | None = None
    status: FieldStatus = "NOT_FOUND"
    reason: str | None = None
    absence_proof: dict | None = None
    attempts: int = 0
    checks: list[dict] = Field(default_factory=list)            # deterministic validation results
    answer: dict | None = None                                  # EngineeringAnswerModel (model_dump) when computed by
    # the per-cell answer path (quantity): persisted as is, with this record added


class Feedback(BaseModel):
    """Evaluator/optimizer output for one field (spec §10)."""

    feedback_id: str
    failure_type: FailureType
    boq_item_id: str
    field: str
    missing_requirement: str | None = None
    evidence_already: list[str] = Field(default_factory=list)
    recommended_method: str | None = None          # a retrieval worker or "recompute" / "vlm" / "human"
    recommended_query: str | None = None
    expected_improvement: str | None = None
    priority: int = 2                              # 1 high .. 3 low
    decision: Decision = "accept"
    source: Literal["deterministic", "critic", "probe"] = "deterministic"
    round: int = 0


class RowState(TypedDict, total=False):
    # identity (spec §7)
    run_id: str | None
    document_id: list[str]          # evidence document version ids of the run
    workbook_id: str
    sheet_name: str
    row_id: int
    boq_item_id: str
    parent_section: str | None
    parent_description: str | None
    item_description: str
    target_fields: list[str]
    # planning and retrieval
    row: dict                       # rows.BoqRow as a dict (requirements per field)
    query_plan: dict                # RowQueryPlan
    executed_queries: Annotated[list[dict], operator.add]
    retrieval_results: Annotated[list[dict], operator.add]   # per worker task: {worker, round, items, trace}
    pending_queries: list[dict]     # CategoryQuery dicts for the next retrieval round
    retrieval_round: int
    evidence_bundle: list[dict]     # BundleItem dicts
    evidence_coverage: dict
    retrieval_metrics: dict
    # answering and evaluation
    computed_fields: dict           # field -> FieldResult dict
    pending_fields: list[str]
    answer_metrics: dict
    validation_results: dict        # field -> [check]
    evaluator_feedback: Annotated[list[dict], operator.add]   # every feedback of the run (audit)
    open_feedback: list[dict]       # the latest evaluation's feedback (routing)
    field_feedback: dict            # field -> its latest answer-evaluation feedback (what finalize resolves)
    retry_count: dict               # {"retrieval": n, "fields": {field: n}}
    token_usage: dict
    execution_time: float
    started_at: float
    deadline: float
    final_status: str | None
    final_boq_record: dict | None
    # control
    options: dict
    commercial_versions: list[str]  # the run's approved commercial source versions
    route: str | None               # the evaluator's decision for the next step (routers read it)
    trace: Annotated[list[dict], operator.add]                # node timings / decisions (audit, metrics)
    error: dict | None
    persisted: dict | None


__all__ = ["BundleItem", "CategoryQuery", "Decision", "FailureType", "Feedback", "FieldResult", "FieldStatus",
           "RowQueryPlan", "RowState"]
