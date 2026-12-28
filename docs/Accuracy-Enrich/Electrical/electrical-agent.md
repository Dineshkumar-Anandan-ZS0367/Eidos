# Implementation Task: EIDOS Electrical BOQ Agentic Vision RAG — Orchestrator, Evaluator/Optimizer, and Evidence-Based Answer Computation

## 1. Role and objective

Act as a senior AI systems architect, Python engineer, LangGraph agent developer, multimodal RAG engineer, and engineering-document intelligence specialist.

You are working on the existing EIDOS Document Intelligence / Copilot application for the Afcons Electrical Bill of Quantities (BOQ) extraction project.

Your task is to inspect the existing implementation and build a production-oriented, evidence-grounded Electrical BOQ extraction workflow that achieves high field-level accuracy and coverage.

The workflow must:

1. Parse the Electrical BOQ template and understand its hierarchical structure.
2. Decompose every BOQ description into multiple independent retrieval queries.
3. Retrieve supporting text and image evidence through the existing Agentic Vision RAG.
4. Use a dedicated Answer Computation Agent to populate the requested BOQ columns.
5. Use a dedicated Evaluator/Optimizer Agent to assess retrieval quality and answer correctness.
6. Implement a bounded feedback loop that improves retrieval and answers when evidence is insufficient.
7. Use RAGAS metrics and engineering-specific evaluation metrics to measure and improve performance.
8. Populate the original Excel template while preserving its structure and formatting.
9. Produce a reproducible evaluation report showing accuracy, evidence quality, coverage, and unresolved fields.

This is an implementation task, not a request for a new architecture document or a standalone demonstration.

Inspect the existing repository and integrate the solution into the current EIDOS application.

Do not create a disconnected prototype, duplicate existing services, or replace functioning components without first understanding their responsibilities.

---

## 2. Mandatory technical references

Study these sources before implementing the relevant components:

### RAGAS

https://docs.ragas.io/en/stable/concepts/metrics/available_metrics/

Use the current RAGAS documentation to identify and implement suitable metrics for:

- Retrieval relevance and ranking
- Retrieval completeness
- Evidence-grounded answering
- Answer relevance and correctness
- Multimodal evidence
- Agent and tool-use quality

Use the current collections-based APIs where applicable. Verify installed package versions and compatibility before choosing imports.

Do not copy deprecated APIs from older examples when a supported current API exists.

### LangGraph workflows and agents

https://docs.langchain.com/oss/python/langgraph/workflows-agents

Study and apply the appropriate patterns:

- Orchestrator-worker
- Evaluator-optimizer
- Parallel execution
- Conditional routing
- Shared workflow state
- Bounded retry loops
- Human-in-the-loop review

Use LangGraph where it provides explicit control over execution, state, retries, and workflow transitions.

Do not introduce Deep Agents merely because they are mentioned in the documentation. Determine whether the existing EIDOS implementation needs a higher-level agent harness or whether LangGraph provides the necessary orchestration.

If Deep Agents is already used, inspect its implementation and preserve compatible behavior.

### Implementation requirements

Before coding:

1. Inspect the repository structure.
2. Identify the existing Excel parser, Agentic Vision RAG, text retrieval, visual retrieval, VLM, LLM, and spreadsheet writer.
3. Identify the current orchestration framework and persistence mechanism.
4. Identify the existing model endpoints, configuration, and environment variables.
5. Identify existing evaluation and logging infrastructure.
6. Identify the existing BOQ extraction prompts and output schemas.
7. Identify the current implementation's failure points.

Produce a concise implementation plan based on the actual repository before modifying files.

Then proceed with the implementation.

Do not stop after writing the plan unless blocked by missing access or a critical dependency.

---

## 3. Existing Electrical BOQ context

The project uses an Electrical BOQ Excel template with hierarchical sections, parent descriptions, equipment descriptions, and commercial fields.

The relevant columns are:

| Column | Field |
|---|---|
| A | Sr No |
| B | DESCRIPTION |
| C | UNIT |
| D | Qty |
| E–F | SCOPE OF SUPPLY |
| G | UNIT RATE |
| H | UNIT RATE IN WORDS |
| I | TOTAL AMOUNT |
| J | CONTINGENCY |
| K | REMARKS |

The spreadsheet uses merged headers, section rows, parent descriptions, and individual equipment descriptions.

Inspect the actual workbook and verify these mappings rather than hardcoding assumptions.

The first example is:

Section: LCS

Parent description:

"Supply of following type of Industrial / Flameproof local control stations & Emergency shutdown stations including all necessary hardware."

This parent description establishes the context for subsequent equipment descriptions.

The individual equipment descriptions may include:

- Industrial LCS
- Flameproof LCS
- Emergency shutdown stations
- Different equipment types and technical attributes

The workflow must distinguish parent descriptions from individual equipment descriptions.

Do not treat the parent description as the complete specification for every individual item.

Do not transfer requirements, quantities, or prices between similar equipment descriptions unless the source explicitly establishes that they are shared.

The Electrical template contains multiple categories, including cables, earthing, LCS, lighting, cable accessories, and other electrical equipment.

The architecture must support these categories through configurable domain-specific query templates and validation rules.

---

## 4. Mandatory architecture

Implement the following logical components as independently testable agents or services.

### Agent A — Orchestrator Agent

Responsibilities:

- Receive a normalized BOQ item.
- Understand its parent section and description hierarchy.
- Determine the target fields.
- Generate the retrieval plan.
- Generate 5–10 distinct retrieval queries for the description.
- Identify the evidence types required for each field.
- Dispatch retrieval queries to the existing Vision RAG.
- Coordinate parallel retrieval where appropriate.
- Merge and deduplicate evidence.
- Evaluate whether evidence coverage is sufficient.
- Dispatch additional retrieval queries when required.
- Send the evidence bundle to the Answer Computation Agent.
- Coordinate the Evaluator/Optimizer feedback loop.
- Return a final validated BOQ record.

The orchestrator must use structured output for its query plan.

Do not make the orchestrator responsible for extracting every field itself.

### Agent B — Retrieval Workers

Use the existing EIDOS retrieval capabilities.

Implement or adapt retrieval workers for:

1. Exact text and identifier retrieval.
2. Semantic text retrieval.
3. Visual evidence retrieval.
4. Table and schedule retrieval.
5. Equipment-tag and drawing-reference retrieval.
6. Parent-section and common-requirement retrieval.
7. Commercial source retrieval.

Use the existing retrieval infrastructure and vector databases.

Do not create a second vector database or duplicate the document ingestion pipeline unless there is a demonstrated technical requirement.

Each retrieval worker must return structured evidence with source metadata.

### Agent C — Evaluator/Optimizer Agent

Responsibilities:

- Evaluate retrieval quality.
- Identify missing evidence.
- Identify irrelevant or incorrectly ranked evidence.
- Detect evidence from the wrong equipment or BOQ item.
- Identify conflicts between sources.
- Evaluate answer correctness and evidence attribution.
- Provide actionable feedback to the orchestrator.
- Recommend the next retrieval query or processing action.
- Decide whether to accept, retry, or escalate a field.

This agent must be independent of the Answer Computation Agent.

It should not simply approve an answer because it was generated by another LLM.

Use evidence comparisons, explicit evaluation criteria, RAGAS metrics, and deterministic validation rules.

### Agent D — Answer Computation Agent

Responsibilities:

- Receive the original BOQ item.
- Receive the parent-section context.
- Receive the evidence bundle.
- Receive the target columns.
- Extract and compute the requested values.
- Return field-level evidence references.
- Identify unsupported, ambiguous, or conflicting values.
- Return a structured BOQ record.

This agent must use both text and image evidence.

Do not assume that OCR text alone contains all the required information.

Use the existing VLM for visual evidence when the evidence contains schematics, drawings, tables, or other visual information that requires visual interpretation.

### Agent E — Validation and Spreadsheet Writer

Responsibilities:

- Validate field values.
- Validate numerical calculations.
- Validate evidence references.
- Validate BOQ item identity.
- Preserve the original workbook structure.
- Write only validated or explicitly reviewable results.
- Maintain a mapping between each output cell and its supporting evidence.

Keep deterministic business rules outside the LLM wherever possible.

---

## 5. Query decomposition: minimum 5–10 queries per description

This requirement is mandatory.

For each individual BOQ description, the Orchestrator Agent must generate at least 5 and normally 5–10 distinct retrieval queries.

The number of queries is not a substitute for query quality.

Do not generate ten superficial paraphrases of the same question.

The queries must target different evidence sources, relationships, attributes, or field requirements.

### Required query categories

For a description with sufficient technical and commercial fields, use the following query plan:

Q1 — Exact description and equipment identity

Retrieve the exact equipment description, equipment type, tag, and associated BOQ references.

Q2 — Technical attributes and specifications

Retrieve voltage, rating, size, protection class, material, equipment type, and other applicable technical attributes.

