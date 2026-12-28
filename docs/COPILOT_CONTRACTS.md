# BOQ Copilot: build contracts (staging copy `Eidos-copilot/`)

The binding contract for the four parallel packages: **W** workbook intelligence, **Q** query and evidence, **R** results, write-back and runs, **U** UI.

- **Plan:** `~/.claude/plans/piped-mapping-dijkstra-of-12553662-f21c-4e13-b0c3-b6b32feb7db1.md`. Read the sections "What the sheets actually contain" and "Architecture as built in code".
- **Spec:** `~/Workspace/Intics/Clients/Afcon/Copilot/Engineering_BOQ_Intelligence_Copilot_Architecture_Review.md`.

## Ground rules

- **Workspace.** Work only in `~/Workspace/Intics/Invest/drawing-analysis/Eidos-copilot/`. Never modify `.../Eidos/` (live, running a long job) or `.../Eidos-rag/`. Never touch the `eidos` or `eidos_rag_dev` databases.
- **Real workbooks.** `~/Workspace/Intics/Clients/Afcon/HRRL_BOQ Template/**` (5 files) **may be read** for profiling and acceptance checks (the user allowed it). They must **never be modified**: open them read-only and write only to copies under a temp dir or `./data-dev`. CIVIL may be open in LibreOffice; reading is fine. No other client files.
- **Test isolation.**
  - Your test database: `EIDOS_TEST_DATABASE_URL=postgresql+psycopg://eidos:eidos@localhost:5432/eidos_test_cop_<w|q|r|u>`.
  - Qdrant collections prefixed `cop_<x>_`, and you only delete your own.
  - Your test folder: `tests/copilot_workbook` (W), `tests/copilot_query` (Q), `tests/copilot_results` (R); U uses svelte-check plus backend contract tests in `tests/copilot_ui_api` only if needed.
  - Tests use synthetic workbooks built with openpyxl that reproduce the real structures, and synthetic drawings. Fake LLM, VLM and ColQwen; no real model calls in tests. Package-level acceptance scripts may read the real workbooks; they never call models.
- **Frozen files** (foundation is done; describe any needed change in your final report):
  - `db/models.py` (the copilot tables are already there), `pipeline/*`, `runs/service.py`
  - `cli.py`, `api/app.py`, `config/seed/profiles.yaml`, `pyproject.toml`, `uv.lock`
  - every `src/eidos/rag/*`, `domain/*` and `kb/*` file (you consume them; you do not change them).
- **No dependency changes:** no `uv add`, `npm install` or `npm run build`. Installed: openpyxl 3.1, polars 2.2, langgraph 1.2, deepagents 0.7, langchain-openai.
- **No hardcoded branching by discipline or client.** Everything that differs per discipline or workbook comes from the approved schema and from DB rulesets and prompts seeded from YAML under `config/seed/copilot/`. Each package owns its own YAML file, so there are no conflicts.
- **Quality.** `uv run ruff check src tests` clean, and your tests green. Run the existing suites you touch.

## Plug-in points (already wired)

- CLI: `eidos.copilot.commands.register(app)`. **R owns `src/eidos/copilot/commands.py`**; W and Q expose plain functions that R wires in.
- API: router `eidos.api.routers.copilot` (prefix `/api/copilot`). **R owns `src/eidos/api/routers/copilot.py`**. W and Q put their endpoints in `src/eidos/copilot/api_workbook.py` (W) and `src/eidos/copilot/api_query.py` (Q), each exposing `router = APIRouter()`. R includes both sub-routers.
- Profile block `copilot` (defaults in `profiles.yaml`; code applies the same defaults).
- **DB tables** in `db/models.py`:
  - `Workbook` (`copilot_workbooks`)
  - `WorkbookProfile` (`copilot_workbook_profiles`; kind profile / proposal / approved)
  - `SheetProfile`
  - `EngineeringRequirement` (`copilot_requirements`)
  - `QueryPlanCache`, `RetrievalCache`
  - `EngineeringAnswer` (`copilot_answers`), `AnswerEvidence`
  - `HitlApproval`
  - `CopilotRun`, `CopilotRunEvent`

## Package ownership

