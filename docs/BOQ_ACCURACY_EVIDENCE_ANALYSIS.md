# HRRL BOQ Copilot: accuracy analysis, checked against the evidence

*Date: 2026-12-04.*

**Companion to** [`BOQ_DATA_SUFFICIENCY_REVIEW.md`](BOQ_DATA_SUFFICIENCY_REVIEW.md). The full per-domain audits, with 15–25 sampled rows each, are in [`boq_audit/`](boq_audit/) (method in [`AUDIT_METHOD.md`](boq_audit/AUDIT_METHOD.md)).

**Sources:** pack version `38ef30e8…` (10,706 pages), read-only. Methods: SQL on the graph, the stored per-page words (`words.json`) and PDF renders viewed by eye. Every page number below was looked up; numbers in **bold** were re-checked by the lead reviewer.

**Model assumption:** Qwen3.8 dense 27B (`qwen38`) for reasoning and vision. It affects only the **vision-dependent** cells, which are marked 👁. The endpoint was not serving during this analysis (HTTP 503), so the 👁 figures are expectations to be measured.

---

## 1. What "accuracy" means here

Three numbers are kept separate, because mixing them is how BOQ tools over-promise:

1. **Fill rate**: share of target cells that get a value backed by cited evidence.
2. **Correctness vs pack**: share of filled values equal (or within tolerance) to what the pack actually supports. This is what the pipeline controls.
3. **Agreement with the final BOQ**: share of filled values matching the contractor's eventual quantities. It is lower wherever detailed engineering changes the tender design. The pipeline cannot control it from this pack.

Tolerances:
- counts: exact;
- lengths and areas measured from drawings: ±15 %;
- calculated weights: ±10 %.

---

## 2. Accuracy per domain

| Domain | Fill rate | Correctness vs pack | Agreement with final BOQ (est.) | Confidence in these estimates |
|---|---|---|---|---|
| **Tank MTO** | 25 % (45 % incl. rough) | **≈90 %** within ±10 % | ≈60 % within ±10 % of the workbook's "NOW" | High for shell/bottom/roof (formula reproduces BID to the kg); medium for the rest |
| **Instrumentation** | 11 % (13 % 👁 with P&IDs) | **≈80–90 %** for valves and gas detectors; **≈70 %** overall exact | ≈70 % exact, ≈85 % within ±20 % | High: counts made tag by tag, DELETED columns handled |
| **Piping, quantities** | ≈4 % | ≈50–60 % | ≈50 % | Medium: 2 of 2 checkable existing values reproduced |
| **Piping, attribute validation** | ≈90 % of non-bolt rows | **≈95 %** | n/a (a check, not a quantity) | High: PMS is clean text (pp. 1261–1395) |
| **Electrical** | ≈5 % | ≈30–50 % | ≈30–40 % | Medium: every value rests on a design-rule assumption |
| **Civil** | ≈3–4 % | ≈55–65 % within ±15 % | lower ("guide drawings": contractor redesigns) | Medium |
| **Overall (quantity cells)** | **≈4 % (≈330 / ≈8,000)** | **≈62 % (≈200 correct cells)** | ≈50 % | — |

---

## 3. Evidence per domain (key rows)

### 3.1 Tank MTO: the most computable domain
| Row (sheet) | Evidence | Method | Pack-basis value | Check |
|---|---|---|---|---|
| COT shell plate | DS-3001 p. 8456 👁 (raster) + **ET-0001 p. 3233** (text: "S1=36, S2=30, S3=24…") | Σ π·(ID+t)·h·t·7850 | 685.5 t | 30-thk course = 122,130 kg; workbook NOW = 122,129.7 ✔ |
| CWDT shell | DS-3002 p. 3251 👁 | same | 57.1 t | BID rows 9870/7895/5921 reproduced to the kg ✔ (BID uses the older 12.5 m height) |
| SRT shell | DS-3003 p. 3249 👁 | same | 35.0 t | BID 33.0 / NOW 34.5 |
| FWT shell | DS-3004 p. 8454 👁 | same | 121.6 t | no Sheet1 block (template gap) |
| SRT / CWDT / FWT roof structure | EIL std 7-68-0668/0669/0670, pp. 5131–5133 👁 (scan) "WT. OF ROOF STR. … = 6.50 / 8.78 / 15.02 T" | direct read | stated | standard's upper diameter bound; −30…−50 % vs NOW |
| COT top/bottom deck | p. 8457 Table-1 "TOP DECK PLATE T 6" | disc area × t × ρ | 159.2 t each | — |
| Manways, nozzles, davits, platforms (~35 rows) | sizes are "BY FABRICATOR" / "HOLDS" (p. 8456) | — | `not_found` | correct abstention |

