# Implementation Specification: Afcons EIDOS Copilot — Evidence-Driven Spreadsheet Intelligence

## Role

Act as a senior AI systems architect, document intelligence engineer, Python backend engineer, and agentic workflow specialist.

You are working on an existing enterprise-grade Document Intelligence product called EIDOS. The product uses Docling, a document metadata graph, an agentic vision RAG system, and LLM-based agents to extract information from engineering documents and populate client spreadsheets.

Your task is to inspect the existing Copilot implementation, identify the root causes of accuracy issues, and implement a robust, production-ready spreadsheet intelligence and evidence-based answer generation pipeline.

This is an implementation task, not a request for a conceptual architecture or a standalone demonstration.

You must work with the existing repository, reuse working components, preserve existing functionality, and implement the changes in the actual Copilot layer.

Do not assume that the current architecture is correct. Inspect the code and validate the implementation before making changes.

---

# PART 1 — BUSINESS REQUIREMENTS

## 1.1 Core objective

Build a dynamic spreadsheet intelligence engine that can understand different client BOQ and MTO spreadsheets without hardcoding:

- Column names.
- Column positions.
- Header rows.
- Domain-specific spreadsheet schemas.
- Description patterns.
- Query strings.
- Measurement units.
- Engineering attributes.
- Quantity calculation formulas.
- Output column mappings.

The system must dynamically understand the spreadsheet and determine what information needs to be extracted, from which documents, through which retrieval strategy, and how the answer must be calculated and validated.

The final output must preserve the client's original spreadsheet format.

## 1.2 Supported document domains

The implementation must support:

1. Civil BOQ.
2. Instrumentation BOQ.
3. Piping MTO.
4. Electrical BOQ.
5. Tank MTO.

Use a common orchestration and evidence architecture across all domains.

Domain-specific behavior must be expressed through configurable policies, semantic interpretation, and dynamically generated execution plans.

Do not create five separate hardcoded implementations.

## 1.3 Existing infrastructure

The product already has, or is intended to have, the following components:

- Docling document processing.
- Document metadata graph.
- Document classification.
- Domain classification.
- Page-level document metadata.
- Text and table extraction.
- Image and schematic understanding.
- Agentic vision RAG.
- Embedding-based retrieval.
- LLM inference through an existing model-serving layer.
- Spreadsheet ingestion and output generation.
- Evidence references and bounding boxes.

Inspect the repository and identify the actual implementations of these components.

Reuse the existing interfaces wherever possible.

Do not replace the existing retrieval infrastructure with a new RAG system unless the inspection proves that the existing implementation cannot support the requirements.

---

# PART 2 — FIRST TASK: DIAGNOSE THE EXISTING ACCURACY ISSUES

Before implementing the new architecture, inspect the current Copilot code.

Identify:

1. Where Excel files are parsed.
2. How the spreadsheet schema is generated.
3. How descriptions are extracted.
4. How columns are mapped to document metadata.
5. How queries are generated.
6. How text retrieval and vision retrieval are selected.
7. How multiple pages are retrieved.
8. How evidence is consolidated.
9. How quantities and engineering calculations are performed.
10. How the final spreadsheet is populated.

Trace one complete row from spreadsheet ingestion to final answer.

For each existing agent, identify:

- Its input.
- Its output.
- Its prompt.
- Its model.
- Its dependencies.
- Its retrieval tools.
- Its validation logic.
- Its failure modes.

Produce an accuracy diagnosis identifying the actual causes of incorrect answers.

Investigate these failure modes explicitly:

- Wrong spreadsheet header detection.
- Incorrect interpretation of merged headers.
- Missing or misidentified description fields.
- Incorrect row-to-column applicability.
- Treating all columns as equivalent.
- Generating generic queries that ignore the target column.
- Searching text when the question requires visual evidence.
- Searching the entire document collection without sufficient filtering.
- Returning only the top-ranked page when multiple pages are required.
- Losing relevant evidence during retrieval.
- Treating absence of retrieved evidence as proof of absence.
- Mixing evidence from different drawings, revisions, locations, or projects.
- Confusing quantities with specifications.
- Confusing units.
- Incorrect conversion between measurement units.
- Double counting.
- Incorrect mathematical calculations.
- Unsupported assumptions made by the final answer agent.
- Overwriting existing spreadsheet values.
- Incorrect confidence scores.
- Populating cells without sufficient evidence.

