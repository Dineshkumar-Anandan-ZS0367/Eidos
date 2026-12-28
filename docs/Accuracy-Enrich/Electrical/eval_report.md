# Electrical BOQ agent: evaluation report (2026-12-08)

> **Provisional.** The answer key (`docs/Accuracy-Enrich/keys/electrical_key.csv`) is a Claude draft and **no row is
> verified by an engineer** ([key README](../keys/electrical_key_README.md)). These numbers are not evidence for or
> against the 60–80% target. No target is claimed.

## What was run

| | |
|---|---|
| Workbook | `Electrical BOQ_MTO.xlsx` / `Sheet1` (`a78112be…`), approved with `--workflow boq_agent` |
| Evidence | Afcon pack `38ef30e8…` (10,706 pages) |
| Rows | the 52 key rows (25 audited rows + 2 sampled rows per section profile), all 7 fields, 364 cells |
| Runs | **Fill run `8be2b58f`:** 52 rows, 364 cells, 0 failed, about 9 min at concurrency 4. **Re-run `1703c94d`:** the 19 cells hit by the two defects fixed afterwards: 18 text-field replies without JSON (fixed by a JSON-only retry) and 1 Qty "conflict" with no sourced values, now NOT_FOUND |
| Models | **Reasoning and adjudication:** `default_llm` (`radon`, OpenAI-compatible endpoint). **Vision:** `default_vlm`. **Retrieval:** ColQwen visual and FastEmbed text. **Critic and RAGAS judge:** `verifier_llm` is **not configured**, so both fell back to `default_llm`. That is the same model family as the answerer, so it is not an independent judge. |
| Config | Code defaults, identical to seed v1 of the four `copilot_boq_*` rulesets. The live DB was seeded after the run. |

## Results on the key (261 key cells: 5 `value`, 256 `not_in_evidence`)

Answerable-cell accuracy and abstention are reported separately. A blank cell counts as a correct abstention **only**
with a valid absence proof.

| Metric | All (261) | Dev (181) | Held-out (80) |
|---|---|---|---|
| Answerable-cell accuracy (key `value` cells) | **0 / 5 = 0%** | 0 / 3 | 0 / 2 |
| Abstention correctness (blank + NOT_FOUND + valid proof) | **256 / 256 = 100%** | 100% | 100% |
| Abstained without proof | 0% | 0% | 0% |
| Unsupported values (a value where the key has none) | **0%** | 0% | 0% |
| NOT_FOUND precision / recall | 98.1% / 100% | 98.3% / 100% | 97.5% / 100% |
| Evidence coverage of value cells (usable evidence in the bundle) | 100% (5/5) | | |
| Attribution / calculation / retry success / worker selection | n/a (no correct value cell to measure) | | |
| Review rate (key cells) | 0% | | |
| Query-plan completeness (5–10 queries, a reason for every skipped category) | 100% (52/52 rows) | | |

### By field (key cells)

| Field | Key cells | Result |
|---|---|---|
| Qty (D) | 52 (4 value) | 48/48 abstentions correct with a proof. **0/4 values found.** |
| Unit Rate / Rate in Words / Total / Contingency (G–J) | 208 | 208/208 NOT_FOUND, each with a `no_commercial_source` proof. No priced schedule exists in the pack and no version is flagged as a commercial source. |
| Remarks (K) | 1 (value) | missed (see below) |
| Scope of Supply (E) | not keyed | Needs engineer judgement (see below) |

By section, every one of the 16 section profiles has 100% abstention correctness and 0% unsupported. The 5 missed
values fall in:
- distribution_board
- earthing
- lcs
- power_cable
- safety_statutory

### All 364 cells of the 52 rows (including fields not in the key)

| Field | FOUND | CALCULATED | NOT_FOUND (valid proof) | NEEDS_REVIEW | CONFLICTING |
|---|---|---|---|---|---|
| Qty | 0 | 0 | 52 | 0 | 0 |
| Scope of Supply | 0 | 0 | 29 | 22 | 1 |
| Remarks | 0 | 0 | 52 | 0 | 0 |
| Unit Rate, Rate in Words, Total Amount, Contingency | 0 | 0 | 4 × 52 | 0 | 0 |

- **Proofs:** all 341 NOT_FOUND cells carry a valid proof. 208 are `no_commercial_source`. 133 are `searched`: the
  queries, categories, retrieval rounds, bundle coverage and (for Qty) the absence probe.
- **The 22 NEEDS_REVIEW Scope cells are drafts.** They are paraphrases of specification clauses that cite evidence
  handles. The answer model marked them AMBIGUOUS itself, mostly because the specification describes the item
  family rather than the row's size or variant. They stay for an engineer and are not filled as FOUND.
- **The critic never ran.** It reviews only FOUND/CALCULATED fields, and no field reached those statuses on this pack.
  It is covered by the mocked e2e tests, not by this live run.

## Why the 5 key values were missed