Q3 — Equipment schedules and quantity evidence

Retrieve the equipment schedule, quantity schedule, equipment count, and associated references.

Q4 — Scope of supply

Retrieve the included equipment, accessories, hardware, installation materials, and explicitly stated exclusions.

Q5 — Electrical drawing and visual evidence

Retrieve the relevant schematics, drawing regions, symbols, callouts, and visual evidence.

Q6 — Parent-section and common requirements

Retrieve general requirements and determine whether they apply to this exact description.

Q7 — Cross-reference and relationship evidence

Follow drawing numbers, equipment tags, schedule references, and other explicit cross-references.

Q8 — Commercial pricing evidence

Retrieve the unit rate and total amount from approved commercial sources.

Q9 — Contingency and commercial notes

Retrieve contingency, commercial qualifications, pricing notes, and calculation basis.

Q10 — Remarks and unresolved evidence

Retrieve relevant notes, exceptions, missing information, and conflicting sources.

These are query categories, not fixed queries that must always be executed.

The orchestrator must generate description-specific query text for each applicable category.

If a category is not relevant to the requested fields, it may be marked not applicable with a reason.

For example, if only the DESCRIPTION and SCOPE OF SUPPLY columns are requested, the orchestrator should not waste retrieval calls searching for pricing.

### Query execution rules

- Start with 5–10 distinct queries.
- Execute independent queries in parallel when appropriate.
- Deduplicate identical queries.
- Deduplicate repeated evidence chunks.
- Preserve distinct evidence regions even when they belong to the same page.
- Track which query retrieved each evidence item.
- Track which fields each evidence item supports.
- Allow additional targeted retrieval attempts when the evaluator identifies missing evidence.
- Enforce configurable limits on total queries, retries, tokens, and execution time.
- Never treat the query count as evidence of retrieval quality.

The workflow must support both parent-level and description-level retrieval.

Parent-level evidence should be reused by related descriptions only when its applicability is established.

---

## 6. RAGAS evaluation framework

Implement a configurable RAGAS evaluation layer.

Use the current RAGAS documentation and installed version to select the supported metrics and API.

Do not force every available metric into the workflow.

Select metrics that provide actionable feedback for Electrical BOQ retrieval and answering.

### A. Retrieval metrics

Implement:

1. Context Precision

Measure whether relevant evidence is ranked above irrelevant evidence.

2. Context Recall

Measure whether the evidence needed to answer the BOQ fields was retrieved.

3. Context Entities Recall

Use when appropriate to measure whether important equipment tags, drawing references, and technical entities are retained.

4. Noise Sensitivity

Measure whether irrelevant retrieved evidence causes incorrect answers.

5. Custom Evidence Coverage

Create a deterministic metric that measures the percentage of required evidence requirements satisfied by the retrieved evidence.

6. Custom Evidence Attribution Accuracy

Measure whether retrieved evidence belongs to the correct BOQ item and source location.

### B. Answer metrics

Implement:

1. Faithfulness

Measure whether the answer is supported by the supplied evidence.

2. Answer Correctness

Compare the generated value with the manually verified reference value.

3. Response Relevancy

Measure whether the answer addresses the requested field.

4. Multimodal Faithfulness

Use where the answer depends on visual evidence and the installed RAGAS version supports the required inputs.

5. Multimodal Relevance

Use where relevant to evaluating the relationship between visual evidence and the generated answer.

### C. Agent and workflow metrics

Evaluate:

- Agent Goal Accuracy
- Tool Call Accuracy
- Tool Call F1
- Query-plan completeness
- Retrieval-worker selection accuracy
- Correct routing of fields to text or visual retrieval
- Correct decision to retry or stop
- Correct identification of unresolved evidence

Use RAGAS agent metrics where supported by the current version.

Add custom deterministic metrics for engineering-specific requirements.

### D. Important evaluation distinction

RAGAS scores must not be treated as absolute proof of engineering correctness.

Use:

- Deterministic validation for calculations and exact identifiers.
- Ground-truth comparison for field correctness.
- Evidence-based evaluation for grounding and attribution.
- RAGAS metrics for retrieval and answer quality.
- Human review for ambiguous engineering interpretations.

Every metric must have a defined input schema, output schema, and interpretation.

Do not report a score when the required inputs are unavailable.

---

## 7. LangGraph orchestration

Implement the workflow using the existing orchestration framework if it is already appropriate.

If LangGraph is already present, extend the existing graph.

If the current application does not have a suitable orchestration layer, use LangGraph's StateGraph and appropriate workflow patterns.

