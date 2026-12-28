# HRRL BOQ Copilot: is the data enough to complete the client requirement?

*Review date: 2026-12-04.*

**Scope**
- The 5 HRRL BOQ/MTO workbooks.
- The processed Afcon pack: version `38ef30e8…`, 10,706 pages, with docling graph, text index and ColQwen visual index.
- The Eidos Copilot layer as built and merged into live Eidos.

**Method**
- Every figure below was checked against the pack, read-only: SQL on the graph, the stored per-page words and page renders.
- One audit per domain. The detailed evidence is in [`boq_audit/`](boq_audit/).
- The headline claims were re-checked by the lead reviewer.

**Model assumption:** Qwen3.8 dense 27B (`qwen38`, thinking on) for both reasoning and vision. The endpoint was not yet serving when this was written (HTTP 503), so the model-dependent figures are expectations, not measurements.

The companion document [`BOQ_ACCURACY_EVIDENCE_ANALYSIS.md`](BOQ_ACCURACY_EVIDENCE_ANALYSIS.md) gives the accuracy per domain with the evidence rows.

---

## 1. Verdict in one paragraph

The architecture is right, but **the data is not enough to complete these BOQs.** The pack is a **tender / basic-design package**: specifications, data sheets, design basis, EIL standards, "guide" GA drawings and geotechnical plots. The documents themselves say that the quantity sources are **contractor deliverables still to be produced**:
- the electrical scope of work: "Contractor shall develop detailed drawings…", cable schedules (p. 2161–2162);
- the instrumentation scope: instrument index, I/O list, cable and JB schedules (pp. 2369–2372, 2712–2713);
- the tank VDR: the shell, bottom and roof layouts named in the weight sheets are post-order vendor drawings (pp. 3176–3177);
- the civil drawings: every building GA is a "GUIDE DRAWING… contractor shall redesign" (e.g. p. 3259).

No retrieval or agent design can read a quantity that is not in the documents. Across all five workbooks, about **4 % of the ~8,000 open target cells** can be filled with evidence today; Tank (≈25 %) and Instrumentation (≈11 %) are the best domains. The rest must honestly stay `not_found` until the documents in §6 are supplied.

> **Correction of my earlier estimate.** The Copilot plan (2026-12-03) estimated "35–55 % of target cells filled". That estimate assumed the pack contained detailed-engineering inputs: isometrics with BOMs, cable schedules, instrument index, IFC structural drawings with BBS. The audit shows it does not, so that figure is withdrawn and replaced by the measured figures below.

---

## 2. Your understanding, point by point

