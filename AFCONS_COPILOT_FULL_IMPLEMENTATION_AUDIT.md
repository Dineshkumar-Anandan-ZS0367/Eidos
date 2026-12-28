# Afcons EIDOS Copilot: Full Implementation Audit for Evidence-Backed Cell Coverage

**Date:** 2026-12-06. **Type:** read-only audit. No application code, configuration or data was changed to produce it.

**Scope:**
- the live system in `Eidos/` (code in `src/eidos/copilot/**`, `src/eidos/api/routers/copilot.py`, `frontend/src/lib/api/copilot.ts`, rulesets in `config/seed/copilot/*.yaml`);
- the live Postgres database (read-only SELECTs, sessions set to read-only);
- the Qdrant collections (collection-info GETs only).

**Tender pack:** document version `38ef30e8-9839-44bf-90df-b5f2e2d86748` (10,706 pages).

**Workbooks:**

| Workbook | ID |
|---|---|
| Instrumentation | `1e1466ca-…` |
| Civil | `3d33dfdb-…` |
| Electrical | `a78112be-…` |
| Piping | `4b204bb5-…` |
| Tank | `31931d60-…` |

**Method:**
- Five auditors read the code and data in parallel, one per area.
- The lead auditor re-checked the load-bearing claims directly in code. Re-checked lines:
  - `investigate.py:253-260`
  - `graph.py:903-917,920-927`
  - `runner.py:597-614`
  - `evaluation.py:395-410`
  - `writeback.py:362-382`
  - `answers.py:245`
  - `planner.py:550-551`
- Existing synthetic tests were run and pass. These are the 9 write-back and xlsx-patch tests and 224 query, orchestrator, compute, take-off, P&ID, census, calc and answers tests. Each uses its own test database.
- `copilot-eval` was re-run read-only, writing to scratch files only.

**Labels used in every section:**
- **[V]** Verified implementation
- **[OF]** Observed failure
- **[LC]** Likely cause
- **[MI]** Missing implementation
- **[RC]** Recommended change

**Disclosure:** code in `src/eidos/copilot/pid_takeoff.py` was modified earlier on 2026-12-06 in this working session (P&ID take-off improvements, ruleset `copilot_pid_takeoff` v5). The audit describes the code as it stood after those changes.

---

## 1. Executive Summary

**The 60–80% goal cannot be measured with the data available today. On the evidence the audit could verify, 60% of all 7,747 cells is out of reach for this tender pack, whatever the code does.**

The denominators are verified:
- 7,747 target cells: Instrumentation 462, Civil 6,289, Electrical 239, Piping 692, Tank 65.
- 89 cells hold a value: 42 supported or calculated, 47 needs_review or conflict. That is **1.1% fill**.
- **4,503 cells were executed.**
- 3,159 Civil cells were never run: 2,269 judged not applicable and 890 left as "review".
- 49 cells were kept because they already held a value.
- About 683 cells were never created, because rows without a unit are dropped before the queue (§4).

**The answer keys show how many cells this pack can answer at all.** Each key was prepared independently of Eidos from the raw PDF. None of the four keys contains contractor values. On the 1,165 key-checked cells, only **85 have a value derivable from the pack:**

| Domain | Key cells | Values in pack | Why the rest is empty (as the key records it) |
|---|---|---|---|
| Piping | 692 | 24 non-zero, 8 zero, 38 contractor values already in the sheet | 618 need isometrics or GA drawings: fittings, bolts, gaskets, flanged joints and pipe lengths |
| Instrumentation | 381 | 34 | 336: whole sections absent from the pack |
| Tank | 49 | 14 (11 of them hand calculations) | 35 not in the pack |
| Civil | 43 (0.7% of Civil) | 13 | the rest not in evidence or not applicable |

**Electrical:** an 8-cell deep dive found no quantity source for any of the cells. The pack's electrical drawings are standard installation drawings only, and the Scope of Work lists the cable schedule as a contractor deliverable (§10).

**An upper bound, even in the best case:**
- Outside Civil, about 116 cells of 1,458 are answerable from the pack (≈8%).
- Civil has 6,289 cells. Even if every Civil cell not judged not applicable (4,020) were answerable and answered, the total would be about 4,136 of 7,747, or **≈53%**.
- So 60–80% of *all* cells needs either documents the pack does not contain or estimated (non-evidence) values.

**The right target is coverage of answerable cells, which must first be measured** (§9, §12 P0-1).

**Where the system is genuinely weak** (ranked by cells affected):

1. **Execution coverage [V][OF].**
   - 50% of Civil never ran.
   - The 890 "review" cells sit in a state nothing ever resolves: the agent does not revisit them, and there is no bulk override (`applicability.run_agent:398`, `override:495`).
   - The 2,269 not-applicable decisions rest on the location name alone, with no evidence check.
   - Tank's current answers come from a 2026-12-04 run on the previous model and pipeline.
2. **Missing routes where the pack *does* contain the data [V].**
   - **Civil sanitary fixtures:** they are drawn untagged on the location plans (pp. 3255–3259). `takeoff.py` counts only legend-tagged symbols.
   - **Tank:** shell dimensions are on ET p.3233 and roof weights on pp. 5131–5133, but neither was retrieved or used.
   - **Instrumentation census:** device-class mapping errors (LAHH not counted as a switch; FV control valves counted as on-off valves).
3. **Retrieval losses that would hide quantities in packs that contain them [V][OF].**
   - Numbers are removed from query subjects (`planner.py:551`), so "1C×630 sq.mm 33 kV" becomes "SQ MM KV".
   - The doc_number stage crowds out every other result: 230 of 343 Electrical queries that ran it returned nothing else.
   - 15,923 numeric fragments are not embedded.
   - The adjudicator sees at most 24 items × 500 characters.
4. **Wrong values written or accepted [OF].**
   - Vision-model (VLM) candidates bypass every adjudication guard (`investigate.py:251-262`). Both VLM-valued answers are wrong ("106 m" from "ASTM A106"; "2" from "SA 2½").
   - Whole-tank weights were written into Tank component rows.
   - A per-location minimum from the PLC spec was written as an Electrical BOQ quantity.
   - P&ID review notes do not force review.
