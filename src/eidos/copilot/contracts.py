"""Shared Pydantic contracts for the BOQ Copilot (binding: docs/COPILOT_CONTRACTS.md).

Every package (W workbook, Q query/evidence, R results/runs, U UI) codes against these models.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class CellRef(BaseModel):
    sheet: str
    cell: str  # "B63"


class ExistingValue(BaseModel):
    value: Any = None
    formula: str | None = None
    kind: Literal["value", "formula", "error"]


ColumnRoleName = Literal[
    "serial", "description", "unit", "quantity", "dimension", "rate", "amount", "remarks", "attribute",
    "revision_quantity", "contingency", "total", "ignore",
]


AttributeRoleName = Literal["identity", "specification", "consistency", "scope", "context", "target", "derived"]


class ColumnSemantics(BaseModel):
    """What a column means and what answering it needs (eidos.copilot.semantics; engineer-editable at HITL #1).

    attribute_role (computed from the sheet's own rows, never from column names):
      identity       - needed to tell one row's item from another (item, class, size; a rating where it separates
                       otherwise identical rows); evidence must match it
      specification  - describes the item (material, schedule, face, standard); verified against a specification,
                       never required next to a quantity in the evidence
      consistency    - determined by another column (size in mm from size in inch); checked, never filtered on
      scope          - remarks that narrow what is counted (HOLD, transferred to another MTO, rest quantity ...)
      context        - the same for every row (nothing to tell rows apart)
      target         - a cell to be answered (quantity / location / revision columns)
      derived        - computed from other cells (totals, amounts, deltas)"""

    meaning: str | None = None
    value_type: Literal["number", "text", "code", "size", "mixed"] | None = None
    attribute_role: AttributeRoleName | None = None
    derived_from: list[str] = Field(default_factory=list)  # column letters this one is determined by
    unit_source: str | None = None  # column letter or "header"
    evidence_required: bool = False  # answering / checking it needs document evidence
    calculation_required: bool | None = None  # the answer is usually computed (length / area / volume / weight)
    applies_to: str | None = None  # "item rows" | "all rows" | a row-class rule
    validation: list[str] = Field(default_factory=list)
    distinct_values: int | None = None
    separates_rows: int | None = None  # rows it tells apart once the identity before it is applied
    source: Literal["computed", "model", "engineer"] = "computed"


class ColumnRole(BaseModel):
    column: str  # "B"
    role: ColumnRoleName
    header: str | None = None
    header_cells: list[str] = Field(default_factory=list)
    attribute: str | None = None  # role=attribute: material|pipe_class|size_inch|size_mm|face_finish|rating|standard|...
    dimension_kind: str | None = None  # role=dimension / revision_quantity: location|area|revision|tank
    dimension_label: str | None = None  # "ADMIN BLDG", "COT Area", "R-1"
    target: bool = False  # cells in this column (on item rows) may receive answers
    reason: str | None = None
    semantics: ColumnSemantics | None = None
    # row-level BOQ workflow (SheetSchema.workflow == "boq_agent"): the BOQ field this column answers
    # (qty | scope_of_supply | unit_rate | unit_rate_words | total_amount | contingency | remarks)
    field: str | None = None


TableType = Literal[
    "location_matrix", "hierarchical", "multi_area", "attribute_rich", "weight_breakup",
    "comparison", "notes", "ignore", "other",
]


class SheetSchema(BaseModel):
    sheet_name: str
    table_type: TableType
    header_rows: list[int]
    data_start_row: int
    data_end_row: int | None = None
    repeated_header_rows: list[int] = Field(default_factory=list)
    columns: list[ColumnRole]
    hierarchy: dict = Field(default_factory=dict)  # {mode: "numbering"|"heading_rows"|"both", heading_rule: ...}
    discipline: str | None = None
    # None = the per-cell copilot graph; "boq_agent" = the row-level BOQ agent (eidos.copilot.boq_agent), which
    # also allows commercial / text columns (rate, amount, contingency, remarks, scope) as targets
    workflow: str | None = None
    unit_source: str | None = None  # column letter holding units
    notes: list[str] = Field(default_factory=list)
    ambiguities: list[str] = Field(default_factory=list)
    confidence: float | None = None


class WorkbookSchemaProposal(BaseModel):
    workbook_type: str = "engineering_boq"
    discipline: str | None = None
    sheets: list[SheetSchema]
    summary: str = ""
    model: str | None = None
    prompt_version: int | None = None


class EngineeringRequirementModel(BaseModel):  # mirrors the copilot_requirements row
    id: str
    workbook_id: str
    sheet_name: str
    source_row: int
    source_cells: dict[str, str]
    discipline: str | None
    item_code: str | None
    description_raw: str
    description_normalized: str | None
    unit_raw: str | None
    unit_normalized: str | None
    dimension: dict = Field(default_factory=dict)  # {kind, label, column}
    parent_context: list[str] = Field(default_factory=list)
    attributes: dict = Field(default_factory=dict)
    remarks: str | None = None
    existing: ExistingValue | None = None
    target: dict  # {field, cell, writable}
    status: str = "pending"


BASE_TARGET_ROLES = ("dimension", "quantity", "revision_quantity")
BOQ_AGENT_TARGET_ROLES = ("attribute", "rate", "amount", "contingency", "remarks")


def target_roles(sheet: SheetSchema | None) -> tuple[str, ...]:
    """Column roles that may hold target cells on this sheet (the row-level BOQ agent adds commercial / text
    fields; every other workflow keeps the quantity-like roles only)."""
    if sheet is not None and getattr(sheet, "workflow", None) == "boq_agent":
        return BASE_TARGET_ROLES + BOQ_AGENT_TARGET_ROLES
    return BASE_TARGET_ROLES


QueryIntent = Literal["identification", "attributes", "scope", "quantity", "validation", "follow_up"]
ApplicabilityAction = Literal["extract", "calculate", "validate_existing", "keep", "not_applicable", "review"]


class Applicability(BaseModel):
    """Phase 3: what to do with one requirement (row x target column). Stored in requirement.attributes
    ["_applicability"] (no schema migration). Only extract / calculate / validate_existing become run work."""

    action: ApplicabilityAction
    reason: str
    source: Literal["rule", "agent", "engineer"] = "rule"
    rule: str | None = None  # id of the deterministic rule or the agent decision key
    confidence: float | None = None


class PlannedQuery(BaseModel):
    """Phase 4: one evidence-seeking query of a requirement's plan (built from column semantics, refined by the
    model). Executed by the orchestrator (Phase 5) in dependency order."""

    id: str  # "Q1".."Qn" (stable within the plan)
    intent: QueryIntent
    text: str  # natural-language query
    evidence_type: str | None = None  # e.g. "line list", "isometric BOM", "P&ID symbol", "data sheet", "GA drawing"
    retrieval: list[Literal["identifier", "structured", "lexical", "text", "table", "graph", "visual", "vlm", "census",
                            "compute"]] = Field(default_factory=list)
    filters: dict = Field(default_factory=dict)  # {identifiers, location, doc_kinds, revision} - identity only
    expected_answer: str | None = None  # value | count | length | list | yes_no | text
    expected_unit: str | None = None
    depends_on: list[str] = Field(default_factory=list)
    acceptance: list[str] = Field(default_factory=list)  # what evidence must show for the query to be answered
    stop_when: str | None = None  # e.g. "identity confirmed on 1 source"
    optional: bool = False
    category: str | None = None  # row-level BOQ agent: query category Q1..Q10 (eidos.copilot.boq_agent)


class QueryPlan(BaseModel):
    requirement_id: str
    plan_key: str
    intent: Literal["count", "length", "area", "volume", "weight", "quantity", "attribute", "other"]
    normalized_description: str
    sub_questions: list[str]
    expected_fields: list[str]
    identifiers: list[str] = Field(default_factory=list)  # tags, drawing numbers (e.g. 020-T-1001), item codes
    location_constraints: dict = Field(default_factory=dict)  # {label, aliases, doc_hints}
    unit_constraints: dict = Field(default_factory=dict)  # {expected_unit, dimension}
    attribute_constraints: dict = Field(default_factory=dict)  # piping specs etc.
    strategy: list[Literal["identifier", "structured", "lexical", "text", "graph", "visual", "vlm"]]
    validation_rules: list[str] = Field(default_factory=list)
    versions: dict = Field(default_factory=dict)
    queries: list[PlannedQuery] = Field(default_factory=list)  # Phase 4 structured plan (empty = legacy flow)


class EvidenceItem(BaseModel):
    ref_kind: str | None
    ref_id: str | None
    document_version_id: str | None
    doc_number: str | None = None
    revision: str | None = None
    page_id: str | None
    page_number: int | None
    region_id: str | None = None
    bbox: dict | None = None
    source_type: str | None = None
    source_text: str | None = None
    graph_node_ids: list[str] = Field(default_factory=list)
    graph_edge_ids: list[str] = Field(default_factory=list)
    retrieval_method: str | None = None
    score: float | None = None
    role: str = "support"
    extracted: dict = Field(default_factory=dict)  # {value, unit, attributes, location} pulled from this evidence


class AdjudicationResult(BaseModel):
    requirement_id: str
    candidates: list[dict]  # [{value, unit, evidence: [EvidenceItem], basis, notes}]
    conflicts: list[dict] = Field(default_factory=list)
    insufficient: bool = False
    missing_fields: list[str] = Field(default_factory=list)
    # Phase 5: {decision: sufficient|missing|conflicting|out_of_scope, reason, missing: [...],
    #           follow_up: [PlannedQuery-like dicts], round: int} - None in the legacy flow
    sufficiency: dict | None = None


class EngineeringAnswerModel(BaseModel):
    requirement_id: str
    value: dict | None  # {value, unit} - None when not found (never 0)
    status: Literal["pending", "supported", "calculated", "needs_review", "conflict", "not_found", "approved", "rejected"]
    basis: Literal["direct_extraction", "calculated", "aggregated", "not_found"] | None
    evidence: list[EvidenceItem] = Field(default_factory=list)
    calculation: dict | None = None  # {formula, inputs:[{value, unit, evidence_index}]}
    validation: dict = Field(default_factory=dict)
    confidence: float | None = None
    reasoning: str | None = None


__all__ = [
    "BASE_TARGET_ROLES",
    "BOQ_AGENT_TARGET_ROLES",
    "AdjudicationResult",
    "Applicability",
    "ApplicabilityAction",
    "AttributeRoleName",
    "CellRef",
    "ColumnRole",
    "ColumnRoleName",
    "ColumnSemantics",
    "EngineeringAnswerModel",
    "EngineeringRequirementModel",
    "EvidenceItem",
    "ExistingValue",
    "PlannedQuery",
    "QueryIntent",
    "QueryPlan",
    "SheetSchema",
    "TableType",
    "WorkbookSchemaProposal",
    "target_roles",
]