**Main risks:**
- **The rows name post-order vendor drawings** (VDR pp. 3176–3177). "020-T-1001~1012" is a **tank tag**, not a drawing number.
- **The tank data sheets are raster images.** Graph extraction captured only their title blocks, so these values depend on 👁 vision reads of thickness and width figures, or on ET-0001's text layer.

### 3.2 Instrumentation: best counts per item
Counting basis:
- unique tags in the BDEP process data sheets;
- unit 020 → COT, unit 010 → RT;
- classified by the **full function string**;
- **DELETED columns excluded**: **27 COT data-sheet pages carry DELETED, e.g. p. 7395 "020-PT-1501 DELETED"**.

| BOQ row | Evidence (pages) | COT / RT |
|---|---|---|
| 1.1 Pressure gauges (PI only) | **pp. 7396–7407; 7690, 7693, 7694** (e.g. "010-PI-1101 CRUDE OIL") | **31 / 6** |
| 1.2 Pressure transmitters (excl. TFMS) | pp. 7396–7403; 7690–7694 (PT/PI…) | 18 / 16 |
| 1.3 DP instruments | 020-PDT/PDI/PDAH-1627…; p. 7695 | 6 / 2 |
| 1.4 Orifice flow transmitters | DS-2316 p. 7543 "ORIFICE" | 3 / 0 |
| 1.5 Ultrasonic flowmeters | p. 7544 "ULTRASONIC"; pp. 7699–7700 | 3 / 3 |
| 1.7 Tuning-fork level switches | p. 7422 "TUNING FORK TYPE" | 13 / 0 |
| 1.14.1–3 TFMS radar / tank PT / multipoint TE | pp. 7391–7437, 7411; typical SK-12 p. 2503 | 28 / 12 / 14 |
| 3 HC gas detectors | pp. 7502–7534 (35 − 3 deleted); RT ×3 | 32 / 3 |
| 11.1 MOV gate | pp. 7471–7489 "GATE VALVE TYPE" (80 − 16 deleted) | 64 / 0 |
| 11.2 MOV ball | pp. 7710–7719 "BALL VALVE" | 0 / 26 |
| 11.5 ROSOV (triple-offset butterfly) | p. 7442 (16 − 3 deleted) | 13 / 0 |
| 11.6 PSV | COT 30 − 3 deleted; RT ×10 | 27 / 10 |
| 24.1 / 24.2 VHF handhelds / static radios | SOW p. 2703 "25 Nos." / "2 Nos." | 25 / – ; 2 / – |
| 13–23 tubing, JBs, cables, trays, glands, MCT, steel | requirement text only (cable/JB schedules are contractor deliverables) | `not_found` |

The two existing workbook values (rows 34–36 = 1/1) **agree** with the pack: 020-DT/DI-1801 (p. 7538) and 010-DI/DX-1201 (p. 7709).

**What a naive pipeline would get wrong (measured):**

| Item | Naive count | Correct count | Why |
|---|---|---|---|
| MOV | 80 | 64 | DELETED columns |
| PSV | 30 | 27 | DELETED columns |
| Pressure gauges | 49 | 31 | composite PT/PI tags counted as gauges |
| Level tags | (+3) | — | duplicate page DS-2219 (pp. 7435/7436) |

That gap is the difference between ≈40 % and ≈80 % correctness, which is why F1–F4 come first.