Do not assume every issue exists. Confirm each issue using the current implementation and available logs or test cases.

Deliver a short root-cause report before beginning major refactoring.

---

# PART 3 — DYNAMIC SPREADSHEET UNDERSTANDING ENGINE

Implement a Spreadsheet Understanding Agent.

This agent must understand the workbook before any document retrieval begins.

## 3.1 Workbook parsing

Inspect every worksheet and identify:

- Worksheet name.
- Actual header rows.
- Data rows.
- Merged cells.
- Multi-level headers.
- Formula cells.
- Hidden rows and columns.
- Existing values.
- Blank rows and section separators.
- Repeated headers.
- Units and measurement fields.
- Description fields.
- Quantity fields.
- Location or facility fields.
- Remarks and scope fields.
- Existing identifiers and engineering attributes.

Preserve the original cell coordinates and workbook structure.

Do not assume the first row contains the headers.

Do not assume every row contains a valid item.

Do not assume every column is intended to be populated.

## 3.2 Semantic column interpretation

For every column, generate a semantic definition.

The definition must include:

- Original column name.
- Worksheet name.
- Column coordinate.
- Parent header, if applicable.
- Semantic meaning.
- Expected value type.
- Associated row description.
- Associated measurement unit.
- Whether the value already exists.
- Whether document evidence is required.
- Whether a calculation is required.
- Whether the field is derived from other columns.
- Whether the field is applicable to all rows.
- Relevant engineering attributes.
- Validation rules.
- Evidence requirements.

The agent must infer these definitions from the actual spreadsheet.

Do not hardcode a mapping such as:

"Column C = Unit"

or:

"Column D = Quantity"

Instead, identify the meaning from the workbook structure and content.

Allow the system to request human review when the semantic interpretation is ambiguous.

## 3.3 Spreadsheet schema output

Create a structured schema representation.

The schema must be machine-readable and versioned.

It must support:

- Multiple worksheets.
- Different header structures.
- Different domains.
- Different column names.
- Dynamic row counts.
- Dynamic column counts.
- Multiple target columns for one description.
- Multiple descriptions associated with one output column.
- Existing and missing values.
- Column dependencies.
- Formula dependencies.

Persist the schema so that it can be reused during query generation, retrieval, validation, and output generation.

---

# PART 4 — ROW AND COLUMN APPLICABILITY ENGINE

Implement a Row-Column Applicability Agent.

This agent determines which columns need to be answered for each spreadsheet row.

Do not generate queries for every column indiscriminately.

For each row, determine:

1. Whether the row represents an actual BOQ or MTO item.
2. Whether it is a section header or explanatory note.
3. What the description means.
4. Which columns apply to the description.
5. Which values already exist.
6. Which values require extraction.
7. Which values require validation.
8. Which values require calculation.
9. Which values are not applicable.
10. Which values require human review.

Generate an applicability matrix.

For example:

| Row | Target column | Applicable | Action |
|---|---|---|---|
| Row 10 | Description | Yes | Read existing value |
| Row 10 | Unit | Yes | Preserve and validate |
| Row 10 | Quantity | Yes | Retrieve evidence and calculate |
| Row 10 | Material | No | Leave unchanged |
| Row 10 | Remarks | Yes | Extract or validate |

The actual applicability decisions must be generated dynamically.

A blank cell is not automatically a request to retrieve evidence.

An existing value is not automatically correct.

An existing value is not automatically incorrect.

The agent must determine the appropriate action using the spreadsheet context.

---

# PART 5 — QUERY DECOMPOSITION AGENT

Implement a Query Decomposition Agent.

This is a critical component.

The agent must generate evidence-seeking queries from the actual row description and the applicable target column.

## 5.1 Query generation context

Every query-generation request must include:

- Workbook and worksheet context.
- Spreadsheet schema.
- Row identifier.
- Original row description.
- Target column semantic definition.
- Existing row values.
- Relevant column dependencies.
- Measurement unit.
- Domain classification.
- Applicable document metadata.
- Relevant evidence already retrieved.
- Query generation requirements.

The agent must generate queries that are specific to the target column.

Do not generate the same five generic queries for every description.

Do not generate queries that ignore the measurement unit.

Do not generate queries that ask for information already available in the spreadsheet unless verification is required.

## 5.2 Five-query baseline

For each applicable description and target column, generate five complementary query intents.

Q1 — Primary identification.

Identify the item, component, activity, or equipment relevant to the target column.

Q2 — Attribute extraction.