5. **The system cannot show why a cell is empty [MI].**
   - Nothing proves "source absent".
   - Retrieval stage traces are not persisted.
   - For not-found answers the examined evidence is not persisted: Electrical has 8 evidence rows for 239 cells.
   - The headline evaluator accuracy (94–98%) counts correct blanks as correct. On value cells only, the result is Instrumentation 74%, Piping 62.5% (87.5% if the key's "0 = none drawn" cells count), Civil 15%, Tank 0%.

**Most likely reason the system fills so few cells:**
- Mainly, most target cells have no stated, countable or derivable quantity in this tender pack. The pack is front-end: P&IDs, specifications, standards and plot plans, with no isometrics, layouts, cable schedules or MTOs.
- Secondly, half of Civil was never executed.
- Thirdly, the few places where the pack *does* hold the data (Civil fixture plans, Tank ET dimensions and roof weights, some instrument classes) lack a working route.

**The first three actions that raise evidence-backed coverage fastest without adding unsupported values:**

1. **Run every cell and account for every cell.** Execute the 890 Civil review cells. Re-check the 2,269 not-applicable decisions against the location's drawings instead of its name. Re-run Tank on the current pipeline. Record the about 683 dropped unitless-row cells as `excluded` with a reason. (Operational, plus a small code change in `applicability.py` / `runner.py`.)
2. **Add the routes for data the pack demonstrably contains:**
   - an untagged-fixture symbol take-off on Civil location plans;
   - Tank weight rows built from ET p.3233 dimensions through `compute`, with roof weights from pp. 5131–5133, and whole-tank totals rejected for component rows;
   - fixes to the Instrumentation census device mapping.
3. **Make absence provable and stop evidence loss:**
   - keep size and rating tokens in queries;
   - cap doc_number slots;
   - persist the retrieval trace and examined evidence;
   - add an exhaustive "absence probe".

   This is also what produces the measured denominator of answerable cells. **At the same time**, close the precision holes so coverage does not rise at the cost of correctness: route VLM candidates through `validate_candidates`, and make P&ID review notes and assumed units force review.

---

## 2. Verified Architecture

**Entry points [V]**
- FastAPI: `api/app.py:51` loads `eidos.api.routers.copilot` as an optional router. `routers/copilot.py:21` sets the prefix `/api/copilot` and covers runs, answers (approve, correct, reject, bulk), export (`:253` POST, `:263` GET), spec-check, viewer, cells, diagnosis, review and report. `:421-427` mounts `copilot/api_workbook.py` (upload `:78`, profile `:136`, propose `:173`, approve `:201`, normalize `:230`, applicability `:275/:284/:295`) and `copilot/api_query.py` (plan, retrieve and adjudicate one requirement, plus cache lookups).
- CLI: `copilot/commands.py:81 register()` defines `copilot-upload/profile/propose/approve/normalize/run/status/export/report/spec-*/pid-index/eval`. It also defines the hidden `copilot-run-worker` (`:313`). `copilot-run --wait` uses `launch="inline"`, and runs without `--wait` use `"process"`.
- Frontend: `frontend/src/lib/api/copilot.ts` (`P='/api/copilot'`) has `startCopilotRun` `:606`, `exportWorkbook` `:751` (POST `{approved_only}`), `getCellDiagnosis` `:1306` and the related calls. Pages are `src/routes/copilot/+page.svelte` and `[id]/+page.svelte`. The tabs live in `src/lib/components/copilot/*Tab.svelte`.

**Orchestration [V]**: `runner.py`
- `start_run` (`:311`) allows only one open run per workbook. It refuses a workbook with no requirements or no `version_ids`, inserts a `copilot_runs` row (`state=queued`) and calls `_launch` (`:348`) in process, thread or inline mode.
- `worker_main` (`:617`) calls `claim` (attempt-guarded), starts a heartbeat thread (`:652`, which UPDATEs `copilot_runs.progress`), builds the work list with `_todo` (`:581`) and runs it on a `ThreadPoolExecutor(max_workers=effective_concurrency)` (`:724`). Concurrency is capped by the provider's `max_concurrency` and by 64.
- `checkpoint()` runs before every submit and handles pause and kill. `_dependency_passes` (`:746`) handles deferred computed cells. `finish_run` (`:558`) records the end state. Events go to `copilot_run_events`.

**Per-requirement graph [V]**: `graph.py:build_graph` (`:861`) is a LangGraph `StateGraph` with 19 nodes. It is invoked without a checkpointer.
- `_guard` (`:195`) wraps plan, retrieve, orchestrate, cache, adjudicate, sufficiency, follow_up, investigate, compute and validate. An exception becomes `state.error`, the router sends it to `fail`, and `fail` goes to `persist`.
- census, compute_plan, compute_fill and compute_gap catch their own exceptions and continue the flow.
- `_staged` (`:847`) tags every node with a usage stage through `budget.stage`, which writes to `usage_events` (`usage/__init__.py:139 record`).

**Persistence [V]**
- `answers.persist` (`:216`) supersedes the previous answer, inserts `copilot_answers` and `copilot_answer_evidence` (with `provenance.evidence_details`) and sets `requirement.status` (`:245`). It then calls `provenance.upsert` (`:470`), which writes `copilot_cell_provenance` (a versioned history) in the same transaction.

**Caches [V]**
- Plan cache: `copilot_query_plan_cache` (`caches.get_plan/put_plan`).
- Retrieval cache: `copilot_retrieval_cache`. Its key combines the plan hash and the corpus snapshot.
- Answer cache: `copilot_answers.answer_key`. `answers.answer_key` (`:157`) hashes the requirement content, plan key, retrieval key, evidence fingerprint, unit and calc/validation policy versions, plus a profile hash.
- Every cache read and write is best effort: on failure it logs and treats the lookup as a miss.

**Config [V]**
- Rulesets are read from the DB table `ConfigRuleSet`. The latest active version wins (`caches.ruleset_rules` `:130`, `calc.load_policy` `:142` with a 5 s TTL).
- Prompts are read through `eidos.registry.get_prompt`, with a code fallback (for example `applicability._prompt` `:258`).
- The YAML-to-DB seeding path was **not verified**. The DB holds several active versions per key (for example `copilot_compute_policy` v1–v6, all `active=t`).

```mermaid
flowchart TD
  FE[frontend lib/api/copilot.ts] -->|/api/copilot| R[api/routers/copilot.py]
  CLI[commands.py copilot-*] --> RUN
  R --> AW[api_workbook.py] & AQ[api_query.py]
  AW --> P[workbook/parser.store_workbook / parse_workbook]
  AW --> PR[workbook/profiler.profile_workbook]
  AW --> SA[workbook/schema_agent.propose_schema / approve_schema]
  AW --> NZ[requirements.normalize -> build_requirements]
  NZ --> AP[applicability.decide / mark_ambiguous]
  AW --> AG[applicability.run_agent / override]
  R --> RUN[runner.start_run -> _launch -> worker_main]
  RUN --> TODO[runner._todo + graph.skip_reason]
  RUN --> G[graph.run_requirement_state -> build_graph.invoke]
  G --> PL[plan: planner.plan] --> RT[retrieve: retrieval.retrieve_detailed] & OR[orchestrate: orchestrator.execute]
  RT & OR --> CE[census: census.census_for / takeoff / pid_takeoff]
  CE --> CP[compute_plan: compute.plan_computation] --> CA[cache: answers.cached_answer]
  CA -->|hit| PS
  CA --> CF[compute_fill: compute.fill_variables] & AD[adjudicate: adjudication.adjudicate_detailed]
  CF -->|pending| DF[defer -> END]
  AD --> SU[sufficiency] --> FU[follow_up] --> AD
  AD & SU --> IV[investigate: investigate.investigate_detailed]
  IV & AD & SU --> GP[compute_gap] --> CF
  AD & IV & CF --> CO[compute: calc.compute + compute.apply_to_answer]
  CO --> VA[validate: validation.validate -> status.spec_status] --> PS[persist: answers.persist -> provenance.upsert]
  G -.error.-> FL[fail] --> PS
  R --> WB[writeback.export_detail] --> XP[xlsx_patch.patch_cells / add_sheet_parts]
  WB --> PV[provenance.traceability_rows]
```

## 3. End-to-End Cell Trace

These are actual Instrumentation cells (workbook `1e1466ca…`, run `fab16b20…`, `force=true`, `concurrency=16`, completed with 456 done, 6 skipped and 0 failed).
- **G6** "PRESSURE GAUGES… RT Area" (requirement `9f2d199d…`, applicability `extract`) ended `calculated`, basis `aggregated`, value `{"value":6,"unit":"nos"}`, confidence 0.68. It has 3 evidence rows, all `calc_input` / `census` with `page_id` and no region. Validation: `evidence_sufficient=true`, `quantity_valid=true`, `arithmetic_check=passed`, `location_valid` unknown, `spec_status=ANSWERED`, sufficiency `sufficient`.
- **G113** "65'' Large video screen…" (requirement `eebcac7a…`) ended `not_found`, value JSON `null`, with 1 evidence row (`rejected`, text, p.7729). Validation: `investigated=true`, sufficiency `missing` after 1 follow-up round, census `skipped: not a count of tagged items`, `spec_status=NEEDS_MORE_EVIDENCE`. Both carry the same validation keys (acceptance, arithmetic_check, calc, census, computed_status, confidence_factors, evidence_checks, orchestration, sufficiency, spec_status, run_id, …).

| Stage | file:function:line | Input → Output | Empty / error handling |
|---|---|---|---|
| Upload | `workbook/parser.py:store_workbook:297` → `parse_workbook:244` | bytes → `Workbook` row; the original is stored by sha256 | Non-.xlsx or unreadable files raise `ValueError`. Identical bytes return the existing row. Merged child cells and `None` cells are not recorded. |
| Profile | `workbook/profiler.py:profile_workbook:956` | snapshot → `WorkbookProfile(kind=profile)` | Deterministic. A missing workbook raises `LookupError`. |
| Schema | `workbook/schema_agent.py:propose_schema:333`, `approve_schema:445` | profile → proposal (template, then LLM, then deterministic fallback) → approved profile, `SheetProfile` rows, `HitlApproval` | A failed or rejected LLM proposal falls back silently to the deterministic proposal (`meta.fallback_reason`). Approval runs `validate_proposal` and raises `SchemaError`. |
| Normalise | `requirements.py:normalize:280` → `build_requirements:158` | approved schema + snapshot → `copilot_requirements` (one per item row × target column) | Sheets with `table_type` notes/ignore are dropped, as are non-item rows and merge-covered target cells (`:194,231`). A target that already holds a value is stored as `status=skipped_existing`, `writable=False` (`:251,258`). Rows no longer produced become `not_applicable` (`:336`). |
| Applicability | `applicability.py:decide:180` (deterministic), `mark_ambiguous:204`, `run_agent:366`, `decision_for:336` | requirement → `attributes._applicability.action` | An agent "no" below 0.6 confidence becomes `review`, and "unsure" becomes `review`. |
| Run select | `runner.py:_todo:581` | requirements filtered by `sheets` / `requirement_ids` → todo | `graph.skip_reason` (`:599`) drops the requirement. Reviewed answers, answers from this run, and requirements with `status=answered` (when the run is not forced) are counted as done and not rerun (`:607`). |
| Skip gate | `graph.py:skip_reason:920`, `_applicability_skip:903` | requirement → reason or None | Skips `skipped_existing` / `not_applicable` status, `writable=False`, no target cell, and any action outside `RUN_ACTIONS` (`:900`): keep, not_applicable and review. |
| plan | `graph.py:n_plan:212` → `planner.plan:1062` | requirement → `QueryPlan` (+orch_cfg) | Guarded: an exception goes to `fail`. |
| retrieve / orchestrate | `n_retrieve:230` → `retrieval.retrieve_detailed:605`; `n_orchestrate:287` → `orchestrator.execute:338` | plan → evidence + retrieval_key | Guarded. Empty evidence is allowed and the flow continues. |
| census | `n_census:302` → `census.census_for:1228`, `to_adjudication:1271`; `_plan_takeoff:342` | count rows → `census_adjudication` + one evidence item per tag | Exceptions are caught and stored in `state.census.error` (`:337`). A count of 0 returns None, so the requirement uses normal adjudication. |
| compute_plan | `n_compute_plan:363` → `compute.plan_computation:905` | → `compute{status:ready/invalid}` | Exceptions are swallowed with a warning (`:386`) and the computation is silently not planned. |
| cache | `n_cache:515` → `answers.cached_answer:267` | → hit routes straight to **persist** (`:768`) | Skipped when `force` is set, `use_answer_cache=false`, or the computation reads cells. |
| compute_fill | `n_compute_fill:395` → `compute.fill_variables:1400` | → calculated adjudication, `gaps`, or `pending_dependency` | Pending inputs route to `defer` and END without persisting (`:787`). Gaps route to adjudicate (fallback). Exceptions become a gap. |
| adjudicate | `n_adjudicate:543` → `adjudication.adjudicate_detailed:884` | evidence → `AdjudicationResult` + rejected evidence | When the LLM budget is exhausted, `_BudgetBlocked` (`:550`) is used and the model is never called. |
| sufficiency / follow_up | `n_sufficiency:576`, `n_follow_up:607` | → decision; up to `max_rounds=2` (`orchestrator.yaml:150`) | Stops on max_rounds, `budget exhausted` (`:593`) or "nothing new to ask". |
| investigate | `n_investigate:622` → `investigate.investigate_detailed:156` | VLM re-read | Runs when the result is insufficient and `max_vlm_calls_per_requirement > 0` and the VLM budget is not exhausted (`_after_adjudicate:803`). |
| compute_gap / gap_restore | `n_compute_gap:467`, `n_gap_restore:487` | nothing stated → one replan | On failure the original not-found result stands. On success the answer carries `review_required`, which forces needs_review, and is never cached (`:735`). |
| compute | `n_compute:649` → `calc.compute:382`; `compute.apply_to_answer:1508`, `reject_echo:1544` | adjudication → answer | No candidate gives `calc._not_found:376` (value None, basis not_found). |
| validate | `n_validate:703` → `validation.validate:218` | → checks, status, confidence | Status order (`:385-401`; confidence floor applied after, `:447-456`): error → needs_review; no value → conflict / needs_review / not_found; then conflict; failed checks or `review_required` → needs_review; otherwise `status_by_basis`, which drops to needs_review when confidence is below 0.4 (`results.yaml:68`). |
| fail | `n_fail:707` | error → needs_review answer with `validation.error` | Always persisted, so the requirement ends `failed`. |
| persist | `n_persist:726` → `answers.persist:216` → `provenance.upsert:470` | → `answer_id` | `requirement.status` becomes `answered` (including not_found) or `failed`. A DB exception is logged and the in-memory answer is set to needs_review (`:741-744`). |
| export | `writeback.export_detail:222` → `xlsx_patch.patch_cells:165` | current answers → filled copy | See the Excel section. |

### Silent skip and non-terminal points

1. **[V][OF] `review` applicability cells never run.** `graph.py:900,916` treats `review` as a skip, and `_todo` (`runner.py:599`) drops it before the graph, with no answer and no event. Data: Civil has **890** `review` cells (all agent decisions, rule `agent:*`) stuck in `status=pending` with 0 answers, and **2,269** `not_applicable` cells also pending. The Civil run of 2026-12-05 14:29 reported `skipped=3160`. `status.spec_status` shows `review` cells with no answer as `NEEDS_MORE_EVIDENCE` (`status.yaml:70`), which implies a search happened when none did. **[RC]** Show them as a distinct "awaiting applicability review" status, or run them by default.
2. **[V][MI] `validate_existing` is unreachable.** Any target with a value is stored as `skipped_existing` with `writable=False` (`requirements.py:251,258`). `skip_reason` checks status and writable *before* applicability (`graph.py:921-924`), so neither an engineer override nor the policy `existing_*_action: validate_existing` ever reaches the graph, even though `planner.py:518` has a branch for it.
3. **[V] Not-found cells are not retried by later runs.** `persist` marks not_found as `answered` (`answers.py:245`), and `_todo:607` skips `answered` unless `force` is set.
4. **[V] An answer-cache hit skips `validate`.** It goes straight from `n_cache` to persist (`graph.py:768`) and reuses the stored `computed_status` (`answers.py:282-295`). The policy version is part of the key, so a policy change does invalidate it.
5. **[V] Deferred computed cells can end without an answer.** `defer` ENDs with nothing persisted (`graph.py:885,952-953`). If the run is paused or killed during the dependency passes, the deferred cells stay unanswered with no event per cell. The run itself ends paused/killed and resumes later.
6. **[V] Swallowed failures in census and computation.** A census exception (`:337`) or a compute_plan exception (`:386`) only logs a warning. The answer records `validation.census.error`, but a compute_plan failure leaves no trace on the answer.
7. **[V][LC] A persist failure is counted as success.** `n_persist` (`:741`) returns a needs_review answer without setting `state.error`. `_account` (`runner.py:786`) then counts it as done with status needs_review and emits no `requirement_failed` event, but nothing is in the DB.
8. **[V] Budget exhaustion turns into normal-looking outcomes.** LLM exhaustion makes adjudication deterministic (`:550`), and sufficiency stops with `stopped: budget exhausted`. All budget limits default to `None` (unlimited) in `caches.COPILOT_DEFAULTS`, so this does not fire today.
9. **[V] Normalisation drops rows and cells.** Non-item rows, merge-covered targets and notes/ignore sheets never become requirements (`requirements.py:172,194,231`). `parser.hidden_rows/hidden_cols` are captured but never read anywhere else (grep), so hidden rows are treated like visible ones. The impact of this is **Unknown**.
10. **[V][OF] Stale answers on cells that later became not_applicable.** Piping has 36 `not_applicable` requirements that still hold current (non-superseded) `not_found` answers and `status=answered`. `spec_status` maps them to NOT_APPLICABLE, so the display is right, but the rows remain in the export's evidence list.
11. **[V] Historical errors, none current.** There are 29 `requirement_failed` events (`KeyError: 'adjudication'` at node `compute`), all dated 2026-12-04 01:31–02:11. No current answer has `validation.error`.
12. **[V] Not a risk: LangGraph recursion.** `invoke()` passes no `recursion_limit`. The installed langgraph 1.2.25 defaults to 10007, and the longest path is about 21 steps at `max_rounds=2`.

## 4. Target-Cell Accounting Audit

### Denominator (reproduced)

**Verified.** The 7,747 total reproduces exactly: 462 IN + 6,289 Civil + 239 EL + 692 Piping + 65 Tank. "89 with a value" also reproduces: 89 current answers whose `value` is a JSON object. Those 89 are 1 supported, 41 calculated, 24 needs_review and 23 conflict. Only 42 of them are supported or calculated.

**Verified.** For every sheet, requirements = item rows × target columns exactly (`count(distinct source_row) * count(distinct column) = count(*)`). No cell was dropped by merges: `target` row = `source_row` for all 7,747.

| Workbook | Total | keep (existing) | not_applicable | review (not run) | work | executed (current answer) | with value | supported | calculated | needs_review | conflict | not_found | never run |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Instrumentation | 462 | 6 | 0 | 0 | 456 | 456 | 48 | 1 | 29 | 20 | 5 | 401 | 6 (keep) |
| Civil | 6,289 | 1 | 2,269 | 890 | 3,129 | 3,129 | 13 | 0 | 2 | 237 | 51 | 2,839 | 3,160 |
| Electrical | 239 | 0 | 0 | 0 | 239 | 239 | 1 | 0 | 0 | 0 | 4 | 235 | 0 |
| Piping | 692 | 42 | 36 (HOLD) | 0 | 614 | 614 **+36 stale** | 25 | 0 | 10 | 1 | 23 | 580 (+36 NA) | 42 |
| Tank | 65 | 0 | 0 | 0 | 65 | 65 | 2 | 0 | 0 | 2 | 0 | 63 | 0 |
| **Total** | **7,747** | 49 | 2,305 | 890 | 4,503 | 4,539 | 89 | 1 | 41 | 260 | 83 | 4,118 (+36) | 3,208 |

All rows add up: keep + NA + review + work = total, and the status columns sum to work. No current answers carry `validation.error` (failed = 0), and no requirement has more than one non-superseded answer.

**Observed discrepancy (minor).** The reported Civil "2,270 not applicable" is 2,269 agent `not_applicable` in the DB. The extra 1 is the single existing-formula `keep` cell. The reported "890 review" is verified: all 890 are agent "unsure" decisions with mean confidence 0.72.

**Observed failure (labelling).** `copilot_requirements.status` does not reflect applicability. All 3,159 Civil NA and review cells have status `pending` (`requirement_counts` reports 3,159 pending). The 36 Piping HOLD cells have status `answered`. Any status-based dashboard overstates the outstanding work.

SQL (sanitised):
```sql
-- per workbook / action / requirement status / current-answer status
WITH cur AS (SELECT requirement_id, count(*) n, max(status) st,
               bool_or(value IS NOT NULL AND value::text <> 'null') hasv, bool_or(validation ? 'error') err
             FROM copilot_answers WHERE NOT superseded GROUP BY 1)
SELECT w.filename, coalesce(r.attributes->'_applicability'->>'action','<none>') action, r.status,
       coalesce(c.st,'<no answer>') ans_status, count(*), count(*) FILTER (WHERE c.hasv) with_value,
       count(*) FILTER (WHERE c.err) err, max(c.n) max_cur
FROM copilot_requirements r JOIN copilot_workbooks w ON w.id=r.workbook_id
LEFT JOIN cur c ON c.requirement_id=r.id GROUP BY 1,2,3,4;
-- rows x columns check against the approved schema
SELECT sheet_name, count(*), count(DISTINCT source_row), count(DISTINCT dimension->>'column')
FROM copilot_requirements GROUP BY workbook_id, sheet_name;
SELECT s->>'sheet_name', s->>'table_type', s->>'data_start_row', s->>'data_end_row',
  (SELECT count(*) FROM jsonb_array_elements(s->'columns') c
   WHERE (c->>'target')::bool AND c->>'role' IN ('dimension','quantity','revision_quantity'))
FROM copilot_workbook_profiles p, jsonb_array_elements(p.body->'sheets') s
WHERE p.kind='approved' AND p.status='approved';
```

### Enumeration logic

- Approved schemas live in `copilot_workbook_profiles` (`kind='approved', status='approved'`, body = `WorkbookSchemaProposal`). They are loaded by `workbook/schema_agent.py:approved_schema:563`. All 5 workbooks are on version 1, and every requirement points to that profile.
- `requirements.py:build_requirements:158-261`. Sheets with `table_type` notes/ignore are skipped (172), as are sheets without target columns (174-176). Rows come from `profiler.classify_rows` and only `is_item` rows are kept (193-195). One requirement is created per target column (221). A target covered by a merge anchored in another column is skipped (`continue`, 230-232). No such case exists in the DB. A target holding a value, formula or error gets `status=skipped_existing` and `writable=false` (234, 256-258). Applicability is attached per cell (`decide`, 241) and then `mark_ambiguous` runs per row (259).
- `workbook/profiler.py:classify_rows:157-296` decides which rows exist:
  - subtotal regex or `SUM(` rows are dropped (215, 220).
  - descriptions shorter than `description_min_chars` become notes (222).
  - sheets without value columns produce notes (231).
  - numbered rows without a unit become `note` + `numbered_without_unit` unless `include_unitless_items` is set (287).
- **Missing implementation.** `parser.py:280-281` collects `hidden_rows` and `hidden_cols`, but nothing in `src/eidos` reads them. Hidden rows and hidden target columns would be enumerated as normal work. The read-only pass found none in the 5 workbooks, so there is no current impact.
- `requirements.py:normalize:280-354` is an idempotent upsert keyed by `stable_id(workbook, sheet, target_cell)`. Progressed statuses are kept (328-333). Engineer decisions and unchanged-basis agent decisions survive (`merge_previous`, 317). Requirements no longer produced are set to `not_applicable` (335-339); there are 0 such stale rows today.
- **Likely risk (code only).** If a vertically merged target ever spans two item rows, both rows map to the same `target_cell` and therefore the same id. On first insert that gives a PK collision. Not observed.

### Applicability audit

- **Verified: the mechanism is mixed.**
  - A deterministic `decide` (`applicability.py:180-201`) runs, in order: column `applies_to=none`, then derived column, then existing value/formula/error, then remark scope regex (HOLD / DELETED, or narrowing), then the unit-kind based extract/calculate.
  - `mark_ambiguous` (204-222) flags location-matrix rows with ≥3 location work cells.
  - Only those cells go to the LLM agent `run_agent` (366-491): one call per row, cached in `copilot_query_plan_cache`.
  - The decision is stored at `attributes._applicability` = {action, reason, source, rule, confidence, basis, work_action}. Every one of the 7,747 cells has a decision with a reason and source.
- Active config: ruleset `copilot_applicability` v3 (`ambiguous_action: work`, `not_applicable_min_confidence: 0.6`, `agent_max_calls: 120`) and prompt `copilot_applicability_agent` v3.
- Breakdown by source:
  - Instrumentation, Electrical and Tank: all `rule:unit`.
  - Piping: `rule:unit` / `unit+remark:narrowed`, plus 36 `remark:hold` NA from remarks "HOLD", "HOLD (FF)" and "HOLD (OWS)". All 36 are correct per the sheet.
  - Civil: all agent-decided (109 rows: 101 General Civil + 8 GI). The split is 3,126 work, 2,269 NA (confidence 0.8–1.0, mean 0.93) and 890 review. Agent rule keys are `agent:<cache-key prefix>`, 81 distinct.
- **Observed.** 108 cache entries were written by model `radon` (05 Dec 14:15–14:25). One entry was written with `model: "client"`; it covers Civil row 103 (PVC doors: 44 NA, 14 extract, 3 review). `model: "client"` means a client object without `model_name` was passed (`_client`, 357-363), so the model behind those 61 decisions is **Unknown / Not Verified**.
- **Observed.** 3 Civil cells still have `rule=ambiguous_location, source=rule`: the agent did not return those columns. They ran as work.
- Top Civil NA reasons, with case variants merged: "foundation only" 311, "tank area" 138, "trench foundation" 52, "operating platform" 36, "pump area" 32, "foundation has no ceiling" 22, "foundation is concrete" 21, "cable trench / ground improvement / CRWS area" 16 each.
- Top review reasons: "depends on building presence" 76, "depends on building structure" 21, "foundation/road width differs" 16 and 14, "roads not typically on foundations" 15, "depends on base material" 14, "steel used for superstructure" 14.
- By heading:
  - NA is concentrated in Doors (745 of 1,098), Toilet Accessories (487 of 732), Flooring (362 of 549) and Plaster/Paint (125 of 183).
  - EARTHWORK, BACKFILLING, Reinforcement, Subgrade and Borrowed earth have 0 NA.
  - No Civil row is entirely excluded; 14 rows are fully work.

Sample of 12 NA cells (`ORDER BY md5(id)`):

| Cell | Item | Location | Reason | Judgement |
|---|---|---|---|---|
| M86 | 8–10 mm floor tiles | Instrument air compressor foundation | Foundation only | plausible |
| AI111 | Conference/Cabin chairs (parent "Doors") | Foam concentrate tank | Tank area | plausible; **parent heading wrong** |
| AK105 | MS gate | HVLR support foundation | Foundation only | plausible |
| P79 | Ceiling plaster | Parking shed | sheds are open | plausible |
| Z76 | External plaster | Crude water drain pumps | Pump location | plausible |
| BA77 | External paint | Manifold foundations | foundations only | plausible |
| N126 | Kitchen sink | Blending & static mixer area | process area | plausible |
| AV124 | Wash basin | CRWS-1 | CRWS area | plausible |
| AN72 | "in cement mortar 1:5 in superstructure…" (fragment) | OWS trench foundation | not superstructure | plausible; description is a continuation fragment |
| AF129 | Soap dispenser | Pipe crossovers | pipe crossovers | plausible |
| BK31 | "6 m wide" (road) | Fencing | not a road | plausible |
| M92 | Cavity floor | Instrument air compressor foundation | concrete | plausible |

Spot checks on structural items: 155 NA cells have excavation, PCC, RCC, reinforcement, backfill or shuttering in the description. Some of these are debatable, for example BJ136 drainage pipe at ROADS ("roads do not contain plumbing pipes") and BK54 M40 concrete at FENCING. **Likely cause:** the decisions rest only on the location name, with no drawings or evidence. Note that applicability is a pre-retrieval guess that removes 36% of Civil cells with no evidence check.

- **Missing implementation.**
  - `run_agent` re-asks only `source=rule` cells (398). An agent "review" is never revisited, and `merge_previous` keeps it while the basis is unchanged.
  - `override` (495) works on a single requirement; there is no bulk endpoint (`api_workbook.py:295`). The 890 review cells can only reach work through 890 individual overrides.
  - `run_agent` writes decisions without an audit `record()`; `override` does write one.

SQL:
```sql
SELECT regexp_replace(attributes->'_applicability'->>'reason','^not at [^:]*:? ?','') reason, count(*)
FROM copilot_requirements WHERE workbook_id=:civil AND attributes->'_applicability'->>'action'='not_applicable'
GROUP BY 1 ORDER BY 2 DESC LIMIT 20;
SELECT versions, count(*) FROM copilot_query_plan_cache WHERE key LIKE 'applicability:%' GROUP BY 1;
SELECT target->>'cell', description_raw, dimension->>'label', attributes->'_applicability'->>'reason'
FROM copilot_requirements WHERE workbook_id=:civil AND attributes->'_applicability'->>'action'='not_applicable'
ORDER BY md5(id::text) LIMIT 12;
```

### Run state, terminal status, resume

- **Verified selection.** `runner.py:_todo:581-614` selects all requirements of the workbook, optionally filtered by `sheets` / `requirement_ids`. It drops anything where `graph.skip_reason` is true (599): status skipped_existing or not_applicable, not writable, no target cell, or an applicability action outside extract/calculate/validate_existing (`graph.py:_applicability_skip:903`). A current answer is kept when it is reviewed, already answered in this run, or answered without error and `force` is off (604-607). Errored answers are always redone.
- **Persistence.** `answers.persist:216-248` supersedes the previous answer, inserts the new one and sets `requirement.status` to answered/failed in one transaction. A run_id is stamped in `validation`.
- **Failure paths.** A graph exception becomes `n_fail`, which persists a needs_review answer with `validation.error` (`graph.py:707`). A worker exception sets the run to `failed` (`runner.py:738`). On pause or kill, in-flight futures finish, then the run moves to paused or killed. Resume increments the attempt and re-plans via `_todo`; `answered_here` prevents duplicates.
- **Verified in DB.**
  - Runs: 30 completed, 5 killed (all on Instrumentation, 04 Dec), 0 failed, 0 open.
  - For every run, `progress.done` equals the number of answers stamped with that run_id, which equals the number of distinct requirements. Nothing was lost or duplicated.
  - The 29 `requirement_failed` events come from the killed IN runs; those answers were superseded by later forced runs.
  - Civil run 6c336750: 3,129 done and 3,160 skipped (2,269 + 890 + 1), which matches the table.
- **Likely risk (code only).** `n_persist` (`graph.py:726-744`) catches a DB error and returns an answer with `answer_id=None`, but it leaves `state.error` unset. `_account` (786) then counts the cell as done (needs_review), not failed, while nothing was stored. Not observed (counts match).
- **Observed.** `worker_main` ignores what `_dependency_passes` returns (727). The last pass runs with `defer_dependencies=False`, which turns pending inputs into gaps, so the cells do terminate in practice. Two `dependency_final` events were recorded.
- **Missing implementation.** `progress.done` counts carried-over answers as done, and per-cell skip reasons are kept only as a count.

```sql
WITH st AS (SELECT validation->>'run_id' rid, count(*) n, count(DISTINCT requirement_id) nreq
            FROM copilot_answers WHERE validation ? 'run_id' GROUP BY 1)
SELECT r.id, r.state, r.options->>'force', r.progress->>'total', r.progress->>'done', r.progress->>'failed',
       r.progress->>'skipped', st.n, st.nreq
FROM copilot_runs r LEFT JOIN st ON st.rid = r.id::text ORDER BY r.workbook_id, r.created_at;
```

### Silent omissions found

1. **Observed failure: 36 stale Piping HOLD answers.**
   - These cells were answered (`not_found`) by run eaafaa12 on 04 Dec 11:56–12:27, before applicability v3 existed (16:17). They were re-normalised to `not_applicable` at 16:22.
   - `normalize` kept status `answered` (333). The forced run 66becbc7 then skipped them (78 skipped = 42 + 36), so the stale answers remain current with nothing flagging them.
   - **Recommended change:** when a cell turns not_applicable, supersede its current answer or mark it stale, and set the requirement status from applicability.
2. **Observed: numbered rows without a unit are dropped before the queue.**
   - Civil General Civil: 11 rows × 61 columns = 671 cells. These are road-section layers a–g at rows 22–28 (e.g. "500MM THK GRANULAR BLANKET"), plus rows 41–43 and 49 (open-graded premix, PVC weep-hole pipe, stone pitching, dry rubble soling).
   - Instrumentation: 5 rows × 2 = 10 cells (e.g. "Trays of 450mm (W) X 100mm (H) with cover", "Skin type temperature element").
   - Electrical: 2 rows × 1 = 2 cells.
   - The only trace is a profile ambiguity note shown at schema approval (`profiler.py:879`). The approved schemas set `include_unitless_items: false`. Several of these rows read like real BOQ items with a missing unit.
   - **Recommended change:** record dropped rows in the requirement table (status `excluded`, with the reason) so they appear in the denominator.
3. **Observed: Tank "Sheet1" (comparison) has 0 target columns, so it silently produces no requirements** (`build_requirements:174`).
4. **Observed failure: 3,159 Civil NA/review cells (50% of Civil) never ran**, and the review ones have no bulk path forward. Recommended change: a bulk override, or an evidence-backed re-check for review cells, and NA decisions verified against drawings instead of location names alone.
5. **Observed: requirement `status` is wrong for 3,195 cells** (Civil 3,159 shown as `pending`, Piping 36 shown as `answered`).
6. **Missing implementation:** hidden rows and columns are ignored. There are no agent-decision audit records, and the model behind 61 Civil decisions is unrecorded (`model: "client"`).
7. **Observed: parent context and description problems leak into applicability inputs.** Examples: AI111 "Conference/Cabin Chairs" under the heading "Doors", and AN72 described by a continuation fragment.

## 5. Retrieval and Evidence Audit

### Evidence representation and index coverage

**[V] What is stored.**
- `pages`: one row per page. Fields include `full_text`, `page_family` and `triage`.
- `regions`: layout boxes. These hold no text column; the text is in `information_objects.content_text`.
- Tables are stored three ways: `extracted_tables` (header_structure, summary), `table_rows.row_data` (a JSON dict per row) and `table_cells`.
- `toc_nodes` (doc_number, doc_kind, discipline, page span), `entities`, and `graph_edges`.

| Item (pack version) | Count |
|---|---|
| Pages (all with full_text; 5,098 `scan_text`, 2,816 text, 1,836 table, 511 datasheet, 353 drawing) | 10,706 |
| Regions, all types | 298,352 (text 140,551 · table 8,317 · boilerplate 27,868) |
| Regions tagged `electrical` (of which tables) | **12,728 (224)**, matching the reported figure |
| information_objects | 303,362 |
| extracted_tables / table_rows (8,831 header rows) / table_cells | 8,381 / 92,017 / 422,078 |
| toc_nodes (1,139 document nodes, 1,135 with doc_number) | 16,079 |
| graph_edges | 125,311 |
| Text vectors in `eidos_text`, bge-small (refs joined via object; collection holds 326,931 points) | 302,053 |
| Visual vectors in `eidos_visual`, ColQwen (page_image 10,706 + view_crop 404; 17.8M multivectors) | 11,110 points |
| TOC vectors in `eidos_toc` | 16,079 refs |

**[V] Embedded units.** One point per object, per non-header table row (`table_row`, 82,131) and per table summary (8,381). Ruleset `index_representations` controls this. Cells are never embedded on their own. Visual vectors are per page plus per view crop.

**[V] Page coverage is complete.** Every page has at least one object except 5 pages, and at most 9 pages per family lack a text vector.

**[OF] Object-level gaps.**
- 58,759 of 127,814 paragraphs are not embedded. 58,751 of them are under 8 characters, below the `min_chars: 8` threshold in the paragraph rule.
- 15,923 of those short fragments are purely numeric.
- `list` (9,443), `image_graphic` (8,961), `stamp_or_signature` and `finding` objects are never embedded.

**[LC]** Numeric fragments are values from scanned or text-layer tables where no table was detected. Their quantities are detached from the item description, and neither the vector nor the lexical item-word channels can reach them.

**[OF] Discipline tags are incomplete.** 204,924 regions have no discipline. The main electrical sources are untagged:
- the Electrical Scope of Work B224-020-16-50 (pp. 2151–2173)
- the LED fixture datasheet B224-000-16-50-DS-1021 (pp. 8006–8008)
- the relay datasheets (p. 7805)

The "12,728 electrical regions" count therefore undercounts the electrical content and is mostly EIL standards. The discipline filter is only a soft boost, so this does not drop evidence.

```sql
-- index coverage per object type (pack version)
WITH ix AS (SELECT DISTINCT information_object_id FROM vector_index_references
            WHERE vector_type='text' AND information_object_id IS NOT NULL)
SELECT o.object_type, count(*), count(ix.information_object_id) AS indexed
FROM information_objects o LEFT JOIN ix ON ix.information_object_id=o.id
WHERE o.document_version_id='38ef30e8-9839-44bf-90df-b5f2e2d86748' GROUP BY 1 ORDER BY 2 DESC;
```

### Retrieval stages as configured and as executed

**[V] Policy loading.** `load_policy` reads the highest active version of `copilot_retrieval_policy`:
- v3, created 2026-12-06 07:44, is the current version.
- The run used v2. The only difference between v2 and v3 is the `adjudication` block (checked with a jsonb diff), so the retrieval settings are identical.

**[V] Stage policy (v2/v3).** Results are fused by weighted RRF with k=60.

| Stage (priority) | Fires when | Inputs / limits | RRF weight |
|---|---|---|---|
| doc_number (10) | has_identifiers | Up to 30 identifiers → toc exact/suffix match (min 6 chars). Per node: 6 tables `ORDER BY page_number`, 12 rows by term overlap from a 400-row scan, 2 pages. | 2.0 |
| identifier (15) | has_identifiers | Up to 12 identifiers, top_k 6 (ILIKE, entity, toc) | 1.5 |
| structured (20) | has_location | Hybrid scoped to the location's TOC nodes, top_k 15. Fewer than 3 hits → relaxation recorded. | 1.3 |
| hybrid (30) | always | lexical (fulltext + table_row, OR-of-prefix tsquery) + text (Qdrant) + identifier; top_k 20; 50 per signal | 1.0 |
| graph (40) | strategy_graph and ≥1 fact item | 3 seeds × 4 neighbours, depth 1, allowlist of 13 relationship types | 0.6 |
| visual (50) | strategy_visual and (fewer than 3 fact items or intent=count) | ColQwen top_k 6 plus grounded objects | 0.8 |

**[V] Wrapping by the orchestrator** (`copilot_orchestrator`).
- Each planned query runs its own retrieval with `max_candidates = per_query_top_k = 10` (graph.py:268).
- Merging interleaves by intent and caps at `max_evidence = 40`.
- Adjudication keeps `max_evidence = 24` and renders each item in at most `evidence_chars = 500` characters.
- `source_text_chars` is 600; `row_data` is attached only when it is at most 1,500 characters.
- Discipline is a soft boost (×1.15, `strict_domains=false`).

**[V] As executed in the Electrical run.** Figures come from 1,335 per-query results recovered from `copilot_retrieval_cache` by key prefix; 338 optional queries were skipped.
- Items by method:
  - text: 4,070
  - doc_number: 2,448 (plus 330 doc_number+identifier)
  - visual: 2,369
  - lexical: 2,180
  - identifier: 1,482
  - graph: never alone, only 36 doc_number+graph
- Visual ran in all 239 cells, as the modality-switch follow-up `F*.*`.
- **No query returned zero hits.**

**[V] Persisted evidence across all workbooks** (`copilot_answer_evidence`, 41,435 rows):
- lexical 12,388 · text 10,347 · identifier 6,202 · visual 5,617 · census 2,869 · lexical+text 1,332 · doc_number 470 · pid_takeoff 316 · vlm 36
- graph-only: 0
- Roles: rejected 37,052 · calc_input 2,924 · support 1,239 · conflict 220

**[OF] Electrical workbook.** Only **8 evidence rows** are persisted for 239 cells, compared with 26–40 items per cell examined according to `validation.sufficiency.checks.evidence`. Results: 235 not_found and 4 conflict; 1 cell has a value.

```sql
SELECT e.retrieval_method, count(*), count(DISTINCT e.answer_id)
FROM copilot_answer_evidence e GROUP BY 1 ORDER BY 2 DESC;
-- per-query results of one workbook (keys are stored truncated to 16 chars in validation)
WITH q AS (SELECT r.source_row, qq->>'id' qid, qq->>'key' k
           FROM copilot_answers a JOIN copilot_requirements r ON r.id=a.requirement_id,
                jsonb_array_elements(a.validation->'orchestration'->'queries') qq
           WHERE r.workbook_id='a78112be-f3cf-4ed3-93fe-2f189352e04a' AND NOT a.superseded)
SELECT q.*, x->>'retrieval_method', x->>'ref_kind', x->'extracted'->'meta'->>'pack_page_number'
FROM q JOIN copilot_retrieval_cache c ON c.key LIKE q.k||'%', jsonb_array_elements(c.results) x;
```

### Failure taxonomy support

| Class | Can it be distinguished today? | Stored support | What is missing |
|---|---|---|---|
| (1) Source absent | **No** (only by an offline audit like section 4) | Nothing on the answer | **[MI]** An absence probe: exhaustive lexical search over `pages.full_text` + `table_rows` for the item's key tokens, with zero-hit proof stored on the answer |
| (2) Present, not indexed | Corpus-level only | `vector_index_references` vs `information_objects` (section 1) | **[MI]** A per-answer link from the target page to its index status |
| (3) Indexed, not retrieved | Partly | `copilot_retrieval_cache.results` (top 10 per query, after caps); `orchestration.queries[].top` (top 5 pages) | **[MI]** Pre-cap candidates and the stage trace (`skipped`, `relaxed`, `domains`, `hits`). `RetrievalOutcome.trace` is never persisted, and a cache hit returns `{"cache":"hit"}` only. |
| (4) Retrieved, not interpreted | Weak | `sufficiency.checks.evidence` (merged count, up to 40) | **[MI]** Which up to 24 items/handles the LLM saw, and their rendered text. Nothing is persisted for not_found answers. |
| (5) Interpreted, rejected | Partly | Count `checks.rejected_candidates` / `out_of_scope_rejections`. Pre-pass rejected evidence is stored with `details.rejection_reasons` (37,052 rows, mostly piping `attribute_absent`). | **[MI]** Rejected candidate values and reasons are cut to `{"reason"}` in graph state (graph.py:560) and never persisted |
| (6) Insufficient | Yes | `sufficiency.decision/missing/reason`, `model_insufficient`, `calc.missing_fields` | Cannot separate "model saw no quantity" from "quantity outside the 24-item window" |

### Evidence-loss points

1. **[V][OF] Numbers are stripped from queries.** `planner.subject_terms` drops every word containing a digit (planner.py:551), so "1C X 630 sq.mm., 33 kV (E), A2XFY" becomes "SQ MM KV XFY". The lexical keywords also drop numeric tokens (`index/text.keywords`). Sizes, ratings and gland threads are lost in every row that differs only by size: well over 100 of 239 rows (strips, cables, glands, lugs, trays, plates; estimate from descriptions). **[RC]** Keep normalised size and rating tokens (e.g. `630SQMM`, `33KV`, `M25`) as soft identifiers or phrase terms.
2. **[V][OF] doc_number crowding.**
   - Mechanism: weight 2.0 with rank-based RRF means doc_number items up to about rank 60 outscore the best hybrid hit (2/120 > 1/61). With `per_query_top_k=10`, **230 of 343 queries that ran doc_number returned only doc_number items**.
   - Which tables: they are chosen `ORDER BY page_number LIMIT 6`, i.e. the first tables of the document, not the relevant ones.
   - Trigger: it fires even from *soft* `via_documents`, the documents a dependency query found.
   - **[RC]** Rank tables by term overlap, cap doc_number at k slots per query, or use a weight below 1.0 for dependency-derived identifiers.
3. **[V] Cap chain.** 50 per signal → `top_k*2+10` resolved → 10 per query → 40 merged → 24 adjudicated → 500 characters per line. Table-kind evidence is a 600-character snippet, so a long schedule's quantity column beyond 600 characters is invisible unless the row itself is retrieved. `row_data` larger than 1,500 characters is dropped.
4. **[V] Granularity.** 15,923 numeric-only fragments (under 8 characters) are not embedded and are separated from their descriptions. On the 2,248 scan_text pages without extracted tables, row and quantity alignment exists only in `full_text`, which no retrieval channel searches directly.
5. **[V] Parent-context drift.** Workbook parents are mis-assigned: "FIRE BLOCKS" heads all cable-tray rows, "STREET LIGHTING POLES" heads luminaires, JBs and tools, and "LV POWER CABLE" heads HV terminations. These words enter queries (row 268 Q2). **[RC]** Validate parent_context during profiling.
6. **[V] Cache.** The key combines plan hash, corpus snapshot, policy hash and `CONFIG_CODE_VERSION=1`. Code changes to signals, the planner or SQL do not invalidate it. Rows with the same query text share results by design. In this run the entries were created during the run (06:32), so staleness is not observed. **[RC]** Hash the retrieval code version into the key.
7. **[MI] Traceability.** For not_found answers, the examined evidence, the stage trace and rejected candidate values are not persisted (only 8 evidence rows for 239 cells). Without them, classes (3)–(5) cannot be proven per cell. **[RC]** Persist the merged evidence references (kind, id, page, method, rank), the adjudicated handles, and rejected candidates with their reasons.
8. **[OF] Follow-up targeting.** The sufficiency loop turns specification attributes (width, height) into follow-ups instead of the quantity (row 162). The graph stage adds no unique evidence (0 graph-only items).

## 6. Agent, Prompt, and Query-Planning Audit

### Query planning (as implemented and as active)

**Verified (code).** `planner.plan` (planner.py:1062) runs in this order:
1. A deterministic pre-extraction, `deterministic_plan` (:402), pulls identifiers, attribute constraints, the unit's dimension, the intent and the location.
2. `build_queries` (:674) fills the query templates of ruleset `copilot_query_decomposition`.
3. One LLM call, `_refine` (:1013), refines the plan with prompt `copilot_query_planner`.
4. If that call fails, the deterministic plan is used and is not cached.

The active templates (DB v4, identical to YAML and to `DECOMPOSITION_DEFAULTS`) are:

| id | intent | text | condition / filters |
|---|---|---|---|
| Q1 | identification | `{subject} {identity} {identifiers}` | filters identifiers, identity |
| Q2 | identification | `{item}` | optional (not run in the first pass) |
| Q3 | identification | `{item} {section}` | |
| – | attributes | `{subject} {identity} {specification}` | only when intent=attribute, or verify_specification (off) |
| – | scope | `{subject} {scope} {remarks}` | only when there is a scope label or remarks; filter location |
| – | quantity | `{subject} {identity} {scope} {measure}` | intent≠attribute; `+census,+visual` for counts; `+compute` when the dimension is length/area/volume/mass, the schema says `calculation_required`, or applicability says `calculate` |
| – | validation | `{subject} {identity} {scope}`, visual only | optional; required only for `validate_existing` |

How row data reaches the queries:
- `{identity}` holds the attributes whose role is identity (`_identity`, :590). Specification values never enter query text.
- The unit goes only into `expected_unit` and acceptance text (`{unit_or_row_unit}`). The measure word comes from `measure_words` (e.g. LENGTH).
- There is no dedicated "location" intent: location is the `scope` query plus the `location` filter. Revision labels never reach a query (`dimension_role` → "client").

The model may rewrite query texts. `_text_allowed` (:760) rejects any rewrite that adds digits or identifiers the requirement does not contain, and `merge_queries` (:777) keeps filters, modes and units deterministic and allows at most 2 new queries (N1, N2).

**Verified (DB).** The orchestrator path is the live path:
- 4,438 of 4,539 current answers carry `validation.orchestration`.
- 101 answers come from planner prompt v1 with no queries (legacy `n_retrieve`).
- 4 used `deterministic_fallback`.
- `copilot_orchestrator` v1 is active with `enabled: true`.
- Evidence carries `query_id`: support 24/32 items, conflict 48/57, rejected 19,207/19,927. Census, take-off and compute `calc_input` items carry none, by design (graph.py:618 keeps them separate).

**Verified: plan cache key.** `caches.plan_key(plan_inputs, plan_versions)`:
- `plan_inputs` (:984): normalized description, unit, discipline, parent_context, dimension kind and label, attributes, `_roles`, remarks.
- `plan_versions` (:1000): schema, ontology (+ `copilot_planner_defaults` version), active prompt version, model name, the decomposition ruleset version plus a hash of its config, and the memory key part.

**Likely cause (stale plans).** Some inputs to the plan are left out of the key:
- `caches.norm_attrs` drops every `_`-prefixed attribute. That includes `_applicability`, yet `query_facts` (:658) reads `_applicability.action` to add the `compute` route and to make the validation query mandatory. A changed applicability decision therefore reuses a cached plan with the old routing.
- Also outside the key: the approved-schema `calculation_required` (it is in the shared decomposition key only), and the versions of `identifier_patterns`, `copilot_location_aliases` and `copilot_units`.

**Verified: shared retrieval.** `query_retrieval_plan` (orchestrator.py:180) keys each sub-plan on the query content only. In the Civil location matrix (CSA BOQ: 109 rows, 6,289 cells, up to 61 per row):
- Identification queries are shared: Q1 ran for 3,129 cells with 1,194 distinct keys, 1,822 of them cache hits.
- Scope, quantity and every follow-up query are per cell: Q4 quantity ran 1,727 times with 1,726 distinct keys.
- The LLM decomposition is shared per description (`share_across_locations`, `{location}` slot).

So identity evidence is fetched about once per description, while quantity and scope evidence is fetched once per cell.

**Verified: DB vs YAML.** The highest active version of every copilot ruleset and prompt matches its YAML, except:
- `copilot_location_aliases` v2 exists only in the DB, and it is the active version.
- `copilot_planner_defaults` v1 in the DB lacks `non_location_dimension_kinds`. The code default fills it, so there is no functional effect.
- Older DB-only versions are inactive by ordering: census_planner 1–3, compute_policy 1–5, adjudication v1, query_planner v1.
- `prompt_assignments` is empty, so the latest active template is the one used.

### Agents and prompts (grounding, risky wording, guards)

**Verified: no model output reaches Excel without going through deterministic code.** Every route goes `n_compute` → `calc.compute` → `validation.validate` → `persist` (graph.py:861).
- The one exception is an answer-cache hit (`n_cache`, :515), which is persisted without re-running validation under the current policy.
- Export writes only `approved` answers by default. Draft export (`approved_only=False`) writes every valued answer, including `needs_review` ones (writeback.py:6–7).

How each agent's output is checked:

| Agent | Schema | Deterministic grounding |
|---|---|---|
| Query planner | `json_schema` | `merge_llm`/`merge_queries`: identifiers and constraints kept only if present in the requirement (`_in_requirement` :915, `_text_allowed` :760) |
| Adjudicator | `json_schema` | `validate_candidates` (adjudication.py:569): handle must exist (:585); value must appear in the cited text (:667); zero needs a printed 0 (:601); unit dimension (:607); row-spec echo (:611); physical unit required (:618); per-installation drawing (:621); scope (:538); aggregate double count and sum (:645, :657); then `colocation_filter` (:807) and `location_mention_filter` (:853) |
| Compute planner | `json_schema` | `validate_plan` (compute.py:575): whitelisted AST, declared variables, known units, expression dimension = row unit |
| Compute inputs | `json_schema` | `_extract_evidence_vars` (:1209): handle check, value in cited text (:1267), unit dimension check |
| VLM investigator | `json_schema` | **none of the adjudication guards** (see Observed failure 1) |
| Census planner | `json_schema` | `clean_spec`/`ground_spec` (census.py:375, :1025) drop codes and phrases the pack never prints |

**Guards present in prompt text (active versions):**
- Adjudication v2: "Never invent, estimate or default a value. A missing value is NOT zero"; "never count the same record twice"; scope `same|whole|part|different`.
- Query planner v2: "never add identifiers, numbers, sizes, revisions or locations that are not written in the requirement".
- Computation inputs v1: "never compute, convert, estimate or default a value".
- VLM v1: "Never estimate, count unseen items, or infer hidden content".

**Risky wording (active prompts):**
- `copilot_computation_planner` v1: "Numbers in the expression are dimensionless" and "assumptions (each explicit)". Nothing forbids literal numbers taken from the description. In the DB, 50 cells hold the plan `25 * 1 m` with rationale "I have used the minimum value of the range"; it is caught only by a syntax error.
- `copilot_computation_planner_gap` v3: "state any averaging or equal split as an explicit assumption". It also lists "counts" among stated quantities. This invites derived lengths such as count × dimension.
- `copilot_census_planner` v8: "A row that installs / erects / tests / hooks up instruments PER UNIT … IS a count of the tagged instruments". This counts tags on data sheets, not drawn items. That is acceptable because of the key dedupe and DELETED exclusion.
- `copilot_applicability_agent` v3: "'n': the item clearly cannot exist at that location". A model decision skips the cell (no value, not zero), so it can hide real quantities.

**Observed failure 1: VLM values bypass all candidate guards.** `investigate_detailed` (investigate.py:251–262) turns any numeric `values[]` entry into a candidate. Its only checks are `found`, `confidence ≥ min_confidence` (active value 0.0), non-zero, and unit dimension when a unit is given. Nothing checks that the field is one of the missing fields, that the value appears in `text_seen`, that it is not a row-spec number, that a physical unit is present, or its scope or location. Both VLM-valued current answers are wrong:
- An MTR pipe row (COT, R-1) got **106 m** from field `material_spec`. The text seen was "ASTM A106 GR. B", and the observation itself says "total_length … not present".
- A Sq.m row got **2** from `preparation_standard` "SA 2½".

Both are `needs_review` (inferred, unit assumed). Draft export would write them.

### Follow-ups, budgets, stop reasons

**Verified: the loop is bounded.**
- At most `max_rounds=2` rounds with `max_follow_ups_per_round=2` each (orchestrator DEFAULTS = DB v1).
- `follow_up_queries` (:394) never repeats a query (same word set and modality). It adds one visual-only query (the modality switch), and on a conflict runs the validation query.
- Stop reasons are set in `n_sufficiency` (graph.py:591–602): `max_rounds`, `budget exhausted`, `nothing new to ask`.
- Covered by tests: test_orchestrator.py:343, 364, 375, 388.

**Observed failure 2: stop reasons are lost.** `n_investigate` (graph.py:642–645) recomputes sufficiency after the loop and drops `stopped` and `follow_up`. 4,359 of 4,438 orchestrated answers have `investigated` and no `stopped`; only 3 keep it. Missing decisions show rounds=1 for 3,650 answers and rounds=2 for 599, so why the loop ended cannot be recovered. The tests run with `investigate: False`, so they do not catch this.

**Verified: budgets.**
- Active limits: `llm: null, retrieval: null, vlm: 2` (recorded on 4,315 answers), so only the VLM is bounded.
- **Missing implementation:** only the adjudication LLM call (graph.py:549), orchestrator retrievals (orchestrator.py:375) and the VLM (graph.py:640) are charged. These are not: planner, census planner/allocation, compute planner, gap planner, compute-input LLM calls, and the per-variable compute retrievals (`n_compute_fill`).

**Retrieval failure vs absence.** `sufficiency` (adjudication.py:959) distinguishes "no evidence was retrieved", "no admissible evidence" (all rejected by identity) and "the evidence does not state X". It does not look at per-query errors (`QueryRun.error`), so a failed retrieval reads as absence. The DB currently shows 0 query errors.

A model failure falls back to `deterministic_extract` or insufficient (1 answer); an LLM-budget block does the same silently, with only `llm.skipped` set. Both end as `not_found`, not `needs_review`.

## 7. Quantity, Unit, and Domain Logic Audit

### Quantity routes

Routing is in graph.py:861: plan → orchestrate → census (→ take-offs) → compute_plan → cache → {compute_fill | adjudicate} → sufficiency/follow_up → investigate → compute_gap → compute → validate.

| Route | Trigger | Output, units, dedupe | Revision, traceability | DB (current) |
|---|---|---|---|---|
| **Direct extraction** (adjudicate + `calc._direct`) | default | value in cited text; unit converted (`calc.convert` :232, raises across dimensions); identical values corroborate, different values become a conflict | revision recorded per evidence, checked only for revision columns | supported 1, needs_review 23 |
| **Deterministic table fallback** (`deterministic_extract` :731) | adjudication LLM exception or budget block | first `value_headers` column of `row_data`; unit from the `(…)` header | no subject match on the row | 1 |
| **Census** (`census_for` :1228) | intent count; `area_units` mapping (never guessed); tags exist; spec countable | 1 per instrument key (unit, variable, device, loop); DELETED anywhere is excluded; sibling allocation by LLM, else conflict | per-tag page/bbox; `document_version_id = version_ids[0]` for every tag (:1279); no superseded-revision filter | part of 41 calculated |
| **Plan take-off** (`takeoff.takeoff` :235) | census counted nothing; count; dimension kind `location` | standalone legend-code tokens on location-named PLAN pages; same drawing number counted once; several drawings or shared codes become a conflict | same `version_ids[0]` mislabel (:315) | in census stats |
| **P&ID take-off** (`pid_takeoff.takeoff_for` :1193) | count; symbol kind from the row; size and class present; PMS rating check | 1 per symbol, or ×N when one label lists N lines | same mislabel (:1277); cached index; only 2 kinds of review note become conflicts (:1294) | spacer 10 `calculated`, figure-8 14 conflict |
| **Compute** (`plan_computation` / `fill_variables` / `calc._calculated`) | quantity query has `compute` (all length/area/volume/mass rows) | SI dimension algebra; inputs from evidence/cell/attribute/constant/reference; `reject_echo` (compute.py:1544) | each input cites handle or key; `arithmetic_check` | ready 1,384, of which 1 has a value; invalid 155 |
| **Gap compute** (`n_compute_gap` :467) | not found, no conflict, intent in length/area/volume/weight | always review (`computed_when_not_stated`), never cached | as compute | 1,408 tried, 2 ready, 0 valued |
| **VLM investigation** | insufficient and VLM budget left | unguarded candidates (Observed failure 1) | status `inferred` → needs_review | 4,359 investigated, 2 valued (both wrong) |
| **Existing-value validation** | applicability `validate_existing` makes the validation query mandatory | no comparison of the computed value against `req.existing` was found in these modules | – | Unknown / Not Verified |

**Observed failure 3: P&ID review notes do not force review.** Spacer answers with value 2 or 3 are `calculated`, which is a bulk-approvable status, while `validation.census.review` says "190 spacer symbol(s) in the index have no readable line number". That points to a likely undercount. `to_adjudication` converts only "pipes away" and "not yet validated" notes into conflicts; `unread`, PMS reclassification, multi-line ×N and rating-from-PMS notes are dropped from status.

**Verified: census dedupe across versions.** `census_for` concatenates `counted` across versions (:1261). The duplicates are removed later, because calc's `_dedupe_key` uses `tag` (= instrument key) (calc.py:364/560). The census `summary.count` itself can be inflated.

**Multi-page and cross-document evidence:**
- The adjudicator may aggregate components from several handles.
- Compute fills each variable from its own retrieval (cross-document by construction).
- Dependency documents found by identification are passed to the quantity query as soft identifiers (`_dependency_documents`).
- The P&ID route joins P&ID symbols with the PMS (rating and items).
- **Missing implementation:** the plan take-off needs the legend on the same page (`page_entry`, takeoff.py:131). A plan whose legend is on another sheet counts nothing. There is no explicit schedule-to-drawing join (for example, door-schedule type × plan tags).

### Unit and validation guards (with tests)

| Guard | Code | Test |
|---|---|---|
| Unsupported value (not in cited text) | adjudication.py:667; compute.py:1267 | test_copq_adjudication.py:120; test_compute.py:171 |
| Unit-incompatible value | adjudication.py:607; calc.convert raises; compute `validate_plan` dimension check; validation `unit_valid` | test_copq_adjudication.py:120; test_compute.py:158 |
| Physical quantity without a unit | adjudication.py:618 | test_copq_integration_fixes.py:85 |
| Wrong location / scope | `location_mention_filter` :853, `colocation_filter` :807, `scope_check` :538 | integration_fixes.py:103, :30; test_copq_adjudication.py:249, :286 |
| Duplicate counts | prepass dedupe (row/object/entity/tag); aggregated printed-occurrence guard :645; calc `_aggregated` dedupe and `duplicate_mismatch` | test_copq_adjudication.py:84; integration_fixes.py:46; test_census.py:120; test_pid_takeoff.py:94 |
| Conflicting revisions | `revision_valid` only for revision columns (validation.py); census "deleted anywhere" | test_census.py:75 |
| Description-number echo | adjudication.py:611; `reject_echo` compute.py:1544 (fired twice in the DB: pile 25 m) | integration_fixes.py:69, :120 |
| Absence as zero | adjudication.py:589–601; calc `_not_found`; investigate zero check; census/take-off return None on zero | test_copq_adjudication.py:119; test_pid_takeoff.py:182; test_census.py:370 |
| Count must be an integer; magnitude bounds | validation.py:312, :316 | test_calc_validation.py |

Rounding: `calc.tidy` rounds to 6 significant decimals; there is no BOQ-precision rounding.

**Gaps in the guards:**
- No guard for conflicting revisions of the same document in quantity columns.
- A unit assumed when the source states none is only a **warning** (validation.py:369; compute `assume_declared`, compute.py:1292, active policy). Such answers can still be `supported` or `calculated` (test_compute.py:127 asserts this behaviour).
- Value-in-text matching is any-number-anywhere in a 500–900-character window. It is not tied to the field, so coincidental matches pass.

### Gaps, including pipe length (MTR)

**Pipe length (MTR) rows.** In the DB, 172 MTR rows are `not_found` and one is `needs_review` with 106 m, which is the VLM misread above. Routes that could produce a length:
- (a) Direct extraction, which needs a length unit near the value or in the text.
- (b) The deterministic fallback: `value_headers.length` includes `QTY`/`QUANTITY` (active policy), so a count column can be read as a length whenever any length unit word appears in the evidence text. **Likely risk.**
- (c) Compute: a `ready` plan `pile_count * pile_diameter` (MTR, 14 cells) passes the dimension check because count is dimensionless. Only missing inputs stopped it. **A length can be inferred from a count.**
- (d) The gap planner, invited to use counts.
- (e) The VLM, which does infer lengths from unrelated text (observed).

No route reads pipe lengths from line lists or isometrics specifically: Missing implementation / Unknown.

**Recommended changes:**
1. Route VLM candidates through `validate_candidates` plus the location filters, require `value ∈ text_seen`, and require the field to be in `missing_fields`.
2. Keep `stopped`/`follow_up` when `n_investigate` recomputes sufficiency, and add a test with investigation on.
3. Turn every P&ID take-off review note (especially unread labels) into `review_required`.
4. Block count × dimension = length plans, and literal description numbers in expressions, in `validate_plan`. Remove the "averaging / equal split" wording from the gap prompt.
5. Drop `QTY`/`QUANTITY` from `value_headers.length/area/volume`, or require the column unit.
6. Make an assumed unit force `needs_review`.
7. Add `_applicability.action`, target semantics and the alias, identifier and unit ruleset versions to the plan key.
8. Set `document_version_id` per tag in census and take-off evidence.
9. Charge all LLM, compute and census calls to the budget, and surface query errors in the sufficiency reason.
10. Add a revision-supersession filter to the quantity routes.
11. Re-validate cached answers under the current policy.
12. Existing-value comparison: Unknown / Not Verified in these modules.

## 8. Excel Writing and Evidence Traceability Audit

- **[V] The original is never modified.**
  - Approved export (`writeback.py:357`): `patch_cells` reads `src` and writes a new zip into a temp dir. Every unchanged part is copied byte for byte.
  - Draft export (`:268`): `shutil.copyfile` to a temp `work` file, then openpyxl, then save.
  - Both run `integrity_check` (`:170`) against the original before the move. Every non-target cell value/formula, the merged ranges and the sheet order must match. The approved path also requires every untouched zip part to be byte-identical (`xlsx_patch.unchanged_entries`).
  - Tests: `test_round_trip_with_zero_answers_is_identical`, `test_only_approved_empty_targets_change` (it asserts the original is untouched), `test_zero_writes_is_byte_identical`, `test_patch_keeps_every_other_part_and_image`. 9/9 passed locally.
- **[V] Only empty, writable, non-formula targets are written.**
  - `export_detail` (`:290-314`) skips a missing sheet or cell, `writable=False`, existing values (from the requirement **and** the live cell), MergedCell, formulas, error cells and non-blank cells. Each is recorded with a reason.
  - `xlsx_patch._set_cell` (`:84`) refuses `<f>` or an existing `<v>/<is>` with `PatchError`.
  - Covered by `test_only_approved_empty_targets_change` (E7 formula, D8 value, F9 `#REF!`, D11 merged, G5 SUM) and `test_patch_refuses_formula_and_filled_cells`.
  - **[LC]** `PatchError` is not an `ExportError`, so `routers/copilot.call` turns it into a generic 500.
- **[V] Missing values are never written as 0.** `not_found` produces `value=None` (`calc.py:376`), and the DB stores JSON `null` for every not_found and conflict-without-value answer (data: 0 answers with value 0). The writer skips `value is None` or blank (`:287`). A real computed `0` *would* be written, because the check is `is None`, not falsy. That is correct behaviour.
- **[V] Draft and approved exports differ.**
  - Approved writes only `status=='approved'` answers. Draft writes every answer that has a value except rejected ones, so needs_review and conflict values are written, coloured with `status_fills`.
  - `effective_value` (`answers.py:210`) uses the engineer's correction ahead of the AI value.
  - The approved export adds **no cell comments or colours** (`test_…:104-105`). The module docstring item 3 says every written cell gets a comment, but that is true of draft only.
- **[V][OF] The approved "Copilot Evidence" sheet is not delivered.**
  - In approved mode it is saved as a separate file `<stem><suffix>_evidence.xlsx` (`:366-380`). The HTTP `_export_response` (`routers/copilot.py:236`) returns only the main workbook, and nothing in `src/` or `frontend/src` reads `evidence_file`. UI users therefore get only the in-package **Traceability** sheet (`viewer.yaml:76` default true).
  - The draft export puts "Copilot Evidence" inside the workbook.
  - Evidence columns (`EVIDENCE_COLUMNS` `:49`): Sheet, Cell, Row, Item, Description, Value, Unit, Status, Basis, Confidence, Sources, Retrieval methods, Approval, Written, Note, Answer ID. There is one row per **current answer**, written or not.
- **[V][MI] Writing does not require sources.** No check at write time requires evidence: an approved answer with zero evidence rows would still be written. Validation forces needs_review when `evidence_sufficient=false`, but an engineer can still approve it. Data today: 0 valued answers lack `support`/`calc_input` evidence.
- **[V] Evidence references are coarse in the export.**
  - Copilot Evidence `_sources` (`:130`) writes `doc_number`, or the first 8 characters of the version UUID, plus `rev`, `p.<page_number>` and `region <8-char>`. Conflict and rejected roles are excluded. It contains **no page_id and no bbox**.
  - Traceability `_sources_text` (`provenance.py:873`) uses filename, `p.N`, `sheet!row` and region. It contains no bbox.
  - Full page_id, bbox and crop URLs exist only in `copilot_answer_evidence.details` and the viewer API.
  - Data: all 171 census and 74 pid_takeoff evidence rows on valued answers have `doc_number=NULL` and `region_id=NULL`, so their Sources text is a UUID prefix plus a page number.
  - **[LC]** `census.to_adjudication` (`:1279`) stamps every tag with `version_ids[0]`. This is wrong when a workbook has more than one evidence version (each workbook has 1 today).
- **[V] Value and evidence consistency.** The Value and Sources columns come from the same answer row. A corrected value keeps the AI's sources, and the Note column says "corrected by engineer". The Traceability sheet reads `copilot_cell_provenance` (`evidence_ids` = non-rejected), so it *includes* conflict evidence, while Copilot Evidence excludes it. That is a minor mismatch.
- **[V] Partial failure.**
  - An integrity mismatch raises `ExportIntegrityError` (HTTP 500 with the mismatches). The temp dir is discarded and no output is moved.
  - In approved mode the evidence file is saved *after* the integrity check and *before* the move of the main file, so a failed move could leave an orphan evidence file.
  - Each export overwrites the same `out_path` (no versioning). The audit record and `workbook.status=exported` are written only after success.
- **[RC]**
  1. Return the evidence workbook from the API, for example as a zip or a second endpoint.
  2. Block writing (or require an explicit override) when an approved answer has no support or calc_input evidence.
  3. Add page_id and bbox (or a crop URL) to the Sources text.
  4. Map `PatchError` to `ExportError`.
  5. Record each census tag's actual document version.

## 9. Evaluation and Metrics Audit

### Metric definitions (from code)

| Metric | Definition | Location |
|---|---|---|
| Tolerance | Empty key tolerance means `default_tolerance` = 0 (absolute). `x%` is relative; a bare number is absolute. | `evaluation.py:_tol:338-345`; `EVAL_DEFAULTS:62` |
| Exact / within tolerance | Numeric: the value is converted to the key unit, then `math.isclose(rel 1e-9, abs 1e-9)`; within = exact or `|got-exp| <= max(abs, rel*|exp|)`. Non-numeric: normalised string equality. | `_compare:352-379` (377-378) |
| Outcome per key cell | `value` → exact / within_tolerance / wrong / missed. `not_in_evidence` → **abstained (counted correct)** or unsupported. `not_applicable` → abstained (correct; a value of 0 is also accepted) or filled_not_applicable. `existing` → preserved or overwritten. | `judge:382-419` (403-410) |
| Cell accuracy (exact / tol) | Correct key cells / matched key cells, over **all** key statuses | `_domain_metrics:431-432` |
| Value recall / precision | (exact + within) / value cells, and (exact + within) / value cells that got a value | `:433-439` |
| Unsupported-answer rate | not_in_evidence cells with a value / not_in_evidence cells | `:440-443` |
| NOT_FOUND precision / recall | Pool = value + not_in_evidence cells. Predicted = no value and spec status in {NOT_FOUND, **NEEDS_MORE_EVIDENCE**} | `:444-448`; `EVAL_DEFAULTS:64` |
| Applicability precision / recall | Predicted NA = requirement `_applicability.action` is not_applicable. A cell with no decision counts as applicable. Computed only when some cell has a decision. | `:461-471` |

**Verified: blank cells count as correct.** An abstained `not_in_evidence` or `not_applicable` key cell is scored `correct_exact = correct_tol = True` (`judge:404, :410`). Every key here is mostly blanks, so the headline cell accuracy mostly measures abstention.

| Workbook | Key cells | Cell accuracy (all) | Correct cells that are blanks | Accuracy on value cells only | Value + existing |
|---|---|---|---|---|---|
| Instrumentation | 381 | 363/381 = **95.3 %** | 332 | 25/34 = **73.5 %** | 31/40 = 77.5 % |
| Civil | 43 | 32/43 = **74.4 %** | 30 | 2/13 = **15.4 %** | 2/13 |
| Piping | 692 | 679/692 = **98.1 %** | 617 | 20/32 = **62.5 %** | 62/74 = 83.8 % |
| Tank | 49 | 33/49 = **67.3 %** | 33 | 0/14 = **0 %** | 0/14 |

Four more scoring problems:

- **Verified: unrun cells count as NOT_FOUND predictions.** A requirement with no answer gets spec status `NEEDS_MORE_EVIDENCE` (`status.py:58, :183-184`), and that status is in `not_found_statuses`. So a cell that was never executed counts as a correct abstention. For Civil this hides 3,159 never-run requirements (50 % of the workbook) inside "NEEDS_MORE_EVIDENCE 3,699".
- **Verified: kept existing values are labelled not applicable.** `requirement_status_map` maps `skipped_existing` to `NOT_APPLICABLE` (`status.py:57`). The 6 Instrumentation and 42 Piping existing cells therefore show as NOT_APPLICABLE in the workbook statistics, although they were kept, not judged out of scope.
- **Verified: the Piping key's zeros can never be matched.** The key holds 8 cells as `value 0` (rows 312, 313, 315 and 316; "none drawn", low confidence). The system's rule is that a blank is never 0 (`status.py:27`). The P&ID take-off did reach the right conclusion: 6 cells were skipped as "class A1A is 150# in the PMS, the row asks 300#" and 2 as "no matching symbol on the indexed P&IDs". The evaluator still scores all 8 as `missed`. If those 8 counted as agreement, Piping value recall would be 28/32 = 87.5 %.
- **Verified: Piping applicability precision of 0 % is a label mismatch.** The 36 predicted-NA cells are rows whose remark says "HOLD" (rule `remark:hold`). The key labels those same rows `not in evidence`. Both sides leave the cells blank, so this is not a system error.

**Tolerance:** exact everywhere except Tank (2 % shells, 10 % bottom, roof and deck plates).

### Requested metrics, recomputed (numerator/denominator)

Definitions used here: "executed" means a current (non-superseded) answer row exists. "Populated" means the answer has a value. "Evidence-supported" means at least one `support` or `calc_input` evidence row.

| Metric | Instrumentation | Civil | Piping | Tank |
|---|---|---|---|---|
| Total requirements | 462 | 6,289 | 692 | 65 |
| Executed | 456 (+6 skipped existing) | 3,129 (+1 kept) | 650 (+42 skipped existing) | 65 |
| Never run | 0 | **3,159** (2,269 of them NA by applicability, 890 "review") | 0 | 0 |
| Populated | 48 / 456 | 13 / 3,129 | 25 / 650 | 2 / 65 |
| Evidence-supported populated | 48 / 48 | 13 / 13 | 25 / 25 | 2 / 2 |
| Populated and keyed: correct / incorrect / unsupported | 25 / 3 / 9 (11 not keyed) | 2 / 0 / 0 (11 not keyed) | 20 / 4 / 1 | 0 / 0 / 2 |
| Not populated, but evidence was considered (`sufficiency.checks.evidence > 0`) | 408 / 408 | 3,116 / 3,116 | 589 / 625 | Unknown (no sufficiency record in this run) |
| No evidence after search | not measurable (see below) | same | same | same |
| NA (spec status) | 6 (all are kept existing values) | 2,270 | 78 (42 existing + 36 HOLD) | 0 |
| Review (NHR + conflict + calc error) | 25 / 456 = 5.5 % | 288 / 3,129 = 9.2 % | 24 / 650 = 3.7 % | 2 / 65 = 3.1 % |
| Exact / within tolerance (value cells) | 25 / 0 of 34 | 2 / 0 of 13 | 20 / 0 of 32 | 0 / 0 of 14 |
| Recall over answerable cells | 25/34 = 73.5 % | 2/13 = 15.4 % | 20/32 = 62.5 % | 0/14 = 0 % |
| Precision (correct / populated value cells) | 25/28 = 89.3 % | 2/2 = 100 % | 20/24 = 83.3 % | n/a (0 filled) |
| Unsupported rate | 9/336 = 2.7 % | 0/18 | 1/618 = 0.2 % | 2/35 = 5.7 % |
| False-NA rate (system NA on key non-NA cells / system NA) | 6/6, all existing (a status-mapping artefact) | 0/9 | 78/78 (42 existing, 36 HOLD) | n/a |
| Key coverage (key cells / requirements) | 381/462 = 82 % | **43/6,289 = 0.7 %** | 692/692 | 49/65 |

**Missing implementation.**

- "No evidence after search" cannot be separated from "evidence considered but rejected". Retrieval always returns top-k hits, and nothing records whether a relevant page was among them. This needs relevance labels per answer, for example key pages compared with the retrieved pages.
- Tank answers (run `4b847ed6`, 2026-12-04 08:06–08:31 UTC) carry no `orchestration` or `sufficiency` records, so their retrieval cannot be audited.
- The 22 populated cells no key covers (11 Instrumentation, 11 Civil): Unknown / Not Verified.
- Civil and Piping answers come from 5 and 4 runs, so each evaluation scores a composite of runs.

**Recommended change:**

- Report value-cell recall and precision as the headline, with blank-cell abstention reported separately.
- Give never-run cells their own status, out of `not_found_statuses`.
- Map `skipped_existing` to a distinct status such as EXISTING_KEPT.
- Treat a key value of 0 as matching a reasoned "none present" skip, or ask the key authors to mark such cells `not_in_evidence`.
- Align the HOLD label between the key and the applicability rules.
- Stamp the evaluation with run ids.

### Answer-key provenance

| Key | Producer and method (as stated) | Cells | Value cells | Notes |
|---|---|---|---|---|
| Instrumentation `instrumentation_key.csv` | Rebuilt from `docs/boq_audit/instrumentation.md` §3. That audit was produced by an AI agent under `AUDIT_METHOD.md` from the raw pack (`baseline.md` "Keys") | 381 | 34 (high 357 / medium 19 / low 5 confidence over all cells) | 336 `not_in_evidence` cells come from section-level absence ("absent from the tender pack…"), not from per-cell proof. "Justified zero" cells are left out. |
| Civil `civil_key.csv` | "Built by hand from Afcon-File.pdf only, PyMuPDF text and page renders; no Eidos DB/search/models" (`baseline.md`) | 43 | 13 (all exact counts from GA plans, pp. 3255–3259) | No confidence column. Covers 0.7 % of the workbook and only Nos rows, although the workbook is mostly m², m³, m and t. |
| Piping answer key v2 xlsx | Sheet "Key notes": "prepared by hand (Claude) from the RAW source PDF only … Nothing from the Eidos database … was used" | 692 (346 rows × R-0/R-1) | 32 (16 rows; confidence high 9 / medium 4 / low 3 rows) | R-0 and R-1 hold the same value (one revision in the pack). The sheet's own R-0/R-1 are later contractor values, used only as context. |
| Tank `tank_key.csv` | From `docs/boq_audit/tank.md` §3: **hand calculations** (π·(ID+t)·h·t·7850, plate areas) from MDS p.8456 (raster) and ET p.3233, plus 3 weights stated in EIL standards pp. 5131–5133 | 49 | 14 (11 calculated with 2 % or 10 % tolerance, 3 stated) | The cell basis itself says "laps and sketch plates not modelled". These are engineering estimates, not pack values. |

**Verified:** no key contains contractor final values. All four were produced by an AI agent or "by hand" from the raw PDF, independently of Eidos. They are reference estimates, not ground truth.

Cases where a key mismatch should not be counted as a system error:

- **Tank:** the 11 calculated cells are estimates (C3 bottom plate ±10 %, with laps not modelled). A system value that differs within engineering reason is a dispute, not an error. The 3 stated roof weights (FWT C6, SRT C7, CWDT C16) are firm.
- **Piping rows 304 and 306:**
  - Key: 103 for row 304 (4"; the basis includes "7385 (3)") and 8 for row 306 (8"; "7385 (5+1), 7386 (2)").
  - System: 101 and 10. On p.7385 it reads one 4" blind, seven 8" figure-8 blinds and one 8" spacer, and two 8" blinds on p.7386.
  - Exactly 2 units move between the rows, which fits two p.7385 blinds being sized 4" by the key and 8" by the system (8"-P-020-1901/1920/1921).
  - The "8" suction blinds on 8" risers" reading was not checked on the drawing here, and `pid_takeoff_proof.md` once logged two p.7385 4" blinds read as 8". **Disputed, Not Verified**: hold these 4 cells out of the error count until adjudicated.
- **Piping 300# zeros (8 cells):** a policy conflict, explained above.
- **Instrumentation F40 and G258:** the key marks them `not_in_evidence` using a section-level rationale, but stored evidence partly supports a value (see below). These are key-granularity disputes.
- **Instrumentation F266:** the key's 25 VHF handhelds has medium confidence, "area by inference". BOQ section 24 is VHF, so the key reading is plausible. The system's value is the wrong item.

## 10. Domain Findings

### Civil (workbook 3d33dfdb, 6,289 requirements, 77 location columns: 61 General Civil + 16 GI)

- **Cells:** a location matrix (`dimension.kind = location` for all 6,289). Units: m² 2,074, Nos 2,074, m³ 1,037, m 767, t 305, none 32.
- **Execution:** 3,129 executed, 3,159 pending (Verified).
- **Routes for populated cells:** `plan_takeoff` (tagged-legend count) answered 12 of the 13 values: steel and PVC doors and one WC at CHEMICAL HOUSE. One m² paint value (N80) came from compute. Compute was attempted on 1,527 cells and `compute_gap` recorded on 1,113.
- **Top not-found reasons** (sufficiency "missing"): quantity 489, volume 342, area 429 (three spellings), total weight 137, length 86; "location" missing in 461. Compute gaps are geometric derivations (shuttering, excavation, RCC volume) with no dimensions retrieved.
- **Observed failure: location-specific toilet fixtures (rows 122–124).** O122 (Gate House WC, key 2) and F122 (Control Bldg WC, key 3) are not_found. Trace for O122 (run `e36533cb`):
  - 7 queries were run: identification, scope ("…GATE HOUSE"), quantity, attributes, validation and a follow-up. None of them returned p.3259 in its top hits. They hit the spec, the vendor list and pp. 8240–8276, 2262 and 2294. 40 evidence items were considered and 0 candidates found.
  - `census.method = plan_takeoff` skipped with "no tagged symbol of this item on the location's plans".
- **Verified, the pack has the plans:**
  - pp. 3255–3259 are drawing pages with a good text layer and contain "TOILET" (p.3259 also "WC").
  - Region extraction found GROUND FLOOR PLAN, TERRACE PLAN and an ARCHITECTURAL FINISHES SCHEDULE on p.3259.
  - None of these pages contains the words "URINAL" or "BASIN". The fixtures are drawn symbols, not text.
  - The building name on p.3259 is extracted as "HOUSE GATE", in broken word order, so `ILIKE '%GATE HOUSE%'` misses it. The take-off still found the page for the door row O103, which shows its location matcher handles the word order.
- **Likely cause / Missing implementation:** `takeoff.py` counts only *tagged* symbols explained by a legend. Its docstring says: "Untagged symbols (a WC drawn without a tag) are not counted here." Doors carry "PD" tags; WCs, urinals and basins carry none. No route counts untagged fixture symbols.
- **Recommended change:** add a symbol detector for sanitary fixtures. The vector-shape approach of `pid_takeoff` could be reused, or vision on the location's plan pages that the take-off already finds. Feed the location-plan pages into retrieval for count rows.

### Instrumentation (workbook 1e1466ca, 462 requirements, run `fab16b20`, radon, 2026-12-06)

- **Cells:** Nos 350, m 106, sets 6.
- **Routes:**
  - All 48 values come from the tag census (30 with a sum). 102 cells had no census, mostly length rows ("cable length … cannot be derived").
- **Top not-found reasons:** quantity 245, length/total length 85, out_of_scope 11, conflicts 5 (consistent with 336 of 381 key cells being absent from the pack).
- **Traced examples (Verified from stored data):**
  - **F12** (tuning-fork level switches, COT): key 13, Copilot 12. The census spec asked for device = switch, variable L, context "TUNING FORK". It counted LSHHH-1101a…1403a (12). The key adds 020-LAHH-1901a. *Likely cause:* an alarm-coded tag (LAHH) is not mapped to device "switch", although p.7422 describes it as a tuning-fork switch.
  - **F126** (on-off valves, ball & butterfly): key 13, Copilot 18. The census spec devices were shutdown_valve, control_valve and motor_operated_valve ("broad spec sharpened from the data sheet titles"). Tags counted: ROSOV ×13 (1101–1403 and 1901) plus FV-1601/1602/1603/1801/1802. Three DELETED ROSOVs were correctly excluded. *Likely cause:* control valves (FV) were included in an on-off valve row, so the spec is too broad.
  - **F266** (IS hand-held equipment): key 25, Copilot 1. The census was skipped ("not a count of tagged items"). The LLM read "1 no. hand held configurator" from spec p.2335 (HART configurators). The key uses SOW-9900B p.2703, "Intrinsically Safe VHF Handhelds (25 Nos.)", and row 24 is the VHF section. *Observed failure:* wrong item.
  - **F40** (pump with motor and LCS, unsupported): value 4 = 2 + 2 summed from pump data-sheet table lines on p.1012 (020-P-8212 A/B); census skipped. The key says skid internals are vendor scope. *Disputed:* the pack does show pumps, but not that they belong to this row's scope.
  - **G258** (RGB-8+8X2 MCT frame, RT, unsupported): value 1 "stated directly" from spec p.2349, "minimum 1 No. RGB 8+8X2 … for cables from field/sub-station". The source is a unit-020 (COT) spec, but the value was written to the RT column (census unit 010). *Likely cause:* a spec-wide minimum was assigned to an area without area evidence.
- **Applicability:** no NA predictions. The 5 RT/TFMS NA key cells were abstained, so applicability recall is 0 %.

### Piping (workbook 4b204bb5, 692 requirements, latest P&ID re-run `a12a95b2`, 2026-12-06 12:52 UTC)

- **Cells:** NOS 610, MTR 82 (the R-0/R-1 revision columns).
- **Routes:** every populated value cell (24) comes from `pid_takeoff` (vector figure-8 and spacer detection, label by geometry, size and class from the line number, rating from the PMS), plus a sum. On the other NOS rows the census skipped:
  - "not a count of tagged items" on 504 cells;
  - "no tag-unit mapping for R-0/R-1" on 32 cells. *Likely cause:* revision columns are treated as area or unit dimensions.
- **Status:** 23 cells are `CONFLICTING_EVIDENCE` while still populated, because of pid_review flags such as "figure8 take-off is not yet validated on every drawing type". These are review-gated values.
- **Results:** 20 of 32 value cells are exact (was 14 before the P&ID fixes). Wrong: rows 304 and 306 (disputed). Missed: the 8 zero cells (policy). In row 304, 24 symbols on 4-line labels count 4 each (= 96), matching the key's Note 10 multiplier by another route.
- **MTR rows (pipe length), Verified:**
  - **No route exists.** The census never ran on any of the 82 MTR cells. compute_gap reports `gap` on 46 and `not_needed` on 29 ("length must be retrieved"). 81 are not_found.
  - The key notes confirm the pack has no isometrics, GADs, MTO or line lengths, and the P&IDs are not to scale. So "no route" is correct behaviour.
  - **Observed failure:** the one exception, AT9 (½" SCH160 pipe, 106 m), is a VLM "observation (inferred)" whose cited evidence is PMS and spec pages (8096, 1287, 6440…) that state no length. It is the only unsupported Piping write and should be blocked by policy: an inferred VLM value must not be accepted as a quantity.

### Tank (workbook 31931d60, 65 requirements, all kg)

- **Run date vs model switch, Verified:**
  - The current answers are run `4b847ed6`, 2026-12-04 08:06–08:31 UTC, with provider and adjudicator qwen38.
  - This is before the radon switch (evening of 2026-12-04) and before the orchestration and sufficiency instrumentation. The answers have no `orchestration` or `sufficiency` keys.
  - Tank has not been re-run since. Current Tank numbers therefore measure an old pipeline.
- **Routes:** none produced a correct value. compute_gap ran on 62 cells (planner "think gap") and found, for example, "shell_plate_thickness … not stated in the evidence" and "bottom_plate_diameter … not stated". Roof-structure rows were marked `not_needed` because "no stated weight … available". All 63 not_found answers have **0 stored evidence rows**.
- **Why the 14 key values were missed:**
  - **Verified, the data exists:**
    - ET-0001 p.3233 has a vector text layer containing ID 66000, annular and shell thicknesses (S1…) for the shell calculations.
    - The stated roof-structure weights "6.50 T / 8.78 T / 15.02 T" exist in the OCR text of scanned pp. 5131–5133. These 3 cells need only retrieval and a diameter-to-tank join.
    - MDS p.8456 is raster (819 characters of text); its shell-course table was not extracted.
  - *Likely cause:* retrieval found none of these pages for the component rows. The run stores no retrieval trace, so this cannot be confirmed: **Not Verified**.
- **Unsupported writes, Observed failure:** CWDT C5 (pipe davit) = 123,000 kg and SRT C6 (roof platform) = 77 kg, both "stated directly in 3 sources" (pp. 3183, 36). 123,000 is the ET's "APPROX ERECTION WEIGHT PER ITEM" for a whole tank. 77 is most likely the 77,000 kg whole-tank figure with its unit or scale dropped (Likely). A whole-tank weight was written into component rows.
- **Recommended change:** re-run Tank on the current pipeline; reject tank-total weights for component rows; route weight rows to compute with the ET p.3233 dimensions.

### Electrical (workbook a78112be, 239 requirements, run e726a826, 2026-12-06)

Every check below is a pack-wide regex over `pages.full_text`, `information_objects.content_text` and `table_rows.row_data`.

**Pack-level [V]:**
- Of the 224 electrical-tagged tables, 3 have a quantity-like header (motor starts, a pipe-sleeve note, thermistors) and **0** have a rate, amount or price header.
- No page contains `A2XFY`, `2XWY`, `630 sq`, `M25×1.5`, "lightning earth", "electronic earth" or "4-way junction box".
- The Electrical SOW (p. 2161) lists "Cable schedule" as a contractor deliverable.
- The pack's electrical drawings are EIL *standard installation* drawings (pp. 5585–7070). It has no electrical layouts, cable schedules or MTOs.

```sql
SELECT p.page_number, p.page_family FROM pages p
WHERE p.document_version_id='38ef30e8-…' AND p.full_text ~* '<pattern>';
SELECT p.page_number, r.row_data FROM table_rows r JOIN extracted_tables t ON t.id=r.table_id
JOIN pages p ON p.id=t.page_id WHERE p.document_version_id='38ef30e8-…'
  AND r.row_data::text ~* '(qty|quantity|"nos?\.?")' AND r.row_data::text ~* '(cable|earth|gland|lighting|tray)';
```

| Row / item (unit) | (a) In pack? | (b) What Copilot retrieved | (c) Adjudication | Class |
|---|---|---|---|---|
| 20 Safety Earth Pits (No) | 20 pages mention earth pits; **no quantity**. p.5447 (6-52-0040, PLC spec): "minimum of two (2) … earth pits … in each Control room" (system earth, a per-location rule) | 5447, 6539, 6545, 6686 (visual). N1 and Q3 were **10/10 doc_number** items from pp. 5415–5430 | conflict; missing `total_quantity_for_all_locations`; 2 out-of-scope rejections | (1) + (5) correctly rejected; "conflict" status is misleading |
| 21 Electronic Earth Pits (No) | Term absent | Same 5447 hit (lexical+text) | **Value 2 nos accepted** ("stated directly"), conflict flagged | **[OF] (4) misinterpretation.** A per-location PLC minimum was taken as the BOQ quantity. True class (1). This is the workbook's single filled cell. |
| 23 Lightning Earth pit (No) | Absent | Q3 via_documents → first tables of the SOW (2151, 2155, 2156, 2162, 2163); 6547; visual 4395 | not_found, missing quantity, 0 candidates | (1) |
| 45 1C×630 mm², 33 kV, A2XFY (Mtrs) | Absent | **Query text became "SQ MM KV XFY"**. Hits: 7059, 6337, 6580–6586, 3285 | not_found, missing total length | (1); query construction would also have caused (3) |
| 89 Gland M25×1.5 for 16 mm² (Nos) | Size absent. Gland specs exist: 6-81-2048 (pp. 5700–5704, scan) and 6-52-0048 (pp. 6362–6369); neither has quantities | 6178, 2553, 3291–3301, 8014–8016, 3267–3273. **5700–5704 never retrieved**; 6368 by visual only | not_found | (1) for quantity; (3) for the identifying spec |
| 162 Ladder tray 300 W×100 H (Mtrs) | Std drawing 7-51-0333 (5591–5593) has dimensions only. p.2162 "750MM tray, Quantity 2/5/3 nos." is a count of **tray tiers for space reservation**, not a length, and a different width | 5591–5593 filled 10/10 slots in 6 queries; 2162 not retrieved | not_found; missing = `item_description, width, height, material_specification` (not length). **Follow-ups F1.2 and F2.1 searched "width" and "height".** | (1) + (6). [OF] Follow-up rounds were spent on specification attributes. |
| 247 Flameproof well-glass LED fixture (Nos) | DS-1021 pp. 8006–8008: fixture-type schedule (S.NO / FIXTURE NO / DESCRIPTION / WATTAGE), **no quantity column** | 8006–8008 rows (doc_number+lexical+text), 5589–5596, visual 8006/8007 | conflict; 3 rejected candidates (S.NO and wattage numbers, not quantities) | (1) + (5) correctly rejected |
| 268 4-way lighting JB (Nos) | Absent; JB spec 6-81-1061 (6049–6053) has no quantities | 5477–5484, 8322, 6049–6051, 4658–4660. Q2 text included the parent "STREET LIGHTING POLES" | not_found | (1) |

**Conclusion [V].** For all 8 cells the pack has no quantity source. The 235 not_found results are mostly correct absence. The real defects are:
- one accepted misreading (row 21)
- "conflict" statuses on rows with no candidate
- query and evidence-loss mechanisms (section 5) that would hide quantities in packs that do contain them

Unit rates and amounts are irrelevant here: no electrical rate or amount table exists.


---

## 11. Root-Cause Matrix

| # | Symptom | Cause (verified or hypothesis) | Supporting evidence | Impact (cells) | Confidence |
|---|---|---|---|---|---|
| R1 | 1.1% of all cells filled | Most target quantities are absent from this front-end pack (no isometrics, layouts, cable schedules, MTOs) | Keys: 85 of 1,165 key cells have values. Electrical: 8 of 8 deep-dive cells have no quantity source. Piping key: 618 cells need isometrics or GA drawings. SOW p.2161 lists the cable schedule as a deliverable. | Most of 7,747 | High (Verified for the keyed cells; extrapolated for the rest) |
| R2 | 3,159 Civil cells never ran | Applicability agent: 2,269 not applicable, 890 "unsure" → `review`. `review` and `not_applicable` are skipped (`graph.py:903-917`, `runner._todo:599`). Review is never revisited (`applicability.run_agent:398`); no bulk override (`api_workbook.py:295`). | DB: Civil run skipped 3,160. 890 cells have 0 answers and status `pending`. | 890 certain; up to 2,269 more if the not-applicable decisions are wrong | High |
| R3 | Not-applicable decisions are unverifiable | The agent decides from location name and description text only; no evidence is consulted | `applicability.run_agent` prompt v3 inputs. 12/12 sample plausible; 155 structural not-applicable cells, some debatable (BJ136, BK54). | 2,269 | Medium |
| R4 | About 683 cells never enumerated | Numbered rows without a unit become `note` (`profiler.classify_rows:287`, `include_unitless_items=false`) | Civil 11 rows × 61 columns = 671; Instrumentation 10; Electrical 2. Only a profile note records it. | 683 | High |
| R5 | Civil fixture counts missed | No route counts untagged symbols. `takeoff.py` counts only legend-tagged codes (docstring: untagged WCs not counted). The plans exist (pp. 3255–3259). | O122/F122 trace: 7 queries, p.3259 never in the top hits; take-off "no tagged symbol" | Civil fixture rows × buildings with toilets (key: 11 of 13 misses) | High |
| R6 | Tank 0 of 14 | Stale run (2026-12-04, previous model, no tracing). Pages holding the data (ET p.3233, pp. 5131–5133) were not retrieved. Component rows accepted whole-tank weights. | `copilot_runs` 4b847ed6. 63 not-found answers with 0 evidence rows. C5 = 123,000 kg "erection weight per item". | 14 keyed (65 total) | High (cause of the non-retrieval is Not Verified: no trace stored) |
| R7 | Instrumentation miscounts | Census device-class mapping: LAHH (tuning-fork switch) not in class "switch"; FV control valves included in an on-off valve row | F12 12 vs 13; F126 18 vs 13 (stored census tags) | 2–5 keyed cells; the pattern likely affects more rows | High |
| R8 | Wrong values accepted from the vision model | VLM candidates skip `validate_candidates` (`investigate.py:251-262`) | 2 of 2 VLM-valued answers wrong (Piping AT9 106 m; Sq.m row "2") | Small count, high risk | High |
| R9 | Quantities lost in retrieval | Digits removed from query subjects (`planner.py:551`); doc_number weight 2.0 + `ORDER BY page_number LIMIT 6`; numeric fragments under 8 characters not embedded; 24 × 500-character adjudication window | Electrical: "SQ MM KV XFY"; 230 of 343 doc_number queries returned only doc_number items; 15,923 numeric fragments | Every size- or rating-distinguished row (Electrical > 100 rows); real gain depends on the pack | Medium (mechanism verified; gain on this pack is low because the sources are absent) |
| R10 | Cells empty with no way to tell why | No absence probe; stage trace and examined evidence not persisted for not-found answers; rejected candidates reduced to `{"reason"}` (`graph.py:560`) | 8 evidence rows for 239 Electrical cells; `RetrievalOutcome.trace` never stored | All 4,118 not-found answers | High |
| R11 | Headline accuracy overstated | Evaluator counts correct blanks and never-run cells as correct (`evaluation.judge:403-410`; `status.py:58,183` maps no-answer to NEEDS_MORE_EVIDENCE, a "not found" status) | Instrumentation 95.3% overall vs 73.5% on value cells; Civil hides 3,159 never-run cells | Reporting | High |
| R12 | Retries never happen | Not-found answers set the requirement to `answered` (`answers.py:245`); `_todo` skips them unless `force` (`runner.py:607`) | Code; runs needed `force=true` | Any re-run after a fix | High |
| R13 | Review signals dropped | P&ID review notes other than 2 kinds don't force review (`pid_takeoff.py:1294`); `n_investigate` drops `stopped` (`graph.py:642-645`); an assumed unit only warns (`validation.py:369`) | Spacer answers `calculated` with "190 unread labels"; 4,359 answers lack a stop reason | Trust in auto-accepted values | High |
| R14 | Evidence sheet not delivered | Approved export saves `_evidence.xlsx` separately; the API returns only the workbook (`routers/copilot.py:236`) | Code | Traceability for every approved cell | High |

## 12. Prioritized Remediation Plan

Priorities are ordered by **expected additional correct cells per unit of effort**, with no rise in unsupported values. "Expected impact" is an estimate wherever the evidence-available denominator is unmeasured. Those cases are marked "Unknown until P0-1".

| ID | Change | Files and functions | Expected impact | Risk | Effort | Depends on | Validation test |
|---|---|---|---|---|---|---|---|
| **P0-1** | **Measure the answerable denominator.** (a) An absence probe per requirement: an exhaustive regex or lexical scan of `pages.full_text` and `table_rows.row_data` for the item's key tokens plus a quantity pattern, with zero-hit proof stored on the answer. (b) Expand the Civil key with a stratified sample of about 150 cells across m²/m³/m/t/Nos rows and locations. | New `copilot/absence.py`, hooked into `graph.n_validate`; `evaluation.py` reports answerable coverage | Turns the 60–80% question into a measurable number. No cells are filled directly. | Low | 1–1.5 d | none | `test_absence_probe_records_zero_hits`; the evaluator prints "answerable = …" |
| **P0-2** | **Close precision holes before scaling up:** VLM candidates through `adjudication.validate_candidates` + `location_mention_filter` + `value ∈ text_seen` + field ∈ missing_fields; every P&ID review note → `review_required`; an assumed unit forces needs_review; component rows reject whole-object totals for the Tank weight scope | `investigate.py:251-262`, `pid_takeoff.to_adjudication:1294`, `validation.py:369`, `adjudication.scope_check:538` | −4 or more wrong values (AT9, the Sq.m row, Tank C5/C6, Electrical row 21) | Low | 0.5–1 d | none | `test_vlm_candidate_must_appear_in_text_seen`; `test_pid_review_note_forces_review`; `test_component_row_rejects_whole_tank_weight` |
| **P0-3** | **Run everything that should run:** a bulk applicability override and/or `review` → run by default (`ambiguous_action: work` already exists for rule cells); have `run_agent` re-ask its own "unsure" decisions; give not-found answers a `retryable` status so later runs pick them up without `force`; record unitless rows as `excluded` requirements with a reason | `applicability.py` (`run_agent:398`, `override:495`), `api_workbook.py:295` (bulk endpoint), `answers.py:245`, `runner._todo:604-607`, `requirements.build_requirements:193` | Civil: 890 cells executed. Gain in correct cells: Unknown until P0-1. Denominator gets an honest +683. | Low | 0.5–1 d | none | `test_review_cells_are_run_or_reported`; `test_not_found_is_retried_without_force`; `test_unitless_rows_are_accounted` |
| **P0-4** | **Re-run Tank on the current pipeline** and route weight rows to `compute` with ET p.3233 dimensions; read the stated roof weights (pp. 5131–5133) | Operational run; `compute.plan_computation` (variables from evidence); retrieval hint via a doc_number query on ET-0001 (from the row's identifiers, not hardcoded) | Up to 14 keyed cells (3 stated, 11 within the key's 2–10% tolerance) | Low | 0.5 d | P0-2 (tank-total guard) | Tank eval: value recall > 0 with no unsupported values |
| **P1-1** | **Untagged fixture take-off for Civil:** count WC, urinal, wash-basin and sink symbols on the location plans that `takeoff` already finds. Reuse the vector-shape approach of `pid_takeoff`, or VLM counting on a plan crop with evidence boxes. | New route in `takeoff.py` (or `fixture_takeoff.py`), wired through `graph._plan_takeoff` | Civil toilet-accessory rows × buildings with toilets (key: 11 of 13 misses). Total Unknown until P0-1. | Medium | 1.5–2 d | P0-3 | Synthetic plan with 3 WCs → 3; O122/F122 match the key |
| **P1-2** | **Census device-class mapping:** alarm-coded switch tags (LAHH tuning fork) → switch when the data sheet says switch; exclude control valves (FV) from on-off valve rows unless the spec says "control" | `census.py` classification rules and ruleset `copilot_census` (configuration, not code branches) | F12, F126, plus similar rows | Low | 0.5 d | none | `test_lahh_tuning_fork_counts_as_switch`; `test_on_off_row_excludes_control_valves` |
| **P1-3** | **Retrieval evidence-loss fixes:** keep normalised size and rating tokens (`630SQMM`, `33KV`, `M25`) as soft identifiers; rank doc_number tables by term overlap and cap them at k slots per query, with a weight below 1 for dependency-derived identifiers; aim follow-ups at the quantity, not specification attributes | `planner.subject_terms:551`, `retrieval` doc_number stage, `orchestrator.follow_up_queries:394` | Low on this pack (sources absent); high on packs that contain schedules | Medium | 1 d | P0-1 (to measure) | Golden retrieval tests: a known schedule page in the top-k for a sized row |
| **P1-4** | **Persist the evidence trail for every answer:** the retrieval stage trace, the handles the model saw, rejected candidates with reasons; hash the code version into the retrieval cache key | `graph.n_persist`, `answers.persist`, `graph.py:560`, `caches` `CONFIG_CODE_VERSION` | Makes failure classes (3)–(5) provable per cell | Low | 0.5–1 d | none | `test_not_found_answer_stores_examined_evidence` |
| **P1-5** | **Evaluation honesty:** headline value-cell recall and precision; a separate abstention score; a NEVER_RUN status outside the not-found statuses; EXISTING_KEPT instead of NOT_APPLICABLE; stamp the run id | `evaluation.py`, `status.py:57-58,183` | Reporting only | Low | 0.5 d | none | `test_never_run_is_not_counted_as_abstention` |
| **P2-1** | Deliver the evidence workbook with approved exports; block approved writes that have no support or calc-input evidence; add page_id and bbox to Sources | `writeback.py:366-380`, `routers/copilot.py:236` | Traceability | Low | 0.5 d | none | `test_approved_export_returns_evidence` |
| **P2-2** | Compute guards: block count × dimension = length plans and literal description numbers; remove "averaging / equal split" from the gap prompt; drop QTY from `value_headers.length` | `compute.validate_plan:575`, prompt `copilot_computation_planner_gap`, adjudication policy | Prevents future unsupported lengths | Low | 0.5 d | none | `test_plan_rejects_count_times_dimension_for_length` |
| **P2-3** | Plan-cache key completeness (`_applicability.action`, `calculation_required`, alias, identifier and unit ruleset versions); per-tag `document_version_id`; revision-supersession filter | `caches.plan_key`, `census.py:1279`, `takeoff.py:315`, `pid_takeoff.py:1277` | Correctness on multi-version packs | Low | 1 d | none | Unit tests per item |
| **P2-4** | **Business decision, not a code fix:** obtain detailed-engineering documents (isometrics, layouts, cable and instrument schedules, MTOs), **or** introduce a clearly separated "estimate" mode (norms and ratios, labelled, never mixed with evidence) | Product decision | The only path to 60–80% of *all* cells | — | — | Client | — |

## 13. Five-Day Execution Plan

The order maximises *verified* evidence-backed coverage while keeping unsupported values at or below today's level.

| Day | Work | Exit criteria |
|---|---|---|
| **1** | P0-2 precision guards; P0-3 run-coverage fixes (bulk override, retryable not-found, excluded rows); P1-5 evaluation statuses | All new tests pass; evaluator shows never-run, abstention and value metrics separately; no change to existing values |
| **2** | P0-4 Tank re-run with the compute route; run the 890 Civil review cells; re-check a 10% sample of Civil not-applicable decisions against the location's plans | Tank value recall > 0 and unsupported ≤ 0; Civil executed count rises by 890 with per-cell outcomes |
| **3** | P0-1 absence probe and Civil key expansion (~150 stratified cells); P1-2 census mapping | Answerable denominator reported per domain; F12 and F126 correct |
| **4** | P1-1 untagged fixture take-off on Civil location plans; P1-4 evidence-trail persistence | Fixture rows match the key on Gate House and Control Building; not-found answers store examined evidence |
| **5** | P1-3 retrieval fixes behind a ruleset flag; full re-run of all five workbooks; evaluation against all keys with the new metrics; write-up of the answerable vs total coverage | One table per domain: total, executed, answerable, populated, correct, unsupported; regression suite green |

## 14. Acceptance Tests

Synthetic unless marked "pack". Each one prevents a regression found in this audit.

**Accounting**
- `sum(keep, not_applicable, review, excluded, work) == total` per workbook.
- Every requirement has exactly one terminal state after a run: answered, not_found, needs_review, conflict, not_applicable, excluded or never_run.

**Review cells**
- After a run with the default options, no requirement has action `review` and no answer, unless it is reported as `awaiting_applicability` in the run summary.

**Retry**
- A `not_found` answer is re-processed by the next non-forced run after the corpus or policy changes.

**No zero for absence**
- No current answer and no written cell holds `0` unless a cited evidence text contains a printed `0` for that field. This already holds; keep it as a DB-level check.

**No description echo**
- A row "PILE 25 M LONG" with no other evidence produces no value of 25 (adjudication, compute and VLM paths).

**VLM grounding**
- A VLM candidate whose value is not in `text_seen`, or whose field is not a missing field, is rejected.
- Fixtures: "ASTM A106" must not yield 106 m; "SA 2½" must not yield 2.

**Scope**
- A component row (e.g. "pipe davit") rejects a value whose evidence says "erection weight per item" or "per tank".

**P&ID review**
- Any take-off review note gives a status other than `calculated` or `supported`.

**Unit**
- An assumed unit gives `needs_review`.
- A count × dimension expression is rejected for a length row.

**Evidence trail**
- A `not_found` answer stores the examined evidence references (kind, id, page, method, rank) and the stage trace.

**Export**
- The approved export returns the evidence workbook.
- Every written cell has at least one support or calc-input evidence row with page_id.
- Re-export with zero approvals is byte-identical (existing test).

**Evaluation**
- Never-run cells are not counted as abstentions.
- The headline metric equals value-cell exact recall.
- Key zeros paired with a reasoned "none present" skip are reported separately.

**Pack regression (read-only data, live models)**
- Instrumentation value recall ≥ 25 of 34 with unsupported ≤ 9.
- Piping value cells ≥ 20 of 32.
- Tank value recall > 0 after P0-4.
- Civil O122 and F122 after P1-1.

## 15. Open Questions and Required Data

1. **Answerable denominator for Civil.** The Civil key covers 43 of 6,289 cells and only Nos rows, while most Civil cells are m², m³, m or t. Whether GA drawings in the pack carry enough dimensions for area and volume take-off is **Unknown**. It needs the expanded key (P0-1b).
2. **Correctness of the 2,269 Civil not-applicable decisions.** The sample is plausible (12 of 12), but the decisions are unverified against drawings. A reviewed sample is needed.
3. **Ground truth.** No key holds contractor or client final quantities. A completed BOQ for this or a comparable project is needed to measure real accuracy.
4. **Piping rows 304/306.**
   - The system reads two p.7385 pump-suction blinds as 8": they sit on pipes fed by the 8"-P-020-1920/1921 risers.
   - The key reads them as 4".
   - The lead auditor checked the drawing crop earlier in the session; the evaluation auditor did not check it independently.
   - Needs an engineer's adjudication.
5. **Key policy on zeros.** Should "none drawn" (Piping rows 312/313/315/316) be scored as agreement with the system's reasoned skip, given the rule that a blank is never 0?
6. **Model behind 61 Civil applicability decisions** (row 103, cache entry `model: "client"`): **Unknown**.
7. **YAML-to-DB ruleset seeding path and hidden rows/columns:** not traced. The hidden-rows impact is **Unknown**; none were found in the five workbooks.
8. **Ingestion pipeline code** (Docling region extraction, table detection on scanned pages): only its stored outputs were audited, not its code. Why 2,248 scanned pages have no extracted tables is **Not Verified**.
9. **Whether the client can supply detailed-engineering documents**, or accepts a separated estimate mode (P2-4). This decides whether 60–80% of all cells is a meaningful goal.

---

## Appendix: Audit working files

The per-area working files are in the session scratch folder `…/scratchpad/audit/`, which is not part of the repository:
- `sec_architecture_trace_excel.md`
- `sec_accounting.md`
- `sec_retrieval_electrical.md`
- `sec_planner_quantity.md`
- `sec_eval_domains.md`
- fresh read-only `copilot-eval` outputs (`*.json`, `*.md`)

They are reproduced here, edited and reordered. The SQL used is included in the sections.