| Your statement | Verdict | What the code / data actually show |
|---|---|---|
| "We have the docling-graph and vision agentic RAG." | ✅ Correct | 10,706 pages processed; 317k text + 16k TOC + 11,110 ColQwen points (10,706 pages + 404 view crops); Evidence agent with visual zoom, sheet-title matching and named-subject filtering (2026-12-03). |
| "The Copilot has a spreadsheet understanding module." | ✅ Correct and proven | Profiler → schema agent → HITL #1 → normalisation ran on **all 5 real workbooks**: 7,839 requirements (Civil 6,289 · Piping 692 · Instrumentation 462 · Electrical 239 · Tank 157). |
| "Query construction along with a caching module." | ✅ Correct | `planner.py` (LLM, JSON) with `query_plan_cache` keyed on description, unit, discipline, parent, location, attributes and schema / prompt / model versions. `retrieval_cache` is keyed on the corpus snapshot. |
| "Don't hardcode; template-aware agents because spreadsheets will vary." | ✅ Correct and respected | No discipline literals in `src/eidos/copilot/*` (only doc examples). Discipline differences live in the approved schema and the DB rulesets. The tank workbook (not in the original review) was profiled without code changes. |
| "We take **all** the evidence for each query and compute the answer." | ❌ **Not true today** | Retrieval is **top-k bounded**: hybrid 20, tables 6, rows 12, visual 6, at most **24 evidence items per requirement** (`config/seed/copilot/query.yaml`). That is right for "find the value". It is **wrong for counts and sums spread over many pages**, e.g. 31 pressure gauges across 11 data-sheet pages, or 64 MOVs across 19 pages. Counting needs an **exhaustive enumerate-and-classify** step (§5 F1). |
| "Compute from graph + text + vision evidence." | ✅ Partly | `calc.py` is deterministic: it sums *distinct* records, converts units, checks arithmetic and keeps the formula and inputs. It can only sum what retrieval returned (see the row above). There is no **geometric calculator** (tank plate weights, areas from plan grids) yet. |
| "For schematics we go through the **legends** on the page." | ❌ **Not implemented in the Copilot** | The knowledge base (979 concepts: 330 legend symbols, 635 abbreviations) is used only by the chat Evidence agent (`kb_lookup`). The Copilot's retrieval and adjudication never consult it. There is also no **instrument tag grammar** (ISA function letters), so the Copilot cannot tell a gauge `020-PI-1101` from a transmitter `020-PT/PI-1601`. |
| "Using **deepagents**." | ⚠️ Partly | The Copilot fill is a **LangGraph** `StateGraph` per requirement with bounded VLM investigation (`investigate.py`). deepagents is used only in the chat Evidence agent. That split is deliberate and correct for a BOQ: deterministic, repeatable and auditable steps for the fill, and agentic exploration only when evidence is insufficient. Keep it. |
| "With an advanced agentic vision RAG we can achieve a better outcome for **all** domains." | ❌ Not with this pack | Better models raise the accuracy of what is **present** (vision reads of raster data sheets and outlined-text P&IDs). They cannot create quantities that are **absent**. Five of the five domains are limited by data, not by the model. |

---

## 3. What the pack contains (inventory)

By EIL department code (field 3 of `B224-020-<dept>-…`); full table in the audit method notes.

| Content | Pages | Comment |
|---|---|---|
| EIL standards (dept 00 and 01–07, 11, 13) | ~3,700 | Mostly **scanned**: typical details, supports, flanges, earthing. No project quantities. |
| Project procedures (dept 86) | 978 | Mostly scanned. No quantities. |
| Basic-design packages (BDEP) COT `SPCBDEP-002` (unit 020) and RT `BDEP-001` (unit 010) | 306 + 85 | **The richest quantity source**: process data sheets per instrument type, line schedules, equipment lists. P&IDs are present but **text-as-outlines** (no text layer). |
| Instrumentation / electrical (dept 16, 17, 10, 20) | ~1,500 | Specifications, design basis, scopes of work, data-sheet *forms*, typical drawings. No cable or instrument schedules. |
| Civil / structural / architectural (dept 81) | 688 (229 "drawing") | **205 of 229 drawing pages are geotechnical report plots** (`B224-020-81-47`). About 10 real drawings: 8 building GAs (all "guide drawings"), plot plan, grading. |
| Mechanical / tanks (dept 80) | 370 | Tank data sheets are **raster images** (DS-3001…3004). Engineering Table ET-0001 (text): course thicknesses, approximate erection weights. |
| Piping (dept 79, 83, 44) | ~550 | **Piping material specification** B224-6-44-0005-9900 (pp. 1261–1395, clean text). Line schedules for about 250 COT lines (no lengths). **No isometrics, BOMs, GADs or MTO.** "Sample Piping GADs" (pp. 7643–7651) belong to another job and must be excluded. |

---

## 4. Domain results (summary; evidence in the companion document)

The percentages are of the **open target cells** in each workbook. "Correctness" is the expected share of *filled* cells that are right: within the stated tolerance of the value the pack supports. Agreement with the client's final BOQ is lower wherever detailed engineering changed the design.

