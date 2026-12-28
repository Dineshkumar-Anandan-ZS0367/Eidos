# Row-level BOQ agent (`boq_agent`)

This document covers the implementation of [electrical-agent.md](electrical-agent.md): code, operation and
configuration. Measured results are in [eval_report.md](eval_report.md).

The agent fills one BOQ **row** at a time, with all of the row's columns together:

- **D** Qty
- **E** Scope of Supply
- **G** Unit Rate
- **H** Rate in Words
- **I** Total Amount
- **J** Contingency
- **K** Remarks

It is opt-in per sheet (`workflow: boq_agent` in the approved schema). Other sheets and disciplines keep the per-cell
copilot graph.

## Architecture

```
resolve_row -> plan_queries -> [Send] retrieve_worker x N -> merge_evidence -> eval_retrieval
   eval_retrieval --gaps & budget left--> targeted_queries -> [Send] retrieve_worker ...        (loop 1)
                  --enough / budget spent--> compute_fields -> validate_fields -> eval_answers
   eval_answers --retry_retrieval--> targeted_queries                                            (loop 2)
                --recompute--------> compute_fields (only the failed fields + their dependents)
                --accept/escalate--> finalize -> persist_row -> END
   any node error -> fail -> persist_row   (every field NEEDS_REVIEW with the error)
```

| Spec agent | Code (`src/eidos/copilot/boq_agent/`) | What it does |
|---|---|---|
| A Orchestrator / query planner | `query_plan.py` | Builds 5–10 description-specific queries from categories Q1–Q10. A category that serves no requested field is recorded as `not_applicable` with its reason. Spec tokens (1C X 630 SQ.MM, 33 KV, A2XFY) are kept. The model may refine the wording, but a refined query must still name the item. |
| B Retrieval workers | `workers.py` | `exact`, `semantic`, `table`, `visual` (ColQwen page images), `tag_ref`, `parent` (parent-section scope), `commercial` (approved commercial documents only). They run in parallel through LangGraph `Send`. |
| Evidence bundle | `evidence_bundle.py` | Dedupes items by evidence unit and gives each a stable `evidence_id`. It keeps every query id and worker that found an item, plus the fields the item applies to. Each item gets an identity verdict: `names_item` / `partial` / `parent_scope` / `unrelated` / `wrong_item`. A sibling's size or voltage is `wrong_item` and is never used. |
| C Evaluator / optimizer | `evaluator.py` | **Retrieval:** per-field coverage, then targeted queries for the gaps. **Answers:** deterministic checks plus an independent critic (`verifier_llm`). The critic sees values, excerpts and rules only, and can only add objections. A deterministic failure always wins. **Absence proof** for every NOT_FOUND. |
| D Answer computation | `answer_agent.py` | **Qty:** the existing adjudicate → VLM investigate → calc → validate nodes. **Scope/Remarks:** one structured call that must cite evidence handles. **Rate/Amount/Contingency:** only from flagged commercial sources. Rate in Words and Total = Qty × Rate are derived (CALCULATED). |
| E Validation / writer | `validators.py`, `writer.py` | Checks units (a "Weight" unit must say kg or t), whole counts, Indian-numbering words (both directions), amount rounding, contingency basis, the commercial gate, evidence-id validity and item identity. Persists one transaction per row. The xlsx export is the existing format-preserving path. |
| Graph / state | `graph.py`, `state.py` | `RowState`, routing, budgets, and the PostgresSaver checkpoint (thread `run_id:boq_item_id`). A killed run resumes a row at its last finished node. |
| Metrics | `metrics/custom.py`, `metrics/ragas_adapter.py`, `metrics/report.py` | Spec §12 metrics and RAGAS 0.4. `ragas_adapter` is the only module that imports ragas. |
| Benchmark | `benchmark.py` | Offline optimisation loop with gated promotion and rollback (spec §13). |

### Field statuses

| Agent status | Stored answer status | Meaning |
|---|---|---|
| FOUND | `supported` | value read from cited evidence that names the item |
| CALCULATED | `calculated` | derived by a validated calculation (words, amount) |
| NOT_FOUND | `not_found` + `absence_proof` | searched and not stated. The proof lists the queries, workers, coverage and the absence probe |
| AMBIGUOUS / NEEDS_REVIEW | `needs_review` | evidence unclear, or a loop budget ran out with objections still open |
| CONFLICTING | `conflict` | sources disagree |
| NOT_APPLICABLE | applicability `not_applicable` (no answer) | the field does not apply to the row, with the reason |

A blank cell without a valid absence proof counts as **not** a correct abstention in the metrics.

### Query plan example (live workbook, row 3.1 `1C X 630 sq.mm., 33 kV (E), A2XFY`, parent `HV POWER CABLE`)