Identify relevant specifications, material, dimensions, ratings, or other attributes.

Q3 — Scope and applicability.

Determine which evidence applies to the item, location, installation scope, or output field.

Q4 — Quantity and measurement.

Identify the evidence needed to establish quantities, counts, dimensions, measurement units, or calculation inputs.

Q5 — Supporting evidence and validation.

Find independent or complementary evidence that validates the answer and resolves ambiguity.

These are query-generation objectives.

The actual questions must be dynamically generated.

The agent may generate more than five queries when the target column requires additional evidence.

The agent may generate fewer than five queries when the information is already sufficiently established.

The system must never force five queries when doing so would create redundant or meaningless questions.

## 5.3 Query plan output

Each query must have a structured definition containing:

- Query ID.
- Row ID.
- Target column ID.
- Query intent.
- Actual natural-language query.
- Required evidence type.
- Expected answer type.
- Expected measurement unit.
- Relevant domain.
- Required document filters.
- Required visual or textual retrieval.
- Dependencies.
- Evidence acceptance criteria.
- Retry conditions.
- Stop conditions.

The query plan must be stored and traceable.

## 5.4 Query execution strategy

Do not execute all queries simultaneously without considering dependencies.

Use the following execution pattern:

1. Generate the query plan.
2. Execute primary identification and attribute retrieval.
3. Inspect the retrieved evidence.
4. Determine whether additional queries are required.
5. Execute dependent queries.
6. Consolidate the evidence.
7. Generate additional queries only when evidence is insufficient or conflicting.

Support parallel execution for independent queries.

Use bounded concurrency, rate limits, and configurable retry policies.

---

# PART 6 — EVIDENCE RETRIEVAL AND FILTERING

Implement an Evidence Retrieval Orchestrator.

It must work with the existing document graph and agentic vision RAG.

## 6.1 Evidence retrieval requirements

The retrieval process must support:

- Document-level filtering.
- Domain-level filtering.
- Drawing and document identifier filtering.
- Revision filtering.
- Page-level filtering.
- Text retrieval.
- Table retrieval.
- Image retrieval.
- Vision-based retrieval.
- Multiple relevant pages.
- Evidence ranking.
- Evidence deduplication.
- Evidence consolidation.

The system must retrieve all relevant evidence within configured limits, not just the highest-scoring result.

Use the target column and row description to determine the retrieval strategy.

## 6.2 Civil retrieval

For Civil BOQ, implement column-wise evidence filtering.

A single description may require evidence from multiple drawings and pages.

A single target column may require evidence from multiple supporting pages.

The retrieval process must:

1. Understand the target column.
2. Identify the associated facility or location.
3. Filter relevant document metadata.
4. Retrieve supporting pages.
5. Search text and tables where appropriate.
6. Search visually when the information is represented in drawings.
7. Consolidate the evidence.
8. Determine whether the evidence is sufficient.

For a target column representing GATE HOUSE, do not return evidence for CONTROL BLDG merely because the description is identical.

Do not treat the absence of a Gate House match in the first retrieved page as proof that the item does not exist.

## 6.3 Instrumentation retrieval

For Instrumentation, retrieve evidence based on:

- Instrument category.
- Instrument tag.
- Instrument type.
- Installation arrangement.
- Associated accessories.
- Applicable location.
- Installation scope.
- Quantity evidence.
- Required unit.

For the pressure gauge description, distinguish between:

- Pressure gauge.
- Pressure gauge accessories.
- Installation activity.
- Instrument supply.
- Excluded items.
- Calibration.
- Mounting arrangement.

Do not count accessories as independent instruments unless the spreadsheet and evidence establish that they should be counted separately.

## 6.4 Piping retrieval

For Piping, understand the structured engineering attributes.

Examples include:

- Item.
- Material description.
- Pipe class.
- Size.
- Face or finish.
- Rating or schedule.
- Dimension standard.
- Quantity.
- Unit.
- Remarks.

Use the existing spreadsheet attributes to narrow retrieval.

Do not retrieve information unnecessarily when the required answer is already present.

Do not treat every structured value as a missing quantity.

If the output requires a different unit from the spreadsheet, determine the conversion basis and required calculation inputs from evidence.

## 6.5 Evidence object

Every retrieved evidence item must contain:

- Evidence ID.
- Document ID.
- Document title.
- Revision.
- Page number.
- Source type.
- Extracted content.
- Bounding box, if available.
- Source coordinates, if available.
- Retrieval query ID.
- Retrieval method.
- Relevance score.
- Evidence classification.
- Original source reference.