Use the Orchestrator-Worker pattern for query planning and retrieval.

Use the Evaluator-Optimizer pattern for evidence refinement and answer correction.

### Required graph flow

BOQ Input
→ Template Parser
→ Section and Description Resolver
→ Orchestrator
→ Query Plan
→ Parallel Retrieval Workers
→ Evidence Merger
→ Retrieval Evaluator
→ Evidence Sufficiency Decision

If evidence is insufficient:

→ Targeted Query Generation
→ Retrieval Workers
→ Evidence Merger
→ Retrieval Evaluator

If evidence is sufficient:

→ Answer Computation Agent
→ Answer Evaluator
→ Answer Validation

If the answer is rejected:

→ Evaluator Feedback
→ Orchestrator or Answer Computation Agent
→ Targeted Retrieval or Re-computation

If accepted:

→ Final BOQ Record
→ Spreadsheet Writer
→ Evaluation Report

### Shared workflow state

Use a typed state schema.

Include at least:

- run_id
- document_id
- workbook_id
- sheet_name
- row_id
- boq_item_id
- parent_section
- parent_description
- item_description
- target_fields
- query_plan
- executed_queries
- retrieval_results
- evidence_bundle
- evidence_coverage
- retrieval_metrics
- computed_fields
- answer_metrics
- validation_results
- evaluator_feedback
- retry_count
- token_usage
- execution_time
- final_status
- final_boq_record

Use stable IDs for BOQ items, queries, evidence, and evaluation records.

Avoid passing large document images repeatedly through the graph state. Store references to the image or evidence artifact and load it when required.

Use checkpointing and resumability where supported by the existing infrastructure.

---

## 8. Evidence bundle and answer computation

Create a reusable evidence bundle for each BOQ description.

Each evidence item must contain:

- evidence_id
- source_document_id
- source_document_name
- source_revision
- page_number
- drawing_number
- equipment_tag
- evidence_region
- extracted_text
- visual_observation
- source_type
- retrieval_query_id
- retrieval_method
- relevance_score
- applicable_boq_items
- applicable_fields
- confidence
- validation_status

The Answer Computation Agent must receive the evidence bundle and the original BOQ description.

It must return one final record per BOQ item.

Each field must include:

- field_name
- value
- normalized_value
- unit
- evidence_ids
- source_references
- calculation_details
- confidence
- status

Allowed statuses:

- FOUND
- CALCULATED
- NOT_FOUND
- AMBIGUOUS
- CONFLICTING
- NEEDS_REVIEW
- NOT_APPLICABLE

Do not use null or an empty string as the only indication of missing information.

The output must distinguish between a missing value and a value that is not applicable.

---

## 9. Engineering and commercial validation rules

Implement deterministic validation wherever possible.

### DESCRIPTION

Preserve the original BOQ description.

Additional technical information may be extracted only when supported by evidence.

### UNIT

Retrieve the unit from the BOQ or applicable quantity schedule.

Validate unit consistency.

### Qty

Retrieve or calculate the quantity from validated schedules or drawings.

Do not count repeated references to the same equipment more than once.

Do not calculate quantities from schematic symbols without a defined counting method.

### SCOPE OF SUPPLY

Extract explicit inclusions and exclusions.

Distinguish common parent-section requirements from item-specific requirements.

### UNIT RATE

Retrieve from the approved commercial source.

Never infer a price from engineering specifications.

### UNIT RATE IN WORDS

Retrieve from the source or convert a validated numerical unit rate into words.

Validate the written value against the numerical value.

### TOTAL AMOUNT

Retrieve the approved amount or calculate only from validated inputs.

Use:

Total Amount = Quantity × Unit Rate

Respect the source's pricing basis, rounding rules, and any applicable adjustments.

### CONTINGENCY

Determine whether contingency is a percentage, fixed amount, or another defined basis.

Do not assume it is included in the total amount.

### REMARKS

Extract relevant notes, qualifications, clarifications, and exclusions.

Attach evidence references.

---

## 10. Autonomous feedback loop

Implement an evaluator-driven feedback loop.

The workflow should improve its retrieval and answer quality within a single BOQ run.

### Retrieval feedback

When the evaluator identifies:

- Missing technical evidence
- Poor evidence ranking
- Missing equipment tags
- Incorrect document revision
- Missing drawing references
- Irrelevant retrieved chunks
- Insufficient visual evidence

It should return structured feedback:

- Failure type
- Affected BOQ item
- Affected field
- Missing evidence requirement
- Evidence already retrieved
- Recommended retrieval method
- Recommended next query
- Expected improvement
- Retry priority

The orchestrator should use this feedback to generate targeted queries.

### Answer feedback

When the evaluator identifies:

- Unsupported answer
- Incorrect equipment mapping
- Missing field
- Wrong unit
- Calculation error
- Conflicting source values
- Incorrect evidence attribution

It should return structured feedback and route the item to the appropriate stage.

Do not rerun the entire BOQ for a single-field error.

Reprocess only the affected field and its relevant dependencies.

### Optimization behavior

The optimizer may:

- Rewrite a retrieval query.
- Change the retrieval method.
- Increase or decrease retrieval depth.
- Request a higher-resolution visual crop.
- Retrieve additional source pages.
- Request a different evidence type.
- Recompute a field using validated evidence.
- Escalate an ambiguous result for human review.

The optimizer must not:

- Invent missing evidence.
- Change a validated ground-truth value.
- Modify production code during a BOQ run.
- Modify the production prompt or model configuration without benchmark evaluation.
- Continue retrying indefinitely.
- Accept a result solely because the retry budget has been exhausted.

Use configurable limits for:

- Maximum retrieval queries per description.
- Maximum retrieval attempts.
- Maximum answer recomputation attempts.
- Maximum execution time.
- Maximum tokens.
- Maximum model calls.

When the retry budget is exhausted, return the best validated result with an explicit unresolved status.

---

## 11. Autonomous workflow improvement across runs

In addition to the per-description feedback loop, implement an offline optimization process.

This process should use evaluation results to identify systematic failures.

Examples:

- Electrical cable descriptions consistently retrieve irrelevant documents.
- LCS descriptions fail to resolve parent-section requirements.
- Quantity extraction misses table values.
- Visual retrieval misses small drawing annotations.
- Similar equipment types are incorrectly merged.
- Commercial fields are incorrectly derived from technical documents.

The optimization process should:

1. Collect evaluation results.
2. Group errors by failure type and electrical category.
3. Identify the highest-impact failure patterns.
4. Generate candidate query-template or configuration changes.
5. Evaluate candidates against a fixed benchmark.
6. Compare candidate performance with the current baseline.
7. Promote only validated improvements.
8. Retain the previous working configuration for rollback.

Use versioned query templates, prompts, retrieval configurations, and evaluation datasets.

Do not allow the system to rewrite its own production code or directly deploy prompt changes without approval.

The optimization loop must be measurable and reproducible.

---

## 12. Ground-truth dataset and evaluation

Build an evaluation dataset from manually verified Electrical BOQ items.

The dataset should include:

- Original BOQ item
- Parent section
- Target fields
- Expected values
- Required evidence references
- Source document and page
- Correct equipment mapping
- Correct calculation basis
- Human review status

Use the dataset to evaluate:

1. Query generation.
2. Retrieval quality.
3. Evidence coverage.
4. Evidence attribution.
5. Field extraction.
6. Calculation correctness.
7. Final spreadsheet accuracy.

Separate the evaluation data into development and held-out test sets.

Do not tune prompts and retrieval settings against the held-out test set.

Report performance by:

- Electrical section
- BOQ field
- Document type
- Evidence modality
- Equipment complexity
- Extraction difficulty

### Required metrics

Report at least:

- Evidence-backed cell accuracy
- Eligible field coverage
- Context Precision
- Context Recall
- Faithfulness
- Answer Correctness
- Evidence Attribution Accuracy
- Unsupported Answer Rate
- Calculation Accuracy
- Retry Success Rate
- Average Queries per Description
- Average Model Calls per Description
- Average Processing Time
- Cost or token usage per Description

Define every metric clearly.

Do not count unsupported or guessed values as successful extraction.

Do not treat a genuinely unavailable source value as a model failure.

---

## 13. Performance and scalability

The workflow must support processing a large Electrical BOQ.

Implement:

- Parallel retrieval where appropriate.
- Shared evidence caching.
- Query deduplication.
- Evidence deduplication.
- Reuse of parent-section evidence.
- Reuse of previously retrieved document regions.
- Incremental processing.
- Per-item retries.
- Resumable execution.
- Configurable concurrency.
- Structured logs and tracing.

Avoid sending the same large document image repeatedly to the VLM.

Use targeted crops and evidence references when appropriate.

Do not sacrifice evidence quality simply to reduce the number of model calls.

Optimize based on measured accuracy, latency, and cost.

---

## 14. Spreadsheet output