```
Q1  exact,semantic   HV POWER CABLE 1C X 630 SQ.MM 33 KV A2XFY
Q2  semantic,table   HV POWER CABLE 1C X 630 SQ.MM 33 KV A2XFY armoured cable specification ...
Q3  table,semantic   HV POWER CABLE 1C X 630 SQ.MM 33 KV A2XFY cable schedule ...
Q4  semantic         HV POWER CABLE scope of supply including accessories hardware exclusions
Q5  visual           HV POWER CABLE 1C X 630 SQ.MM 33 KV A2XFY cable layout single line ...
Q6  parent           ... HV POWER CABLE (parent section scope)
Q7  tag_ref          HV POWER CABLE 1C X 630 SQ.MM 33 KV A2XFY drawing schedule reference
Q8  commercial       HV POWER CABLE 1C X 630 SQ.MM 33 KV A2XFY unit rate price amount
Q9  commercial       HV POWER CABLE contingency pricing basis commercial notes
Q10 semantic         HV POWER CABLE 1C X 630 SQ.MM 33 KV A2XFY note exclusion clarification
```

Section profiles (LCS, earthing, power cable, gland, lug, termination, trefoil, fire block, tray, street lighting,
lighting fixture, socket/switch, junction box, distribution board, tools, safety/statutory) add search vocabulary
only. They never add a value.

## Operating it

```bash
# 1. mark the sheet for the row-level agent (starts from the approved schema)
uv run eidos copilot-approve WB --workflow boq_agent --actor NAME
uv run eidos copilot-normalize WB

# 2. (only when a priced source exists) approve commercial documents - rates/amounts come ONLY from these
uv run eidos copilot-commercial-source VERSION_ID --actor NAME      # --off to remove

# 3. fill (row by row for boq_agent sheets); --force re-answers cells answered before
uv run eidos copilot-run WB --wait [--force] [--no-critic] [--workflow cell]

# 4. export the filled copy (format preserving) and evaluate against a key
uv run eidos copilot-export WB --draft
uv run eidos copilot-eval WB --key docs/Accuracy-Enrich/keys/electrical_key.csv --metrics boq \
    [--split dev|heldout] [--no-ragas] --out report.md --json report.json

# 5. offline optimisation round (writes no answers; candidate rulesets staged INACTIVE)
uv run eidos copilot-boq-bench WB --key docs/Accuracy-Enrich/keys/electrical_key.csv [--patch patch.yaml] \
    [--limit N] --out bench.md
#    the dev baseline runs twice: a gain must exceed the spread of the two runs (model variance), flips are listed;
#    a ruleset missing from the DB is seeded (v1 = code defaults) before the candidate is staged
uv run eidos copilot-boq-promote BENCH_ID --approve-by NAME   # refused unless the round passed AND the key is verified
uv run eidos copilot-boq-rollback [BENCH_ID]                 # re-activate the versions active before the promotion
```

### Models

| Role | Provider | Used for |
|---|---|---|
| reasoning | `default_llm` (`EIDOS_LLM_*`) | query refinement, text fields, commercial extraction, adjudication |
| vision | `default_vlm` (`EIDOS_VLM_*`) | drawing / page-image investigation of Qty |
| critic, RAGAS judge | `verifier_llm` (`EIDOS_VERIFIER_*`) | independent check. **If it is not configured, the critic and RAGAS fall back to `default_llm`**, with a warning in the log and in the evaluation report (a less independent judge). An Anthropic verifier needs the `anthropic` package for RAGAS. |

### Configuration (versioned rulesets; seed `config/seed/copilot/boq_agent.yaml`)

| Ruleset | Contents |
|---|---|
| `copilot_boq_agent` | Fields and header patterns, field dependencies (qty, rate → amount; rate → words; amount → contingency), query counts, per-row budgets (queries 14, retrieval rounds 2, recomputes per field 2, LLM calls 16, VLM calls 2, 420 s), retrieval, coverage, critic, absence probe, checkpointing |
| `copilot_boq_queries_electrical` | Q1–Q10 templates (fields served, workers), worker channels, section profiles, spec-token patterns, unit words |
| `copilot_boq_validation_electrical` | Ambiguous units, words (Rupees/Paise/Only), amount tolerance, contingency bases, identity strictness, commercial gate, text length |
| `copilot_commercial_sources` | Approved commercial document versions (alongside the per-version flag) |

Edit a ruleset in Admin to create a new version, or use the benchmark (staged inactive, promoted with approval).
The code holds the same defaults, and `tests/copilot_boq_agent/test_boq_seed.py` checks that the seed and the code
agree.

## Tests

`uv run pytest -q tests/copilot_boq_agent` (49 tests, own database `eidos_test_cop_boq`, no model endpoint called):

| Area | Tests cover |
|---|---|
| Validators | Indian-words round trip, amount rounding, units incl. Weight, voltage-grade identity |
| Rows and plan | Row resolution and parents, query plans (count, dedupe, N/A reasons, model refinement) |
| Workers and bundle | Workers, bundle merge |
| Seed | Seed/code agreement |
| End to end | Cable row, commercial with and without a flagged source, critic loop, unit recompute, Weight row, no evidence → proof, failure path, kill and resume from the checkpoint |
| Runner | Runner branch |
| Metrics | Metrics and report, RAGAS "not computed" reasons |
| Benchmark | Dry runs, staging, the gate and its noise band, seeding before staging, promotion refused on an unverified key or a non-candidate version, promotion and rollback |