### 3.3 Piping: quantities absent; validation strong
- **Quantities:**
  - 0 isometrics, BOM tables or MTO in the pack. The 43 "isometric" mentions are all requirement text.
  - Countable from 👁 P&IDs (pp. 7377–7389, text as outlines): about 10–18 rows of blinds and spacers.
  - **2 existing values reproduced:**
    - row 285 (24″ blind with davit = 12): P&ID p. 7379 note 11, 24″ manway per tank manifold, × 12 tanks;
    - row 288 (4″ blind A93A = 48): note 10, 4 siphon drains per tank × 12.
- **Attribute validation** against the PMS B224-6-44-0005-9900 (**pp. 1261–1395, "PIPING MATERIAL SPECIFICATION … Page 1 of 131"**), which covers all 6 classes in the workbook. Conflicts found in a 24-row sample:
  - row 12: 1.5″ pipe, BE vs spec PE;
  - row 30: A3K 1″, SCH 80S vs spec 40S;
  - row 301: figure-8 blind, RF vs spec FF;
  - row 316: should be a figure-8, not spacer + blind.
- **Workbook internal errors:** 40 rows, e.g. row 22 (20″ with 450 mm) and rows 432–435 (identical bolt lengths).
- **Must exclude:** "Sample Piping GADs" pp. 7643–7651, which belong to another job (A849, 2016).

### 3.4 Electrical: structurally unfillable from a tender pack
- **The quantity sources are contractor deliverables:**
  - **p. 2161:** "Cable schedule, interface drawings, interconnection diagrams…";
  - **p. 2162:** "Contractor shall develop detailed drawings…".
- **The key drawings are listed but absent** (p. 2164): COT key SLD B224-020-16-50-00001 and area classification B224-020-16-50-06010.
- **Derivable by assumption only:**
  - tank earth connections: std 7-51-0108 p. 6548 👁 × tank diameters = 108, *if* connections = pits;
  - LCS counts from motor tags (type split unknown);
  - tray ≥ 6,500 m from "650 m approx." × 10 tiers (p. 2162);
  - LDB/ELDB = 1 per substation.
- **New find:** pp. 2155–2156 have a "Feeders for Owner's use … Quantity" table. A few feeder counts are stated; check them against the BOQ rows during the pilot.

### 3.5 Civil: location coverage is the limit
- **Only 8 of 61 location columns have a dimensioned GA:**

  | Building | Page |
  |---|---|
  | Admin | 2827 |
  | Watch Tower | 3253 |
  | Warehouse | 3254 |
  | Substation | 3255 |
  | Fire Station | 3256 |
  | Fire Water Pump House | 3257 |
  | Control Room | 3258 |
  | Gate House | 3259 |

  30 appear only as a footprint or symbol, 21 have no drawing, and no ground-improvement location has a quantity.
- **205 of 229 dept-81 "drawing" pages are geotechnical report plots** (B224-020-81-47).
- **Every GA is a "GUIDE DRAWING"** (verified on p. 3259, Note 1). Foundations, piles, concrete, reinforcement and steel (about 40 of the 105 item rows) cannot be filled for any location.
- **Measurable from GAs (👁 for outlined labels):** floor, ceiling and roof areas, door and window counts, finishes (the Gate House finishes schedule was read correctly in 6 of 6 runs on 2026-12-03).

| Measurement | Accuracy |
|---|---|
| Floor and roof areas from grid dimensions | 70–85 % within ±10 % |
| Door counts | 60–75 % exact (tags repeat across plan, elevation and legend) |
| Plaster and paint areas | 40–55 % within ±15 % |

- **The vision model's limit was observed on 2026-12-03:** the 9B model summed the Gate House dimension chain wrongly (answered 12,500; correct 34,800 mm). The 27B model is expected to do better. **Measurement should still be done by a deterministic calculator on extracted dimensions (F7), never by the model's arithmetic.**

---

## 4. Effect of the 27B model (expectation, to be measured)