Populate the original Electrical BOQ template.

Preserve:

- Sheet names
- Original row order
- Original columns
- Merged cells
- Formatting
- Formulas
- Existing values
- Blank rows and section headers

Do not create a new spreadsheet structure unless explicitly required.

For each populated cell, maintain a traceable mapping to:

- BOQ item ID
- Field name
- Evidence IDs
- Source document
- Source page
- Calculation details, if applicable
- Validation status

If the workbook contains existing values, preserve them unless the implementation has an explicit and validated replacement policy.

---

## 15. Testing requirements

Implement unit tests, integration tests, and end-to-end tests.

### Unit tests

Test:

- Excel header mapping.
- Row classification.
- Parent-section resolution.
- Description extraction.
- Query generation.
- Query deduplication.
- Evidence schema validation.
- Field computation.
- Numerical calculations.
- Status handling.
- Spreadsheet writing.

### Integration tests

Test:

- Orchestrator to retrieval worker.
- Retrieval worker to evidence merger.
- Evidence merger to evaluator.
- Evaluator feedback to orchestrator.
- Evidence bundle to Answer Computation Agent.
- Answer evaluator to retry routing.
- Final result to spreadsheet writer.

### End-to-end tests

Test:

- One LCS parent description.
- One LCS individual equipment description.
- One cable description.
- One quantity-heavy description.
- One description with visual-only evidence.
- One description with missing evidence.
- One description with conflicting evidence.
- One description with commercial fields.

Use mock models for deterministic unit tests and the actual configured models for controlled integration tests.

---

## 16. Implementation deliverables

Complete the following:

1. Repository assessment.
2. Implementation plan.
3. Updated architecture.
4. Query decomposition engine.
5. Orchestrator Agent.
6. Retrieval worker integration.
7. Evaluator/Optimizer Agent.
8. Answer Computation Agent.
9. RAGAS evaluation integration.
10. Engineering-specific evaluation metrics.
11. Evidence bundle schema.
12. Validation layer.
13. Bounded feedback loop.
14. Offline optimization and benchmark workflow.
15. Excel writer integration.
16. Tests.
17. Configuration and environment variable documentation.
18. Updated README and deployment instructions.
19. Evaluation report using the Afcons Electrical BOQ.
20. Final implementation summary with changed files and remaining limitations.

---

## 17. Acceptance criteria

The implementation is complete only when:

1. The existing EIDOS application can process the Electrical BOQ.
2. The parser correctly identifies parent sections and individual descriptions.
3. Each description receives a distinct retrieval plan with at least 5–10 relevant query categories or queries.
4. The Orchestrator Agent can dispatch parallel retrieval workers.
5. The evidence bundle preserves source document, page, region, and equipment identity.
6. The Evaluator/Optimizer Agent can identify retrieval and answer failures.
7. The workflow can retry a failed field without reprocessing the entire BOQ.
8. The Answer Computation Agent returns structured field-level results.
9. Every populated value is evidence-backed or explicitly marked as calculated.
10. Missing and ambiguous values are handled safely.
11. The system does not invent engineering or commercial values.
12. RAGAS evaluation runs successfully against the supported installed version.
13. The workflow produces a reproducible accuracy and coverage report.
14. The original Excel template is populated without losing its formatting.
15. Tests pass.
16. The implementation can be resumed after an interrupted run.
17. The system reports unresolved fields instead of silently filling them with unsupported values.

The initial target is at least 60–80% evidence-backed accuracy across eligible Electrical BOQ cells, with the ambition to improve beyond this through measured optimization.

Do not claim that the target has been achieved unless the evaluation report demonstrates it.

---

## 18. Final execution instructions

Start by inspecting the existing EIDOS repository.

Identify the actual implementation gaps before changing code.

Then implement the complete workflow in the existing codebase.

Prioritize correctness, evidence traceability, and reliable field-level computation.

Use the current RAGAS and LangGraph APIs verified against the installed package versions.

Do not stop at architecture or pseudocode.

Do not replace the existing retrieval system without evidence that replacement is necessary.

Do not add unnecessary infrastructure or new databases.

Do not invent model capabilities or environment variables.

Run the relevant tests and report their actual results.

At the end, provide:

1. Files inspected.
2. Files modified and created.
3. Implemented architecture.
4. Query decomposition examples.
5. RAGAS metrics implemented.
6. Evaluation results.
7. Accuracy and coverage by electrical category.
8. Remaining failures.
9. Deployment and execution instructions.
10. Recommended next improvements based on measured errors.
