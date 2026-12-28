# Copilot accuracy: root-cause report (Phase 1 of copilot-evidence.md)

Date: 2026-12-04. Every finding below comes from the current code and from stored runs on the live pack (`38ef30e8…`):
- Instrumentation run B4 (qwen38);
- Tank run T4 (qwen38 with the gap planner);
- Piping run of 11:54 UTC (default models: gemma + qwen9b, started from the app);
- Civil profile and requirements in staging (`eidos_copilot_dev`).

I also used the hand-built Piping answer key v2 and the 34-cell Instrumentation reference.

## 1. Pipeline as built (one row's path)

| Step | Code | Input → output | LLM? |
|---|---|---|---|
| Parse | `copilot/workbook/parser.py` | xlsx → cell model (values, formulas, merges, styles, hidden) | no |
| Profile | `workbook/profiler.py` | header bands, row kinds, column statistics | no |
| Schema | `workbook/schema_agent.py` (+ HITL #1) | profile → `WorkbookSchemaProposal` (column **role** + target flag) | yes (1 call / workbook) |
| Normalise | `requirements.py` | approved schema → one requirement per item row × target column (attributes, parent context, remarks, unit) | no |
| Plan | `planner.py` | requirement → `QueryPlan` (intent, sub-questions, identifiers, strict attribute constraints, location/unit constraints) | deterministic, plus 1 optional LLM merge |
| Retrieve | `retrieval.py` | **one** staged retrieval (doc_number, identifier, structured/location, hybrid, graph, visual), RRF top 20 | no |
| Census | `census.py` | count rows: exhaustive tag enumeration plus allocation | yes (spec + allocation, cached) |
| Compute plan / fill | `compute.py` | computed rows (+ gap re-plan) | yes |
| Adjudicate | `adjudication.py` | evidence handles → candidates (prepass attribute filter, scope guard) | yes |
| Investigate | `investigate.py` | VLM on crops when insufficient | yes (bounded) |
| Calc / validate | `calc.py`, `validation.py` | value, unit, checks, confidence, status | no |
| Persist / write | `answers.py`, `provenance.py`, `writeback.py` | answer + evidence + provenance; approved values → surgical xlsx patch | no |

Traces for the sample rows (the plans are the planner's deterministic output):

- **Instrumentation row 12 (COT).** Level switch tuning fork, "Nos".
  - Count intent → census → 12 (calculated, confidence 0.68).
  - Sub-questions: *"Identify the drawings, schedules and tables that belong to COT Area"*, *"Find entries matching: <full 300-character description>"*, …
- **Tank "COT tank weight" row 4.** Shell plate layout, kg.
  - Identifiers = 12 expanded tank tags.
  - Sub-question 1: *"Find the documents / tags 020-T-1001 … 1006 …"* → not_found, with 0 evidence kept.
- **Piping row 12 (1.4, R-1).** PIPE, MTR.
  - Strict constraints on all 7 attributes (rating, size_mm, material, standard, size_inch, class, face).
  - Location = **"R-1" treated as a revision location**. Sub-question: *"Identify the drawings … that belong to R-1"*.
  - Result: not_found with **20 of 20 evidence items rejected**.
- **Civil "General Civil" row 10 × GATE HOUSE.** "0 m to 1.5 m", Cub.m.
  - The description's meaning is only in the parent context (EARTHWORK › Excavation …).
  - Pending like the other 6,160 cells. A sibling column is named "GATES".

## 2. Failure modes (spec Part 2): confirmed or not

| # | Failure mode | Verdict | Evidence |
|---|---|---|---|
| 1 | Wrong header detection | **Not observed** | Gate 1 on all 5 workbooks matched the hand audit (e.g. Piping: 13 repeated headers, 346 rows); HITL #1 catches the rest |
| 2 | Merged / multi-level headers | **Not observed** | Instrumentation (299 merges) and Piping (5,152 merges) parsed correctly; header paths kept |
| 3 | Missing / misidentified description field | **Partly** | Tank Sheet1 column B (Surge Relief block descriptions) proposed as "ignore" by qwen38; fixed at HITL review |
| 4 | **Row-to-column applicability** | **Confirmed** | Every blank target cell on an item row becomes a requirement. Civil = 6,289 pending (101 rows × 61 locations + GI 8 × 16), with no decision on whether an item can exist at a location |
| 5 | **All columns treated as equivalent** | **Confirmed** | `planner.attribute_constraints` makes every attribute strict; adjudication prepass rejects evidence that does not print all of them. Piping run: **12,997 of 13,000 evidence items rejected ("attribute_absent": material, size_mm, schedule, bolt text)** |
| 6 | **Generic queries ignoring the target column** | **Confirmed** | Template sub-questions for every row; the column only appears as a location label. Revision column "R-1" becomes "drawings that belong to R-1"; Civil GATE HOUSE is a label, not a building to find |
| 7 | Text search where visual evidence is needed | **Partly** | The visual stage runs only when fewer than 3 fact items are found or the intent is a count; drawing-only facts (Tank GA weight table, P&ID symbols) are reached only via census/VLM |
| 8 | Whole collection searched without filtering | **Partly** | Location resolution scopes Civil/Instrumentation; no domain or document-type filter comes from column semantics; identifiers flood the ranking (Tank: 12 tags → process-package paragraphs) |
| 9 | Only the top page when several are needed | **Partly** | One fused list (max 20) per requirement; census is exhaustive for counts, but quantity rows get no per-intent retrieval and no coverage check |
| 10 | **Evidence lost during retrieval** | **Confirmed** | #5 (strict attributes), #8 (identifier flooding), `max_evidence` 24 truncation, 500-character evidence windows (fixed for compute inputs only) |
| 11 | Absence of evidence treated as proof | **Partly** | Never zero (by design), but `not_found` follows a **single** retrieval pass: there is no sufficiency decision and no follow-up queries (except compute-on-gap) |
| 12 | Mixing drawings / revisions / locations / projects | **Partly** | The pack mixes job B068 (COT) and B224 (RT); "Sample piping GADs" belong to another job; Tank BID uses older heights than pack rev D; there is no revision selection policy |
| 13 | Quantity confused with specification | **Confirmed, now guarded** | Whole-tank erection weights accepted as component weights (Tank SRT/CWDT); scope + subject guard added today, so they now go to needs_review |
| 14 | Unit confusion | **Confirmed, now guarded** | 77 (t) written as 77 kg; unit-doubt guard added today |
| 15 | Wrong unit conversion | **Not observed** | Deterministic unit registry; no MT↔Nos coercion |
| 16 | Double counting | **Partly** | Census dedupes tags; earlier sibling double counting fixed by joint allocation; RT pressure-transmitter allocation still ambiguous |
| 17 | Wrong arithmetic | **Not observed** | `compute.evaluate` and `calc` are deterministic, with arithmetic re-checks |
| 18 | Unsupported assumptions by the answer agent | **Partly** | Adjudicator inferences (e.g. pneumatic sampler "1" inferred from one tag); value-in-evidence check limits it, but there is no explicit sufficiency gate |
| 19 | Overwriting existing values | **Not observed** | `skipped_existing`, formula/merge guards, byte-level integrity check on export |
| 20 | Wrong confidence | **Partly** | Confidence is computed from factors (source strength, checks), but is not calibrated per domain; Instrumentation B3 had 3 wrong values marked calculated |
| 21 | Cells populated without sufficient evidence | **Partly** | The HITL #2 gate blocks unapproved writes, but needs_review values with weak evidence reach the reviewer (6 such values in B3, gone in B4) |

## 3. Root causes (what to fix, in order of impact)
1. **No column semantics** (#5, #6, #8, #12). The schema gives a role and a target flag, but not *what evidence a column needs* or which attributes identify the row versus describe its specification. Fix: Phase 2.
2. **No applicability decision** (#4, cost). Blank = request. Fix: Phase 3.
3. **One-shot generic plan and a single retrieval** (#6, #7, #9, #10). Fix: Phase 4 (structured per-intent queries) and Phase 5 (orchestrator executing them).
4. **No sufficiency loop** (#11, #18, #21). Fix: Phase 5 (sufficiency decision and bounded follow-ups).
5. **Status set and calibration** (#20). Fix: Phase 6 (spec statuses, stored factors) and Phase 7 (per-domain keys and thresholds).

## 4. Baseline for the evaluation (to beat in Phase 7)

| Domain | Run | Outcome on this pack | Against the key |
|---|---|---|---|
| Instrumentation | B4 (qwen38) | 21 calculated, 9 needs review, 3 conflict, 423 not found | 34-cell reference: 13 exact, 3 wrong, 18 missed |
| Tank | T4 (qwen38 + think gap) | 0 values, 2 needs review (whole-tank weights), 63 not found | key: COT/CWDT/SRT/FWT plate weights are derivable in principle; 0 found |
| Piping | 11:54 run (gemma/qwen9b) | 648 not found, 2 conflict (WN flange 3/4" and 4", R-0) | key v2: 16 values from evidence, 309 not in evidence, 21 existing. Run: **0 of 16 found; not-found verdicts right for the wrong reason (attribute filter)**; 2 conflicts are unsupported |
| Civil | not run | 6,289 pending requirements | no key yet (Phase 7 builds one) |