| Vision-dependent task | Pages | Expected effect of 27B over 9B |
|---|---|---|
| Tank MDS shell-course tables (raster) | 3249–3252, 8454–8458 | Reliable reading of thickness and width figures. Values must still be cross-checked against ET-0001's text where available. |
| Outlined-text P&IDs (tags, notes) | 7377–7389, 7675–7680 | Tag OCR at ≥200 dpi; +2 % instrumentation fill; piping blind counts. |
| Scanned EIL standards (roof-structure weights, earthing tables) | 5131–5133, 6548 | Direct reads of stated weights and tables. |
| Civil outlined labels and dimension strings | 988, 1002, GAs | Better label reading. Arithmetic stays in `calc.py`. |

**What the model cannot change:** the ≈90 % of cells whose source document is absent. Model quality moves correctness on the ≈4 % that is fillable. It does not move the fill rate beyond the 👁 rows.

---

## 4b. Update 2026-12-04: census fixes F1–F4 + F10 implemented

**Where:** `src/eidos/copilot/census.py`, wired as the `census` node of the requirement graph. Ruleset `copilot_census` and prompt `copilot_census_planner` are in `config/seed/copilot/census.yaml`.

**What the census does:**
- enumerates every tag of the version (stored words, ~6.5 s for 10,706 pages, once per process);
- classifies composite tags as one instrument using a configurable ISA grammar;
- excludes DELETED columns, detected per column;
- re-joins tags cut by the cell width within the same text block;
- matches sub-type context ("GATE VALVE", "ORIFICE", "ULTRASONIC") per printed data sheet;
- dedupes by instrument;
- resolves rows that share tags (e.g. field PTs vs tank-farm PTs) with a sibling-allocation step, or reports the sharing as a `conflict`;
- takes area → unit codes (COT → 020, RT → 010) from the alias registry, approved at HITL #1 and never guessed.

**Deterministic validation on the real pack (read-only), against the hand audit:**

| Row | Census | Audit |
|---|---|---|
| 1.1 pressure gauges COT / RT | 31 / 6 | 31 / 6 ✓ |
| 1.3 DP instruments COT / RT | 6 / 2 | 6 / 2 ✓ |
| 1.4 orifice / 1.5 ultrasonic (COT) | 3 / 3 | 3 / 3 ✓ |
| 1.7 tuning-fork level switches | 13 | 13 ✓ |
| Level transmitters COT (TFMS 28 + 2) | 30 | 30 ✓ |
| 11.1 MOV gate (16 deleted excluded) | 64 | 64 ✓ |
| 11.2 MOV ball (RT) | 26 | 26 ✓ |
| 11.5 ROSOV | 13 | 13 ✓ |
| 11.6 PSV COT / RT | 27 / 10 | 27 / 10 ✓ |
| 3 HC gas detectors COT / RT | 32 / 3 | 32 / 3 ✓ |
| Pressure transmitters COT, before allocation | 30 = 18 field + 12 TFMS | split across rows 1.2 / 1.14.2 by allocation |

The **deterministic layer** (grammar, deleted columns, joins, context, dedupe) is therefore exact on every audited row. What remains model-dependent is only the **spec**: mapping a row's text to "which devices", and the sibling allocation. The pilot measures that.

## 5. How these estimates become measurements (Gate 4)

1. Implement F1–F4 (census, tag grammar, DELETED, dedupe), then run the **Instrumentation** workbook through the Copilot: HITL #1 → fill → HITL #2.
2. You check about 30 cells per workbook against the cited pages. Each cell's diagnosis panel already shows the evidence, calculation and validation.
3. Report for each domain:
   - precision of filled cells;
   - recall against the cells this document marks fillable;
   - unit and location errors;
   - `not_found` rate;
   - abstention correctness (no value where the pack has none).
4. Replace the estimates in §2 with the measured figures. Re-measure whenever the client supplies documents from the request list in the review.

**Regression anchors already known:**
- Instrumentation rows 34–36 (1/1);
- Piping rows 285 (12) and 288 (48);
- Tank BID shell rows (CWDT 9870/7895/5921, SRT 6317/4737);
- Instrumentation 1.1 = 31 / 6.