Use the existing evidence format if one is already implemented.

Do not invent source references.

Do not fabricate bounding boxes.

---

# PART 7 — EVIDENCE CONSOLIDATION AGENT

Implement an Evidence Consolidation Agent.

This agent receives the evidence retrieved for a row and target column.

It must:

1. Identify relevant evidence.
2. Remove duplicate evidence.
3. Group evidence by document, revision, page, and semantic relationship.
4. Identify evidence supporting the answer.
5. Identify evidence contradicting the answer.
6. Identify evidence that is incomplete.
7. Identify missing evidence.
8. Determine whether the evidence is sufficient for an answer.
9. Generate follow-up queries when necessary.

The agent must not generate unsupported answers.

If evidence conflicts, preserve the conflicting evidence and mark the result for resolution.

Do not silently select the most convenient source.

Do not merge evidence from different revisions without validating their applicability.

The output must contain an evidence sufficiency decision and a reason for that decision.

---

# PART 8 — ENGINEERING ANSWER AND COMPUTATION AGENT

Implement a separate Answer and Computation Agent.

This agent receives:

- The original row.
- The target column.
- The spreadsheet schema.
- The measurement unit.
- The query plan.
- The consolidated evidence.
- The calculation dependencies.
- The applicable validation rules.

Its responsibility is to produce the final answer for one target cell.

## 8.1 Required behavior

The agent must determine whether the answer requires:

- Direct extraction.
- Counting.
- Mathematical calculation.
- Geometric calculation.
- Dimensional interpretation.
- Unit conversion.
- Visual measurement.
- Engineering interpretation.
- Evidence-based inference.

The system must distinguish between these operations.

## 8.2 Mathematical calculations

For calculations, generate a structured calculation plan.

The plan must include:

- Formula.
- Input values.
- Input units.
- Evidence references for each input.
- Conversion factors.
- Calculation steps.
- Final result.
- Final unit.
- Rounding rules.
- Validation result.

Do not allow the LLM to perform unverified arithmetic in free-form text.

Use deterministic Python functions for arithmetic wherever possible.

The LLM may interpret the engineering requirement and determine which calculation is needed.

The actual numerical computation should be performed by a deterministic calculation engine.

## 8.3 Vision-based computations

When visual evidence is required, use the existing vision RAG or vision model.

Examples include:

- Counting components in a drawing.
- Reading dimensions.
- Identifying symbols.
- Determining relationships between components.
- Reading engineering annotations.
- Interpreting drawing legends.

Preserve the source page and bounding box for every visual result.

If the model cannot reliably distinguish the required object or dimension, request additional evidence or human review.

Do not invent dimensions or quantities.

---

# PART 9 — DOMAIN-SPECIFIC POLICIES

Implement domain-specific policies through configuration and agent instructions.

Do not hardcode the spreadsheet structure.

## 9.1 Civil

The Civil workflow must use:

Description + Target Column + Location + Unit + Evidence.

The target column is a first-class input to the query-generation and retrieval process.

The system must support:

- Location-wise quantity extraction.
- Multiple supporting drawings.
- Multiple pages per column.
- Counting.
- Dimensional calculations.
- Quantity calculations.
- Unit validation.
- Scope interpretation.

## 9.2 Instrumentation

The Instrumentation workflow must use:

Description + Instrument Category + Installation Scope + Quantity Evidence + Unit.

The system must support:

- Instrument identification.
- Instrument tag retrieval.
- Accessory identification.
- Installation scope interpretation.
- Included and excluded scope.
- Instrument counting.
- Area-wise quantities.
- Unit validation.

## 9.3 Piping

The Piping workflow must use:

Structured Attributes + Document Evidence + Quantity Requirement + Unit.

The system must support:

- Structured attribute understanding.
- Material and specification validation.
- Pipe class and size interpretation.
- Quantity extraction.
- Unit conversion.
- Dimensional calculations.
- Existing-value validation.

Do not use the Civil location-column retrieval strategy for Piping unless the actual spreadsheet requires it.

---

# PART 10 — ANSWER VALIDATION AND CONFIDENCE

Implement an Answer Validation Agent.

Every proposed answer must pass validation before it is written to Excel.

## 10.1 Validation requirements

Validate:

- Evidence sufficiency.
- Correct row association.
- Correct target column.
- Correct location.
- Correct document revision.
- Correct measurement unit.
- Correct calculation.
- Correct source references.
- Correct interpretation of the description.
- Correct interpretation of the scope.
- Consistency with other relevant values.
- Consistency with the original spreadsheet.

## 10.2 Confidence

Do not use an LLM-generated confidence percentage as the sole basis for accepting an answer.

Generate confidence from measurable factors, including:

- Evidence completeness.
- Evidence relevance.
- Evidence agreement.
- Source quality.
- Retrieval coverage.
- Calculation validation.
- Unit validation.
- Ambiguity.
- Conflict severity.

Store the individual confidence factors.

Calibrate acceptance thresholds using labeled examples from the actual Afcons documents.

Do not assume that a fixed threshold is accurate across Civil, Instrumentation, and Piping.

## 10.3 Answer status

Every cell must have one of the following statuses:

- ANSWERED
- NEEDS_MORE_EVIDENCE
- CONFLICTING_EVIDENCE
- NEEDS_HUMAN_REVIEW
- NOT_APPLICABLE
- NOT_FOUND
- CALCULATION_ERROR

Do not populate a final answer for a cell whose evidence or calculation is insufficient.

A zero quantity must not be used as a substitute for NOT_FOUND.

An empty cell must not be interpreted as zero.

---

# PART 11 — FINAL SPREADSHEET GENERATION

The final spreadsheet generation must preserve:

- Original workbook.
- Original worksheets.
- Original row order.
- Original column order.
- Merged cells.
- Existing formulas.
- Formatting.
- Existing values.
- Client-specific structure.

Write only to cells that are explicitly approved for population.

Do not overwrite original values without an explicit validation or update policy.

The output must include a traceability mechanism connecting each generated cell to:

- Row ID.
- Target column.
- Query plan.
- Evidence references.
- Calculation plan.
- Validation result.
- Final answer.
- Confidence factors.
- Answer status.

Prefer a separate audit worksheet or structured sidecar file for detailed evidence.

Do not insert evidence metadata into client-facing cells unless the spreadsheet explicitly requires it.

---

# PART 12 — REQUIRED IMPLEMENTATION ARCHITECTURE

Implement the following logical components:

1. Workbook Parser.
2. Spreadsheet Understanding Agent.
3. Semantic Schema Generator.
4. Row-Column Applicability Agent.
5. Query Decomposition Agent.
6. Query Execution Orchestrator.
7. Evidence Retrieval Adapter.
8. Evidence Consolidation Agent.
9. Answer and Computation Agent.
10. Answer Validation Agent.
11. Spreadsheet Writer.
12. Audit and Traceability Store.

These are logical responsibilities, not a requirement to create twelve separate LLM agents.

Use deterministic Python components for parsing, calculations, validation, and writing.

Use LLM agents where semantic interpretation, query generation, or engineering reasoning is genuinely required.

Avoid unnecessary LLM calls.

Keep the architecture modular and testable.

---

# PART 13 — PERFORMANCE AND COST CONTROL

The system must support 150 descriptions and 67 columns without blindly generating and executing 50,250 LLM calls.

Implement:

- Applicability-based query generation.
- Query deduplication.
- Semantic caching.
- Evidence reuse.
- Shared retrieval results.
- Batch processing.
- Bounded concurrency.
- Incremental execution.
- Retry limits.
- Early stopping when evidence is sufficient.
- Additional retrieval only when required.
- Query and token usage tracking.

The five-query baseline should be maintained as a query-generation strategy.

Do not treat five queries as five mandatory LLM calls.

The system must distinguish between:

- Query generation.
- Query execution.
- Retrieval calls.
- LLM reasoning calls.
- Vision model calls.
- Calculation operations.

Measure each separately.

Provide a configurable execution budget per row, per column, and per workbook.

---

# PART 14 — TESTING AND ACCURACY EVALUATION

Implement a complete evaluation framework.

Use the actual uploaded Afcons workbooks as spreadsheet inputs.

Use the existing source documents and available evidence as the retrieval corpus.

Do not fabricate ground-truth answers.

## 14.1 Test cases

Create test cases covering:

- Correct header detection.
- Merged headers.
- Multi-level headers.
- Civil location-specific columns.
- Instrumentation descriptions.
- Piping structured attributes.
- Existing values.
- Missing evidence.
- Multiple supporting pages.
- Conflicting revisions.
- Unit conversion.
- Counting.
- Mathematical calculations.
- Vision-based extraction.
- Empty cells.
- Zero quantities.
- Unsupported answers.
- Output workbook preservation.