| Cell | Key value (basis) | What the agent saw |
|---|---|---|
| D16 LCP for air compressor | 1 (audit assumption: one package → one LCP) | Bundle 18 items naming LCS/LCP. No printed count; the probe found no candidate. The key value is an inference, not a printed fact. |
| D24 additional earth pits for tanks | 108 (derived: std 7-51-0108 Table A × tank connections) | Bundle 26 items naming earth pits. No count. The derivation needs a multi-document design rule the agent does not run. |
| D272 normal LDB | 1 (design basis p8392 "LDB at each substation") | p8392 **was retrieved** ("Centralised with LDB: Yes"). The agent does not turn "Yes" into a count of 1. That is a deliberate no-invention behaviour; an engineer may accept the rule. |
| D305 illuminated SLD board | 1 (SOW p2155/p2162) | SOW pages **not retrieved**. |
| K45 33 kV cable remarks | "33 kV incomer; battery limit" (SOW p2162 exclusion 2.1) | p2162 **not retrieved** with the size-specific Q10 query. A generic "{item} scope of work exclusions" query does reach p2162 (probe), but in the benchmark round below the remark was still not written. |

The pack itself states **no** electrical quantity (audit: no cable schedules, layouts or MTOs; [electrical.md](../../boq_audit/electrical.md)).
All 5 key values are derived or assumed, so this key cannot measure direct-extraction accuracy.

## RAGAS (judge: `default_llm` fallback, not independent)

RAGAS 0.4.4 (collections API) ran over 261 samples. Each sample has:
- **user_input:** the row description and field;
- **response:** the agent's value, or "NOT_FOUND: the documents do not state this value";
- **reference:** the key value, or "The value is not stated in the documents";
- **retrieved_contexts:** the cited evidence of the answer.

The run took 40 min at concurrency 12. A few judge calls failed on connection errors and were skipped per sample.

| Metric | Value | n | Note |
|---|---|---|---|
| answer_accuracy | 0.981 | 261 | |
| answer_correctness (factual part only, weights [1, 0]: no RAGAS embedding model) | 0.981 | 257 | 4 skipped |
| factual_correctness | 0.981 | 231 | 30 skipped (judge failures / no claims) |
| context_precision, context_recall, context_entity_recall, noise_sensitivity | not computed | 0 / 5 | Need retrieved contexts. No answer cited evidence (every key cell was an abstention or a miss) |
| faithfulness, response_groundedness | not computed | 0 / 261 | Same reason |
| response_relevancy | not computed | | Needs an embedding model for RAGAS (not configured) |
| multimodal_faithfulness / multimodal_relevance | not computed | | Page images are not passed to the judge (the run stores image references) |
| tool_call_accuracy / agent_goal_accuracy | not computed | | The graph calls retrieval directly and keeps no tool-call or multi-turn message trace |

**How to read this.** 256 of the 261 references are "not stated". So the ~0.98 answer scores mostly measure the
judge's agreement that an abstention matches a "not stated" reference, and the misses on the 5 value cells pull
them down slightly. They do **not** show extraction quality. The judge is the same model family as the answerer (no
`verifier_llm`).

## Cost per description (52 rows)

| | Mean | Max |
|---|---|---|
| Queries (planned + targeted) | 10.3 | 11 |
| LLM calls | 3.8 | 6 |
| VLM calls | 2 | 2 |
| Critic calls | 0 | 0 |
| Tokens | 8,954 | 17,070 |
| Seconds | 40.2 | 75.9 |

## Benchmark round (offline optimisation loop)

**Round `bd92b3b22edd`.** Candidate: Q10 "{item} {spec} note exclusion clarification" → "{item} scope of work
exclusions clarification", aimed at the K45 retrieval gap.
- **Dev:** abstention correctness 98.3% → 99.4%, abstained-without-proof 1.1% → 0%. Answerable accuracy unchanged
  (K45 still missed).
- **Held-out:** no change.

The gate of that version **passed, but the gain was model variance.** The changed cells were two dev Qty cells,
D249 and D274. They were CONFLICTING (no proof) in the baseline run and NOT_FOUND with a proof in the candidate run.
Q10 serves Remarks only, so the patch cannot have changed a Qty answer. The gate now runs the dev baseline **twice**.
A gain must exceed the spread of the two runs, and the cells that flip are listed.

The candidate was **withdrawn**, with an audit record. Promotion was blocked in any case because the key is
unverified. The same variance appears elsewhere:
- **D241** (street-light poles) gave Qty 27 as NEEDS_REVIEW in both bench runs. That is an unsupported value against
  the key, giving a dev unsupported rate of 0.56%. The fill run gave NOT_FOUND. The row is worth an engineer's look.
- **The dev baseline** abstention correctness was 98.3% (2 CONFLICTING Qty cells), against 100% in the fill run.

Single-cell outcomes are not stable from run to run on this pack.

Raw results: [eval_run_2026-12-08.json](eval_run_2026-12-08.json) (every judged cell, metrics, RAGAS), [bench_bd92b3b22edd.md](bench_bd92b3b22edd.md).

## Remaining failures and next improvements

1. **Verify the key** (engineer). Until then nothing can be promoted and no accuracy figure is meaningful.
2. **Retrieval of SOW and exclusion pages** for item rows (D305, K45). A section-level SOW query category, not tied
   to size tokens, should go through `copilot-boq-bench` once the key is verified.
3. **Design-rule quantities** (D24, D272). Counts derived from standards and design basis ("one LDB per
   substation", pits per tank connection) need an explicit, engineer-approved rule set. They must not be inferred
   by the model.
4. **Scope of Supply drafts.** Decide the target wording per section (engineer). Then key E for a sample and
   measure.
5. **Independent judge.** Configure `EIDOS_VERIFIER_*` (another model family) for the critic and RAGAS. Run-to-run
   variance on single cells is visible, so repeat runs or majority voting on Qty adjudication is worth testing.
6. **Commercial columns.** These can only be filled when a priced schedule is added and flagged with
   `eidos copilot-commercial-source`.