| Domain | Open target cells | Stated in pack | Computable (count / measure / calculate) | **Fill with evidence** | **Expected correctness of filled cells** | Must stay `not_found` |
|---|---|---|---|---|---|---|
| **Tank MTO** | 65 weights (+4 totals; Sheet1 already filled) | 5 % | 20 % good + ~22 % rough | **25 %** (45 % incl. rough) | **≈90 %** within ±10 % of the pack basis; ≈60 % within ±10 % of the client's "NOW" | 55 % |
| **Instrumentation** | 456 (462 − 6 existing) | 1 % | 10 % (tag counts in data sheets, typicals) | **11 %** (13 % with P&ID vision) | **≈70 %** exact; ≈85 % within ±20 % | 86–89 % |
| **Piping, quantities** | 692 (346 rows × R0/R1) | 0 % | 3–5 % (P&ID-countable blinds and spacers) | **≈4 %** | **≈50–60 %** | ≥95 % |
| **Piping, attribute validation** *(different deliverable)* | ~283 non-bolt rows | — | ≈90 % of rows checkable against the PMS | **≈90 %** of rows | **≈95 %** (deterministic table look-up) | — |
| **Electrical** | 239 | ≈0 % | 4–6 % (by design rule or assumption) | **≈5 %** | **≈30–50 %** | 94–96 % |
| **Civil** | ~6,541 (6,405 General Civil + 136 GI) | ≈0 % | 3–4 % (8 building GAs + site layout) | **≈3–4 %** | **≈55–65 %** within ±15 % | ≈96 % |
| **All quantity cells** | ≈8,000 | <1 % | ≈4 % | **≈4 % (≈330 cells)** | **≈62 %** weighted → **≈200 correct cells** | ≈96 % |

Without Civil (whose 61 locations × 105 items dominate the cell count): **≈7.5 % filled (108 of 1,456), ≈65 % correct (≈71 cells)**.

How the totals are worked out (mid-points):
- Filled: Civil 225 + Electrical 12 + Instrumentation 52 + Piping 28 + Tank 16 = **333**.
- Correct: 225 × 0.60 + 12 × 0.40 + 52 × 0.70 + 28 × 0.55 + 16 × 0.90 ≈ **206**.

---

## 5. Flaws found

### 5.1 Pipeline flaws (fixable, mostly at query time, without reprocessing the pack)

| # | Flaw | Effect | Fix |
|---|---|---|---|
| **F1** | Top-k retrieval used for counts and sums | Counts are capped by k and silently incomplete. | Add a **census step** that enumerates every matching record (graph SQL + stored words) for requirements whose plan says count or sum. Bounded by document scope, not by k. |
| **F2** | No instrument tag grammar | `PT/PI-1601` (transmitter) gets counted as a gauge. The graph's `entities` table already split 20 composite tags into false bare "PI" entities. | Parse ISA function strings from configuration, not code. A composite tag is one instrument; the classification is the full function set. |
| **F3** | DELETED columns not recognised | Overcounts: MOV 80 vs 64, PSV 30 vs 27, AE 35 vs 32, ROSOV 16 vs 13, tank PT 15 vs 12 (27 COT data-sheet pages carry DELETED, e.g. p. 7395). | Column-status detection on data-sheet tables; exclude DELETED and HOLD. |
| **F4** | Duplicate and colliding pages | DS-2219 is printed twice (pp. 7435/7436). DS-2723 is used for two different sheets. | Dedupe by tag, never by page. |
| **F5** | Legends and KB unused by the Copilot | Symbols on schematics can't be mapped to BOQ items. | Pass `kb_lookup` (legend symbols, abbreviations) into adjudication and VLM investigation prompts. |
| **F6** | Outlined-text P&IDs and raster data sheets unread | The tank MDS shell-course tables and the P&ID tags are invisible to text and graph search. | Targeted vision reads of about 30 known pages (P&IDs pp. 7377–7389 and 7675–7680; MDS pp. 3249–3252 and 8454–8458) with the 27B model, cached. This is additive, and **your go is needed** before storing results. |
| **F7** | No geometric calculator | Tank plate weights, floor areas and finish areas need deterministic geometry with evidence-linked inputs. | Add calculators (shell course, annulus, disc, cone, rectangle from grid) to `calc.py`, each input citing its evidence. **Built generically (2026-12-04):** the agent plans each computation, code evaluates it with dimensional analysis, and constants / reference tables are configuration; see [`COPILOT_COMPUTATION.md`](COPILOT_COMPUTATION.md). |
| **F8** | No "not applicable" status | Template cells that don't apply to this project look like failures: a "Jetty" column, Ø750/Ø1000 piles where the pack says Ø500, "sludge relief" where it means "surge relief". | Add `not_applicable` (with reason) alongside `not_found`, so a reviewer can tell "absent" from "irrelevant". |
| **F9** | Revision mixing | The workbook's BID uses older tank heights (12.5/11.25 m) than the pack's rev D (13.3/12.1 m), and NOW uses a contractor GAD not in the pack. Civil layouts disagree by revision (p. 1002 rev A vs p. 988 rev 2). | Revision-aware selection: latest revision wins, the revision is stored on every value, and conflicts are surfaced. |
| **F10** | Area mapping implicit | COT = unit 020 and RT = unit 010 is true for the two BDEPs. | Put this in the location/alias registry (configuration), approved at HITL #1. Never infer it in code. |