## 14.2 Metrics

Measure:

- Spreadsheet schema accuracy.
- Row classification accuracy.
- Column applicability precision and recall.
- Query relevance.
- Evidence retrieval recall.
- Evidence retrieval precision.
- Evidence sufficiency accuracy.
- Cell-level answer accuracy.
- Quantity accuracy.
- Unit accuracy.
- Calculation accuracy.
- Unsupported answer rate.
- Human review rate.
- Evidence traceability completeness.

Evaluate accuracy separately for Civil, Instrumentation, and Piping.

Do not report a single overall accuracy percentage without domain-wise results.

## 14.3 Regression tests

Before modifying the existing implementation, capture representative current outputs.

After implementing the changes, compare the results against the original behavior.

Ensure that the new pipeline does not break:

- Existing document processing.
- Existing graph retrieval.
- Existing vision RAG.
- Existing APIs.
- Existing spreadsheet output.
- Existing Copilot user interface.

---

# PART 15 — IMPLEMENTATION SEQUENCE

Implement this incrementally.

### Phase 1 — Repository inspection

Inspect the codebase and identify the current pipeline.

Deliver the root-cause report.

### Phase 2 — Spreadsheet schema

Implement dynamic workbook parsing and semantic schema generation.

Validate it against the actual Civil, Instrumentation, and Piping spreadsheets.

### Phase 3 — Row-column applicability

Implement the applicability matrix.

Validate that irrelevant columns are excluded and required columns are included.

### Phase 4 — Query decomposition

Implement the dynamic five-query baseline and query planning.

Validate that queries are specific to each row and target column.

### Phase 5 — Retrieval and evidence consolidation

Integrate the existing document graph and vision RAG.

Validate multiple-page retrieval, location filtering, revision handling, and evidence completeness.

### Phase 6 — Answer and computation

Implement structured answer generation and deterministic calculations.

Validate unit handling, quantities, and unsupported-answer prevention.

### Phase 7 — Validation and output

Implement the answer validation agent, traceability, and spreadsheet writing.

Validate the generated workbook against the original.

### Phase 8 — Accuracy optimization

Run the evaluation suite.

Identify the highest-impact failure modes and optimize the pipeline based on measured results.

Do not proceed to the next phase until the previous phase has passing tests and documented results.

---

# PART 16 — DELIVERABLES

Provide:

1. Root-cause report of the existing accuracy issues.
2. Updated architecture diagram.
3. Dynamic spreadsheet schema implementation.
4. Row-column applicability implementation.
5. Query decomposition implementation.
6. Evidence retrieval and consolidation implementation.
7. Answer and computation implementation.
8. Validation and confidence implementation.
9. Final spreadsheet writer.
10. Automated tests.
11. Accuracy evaluation report.
12. API and integration changes.
13. Deployment and configuration updates.
14. Documentation for the new pipeline.

For every modified file, explain what changed and why.

Provide the exact commands to run the tests.

Provide sample execution output for one Civil row, one Instrumentation row, and one Piping row.

Do not claim that accuracy has improved until the evaluation tests demonstrate it.

---

# IMPORTANT IMPLEMENTATION RULES

- Inspect the existing code before making changes.
- Do not rewrite the entire application unnecessarily.
- Do not invent APIs, database tables, or model interfaces.
- Reuse the existing LLM and retrieval infrastructure.
- Do not hardcode spreadsheet schemas.
- Do not hardcode query strings.
- Do not assume a fixed number of rows or columns.
- Do not assume that five queries are always sufficient.
- Do not assume that every column requires document retrieval.
- Do not treat missing evidence as zero.
- Do not fabricate evidence or bounding boxes.
- Do not generate unsupported answers.
- Do not overwrite existing spreadsheet values without validation.
- Preserve existing working functionality.
- Use typed interfaces and structured outputs.
- Keep all calculations deterministic and testable.
- Make all agent outputs traceable.
- Use actual document evidence to establish answers.
- Implement and test the changes in the existing repository.

Start by inspecting the current Copilot code and producing the root-cause report. Then proceed through the implementation phases in order.

The goal is a production-ready, evidence-driven Copilot that understands the client's spreadsheet dynamically and produces accurate, traceable, and auditable engineering quantities without hardcoded spreadsheet structures or generic query logic.