| Pkg | Files (`src/eidos/copilot/…` unless noted) | Responsibility |
|---|---|---|
| W | `__init__.py` (minimal), `contracts.py` (**the Pydantic models below; W writes them first, others import them**), `workbook/{__init__,parser,profiler,schema_agent}.py`, `requirements.py`, `units.py`, `aliases.py`, `api_workbook.py`, `config/seed/copilot/workbook.yaml`, `tests/copilot_workbook/` | upload/store original, parse, deterministic profile, schema proposal (LLM), HITL #1 (edit, approve), template reuse, normalization into requirements, unit registry, location aliases |
| Q | `planner.py`, `retrieval.py`, `location.py`, `adjudication.py`, `investigate.py`, `caches.py`, `api_query.py`, `config/seed/copilot/query.yaml`, `tests/copilot_query/` | query plans + plan cache, retrieval orchestration over `eidos.rag.retrieval_service.RetrievalService` + retrieval cache, location resolution, evidence fusion/adjudication, targeted VLM investigation |
| R | `calc.py`, `validation.py`, `answers.py`, `graph.py` (LangGraph per-requirement workflow wiring Q's functions), `runner.py` (background `CopilotRun`: pause/resume/kill, concurrency, checkpoints, events), `writeback.py`, `report.py`, `commands.py`, `src/eidos/api/routers/copilot.py`, `config/seed/copilot/results.yaml`, `tests/copilot_results/` | calculation, validation, answer + evidence persistence + answer cache, HITL #2 API, run orchestration, Excel write-back with integrity check, evidence report, CLI |
| U | `frontend/src/lib/api/copilot.ts`, `frontend/src/routes/copilot/**`, `frontend/src/lib/components/copilot/**`, one nav entry in the existing sidebar/top nav component | the "BOQ Copilot" screens |

W writes `contracts.py` **first, in its first few minutes**. Q, R and U code against the schemas listed here; if `contracts.py` isn't there yet, use these definitions verbatim.

## Pydantic contracts (`eidos.copilot.contracts`)

```python
class CellRef(BaseModel): sheet: str; cell: str            # "B63"
class ExistingValue(BaseModel): value: Any = None; formula: str | None = None; kind: Literal["value","formula","error"]

class ColumnRole(BaseModel):
    column: str                         # "B"
    role: Literal["serial","description","unit","quantity","dimension","rate","amount","remarks","attribute",
                  "revision_quantity","contingency","total","ignore"]
    header: str | None = None; header_cells: list[str] = []
    attribute: str | None = None        # for role=attribute: material|pipe_class|size_inch|size_mm|face_finish|rating|standard|...
    dimension_kind: str | None = None   # for role=dimension / revision_quantity: location|area|revision|tank
    dimension_label: str | None = None  # "ADMIN BLDG", "COT Area", "R-1"
    target: bool = False                # cells in this column (on item rows) may receive answers
    reason: str | None = None

class SheetSchema(BaseModel):
    sheet_name: str
    table_type: Literal["location_matrix","hierarchical","multi_area","attribute_rich","weight_breakup",
                        "comparison","notes","ignore","other"]
    header_rows: list[int]; data_start_row: int; data_end_row: int | None = None
    repeated_header_rows: list[int] = []
    columns: list[ColumnRole]
    hierarchy: dict = {}                # {mode: "numbering"|"heading_rows"|"both", heading_rule: ..., ...}
    discipline: str | None = None
    unit_source: str | None = None      # column letter holding units
    notes: list[str] = []; ambiguities: list[str] = []; confidence: float | None = None

class WorkbookSchemaProposal(BaseModel):
    workbook_type: str = "engineering_boq"; discipline: str | None = None
    sheets: list[SheetSchema]
    summary: str = ""; model: str | None = None; prompt_version: int | None = None

class EngineeringRequirementModel(BaseModel):   # mirrors the copilot_requirements row
    id: str; workbook_id: str; sheet_name: str; source_row: int
    source_cells: dict[str, str]; discipline: str | None
    item_code: str | None; description_raw: str; description_normalized: str | None
    unit_raw: str | None; unit_normalized: str | None
    dimension: dict = {}                # {kind, label, column}
    parent_context: list[str] = []; attributes: dict = {}; remarks: str | None = None
    existing: ExistingValue | None = None
    target: dict                         # {field, cell, writable}
    status: str = "pending"

class QueryPlan(BaseModel):
    requirement_id: str; plan_key: str
    intent: Literal["count","length","area","volume","weight","quantity","attribute","other"]
    normalized_description: str
    sub_questions: list[str]
    expected_fields: list[str]
    identifiers: list[str] = []          # tags, drawing numbers (e.g. 020-T-1001), item codes
    location_constraints: dict = {}      # {label, aliases, doc_hints}
    unit_constraints: dict = {}          # {expected_unit, dimension}
    attribute_constraints: dict = {}     # piping specs etc.
    strategy: list[Literal["identifier","structured","lexical","text","graph","visual","vlm"]]
    validation_rules: list[str] = []
    versions: dict = {}

class EvidenceItem(BaseModel):
    ref_kind: str | None; ref_id: str | None; document_version_id: str | None; doc_number: str | None = None
    revision: str | None = None; page_id: str | None; page_number: int | None; region_id: str | None = None
    bbox: dict | None = None; source_type: str | None = None; source_text: str | None = None
    graph_node_ids: list[str] = []; graph_edge_ids: list[str] = []
    retrieval_method: str | None = None; score: float | None = None; role: str = "support"
    extracted: dict = {}                 # {value, unit, attributes, location} pulled from this evidence

class AdjudicationResult(BaseModel):
    requirement_id: str
    candidates: list[dict]               # [{value, unit, evidence: [EvidenceItem], basis, notes}]
    conflicts: list[dict] = []; insufficient: bool = False; missing_fields: list[str] = []

class EngineeringAnswerModel(BaseModel):
    requirement_id: str
    value: dict | None                   # {value, unit} - None when not found (never 0)
    status: Literal["pending","supported","calculated","needs_review","conflict","not_found","approved","rejected"]
    basis: Literal["direct_extraction","calculated","aggregated","not_found"] | None
    evidence: list[EvidenceItem] = []
    calculation: dict | None = None      # {formula, inputs:[{value, unit, evidence_index}]}
    validation: dict = {}; confidence: float | None = None; reasoning: str | None = None
```

## Function interfaces

**W:**
- `store_workbook(path_or_bytes, filename) -> Workbook`
- `profile_workbook(workbook_id) -> WorkbookProfile` (deterministic; writes kind=profile)
- `propose_schema(workbook_id, *, client=None) -> WorkbookSchemaProposal` (kind=proposal; reuses an approved template with the same header signature when present)
- `approve_schema(workbook_id, proposal: WorkbookSchemaProposal, actor, note) -> WorkbookProfile` (kind=approved, plus a `HitlApproval`)
- `normalize(workbook_id) -> list[EngineeringRequirementModel]` (idempotent; stable IDs; existing values preserved; `status=skipped_existing` where the target already has a value)
- `units.normalize_unit(raw) -> (normalized, dimension)`
- `aliases.location_aliases(label) -> list[str]`

**Q:**
- `plan(req, *, client=None) -> QueryPlan` (cached)
- `retrieve(req, plan, *, version_ids, service=None) -> list[EvidenceItem]` (cached)
- `adjudicate(req, plan, evidence, *, client=None) -> AdjudicationResult`
- `investigate(req, plan, adjudication, *, vision_client=None) -> AdjudicationResult` (targeted VLM on crops; bounded)

**R:**
- `calc.compute(req, adjudication) -> EngineeringAnswerModel`
- `validation.validate(req, answer, plan) -> EngineeringAnswerModel` (deterministic status)
- `answers.persist(answer)` and `answers.cached_answer(req, plan_key, retrieval_key)`
- `graph.run_requirement(req, version_ids) -> EngineeringAnswerModel` (LangGraph: plan → retrieve → adjudicate → (investigate if insufficient and allowed) → compute → validate → persist)
- `runner.start_run(workbook_id, options) -> CopilotRun`, plus pause / resume / kill
- `writeback.export(workbook_id, *, approved_only=True) -> Path` (copy of the original; only approved values, only into writable empty non-formula target cells; Evidence sheet and comments; integrity check)
- `report.evidence_report(workbook_id) -> Path`

## Key facts from the real workbooks

These must be handled generically, from rules and the schema, never by hardcoding:
- **Units:** Civil General Civil keeps its unit in **C**; GI keeps it in **U**, with T as a SUM total that stays a formula.
- **The only existing Civil value is I63 = `=94+75+102+82+77`** (WARE HOUSE). It is an existing formula and must be kept.
- **Same description, different parent:** Electrical "100 X 10 mm GI strip" under Outdoor and Indoor; Instrumentation RADAR LEVEL at 1.6 and under 1.14 TFMS.
- **Serials stored as floats** (2.10 → 2.1). Read the displayed text using the cell's number format, and use the row position for identity.
- **Remarks are constraints** (Instrumentation H).
- **Piping COT:**
  - repeated header rows (about 13);
  - BK = `=AT-AQ` formulas;
  - R1 can be a formula;
  - row 22 has a 20″ vs 450 mm inconsistency (flag it);
  - 5,152 merged cells.
- **Tank MTO:**
  - Sheet1 is a BID vs POST-BID comparison in per-tank blocks, with SUM, quantity and total-weight formulas and a `#REF!` in K23 (keep it and report it);
  - the 4 weight-breakup sheets have one row per tank drawing, with the doc number in the title (`020-T-1001 ~ 1012`, `020-T-2001`). Identifier lookup comes first.