### 5.2 Data flaws (the main limitation; only the client can fix these)
- Quantities are **contractor deliverables not yet produced** (stated in the scopes and VDRs quoted in §1).
- The key electrical drawings are **listed as attachments but absent**: COT key single-line diagram B224-020-16-50-00001 and area classification B224-020-16-50-06010 (p. 2164).
- **Only 8 of 61 civil locations** have their own drawing.
- **No piping isometrics, BOMs or MTO**, and no utility/drain line lists (A93A, A94A, A3A, A33A).

### 5.3 Workbook defects (flag to the client; never "fix" silently)
- Tank: `K23 = =#REF!/1000`; implausible E12/E13; empty totals, so K49 and K74 return 0; column-A curb-angle labels disagree with ET-0001.
- Piping: 40 rows with internal inch/mm or bolt-size mismatches (e.g. row 22 is 20″ with 450 mm); 4 attribute conflicts with the PMS found in a 24-row sample.
- Civil: the template was built for another project (Mecon notes, Jetty column); `I63 = =94+75+102+82+77` (430 MT) has no supporting evidence.

---

## 6. What to request from the client (largest accuracy lever)

| Domain | Documents | Expected fill after receipt (estimate) |
|---|---|---|
| Instrumentation | Instrument index (with unit/area), I/O list, instrument cable and JB schedules, tray/duct layouts, hook-up drawings with BOM, FAS/CCTV/PA/ACS device layouts, IFC P&IDs, TFMS vendor configuration | 60–75 % |
| Electrical | COT key SLD, area classification, filled load list, cable schedule, earthing / lighting / tray layouts | 70–80 % |
| Piping | Isometrics with BOM (or the 3D-model MTO), piping GADs, utility/drain line lists, U/G piping layouts, tie-in list | 70–85 % |
| Tank | Contractor post-bid GADs and the VDR detail drawings (shell, bottom and roof layouts, floating roof, roof structure, stairs, COD/manway) with weight tables | 80–90 % |
| Civil | Civil BOQ or EIL estimate, IFC foundation/structural drawings with BBS, PEB tonnage, piling and ground-improvement design, door/window schedules, final plot plan, GAs for the 53 locations without one | 50–70 % |

These are estimates; they are re-measured with Gate 4 once the documents arrive.

---

## 7. Recommended plan

1. **Re-baseline the deliverable with the client.** From this pack the honest output is:
   - evidence-backed tender-stage quantities for the cells the pack supports;
   - validation findings (piping vs PMS, workbook defects);
   - a per-cell gap list naming the missing document.

   It is not a filled BOQ.
2. **Build F1–F4 first** (census, tag grammar, DELETED, dedupe): small, deterministic, query-time and testable. Then run the **Instrumentation** workbook end-to-end as the pilot: HITL #1 is already done, and it has the best evidence-to-effort ratio.
3. **F6 + F7 with the 27B model** for Tank (MDS vision + geometric weights), the second pilot.
4. **Piping attribute validation** against the PMS as its own deliverable. It is high value and nearly deterministic.
5. **Gate 4:** you spot-check about 30 cells per workbook, and accuracy is measured, not estimated.
6. Send the §6 request list to the client in parallel. Every arriving document raises the fill rate with no code change, because the pipeline is template- and document-agnostic.

Nothing in this plan re-runs the 10K-page processing.
